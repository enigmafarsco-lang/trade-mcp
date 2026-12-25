#!/usr/bin/env python3
"""تریدر لایو قهرمان روی حساب دمو (Alpari / MT5) — همان الگوریتم استودیو.

این برنامه روی کامپیوتر خودتان اجرا می‌شود (جایی که MT5 نصب است)، از طریق
بریج فایل (Expert ‏TradeMCPFile) به ترمینال وصل می‌شود و الگوریتم نهایی
تحقیق را به‌صورت زنده اجرا می‌کند:

  * مادر = موتور baseline قهرمان (همان ChampionsPaperEngine استودیو، بدون
    شتاب‌دهنده)، با همان سایزینگ استودیو (risk_pct از اکوئیتی، کف/سقف لات
    پیش‌فرض موتور).
  * ده فرزند ترتیبی: کندل‌های رتبه‌دار 1..220 با ضرایب قدرت
    [10,10,9,8,7,6,5,4,3,2] — چیدمان (کندل‌ها + ساعت‌های بد) از داده‌ی
    تاریخی خودتان محاسبه و در فایل layout ذخیره می‌شود. قانون ترتیبی:
    اولین کندل انتخابی که R آن در بسته‌شدن آن کندل > 0 نباشد (یا مادر
    بسته شده باشد) بقیه‌ی فرزندهای آن مادر را متوقف می‌کند. فرزند با
    همان جهت مادر، استاپ روی استاپ اولیه‌ی مادر، و حجمی متناسب با
    ضریب × ریسک اولیه‌ی مادر باز می‌شود و با بسته‌شدن مادر بسته می‌شود.
  * فیلتر ساعت بد: باکت‌های نسبی سشن London/NewYork (بازشدن 08:00 محلی،
    باکت بد اگر روی همه‌ی مادرهای تاریخی net<0 و n>=5) — مادر در ساعت بد
    روی بروکر باز نمی‌شود (ولی در زنجیره‌ی ضرر حساب می‌شود، عین مرجع).
  * زنجیره‌ی ۳ ضرر: بعد از بسته‌شدن سومین ضرر متوالی، مادرهایی که در
    ۳۰۰۰ کندل M1 بعدی باز شوند رد می‌شوند (عین apply_cooldown مرجع).

ایمنی:
  * فقط حساب demo: اگر trade_mode حساب demo نباشد برنامه اصلاً شروع
    نمی‌شود و هیچ سفارشی نمی‌فرستد (هیچ سوییچ دورزدنی وجود ندارد).
  * هر سفارش از لحظه‌ی اول SL دارد؛ پوزیشن‌ها با magic جدا
    (مادر ‎770101، فرزند ‎770102) علامت می‌خورند و برنامه فقط همان‌ها را
    مدیریت می‌کند.
  * در هر شروع، پوزیشن‌های بازِ همین magicها بسته می‌شوند (شروع تمیز)؛
    زنجیره‌ی ضرر و تریگرها از فایل state بازیابی می‌شوند.
  * فایل STOP در پوشه‌ی state = توقف اضطراری: همه‌ی پوزیشن‌های خودمان
    بسته و برنامه خارج می‌شود.
  * حالت ‎--dry-run‎: اتصال و محاسبه و لاگ کامل، بدون هیچ سفارشی.

توجه‌ی صادقانه: رتبه‌بندی کندل‌های فرزند و ساعت‌های بد روی همان داده‌ی
تاریخی‌ای که به برنامه می‌دهید انتخاب می‌شوند (in-sample). این انتخاب
بهینه‌سازی روی گذشته است و سود آینده را تضمین نمی‌کند؛ اول روی دمو و با
ریسک پیش‌فرض موتور اجرا کنید و نتایج را با استودیو مقایسه کنید.

اجرا (از ریشه‌ی ریپو):
    python3 champions-offline/scripts/champions_live_trader.py \
        --files-dir "/path/to/MQL5/Files" \
        --history-csv "/path/to/XAUUSD_i_M1.csv"

پیش‌نیاز: Expert ‏TradeMCPFile روی یک چارت MT5 فعال باشد
(Algo Trading روشن و ‎InpAllowTrading=true‎).
"""
from __future__ import annotations

import argparse
import collections
import json
import math
import os
import signal
import sys
import time
import uuid
from datetime import datetime, time as dtime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from trade_mcp.worker_lock import live_worker_lock  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]          # champions-offline/
REPO = ROOT.parent                                   # repo root
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(REPO / "src"))

import champions_offline_report as cor  # noqa: E402  (KIT/snapshot paths)
import child_no_return_analysis as cna  # noqa: E402

MAX_CANDLE = 220
CHILD_COUNT = 10
MULTIPLIERS_BY_STRENGTH = [10.0, 10.0, 9.0, 8.0, 7.0, 6.0, 5.0, 4.0, 3.0, 2.0]
SESSIONS = [("London", "Europe/London", dtime(8, 0)),
            ("NewYork", "America/New_York", dtime(8, 0))]
CHAIN_TRIGGER_N = 3
CHAIN_COOLDOWN_CANDLES = 3000
MIN_BUCKET_N = 5


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def rel_bucket(ts, tz_name, open_time):
    """باکت نسبی سشن — عین child_ten_filter_stats.rel_bucket."""
    tz = ZoneInfo(tz_name)
    local = datetime.fromtimestamp(float(ts), tz=timezone.utc).astimezone(tz)
    open_dt = datetime(local.year, local.month, local.day,
                       open_time.hour, open_time.minute, tzinfo=tz)
    return int(math.floor((float(ts) - open_dt.timestamp()) / 3600.0))


def session_buckets(ts: float) -> list[str]:
    """The bucket that decided a mother's fate, written so it can be audited.

    "SKIPPED (bad-hour London)" is useless on its own: the user cannot tell
    whether the session clock, the broker clock or the log clock was wrong
    (2026-12-11). Print the bucket with the UTC, Tehran and local hour it was
    computed from, plus the bad buckets of the layout, so the arithmetic can be
    checked by reading one line.
    """
    out = []
    utc = datetime.fromtimestamp(float(ts), tz=timezone.utc)
    tehran = utc.astimezone(ZoneInfo("Asia/Tehran"))
    for sname, tz_name, open_time in SESSIONS:
        tz = ZoneInfo(tz_name)
        local = utc.astimezone(tz)
        hours_since_open = rel_bucket(ts, tz_name, open_time)
        out.append(f"{sname} bucket={hours_since_open:+d} "
                   f"[session opened {open_time.hour:02d}:{open_time.minute:02d} "
                   f"{tz_name}] UTC {utc:%H:%M} | Tehran {tehran:%H:%M} | "
                   f"local {local:%H:%M}")
    return out


def floor_step(v: float, step: float) -> float:
    if step <= 0:
        return float(v)
    return math.floor((float(v) + 1e-12) / step) * step


# ---------------------------------------------------------------- layout ---
def compute_layout(bars, spreads, idx, spec, *, symbol, risk_pct, capital,
                   commission):
    """چیدمان فرزندها + ساعت‌های بد، با همان فرمول‌های مرجع
    (child_ten_filter_stats) روی ریپلی baseline."""
    import bisect
    closes = [b[4] for b in bars]
    median_close = sorted(closes)[len(closes) // 2] if closes else 0.0
    min_h1_atr = 5.0 if "XAU" in symbol.upper() else median_close * 0.0015
    factory = lambda: cor.ChampionsPaperEngine(  # noqa: E731
        spec=spec, enable_accel_engines=False, risk_pct=risk_pct,
        min_h1_atr=min_h1_atr, initial_capital_usd=capital)
    res = cor.replay(bars, spreads, engine_factory=factory,
                     commission_per_lot=commission)
    moms = []
    for t in res.trades:
        e = dict(t)
        e["_open_idx"] = bisect.bisect_left(idx, int(t["opened_at"]))
        e["_close_idx"] = bisect.bisect_right(idx, int(t["closed_at"])) - 1
        e["_won"] = float(t.get("net_after_cost_usd") or 0.0) > 0
        got = cna.r_path(bars, idx, t)
        stop = t["initial_stop_dist_price"]
        vol = t.get("volume") or 0.0
        if got:
            oi, path = got
            e["_oi"] = oi
            e["_path"] = path
        else:
            e["_oi"] = e["_open_idx"]
            e["_path"] = None
        e["_vol"] = vol
        e["_conv"] = (t["initial_risk_usd"] / (stop * vol)) if vol and stop else 100.0
        for sname, tz_name, open_time in SESSIONS:
            e[f"_rel_{sname}"] = rel_bucket(t["opened_at"], tz_name, open_time)
        moms.append(e)
    moms.sort(key=lambda t: t["opened_at"])

    def child_net_1x(m, x):
        j = m["_oi"] + x
        sc = (spreads[j] if j < len(spreads) else 0.30) * m["_vol"] * m["_conv"]
        return (m["_path"][-1] - m["_path"][x]) * m["initial_risk_usd"] - sc

    tot = {}
    for m in moms:
        if not m["_path"]:
            continue
        last = len(m["_path"]) - 1
        for x in range(1, min(last, MAX_CANDLE + 1)):
            if m["_path"][x] <= 0.0:
                continue
            s, n = tot.get(x, (0.0, 0))
            tot[x] = (s + child_net_1x(m, x), n + 1)
    ranked = sorted(tot.items(), key=lambda kv: kv[1][0], reverse=True)
    chosen = [(x, s, n) for x, (s, n) in ranked[:CHILD_COUNT]]
    assignment = {int(x): float(mm)
                  for (x, _s, _n), mm in zip(chosen, MULTIPLIERS_BY_STRENGTH)}

    bad = {}
    for sname, _tz, _ot in SESSIONS:
        stats = {}
        for t in moms:
            d = stats.setdefault(t[f"_rel_{sname}"], [0, 0.0])
            d[0] += 1
            d[1] += float(t["net_after_cost_usd"])
        bad[sname] = sorted(b for b, (n, net) in stats.items()
                            if net < 0 and n >= MIN_BUCKET_N)

    return {
        "version": 1,
        "symbol": symbol,
        "mothers": len(moms),
        "candles": {str(k): v for k, v in sorted(assignment.items())},
        "bad_buckets": bad,
        "min_r": 0.0,
    }


# ---------------------------------------------------------------- buckets --
class _Bucket:
    __slots__ = ("key", "o", "h", "l", "c", "v", "n")

    def __init__(self, key, bar):
        self.key = key
        self.o, self.h, self.l, self.c, self.v = bar[1], bar[2], bar[3], bar[4], bar[5]
        self.n = 1

    def add(self, bar):
        self.h = max(self.h, bar[2])
        self.l = min(self.l, bar[3])
        self.c = bar[4]
        self.v += bar[5]
        self.n += 1

    def row(self):
        return [float(self.key), self.o, self.h, self.l, self.c, self.v]


# ---------------------------------------------------------------- trader ---
class LiveTrader:
    def __init__(self, mt5, a):
        self.mt5 = mt5
        self.a = a
        self.symbol = a.symbol
        self.state_dir = Path(a.state_dir).expanduser()
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.log_file = self.state_dir / "trader.log"
        self.state = self._load_state()
        self.layout = None
        self.eng = None
        self.spec = None
        self.sym = None          # symbol_info dict
        self.multiplier = 0.0
        self.digits = 2
        self.vol_min = 0.01
        self.vol_max = 1.0
        self.vol_step = 0.01
        self.mothers = {}        # engine name -> ctx dict
        self.b5 = self.b15 = self.b60 = None
        self.m5: list = []
        self.m15: list = []
        self.h1: list = []
        self.last_fed_ts = 0     # last closed M1 bar ts fed to buckets
        self.last_bid = 0.0
        self.last_ask = 0.0
        self.last_tick_ts = 0.0
        # The EA returns broker SERVER time (tick.time, rate.time, deals).
        # Session hours are UTC rules, so this offset is measured and removed
        # before any bucket math — see measure_server_offset().
        self.server_offset = 0.0
        self.server_offset_source = "not measured yet"
        self.warmup = True
        self._last_reconcile = 0.0
        self._loops = 0
        self.stop_requested = False
        self._log_lines = collections.deque(maxlen=400)
        self._ea_down_since = None      # first EA timeout of the current outage
        self._ea_notice_at = 0.0        # last "EA still down" reminder
        self.last_account = None
        # Market-data freshness. The M1 bars are gated on the tick timestamp
        # (``b[0] + 60 <= last_tick_ts``), so a tick that stops advancing freezes
        # the whole engine silently: no new bar, no signal, no log line, no error.
        # 2026-12-15: the EA's last tick was 10:13Z while the engine had started at
        # 12:35Z and the terminal reported ``terminal_connected: False`` — the app
        # sat "4/4 RUNNING, 0 trades" for hours. The freeze is measured here and
        # written to state.json so the Studio can say it instead of being silent.
        self.feed: dict = {
            "last_tick_ts": 0.0, "last_tick_utc": "", "bid": 0.0, "ask": 0.0,
            "frozen_seconds": 0.0, "terminal_connected": None, "ea_login": None,
            "updated": "",
        }
        self._feed_frozen_since: float | None = None
        self._feed_warn_at = 0.0
        self._feed_status_warn_at = 0.0
        self._feed_login_warn_at = 0.0
        self._last_status_check = 0.0
        self._last_status_persist = 0.0

    # ------------------------------------------------------------- signals
    def _install_signal_handlers(self):
        """SIGTERM/SIGINT = stop like a STOP file, not like a trip on a cable.

        The Studio stops a worker with SIGINT. Without this handler the loop is
        killed wherever it is: an open request never logs its answer, and the
        state file is not written. Turning the signal into "finish this step,
        write state, exit WITHOUT closing anything" makes a restart safe — the
        broker keeps the SL/TP, and the next start adopts the position.

        This docstring used to say "flatten only my own positions", and the log
        line said "flattening my own positions, then exit" long after the code
        stopped doing it. A message like that is what makes an operator believe
        the trade was closed when it is still open (2026-12-11).
        """
        def _handle(signum, _frame):
            if self.stop_requested:
                return            # second signal: the loop is allowed to die
            self.stop_requested = True
            try:
                name = signal.Signals(signum).name
            except ValueError:
                name = str(signum)
            self.log(f"signal {name} received -> finishing the current step and "
                     "exiting WITHOUT closing: positions stay open with their "
                     "SL/TP on the broker")

        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                signal.signal(sig, _handle)
            except (ValueError, OSError):
                pass          # not the main thread: nothing to install

    # ------------------------------------------------------------ logging
    def log(self, msg):
        line = f"[{now_iso()}] {msg}"
        print(line, flush=True)
        self._log_lines.append(line)
        try:
            with open(self.log_file, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass

    def _code_version(self) -> str:
        """Short git stamp of the code that is actually running.

        The user's ritual starts the Studio (stop -> stop -> pull -> start), but
        an engine process that was already alive keeps running the OLD file on
        disk. Printing the version into the log makes "am I on the new code?"
        answerable instead of guessable.
        """
        try:
            import subprocess
            out = subprocess.run(
                ["git", "-C", str(Path(__file__).resolve().parents[2]),
                 "log", "-1", "--format=%h %ad", "--date=short"],
                capture_output=True, text=True, timeout=2.0)
            return (out.stdout or "").strip() or "unknown"
        except Exception:  # noqa: BLE001 - never block the engine on this
            return "unknown"

    def _archive_previous_run(self):
        """Keep yesterday's log, but move it out of today's view.

        trader.log was appended forever, so days of buffer piled up and the
        Studio showed yesterday's outage (2026-12-10: 1330 timeouts) as if it
        were happening now. On each start the old file becomes
        trader-<stamp>.log next to it: nothing is deleted, today starts clean.
        """
        try:
            if self.log_file.exists() and self.log_file.stat().st_size > 0:
                stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
                self.log_file.rename(
                    self.log_file.with_name(f"{self.log_file.stem}-{stamp}.log"))
        except OSError:
            pass

    # -------------------------------------------------------------- state
    def _load_state(self):
        p = self.state_dir / "state.json"
        if p.exists():
            try:
                return json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                pass
        return {"loss_streak": 0, "triggers": [], "stats": {}}

    def persist(self):
        self.state["updated"] = now_iso()
        p = self.state_dir / "state.json"
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(json.dumps(self.state, ensure_ascii=False, indent=1),
                       encoding="utf-8")
        os.replace(tmp, p)

    def bump(self, key, n=1):
        st = self.state.setdefault("stats", {})
        st[key] = int(st.get(key, 0)) + n

    # ------------------------------------------------------------- feed state
    def _track_feed(self, tick):
        """Say when the market-data feed freezes, and read the terminal's own flag.

        A frozen tick is not an exception: ``on_tick`` still runs, ``on_bars``
        never does (no new M1 bar passes ``b[0] + 60 <= last_tick_ts``), and the
        engine waits forever with nothing in the log. This measures the gap and
        writes it to ``state.json`` (the Studio reads it), so "no trades" is
        either explained by the engine's own last bar or by a dead feed.
        """
        raw = float((tick or {}).get("time") or 0.0)
        if raw and raw > float(self.feed.get("last_tick_ts") or 0.0):
            self.feed.update(
                last_tick_ts=raw,
                last_tick_utc=datetime.fromtimestamp(
                    self.to_utc(raw), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                bid=self.last_bid, ask=self.last_ask, frozen_seconds=0.0)
            self._feed_frozen_since = None
        else:
            if self._feed_frozen_since is None:
                self._feed_frozen_since = time.time()
            frozen = time.time() - self._feed_frozen_since
            self.feed["frozen_seconds"] = round(frozen, 1)
            if frozen >= 90.0 and time.time() - self._feed_warn_at >= 300.0:
                self._feed_warn_at = time.time()
                self.log(f"WARN market data frozen: the EA's last tick for "
                         f"{self.symbol} is {self.feed['last_tick_utc'] or 'unknown'} "
                         f"(bid={self.feed['bid']} ask={self.feed['ask']}) and has not "
                         f"advanced for {int(frozen)}s -> no new M1 bars, no entries. "
                         f"Check the MT5 broker connection and Algo Trading.")
        # The EA's own connection flag, read at most every 30 s (it is a file read
        # plus a dict lookup; the point is to not spam the log, not to save I/O).
        if time.time() - self._last_status_check >= 30.0:
            self._last_status_check = time.time()
            try:
                st = self.mt5.status() or {}
            except Exception:                               # noqa: BLE001
                st = {}
            # FileBridge puts the EA's status.json at ``ea_hello``; the native
            # bridge puts the same flag there. Read both, so neither transport
            # silently reports "unknown" while the terminal is disconnected.
            hello = st.get("ea_hello") if isinstance(st.get("ea_hello"), dict) else {}
            conn = hello.get("terminal_connected")
            if conn is None:
                conn = st.get("terminal_connected")
            self.feed["terminal_connected"] = conn
            login = hello.get("login", st.get("login"))
            self.feed["ea_login"] = login
            if conn is False and time.time() - self._feed_status_warn_at >= 300.0:
                self._feed_status_warn_at = time.time()
                self.log("WARN EA reports terminal_connected=False -> the terminal is "
                         "not connected to the broker: quotes are frozen and no order "
                         "can be filled. Reconnect MT5 (the app can restart it).")
            # A terminal that is up but not logged in can never quote or fill; say
            # it once, because "restart the terminal" will not log anyone in.
            if (login is not None and str(login) == "0"
                    and time.time() - self._feed_login_warn_at >= 300.0):
                self._feed_login_warn_at = time.time()
                self.log("WARN EA reports login=0 -> the terminal is not logged in to "
                         "the broker: no quotes, no orders. Log in inside MetaTrader "
                         "(the app cannot enter the account password).")
        self.feed["updated"] = now_iso()

    def _persist_status(self):
        """Write the live feed/snapshot block so the Studio can show WHY it is quiet."""
        self.state["feed"] = dict(self.feed)
        try:
            self.state["engine_snapshot"] = dict(self.eng.last_snapshot) if self.eng else {}
        except Exception:                                   # noqa: BLE001
            self.state["engine_snapshot"] = {}
        self.persist()

    # ------------------------------------------------------------- guards
    def check_demo_account(self):
        acct = self.mt5.account_info()
        mode = str(acct.get("trade_mode", "")).strip().lower()
        login = acct.get("login")
        if mode != "demo":
            raise SystemExit(
                f"STOP: account {login} trade_mode={mode!r} is NOT demo. "
                "This trader only runs on demo accounts.")
        self.log(f"account ok: login={login} DEMO balance={acct.get('balance')} "
                 f"equity={acct.get('equity')} currency={acct.get('currency')}")
        self.last_account = acct
        return acct

    # -------------------------------------------------------------- setup
    def setup_symbol_and_engine(self, balance):
        info = self.mt5.symbol_info(self.symbol)
        if not info:
            raise SystemExit(f"STOP: symbol_info empty for {self.symbol}")
        self.sym = info
        self.digits = int(info.get("digits") or 2)
        self.vol_min = float(info.get("volume_min") or 0.01)
        self.vol_max = float(info.get("volume_max") or 1.0)
        self.vol_step = float(info.get("volume_step") or 0.01)
        self.spec = dict(info)
        capital = float(self.a.capital) if self.a.capital > 0 else float(balance or 1000.0)
        min_h1_atr = float(self.a.min_h1_atr)
        if min_h1_atr <= 0:
            if "XAU" in self.symbol.upper():
                min_h1_atr = 5.0
            else:
                px = float(info.get("bid") or info.get("ask") or 0.0)
                min_h1_atr = px * 0.0015 if px > 0 else 5.0
        self.min_h1_atr = min_h1_atr
        self.eng = cor.ChampionsPaperEngine(
            spec=self.spec, symbol=self.symbol, enable_accel_engines=False,
            risk_pct=self.a.risk, min_h1_atr=min_h1_atr,
            initial_capital_usd=capital)
        self.multiplier = float(self.eng.multiplier)
        if self.multiplier <= 0:
            raise SystemExit("STOP: engine multiplier <= 0 (bad spec/pricing basis)")
        # The lot is sized from this number, so print it next to the account
        # balance it was supposed to come from (2026-12-11: 0.02 x 1437 = $28.74
        # risk on a 2410 balance is 1.19%, not the configured 1.5% — the engine
        # was started with a capital that is not the live balance).
        _live = float(balance or 0.0)
        self.log(f"capital for sizing: engine={capital:.2f} risk={self.a.risk}% "
                 f"-> risk/1x-lot at this stop = {capital * self.a.risk / 100.0:+.2f} USD"
                 + ("" if not _live else f" | live balance={_live:.2f}"
                    f" (differs from the engine capital by {capital - _live:+.2f} — "
                    f"set --capital 0 to size from the live balance)")
                 if _live and abs(capital - _live) > 0.01 else "")
        # The exact fields the sizing math reads, printed once: a tape replay
        # must use THESE numbers, not invented ones (contract_size/tick_value
        # of the broker's own symbol_info).
        self.log("spec: " + json.dumps({
            "symbol": self.symbol,
            "trade_contract_size": info.get("trade_contract_size"),
            "trade_tick_size": info.get("trade_tick_size"),
            "trade_tick_value": info.get("trade_tick_value"),
            "point": info.get("point"), "digits": self.digits,
            "volume_min": self.vol_min, "volume_step": self.vol_step,
            "volume_max": self.vol_max,
            "currency_profit": info.get("currency_profit"),
            "trade_calc_mode": info.get("trade_calc_mode"),
            "pricing_basis": self.eng.pricing_basis,
            "multiplier": self.multiplier,
        }, ensure_ascii=False))
        # Include the full numbers in the very same line: the tape replay reads
        # this line from a log written by an EARLIER build, so a separate
        # "spec: {...}" line is not enough (2026-12-11: "spec: not found" on a
        # machine whose engine has been running since before that line existed).
        self.log(f"spec: {self._spec_line(info, capital)}")
        self.log(f"symbol {self.symbol}: digits={self.digits} "
                 f"vol {self.vol_min}..{self.vol_max} step {self.vol_step} "
                 f"contract={info.get('trade_contract_size')} "
                 f"tick_value={info.get('trade_tick_value')} "
                 f"tick_size={info.get('trade_tick_size')} "
                 f"point={info.get('point')} "
                 f"pricing_basis={self.eng.pricing_basis} multiplier={self.multiplier} "
                 f"engine_capital={capital} min_h1_atr={min_h1_atr}")

    def _spec_line(self, info, capital) -> str:
        """One JSON line with every number the sizing math reads."""
        return json.dumps({
            "symbol": self.symbol,
            "trade_contract_size": info.get("trade_contract_size"),
            "trade_tick_size": info.get("trade_tick_size"),
            "trade_tick_value": info.get("trade_tick_value"),
            "point": info.get("point"), "digits": self.digits,
            "volume_min": self.vol_min, "volume_step": self.vol_step,
            "volume_max": self.vol_max,
            "currency_profit": info.get("currency_profit"),
            "trade_calc_mode": info.get("trade_calc_mode"),
            "pricing_basis": getattr(self.eng, "pricing_basis", ""),
            "multiplier": self.multiplier,
            "engine_capital_usd": float(capital or 0.0),
        }, ensure_ascii=False)

    def load_or_compute_layout(self):
        lp = Path(self.a.layout_file).expanduser() if self.a.layout_file \
            else self.state_dir / "layout.json"
        if lp.exists() and not self.a.refresh_layout:
            self.layout = json.loads(lp.read_text(encoding="utf-8"))
            self.log(f"layout loaded from {lp}: candles={self.layout['candles']} "
                     f"bad={self.layout['bad_buckets']}")
            if self._layout_is_stale():
                self.log("layout STALE: it was learnt on a different capital or an "
                         "older build -> recomputing it (a stale layout refuses "
                         "hours the live account never proved bad)")
                self.layout = None
            else:
                return
        if not self.a.history_csv:
            raise SystemExit(
                "STOP: no layout file and no --history-csv to compute it from. "
                "Copy + compile the exporter (bash scripts/setup_mql5), run it once "
                "in MT5 (Navigator -> Scripts -> ExportSymbolsM1), then pass "
                f"--history-csv \"<MQL5/Files>/{self.symbol}_m1_2024_2026.csv\"")
        csv_path = Path(self.a.history_csv).expanduser()
        self.log(f"computing layout from {csv_path} (baseline replay, "
                 f"{self.a.risk}% risk) — this can take a few minutes…")
        bars, spreads, idx = cna.load_bars(csv_path)
        self.log(f"layout replay: {len(bars)} M1 bars "
                 f"({datetime.fromtimestamp(bars[0][0], timezone.utc):%Y-%m-%d} .. "
                 f"{datetime.fromtimestamp(bars[-1][0], timezone.utc):%Y-%m-%d}) — "
                 f"this is the one-off step; the next starts reuse it")
        spec = cor.load_spec(csv_path, None)
        capital = float(self.a.capital or 0.0) or float(
            (self.last_account or {}).get("balance") or 0.0) or 1000.0
        self.layout = compute_layout(
            bars, spreads, idx, spec, symbol=self.symbol,
            risk_pct=self.a.risk, capital=capital,
            commission=self.a.commission)
        # Provenance, so the next start can tell a fresh layout from a stale one.
        self.layout["engine_capital_usd"] = float(capital)
        self.layout["clock_fix"] = "server-offset measured from server_epoch"
        self.layout["built_utc"] = now_iso()
        lp.parent.mkdir(parents=True, exist_ok=True)
        lp.write_text(json.dumps(self.layout, ensure_ascii=False, indent=1),
                      encoding="utf-8")
        self.log(f"layout computed on {len(bars)} bars / "
                 f"{self.layout['mothers']} mothers -> {lp}: "
                 f"candles={self.layout['candles']} bad={self.layout['bad_buckets']}")

    # -------------------------------------------------------------- clocks
    def measure_server_offset(self):
        """Broker server clock minus UTC, in seconds — measured, never assumed.

        Every timestamp the EA hands over (``tick.time``, ``rate.time``, deal
        times) is broker *server* time, while the session rules ("London opened
        at 08:00") are UTC rules. Until 2026-12-11 the trader compared server
        epochs to them directly, so every bucket was shifted by the broker
        offset: a mother at 06:20 UTC was bucketed as 08:20 local and could be
        refused by an hour the layout had never marked bad. The refused
        mothers of that day were exactly this bug, not a strategy choice.
        """
        off, src = None, ""
        try:
            hello = (self.mt5.status() or {}).get("ea_hello") or {}
            # server_epoch is broker wall-clock time, so the offset is
            # server_epoch - now. Never TimeCurrent()-TimeGMT(): inside the
            # terminal (under Wine) TimeGMT() was an hour off, and that hint
            # put the same instant on two different clocks (2026-12-11).
            server = hello.get("server_epoch")
            if server:
                off = round((float(server) - time.time()) / 900.0) * 900
                src = "EA status.json server_epoch vs host clock (rounded to 15 min)"
            else:
                off = hello.get("server_offset_seconds")
                src = "EA status.json server_offset_seconds (hint, no server_epoch)"
        except Exception:                                  # noqa: BLE001
            off = None
        if off is None:
            # Fallback: compare the broker's own tick clock with the host clock
            # and round to the nearest 15 min (all brokers sit on :00/:30/:45).
            try:
                raw = float((self.mt5.tick(self.symbol) or {}).get("time") or 0)
                if raw > 0:
                    off = round((raw - time.time()) / 900.0) * 900
                    src = "tick time vs host clock (rounded to 15 min)"
            except Exception:                              # noqa: BLE001
                off = None
        if off is None:
            self.server_offset = 0.0
            self.server_offset_source = "UNKNOWN -> 0 (session math may be shifted)"
            self.log("WARN broker server offset could not be measured: assuming 0. "
                     "Session buckets may be shifted until the EA answers.")
            return 0.0
        self.server_offset = float(off)
        self.server_offset_source = src
        self.log(f"broker server offset: {self.server_offset:+.0f}s "
                 f"({self.server_offset / 3600.0:+.2f}h) from {src} -> every "
                 f"timestamp from the EA is shifted to UTC before session math "
                 f"and before it is logged")
        return self.server_offset

    def to_utc(self, server_ts) -> float:
        """Broker server epoch -> UTC epoch (the clock every rule uses)."""
        try:
            return float(server_ts) - float(self.server_offset)
        except (TypeError, ValueError):
            return time.time()

    def tick_utc(self, tick) -> float:
        raw = (tick or {}).get("time")
        return self.to_utc(raw) if raw else time.time()

    # -------------------------------------------------------- layout sanity
    def _layout_is_stale(self) -> bool:
        """Was this layout learnt for another balance, or by an older build?

        The layout is a file on disk, so it survives restarts and updates. A
        layout computed for 1916 USD made the engine size the lot from 1916 while
        the account holds 2413 (2026-12-11: 28.74 risk instead of 36.16), and a
        layout computed before the clock fix keeps refusing the shifted hours.
        Recomputing is 30 s; obeying a stale file is a wrong trade.
        """
        lay = self.layout or {}
        reasons = []
        cap = lay.get("engine_capital_usd")
        live = float((self.last_account or {}).get("balance") or 0.0)
        if cap and live and abs(float(cap) - live) / live > 0.02:
            # NOT a reason to recompute: the candle multipliers and the bad hours
            # are scale-free, and the lot itself is sized from the live capital
            # at run time. A balance that moves with every trade would otherwise
            # trigger a multi-minute replay on every restart (2026-12-11).
            self.log(f"layout note: it was learnt for {float(cap):.2f} and the "
                     f"balance is {live:.2f}; the lot uses the live balance, so "
                     f"this is only a note. To re-learn it for this balance: "
                     f"--refresh-layout")
        if not lay.get("clock_fix"):
            reasons.append("no clock marker (learnt before the server-clock fix)")
        self._stale_reasons = reasons
        if reasons:
            self.log("layout check: " + "; ".join(reasons))
        return bool(reasons)

    # ------------------------------------------------------------- orders
    def broker_positions(self):
        try:
            return self.mt5.positions()
        except Exception as e:
            # One line per outage: this is called every reconcile (15 s), so
            # logging each failure buried the whole file (2026-12-10).
            self._pos_fail = getattr(self, "_pos_fail", 0) + 1
            if self._pos_fail == 1:
                self.log(f"WARN positions() failed: {e} -> EA not answering; "
                         "further identical failures are counted, not logged")
            return []

    def our_positions(self):
        magics = {int(self.a.magic_mother), int(self.a.magic_child)}
        return [p for p in self.broker_positions()
                if int(p.get("magic") or 0) in magics
                and p.get("symbol") == self.symbol]

    def stop_and_exit(self, how):
        """Leave WITHOUT closing anything, and say what was left open.

        One method for every stop path (STOP file, SIGINT/SIGTERM): the message
        and the behaviour cannot drift apart, which is what happened when the
        log still promised a flatten months after the code stopped doing it
        (2026-12-11). The broker SL/TP stay on the positions; the next start
        adopts them.
        """
        own = self.our_positions()
        self.log(f"{how} -> exit WITHOUT closing ({len(own)} own position(s) left "
                 f"open, SL/TP stay on the broker"
                 + (": " + ", ".join(f"ticket={p.get('ticket')}" for p in own)
                    if own else "") + ")")
        self.persist()
        return 0

    def flatten_own(self, why):
        """Close our own positions — only when a HUMAN asks for it.

        Never called from a stop path: see the STOP-file and signal branches.
        """
        if self.a.dry_run:
            self.log(f"[dry-run] flatten_own skipped ({why})")
            return
        for p in self.our_positions():
            try:
                r = self.mt5.close_position(int(p["ticket"]))
                self.log(f"flatten ({why}) ticket={p['ticket']} -> {r}")
            except Exception as e:
                self.log(f"ERROR flatten ticket={p.get('ticket')}: {e}")

    def open_broker(self, *, side, volume, sl, tp, magic, comment):
        vol = floor_step(float(volume), self.vol_step)
        vol = max(self.vol_min, min(self.vol_max, vol))
        sl = round(float(sl or 0.0), self.digits)
        tp = round(float(tp or 0.0), self.digits)
        if self.a.dry_run:
            self.log(f"[dry-run] OPEN {side} {vol} {self.symbol} sl={sl} tp={tp} "
                     f"magic={magic} comment={comment}")
            return -1
        # v1.02: one order per (bar, magic, side, comment). When an exception
        # interrupts a bar the engine re-runs that bar; the old code then sent
        # the same open again (2026-12-11 11:01: 828, 829 and 830 were three
        # sells from one signal). A key that was already sent is never re-sent.
        sent = self.__dict__.setdefault("_open_keys", set())
        key = (getattr(self, "last_fed_ts", None), int(magic), side, comment)
        if key in sent:
            self.log(f"OPEN skipped: already sent for this bar ({comment}, {side})")
            return None
        sent.add(key)
        try:
            r = self.mt5.open_order(self.symbol, side, vol, sl=sl, tp=tp,
                                    comment=comment, magic=int(magic))
        except Exception as e:
            # Unknown outcome: the EA may still execute the request. Look at the
            # broker before doing anything else; never send a second order here.
            self.log(f"OPEN UNKNOWN ({e}) -> checking broker, NOT re-sending")
            found = [q for q in self.our_positions()
                     if int(q.get("magic") or 0) == int(magic) and str(q.get("type")) == side]
            if found:
                t = int(max(found, key=lambda q: int(q.get("time") or 0))["ticket"])
                self.log(f"OPEN UNKNOWN resolved: broker has position ticket={t}")
                return t
            return None
        ticket = None
        if isinstance(r, dict):
            ticket = r.get("position") or r.get("ticket") or r.get("order")
        if not ticket:
            # fall back: newest own position with this magic/side
            cands = [p for p in self.our_positions()
                     if int(p.get("magic") or 0) == int(magic)
                     and str(p.get("type")) == side]
            if cands:
                ticket = int(max(cands, key=lambda p: int(p.get("time") or 0))["ticket"])
        self.log(f"OPEN {side} {vol} {self.symbol} sl={sl} tp={tp} magic={magic} "
                 f"comment={comment} -> ticket={ticket} resp={r}")
        return int(ticket) if ticket else None

    def close_ticket(self, ticket, why):
        if not ticket or int(ticket) < 0:
            return
        if self.a.dry_run:
            self.log(f"[dry-run] CLOSE ticket={ticket} ({why})")
            return
        try:
            r = self.mt5.close_position(int(ticket))
            self.log(f"CLOSE ticket={ticket} ({why}) -> {r}")
        except Exception as e:
            msg = str(e)
            # The EA answers "not_found" when the terminal has no OPEN position
            # with this ticket. That is the broker having already closed it — a
            # stop_loss/take_profit, or an earlier close request that succeeded.
            # Flat is the goal and flat is already true, so this is a success,
            # not a failure: 2026-12-17 ETH's stop_loss closed the mother and both
            # children, and the log called all three confirmed closes "WARN".
            if "not found" in msg.lower():
                self.log(f"CLOSE ticket={ticket} ({why}) -> already closed on the "
                         f"broker, nothing to do ({msg})")
                self.bump("closes_already_closed")
            else:
                self.log(f"WARN close ticket={ticket} ({why}): {msg}")

    # ------------------------------------------------------- event logic
    def mother_skip_reason(self, pos):
        opened = float(pos["opened_at"])
        for sname, tz_name, open_time in SESSIONS:
            if rel_bucket(opened, tz_name, open_time) in \
                    set(self.layout["bad_buckets"].get(sname, [])):
                return f"bad-hour {sname}"
        if not getattr(self.a, "no_chain", False):
            entry_bar = int(opened // 60)
            for trig in self.state.get("triggers", []):
                if 0 < entry_bar - int(trig) <= CHAIN_COOLDOWN_CANDLES:
                    return f"3-loss chain cooldown (trigger bar {trig})"
        if self.a.max_spread > 0 and self.last_ask - self.last_bid > self.a.max_spread:
            return f"spread {self.last_ask - self.last_bid:.3f} > {self.a.max_spread}"
        return None

    def handle_events(self, events):
        for ev in events:
            kind = ev.get("type")
            if kind == "OPEN":
                self.on_mother_open(ev["position"])
            elif kind == "TRAIL":
                ctx = self.mothers.get(ev.get("engine"))
                if ctx and ctx.get("traded") and ctx.get("ticket"):
                    new_stop = round(float(ev["new_stop"]), self.digits)
                    if not self.a.dry_run:
                        try:
                            self.mt5.modify_position(int(ctx["ticket"]),
                                                     sl=new_stop,
                                                     tp=float(ctx.get("tp") or 0.0))
                        except Exception as e:
                            self.log(f"WARN trail modify {ctx['ticket']}: {e}")
                    self.log(f"TRAIL {ev.get('engine')} ticket={ctx['ticket']} "
                             f"new_stop={new_stop}")
            elif kind == "CLOSE":
                self.on_mother_close(ev["trade"])

    def on_mother_open(self, pos):
        eng_name = pos["engine"]
        skip = self.mother_skip_reason(pos)
        ctx = {
            "engine": eng_name, "side": pos["side"], "traded": skip is None,
            "entry": float(pos["entry"]), "stop0": float(pos["stop"]),
            "stop_dist": float(pos["initial_stop_dist_price"]),
            "risk_usd": float(pos["initial_risk_usd"]),
            "entry_bar": int(float(pos["opened_at"]) // 60),
            "opened_at": float(pos["opened_at"]),
            "tp": float(pos.get("tp") or 0.0),
            "ticket": None, "children": {}, "child_ptr": 0, "blocked": False,
        }
        self.mothers[eng_name] = ctx
        if skip:
            self.bump("mothers_skipped")
            self.log(f"MOTHER {eng_name} {pos['side']} entry={pos['entry']} "
                     f"SKIPPED ({skip}) — shadow only, no order sent")
            self.log(f"  session math for {eng_name}: " + " | ".join(session_buckets(pos["opened_at"])))
            bad = self.layout.get("bad_buckets") or {}
            self.log(f"  layout bad buckets: {bad} (bucket numbers above; a "
                     f"'bad-hour' skip means one of these matched)")
            self.log(f"  spread check for {eng_name}: spread={self.last_ask - self.last_bid:.5f} "
                     f"max_spread={self.a.max_spread} "
                     f"({'blocks' if self.a.max_spread > 0 and self.last_ask - self.last_bid > self.a.max_spread else 'does not block'})")
            return
        ticket = self.open_broker(
            side=pos["side"], volume=float(pos["volume"]), sl=pos["stop"],
            tp=pos.get("tp") or 0.0, magic=self.a.magic_mother,
            comment=f"CHM-{eng_name}"[:31])
        ctx["ticket"] = ticket
        if not self.a.dry_run and not ticket:
            ctx["traded"] = False
            self.log(f"ERROR: mother order for {eng_name} was not placed "
                     f"(no ticket) -> treated as shadow, no children")
        self.bump("mothers_opened")
        self.log(f"MOTHER {eng_name} {pos['side']} vol={pos['volume']} "
                 f"entry={pos['entry']} stop={pos['stop']} "
                 f"risk=${pos['initial_risk_usd']} ticket={ticket}")
        self.persist()

    def on_mother_close(self, trade):
        eng_name = trade["engine"]
        ctx = self.mothers.pop(eng_name, None)
        net_after = float(trade.get("net_pnl_usd") or 0.0) \
            - float(self.a.commission) * float(trade.get("volume") or 0.0)
        won = net_after > 0
        # --- chain state: every virtual mother counts (exact reference) ---
        if won:
            self.state["loss_streak"] = 0
        else:
            self.state["loss_streak"] = int(self.state.get("loss_streak", 0)) + 1
            if self.state["loss_streak"] == CHAIN_TRIGGER_N and \
                    not getattr(self.a, "no_chain", False):
                trig_bar = int(float(trade["closed_at"]) // 60)
                self.state.setdefault("triggers", []).append(trig_bar)
                self.state["triggers"] = self.state["triggers"][-20:]
                self.log(f"CHAIN TRIGGER: 3 consecutive losses at bar {trig_bar} "
                         f"-> mothers blocked for {CHAIN_COOLDOWN_CANDLES} candles")
        if ctx and ctx.get("traded"):
            for x, tk in list(ctx["children"].items()):
                self.close_ticket(tk, f"mother {eng_name} closed")
            self.close_ticket(ctx.get("ticket"), f"mother {eng_name} closed "
                              f"({trade.get('exit_reason')})")
            self.bump("mothers_closed")
            self.log(f"MOTHER CLOSED {eng_name} net_after_cost={net_after:.2f} "
                     f"won={won} reason={trade.get('exit_reason')} "
                     f"children={len(ctx['children'])}")
        else:
            self.log(f"SHADOW MOTHER CLOSED {eng_name} net_after_cost={net_after:.2f} "
                     f"won={won} (not traded)")
        self.persist()

    # ------------------------------------------------------------ children
    def children_eval(self, bar):
        if not self.layout:
            return
        candles = sorted(int(k) for k in self.layout["candles"].keys())
        if not candles:
            return
        bar_no = int(bar[0] // 60)
        close = float(bar[4])
        for ctx in list(self.mothers.values()):
            if not ctx.get("traded") or ctx.get("blocked"):
                continue
            ptr = ctx["child_ptr"]
            if ptr >= len(candles):
                continue
            x = candles[ptr]
            cur = bar_no - ctx["entry_bar"]
            if cur < x:
                continue
            if cur > x:
                ctx["blocked"] = True
                self.log(f"CHILD {ctx['engine']} candle {x} missed (bar jump) "
                         f"-> blocked")
                continue
            sgn = 1.0 if ctx["side"] == "buy" else -1.0
            r_now = sgn * (close - ctx["entry"]) / ctx["stop_dist"] \
                if ctx["stop_dist"] > 0 else 0.0
            if r_now <= float(self.layout.get("min_r", 0.0)):
                ctx["blocked"] = True
                self.log(f"CHILD {ctx['engine']} candle {x}: R={r_now:.3f} <= 0 "
                         f"-> sequential stop, no more children")
                continue
            mult = float(self.layout["candles"][str(x)])
            entry_px = self.last_ask if ctx["side"] == "buy" else self.last_bid
            dist = abs(entry_px - ctx["stop0"])
            if dist <= 0 or self.multiplier <= 0:
                ctx["child_ptr"] += 1
                continue
            vol_raw = mult * ctx["risk_usd"] / (dist * self.multiplier)
            vol = floor_step(vol_raw, self.vol_step)
            if vol < self.vol_min:
                self.log(f"CHILD {ctx['engine']} candle {x} {mult}x: vol {vol_raw:.4f} "
                         f"< min {self.vol_min} -> skipped (not blocking)")
                ctx["child_ptr"] += 1
                continue
            ticket = self.open_broker(
                side=ctx["side"], volume=vol, sl=ctx["stop0"], tp=0.0,
                magic=self.a.magic_child,
                comment=f"CHC-{ctx['engine']}-{x}"[:31])
            ctx["children"][x] = ticket
            ctx["child_ptr"] += 1
            self.bump("children_opened")
            self.log(f"CHILD {ctx['engine']} candle {x} {mult}x vol={vol} "
                     f"R={r_now:.3f} sl={ctx['stop0']} ticket={ticket}")
            self.persist()

    # -------------------------------------------------------------- feeding
    def feed_m1_bar(self, bar):
        """bar = [ts, o, h, l, c, v]; only strictly closed bars."""
        ts = int(bar[0])
        if ts <= self.last_fed_ts:
            return
        self.last_fed_ts = ts
        k5, k15, k60 = ts // 300 * 300, ts // 900 * 900, ts // 3600 * 3600
        new_m5 = False
        if self.b5 is None:
            self.b5, self.b15, self.b60 = _Bucket(k5, bar), _Bucket(k15, bar), _Bucket(k60, bar)
        else:
            if k5 != self.b5.key:
                if self.b5.n >= 3:
                    self.m5.append(self.b5.row())
                    new_m5 = True
                self.b5 = _Bucket(k5, bar)
            else:
                self.b5.add(bar)
            if k15 != self.b15.key:
                if self.b15.n >= 2:
                    self.m15.append(self.b15.row())
                self.b15 = _Bucket(k15, bar)
            else:
                self.b15.add(bar)
            if k60 != self.b60.key:
                if self.b60.n >= 3:
                    self.h1.append(self.b60.row())
                self.b60 = _Bucket(k60, bar)
            else:
                self.b60.add(bar)
        self.m5, self.m15, self.h1 = self.m5[-600:], self.m15[-400:], self.h1[-400:]
        if new_m5 and len(self.m5) >= 35 and len(self.m15) >= 25 and len(self.h1) >= 25:
            evs = self.eng.on_bars(m5_bars=list(self.m5), m15_bars=list(self.m15),
                                   h1_bars=list(self.h1), bid=self.last_bid,
                                   ask=self.last_ask,
                                   server_now_ts=float(ts + 60))
            if not self.warmup:
                self.handle_events(evs)
        if not self.warmup:
            self.children_eval(bar)

    def rates_to_bars(self, rows):
        bars = []
        for r in rows or []:
            try:
                bars.append([int(round(self.to_utc(r["time"]))), float(r["open"]),
                             float(r["high"]),
                             float(r["low"]), float(r["close"]),
                             float(r.get("tick_volume") or r.get("volume") or 0.0)])
            except Exception:
                continue
        bars.sort(key=lambda b: b[0])
        return bars

    def do_warmup(self):
        rows = self.mt5.candles(self.symbol, "M1", count=int(self.a.warmup_bars))
        bars = self.rates_to_bars(rows)
        now = self.last_tick_ts or time.time()
        closed = [b for b in bars if b[0] + 60 <= now]
        self.log(f"warmup: {len(closed)} closed M1 bars "
                 f"({datetime.fromtimestamp(closed[0][0], timezone.utc) if closed else '-'}"
                 f" .. {datetime.fromtimestamp(closed[-1][0], timezone.utc) if closed else '-'})")
        for b in closed:
            if b[0] == closed[-1][0]:
                pass
            self.feed_m1_bar(b)
        # start clean: drop any virtual trade state built during warmup
        self.eng.positions.clear()
        if hasattr(self.eng, "pending_m5_pullback"):
            self.eng.pending_m5_pullback = None
        if hasattr(self.eng, "pending_unfilled_pb_bar_ts"):
            self.eng.pending_unfilled_pb_bar_ts = None
        self.warmup = False
        self.log(f"warmup done: m5={len(self.m5)} m15={len(self.m15)} h1={len(self.h1)} "
                 f"last_fed={self.last_fed_ts}")

    # ------------------------------------------------------------ reconcile
    def adopt_unknown_own_positions(self):
        """Take ownership of own positions the current process did not open.

        After a restart the in-memory map is empty, so every position this engine
        opened before the restart was reported as a SAFETY ALERT and then left
        alone forever: nothing managed its stop and nothing closed it. That is
        literally "trades that opened and never closed" (2026-12-11). A restart
        is not a reason to orphan a live trade — the magic says it is ours, so it
        is adopted with its real entry/stop and managed from now on.
        """
        adopted = 0
        known = {int(ctx.get("ticket") or 0) for ctx in self.mothers.values()}
        known |= {int(tk) for ctx in self.mothers.values()
                  for tk in (ctx.get("children") or {}).values() if tk}
        # A mother and its children carry the SAME engine name, and self.mothers
        # is keyed by that name. Adopting each position as its own entry made every
        # child overwrite the mother, and the last child overwrite the others:
        # ETH 415993298 + 416058543/416060538 collapsed into one child-only
        # context, the mother was lost, and reconcile() then reported the two
        # lost tickets as orphans every 15 s (210 SAFETY ALERT lines by 16:49).
        # Children belong INSIDE their mother's context, so mothers go first.
        positions = list(self.our_positions())
        positions.sort(key=lambda p: 0 if str(p.get("comment") or "").startswith("CHM-") else 1)
        for p in positions:
            ticket = int(p.get("ticket") or 0)
            if not ticket or ticket in known:
                continue
            magic = int(p.get("magic") or 0)
            child_ticket = magic == int(self.a.magic_child)
            side = str(p.get("type") or "buy").lower()
            entry = float(p.get("price_open") or 0.0)
            stop = float(p.get("sl") or 0.0)
            if not stop:
                # No stop on the broker: derive one from the layout's risk so the
                # adopted trade is not blindly naked; the engine's own rule wins
                # as soon as it manages the position.
                dist = entry * 0.01 if entry else 0.0
                stop = entry - dist if side == "buy" else entry + dist
            # Which champion engine opened it? The broker comment is the only
            # record that survives a restart: the trader writes
            # ``CHM-<engine>`` on a mother and ``CHC-<engine>-<candle>`` on a
            # child. Without it the ticket is adopted under a synthetic name and
            # no champion rule can ever manage it.
            comment = str(p.get("comment") or "")
            eng_name = None
            candle = None
            if comment.startswith("CHM-"):
                eng_name = comment[4:].strip() or None
            elif comment.startswith("CHC-"):
                rest = comment[4:].strip()
                eng_name = rest.split("-")[0].strip() or None
                tail = [c for c in rest.split("-")[1:] if c.strip().isdigit()]
                if tail:
                    candle = int(tail[-1])
            opened_at = self.to_utc(p.get("time") or 0)
            stop_dist = abs(entry - stop)
            base = {
                "side": side,
                "volume": float(p.get("volume") or self.vol_min),
                "entry": entry,
                "stop0": stop,
                # children_eval() reads these two on EVERY M1 bar. They were
                # only ever set in on_mother_open(), so an adopted context
                # raised KeyError('entry_bar') once per bar — 1 100 lines in 18 h
                # that condense_loop_errors then mislabelled "bridge timeouts"
                # (BTC 414621883, 2026-12-15).
                "stop_dist": stop_dist,
                "entry_bar": int(opened_at // 60),
                "risk_usd": stop_dist * float(p.get("volume") or 0.0) * (self.multiplier or 1.0),
                "tp": float(p.get("tp") or 0.0),
                "blocked": False,
                "traded": True,
                "adopted": True,
                "opened_at": opened_at,
            }
            if child_ticket or comment.startswith("CHC-"):
                key = eng_name or f"adopted-{ticket}"
                ctx = self.mothers.get(key)
                if ctx is None:
                    ctx = dict(base)
                    ctx.update({"engine": key, "champion_engine": eng_name,
                                "ticket": None, "children": {}, "child_ptr": 0})
                    self.mothers[key] = ctx
                ctx["children"][int(candle or 0)] = ticket
                # don't let children_eval re-open a candle that is already open
                ctx["child_ptr"] = max(int(ctx.get("child_ptr") or 0),
                                       int(candle or 0) + 1)
                known.add(ticket)
                adopted += 1
                self.log(f"ADOPTED child ticket={ticket} magic={magic} {side} "
                         f"vol={p.get('volume')} entry={entry} sl={stop} "
                         f"candle={candle} engine={key} comment={comment or '-'} "
                         f"(opened {datetime.fromtimestamp(opened_at, timezone.utc):%Y-%m-%d %H:%M}Z) "
                         f"-> attached to its mother, not closed")
                continue
            ctx = dict(base)
            ctx.update({
                # The engine name is the key on_mother_close() looks up, so an
                # adopted mother MUST carry the champion engine's name.
                "engine": eng_name or f"adopted-{ticket}",
                "champion_engine": eng_name,
                "ticket": ticket,
                "children": {},
                "child_ptr": 0,
            })
            # a child-only context from an earlier position of the same engine
            prev = self.mothers.get(ctx["engine"])
            if prev and not prev.get("ticket") and prev.get("adopted"):
                ctx["children"] = dict(prev.get("children") or {})
                ctx["child_ptr"] = max(0, int(prev.get("child_ptr") or 0))
            self.mothers[ctx["engine"]] = ctx
            known.add(ticket)
            adopted += 1
            self.log(f"ADOPTED own position ticket={ticket} magic={magic} {side} "
                     f"vol={p.get('volume')} entry={entry} sl={stop} "
                     f"stop_dist={stop_dist:.4f} engine={ctx['engine']} "
                     f"comment={comment or '-'} (opened "
                     f"{datetime.fromtimestamp(opened_at, timezone.utc):%Y-%m-%d %H:%M}Z) "
                     f"-> managed from now on, not closed")
        if adopted:
            self.persist()
        return adopted

    def seed_adopted_strategy(self, *, only_live=None):
        """Hand adopted mothers to the champion engine so ITS rule manages them.

        Adoption fills ``self.mothers`` so the ticket is known, but the only
        close path is a ``CLOSE`` event from ``self.eng``, and the engine's own
        state is rebuilt from the warmup bars. An adopted ticket was therefore
        never trailed and never closed: BTC 414621883 (sell 0.03, opened
        2026-12-14 09:01Z) was still open 20 h later, +$66, with no manager.

        Seeding a virtual position under the same engine name makes the
        champion's existing stop / trail / exit rule apply, and
        ``on_mother_close`` then closes the real broker ticket. The rule itself
        is not changed — this only wires a position the engine already owns
        (the broker comment names its engine) into the engine.

        ``only_live`` (a set of broker tickets) restricts seeding to positions
        the broker still reports open, so a ticket that closed while the engine
        did not know cannot come back as a phantom position.
        """
        if self.eng is None:
            return 0
        seeded = 0
        for ctx in list(self.mothers.values()):
            ticket = ctx.get("ticket")
            eng_name = ctx.get("champion_engine")
            if not ctx.get("adopted"):
                continue
            if only_live is not None and int(ticket or 0) not in only_live:
                continue          # the broker already closed it; do not invent a position
            if not ticket or not eng_name:
                # A child without its mother, or a ticket with no CHM- comment:
                # there is no champion rule to hand it to. reconcile() calls
                # this every 15 s, so the line is throttled to once per 5 min —
                # an unmanaged position must be visible, not flood the file.
                if ticket:
                    now = time.time()
                    if now - float(getattr(self, "_unmanaged_log_at", 0.0)) > 300.0:
                        self._unmanaged_log_at = now
                        self.log(f"ADOPTED but UNMANAGED ticket={ticket} "
                                 f"engine={ctx.get('engine')} (no CHM- comment) "
                                 f"-> no champion rule applies; close it in MT5")
                continue
            if eng_name in self.eng.positions:
                continue
            try:
                pos = self._adopted_position_payload(ctx, eng_name, int(ticket))
            except Exception as e:                       # noqa: BLE001
                # One bad context must not abort the others (reconcile calls
                # this), and the failure has to be readable.
                self.log(f"WARN could not seed adopted ticket={ticket} "
                         f"engine={eng_name}: {type(e).__name__}: {e}")
                continue
            self.eng.positions[eng_name] = pos
            seeded += 1
            self.log(f"ADOPTED->ENGINE {eng_name} ticket={ticket} "
                     f"entry={pos['entry']} stop={pos['stop']} best_px={pos['best_px']} "
                     f"bars_held={pos['bars_held']} -> the champion's own "
                     f"stop/trail/exit rule manages it now; its CLOSE event "
                     f"closes the broker ticket")
        return seeded

    def _adopted_position_payload(self, ctx, eng_name, ticket):
        """Build the engine's position record for one adopted broker ticket."""
        opened_at = float(ctx.get("opened_at") or 0.0)
        is_m5 = "M5" in eng_name
        bars = getattr(self, "m5" if is_m5 else "h1", []) or []
        best = float(ctx["entry"])
        for b in bars:
            if float(b[0]) < opened_at:
                continue
            best = (min(best, float(b[3])) if ctx["side"] == "sell"
                    else max(best, float(b[2])))
        # How long the position has really been held. Counting only the bars in
        # this process's memory understates it: the engine rebuilds its bars
        # from the warmup, so a position opened before the restart looked brand
        # new and the champion's max-hold rule (100 H1 bars) never fired. The
        # elapsed time since entry is the honest number.
        period = 300.0 if is_m5 else 3600.0
        now_ts = float(self.last_tick_ts or time.time())
        held = int(max(0.0, now_ts - opened_at) // period)
        return {
            "trade_id": int(ticket),
            "engine": eng_name,
            "symbol": self.symbol,
            "side": ctx["side"],
            "volume": float(ctx["volume"]),
            "entry": round(float(ctx["entry"]), 4),
            "stop": round(float(ctx["stop0"]), 4),
            "initial_stop_dist_price": round(float(ctx["stop_dist"]), 4),
            "initial_risk_usd": round(float(ctx["risk_usd"]), 4),
            "entry_spread_price": 0.0,
            "opened_at": opened_at,
            "opened_utc": datetime.fromtimestamp(
                opened_at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "bars_held": held,
            "trailed": False,
            "best_px": round(best, 4),
            "legs_count": 1,
            "tp": float(ctx.get("tp") or 0.0) or None,
            "adopted_ticket": int(ticket),
        }

    def reconcile(self):
        live = {int(p["ticket"]) for p in self.our_positions()}
        known = set()
        for ctx in self.mothers.values():
            if ctx.get("ticket"):
                known.add(int(ctx["ticket"]))
            for tk in ctx["children"].values():
                if tk:
                    known.add(int(tk))
        for tk in sorted(known - live):
            self.log(f"NOTE: broker ticket {tk} no longer open (SL/TP or closed)")
        # SAFETY (2026-12-11): an unknown own position is ONLY reported here,
        # never closed automatically. The ticket bookkeeping after an open is
        # not yet verified against the broker (a logged open of 828 was seen
        # together with 829/830 as "orphans" and close requests were sent),
        # and after a restart the in-memory map is empty, so auto-closing
        # would close live positions. Close such positions manually in MT5.
        reported = self.__dict__.setdefault("_orphans_reported", set())
        for p in self.our_positions():
            ticket = int(p["ticket"])
            if ticket not in known and ticket not in reported:
                reported.add(ticket)
                self.log(f"SAFETY ALERT: own position ticket={ticket} "
                         f"magic={p.get('magic')} is not a ticket this trader "
                         f"knows (no mother, no child) -> NOT closed "
                         f"automatically (check MT5)")
        # An ADOPTED mother whose engine no longer holds it is unmanaged: the
        # broker ticket stays open with no stop, no trail and no close. Hand it
        # back to the champion rule — this is not a close, the rule decides when
        # to close it. Without this, BRN 418010145 (opened 2026-12-22 10:01Z)
        # sat open for two days with nothing managing it and no close line.
        lost = []
        for ctx in list(self.mothers.values()):
            if self.eng is None or not ctx.get("adopted"):
                continue
            eng_name = ctx.get("champion_engine")
            ticket = int(ctx.get("ticket") or 0)
            if not eng_name or not ticket or ticket not in live:
                continue
            if eng_name not in self.eng.positions:
                lost.append((eng_name, ticket))
        if lost:
            seeded = self.seed_adopted_strategy(only_live=live)
            if seeded:
                self.log(f"RE-SEEDED {seeded} adopted position(s) the engine had "
                         f"lost -> the champion rule manages them again: "
                         + ", ".join(f"{e} ticket={t}" for e, t in lost))
            else:
                # Seeding failed every time: say so on every reconcile instead
                # of once, because a silently unmanaged position is the bug.
                now = time.time()
                if now - float(getattr(self, "_unmanaged_warn_at", 0.0)) > 60.0:
                    self._unmanaged_warn_at = now
                    self.log(f"WARN adopted position(s) still UNMANAGED (not in "
                             f"the engine's map, broker ticket still open): "
                             + ", ".join(f"{e} ticket={t}" for e, t in lost)
                             + " -> no stop/trail/close is applied to them")

    def wait_for_ea(self):
        """Original bridge behaviour (FileBridge.wait_for_ea): wait until
        the EA heartbeat is fresh instead of firing requests into the void."""
        if not hasattr(self.mt5, "status"):
            return {}
        st = self.mt5.status()
        if st.get("ea_connected"):
            return st
        hello = st.get("ea_hello") or {}
        if hello and not hello.get("alive", True):
            self.log("EA heartbeat says alive=false: TradeMCPFile was "
                     "stopped/removed. Re-attach it to a chart.")
        else:
            self.log("EA heartbeat is stale/absent.")
        wait = float(getattr(self.a, "ea_wait", 180.0))
        self.log(f"waiting up to {wait:.0f}s for TradeMCPFile EA "
                 f"(attach to any chart, Algo Trading ON)...")
        deadline = time.monotonic() + wait
        last_note = 0.0
        while time.monotonic() < deadline and not self.stop_requested:
            time.sleep(1.0)
            st = self.mt5.status()
            if st.get("ea_connected"):
                self.log("EA connected.")
                return st
            if time.monotonic() - last_note > 15:
                last_note = time.monotonic()
                self.log(f"still waiting for EA... (age={st.get('age_seconds')}s)")
        if self.stop_requested:
            return st
        # Closing MT5 for five minutes is not a crash: the engine waits for the
        # EA to come back instead of dying and needing a human (2026-12-11: the
        # engine exited with SystemExit and an open position stayed unmanaged).
        # A 180 s wait is the startup grace; after it, keep waiting but say so
        # every 5 minutes, and exit at once if a STOP file appears.
        self.log("EA did not answer within the startup grace: WAITING for it "
                 "(no orders are sent while it is down). Reopen MT5, attach "
                 "TradeMCPFile to a chart, Algo Trading ON — or stop the engine.")
        last_note = time.monotonic()
        while not self.stop_requested:
            if (self.state_dir / "STOP").exists():
                return self.stop_and_exit("STOP file found while waiting for the EA")
            time.sleep(2.0)
            st = self.mt5.status()
            if st.get("ea_connected"):
                self.log(f"EA connected again after "
                         f"{int(time.monotonic() - deadline)}s of waiting.")
                return st
            if time.monotonic() - last_note > 300:
                last_note = time.monotonic()
                self.log("still waiting for the EA "
                         f"(age={st.get('age_seconds')}s) — no orders are being sent")
        return st

    # ----------------------------------------------------------------- run
    def run(self, max_loops=None):
        self._install_signal_handlers()
        self._archive_previous_run()
        self.log(f"===== new process pid={os.getpid()} code={self._code_version()} "
                 f"(if this line is old, the engine is running the previous checkout) =====")
        self.log("startup: waiting for the TradeMCPFile EA…")
        self.wait_for_ea()
        acct = self.check_demo_account()
        self.setup_symbol_and_engine(acct.get("balance"))
        self.measure_server_offset()
        self.log("startup: symbol ready, loading layout…")
        self.load_or_compute_layout()
        if self.a.layout_only:
            self.log("layout-only mode: done, not trading.")
            return 0
        # A STOP file that is already there is obeyed BEFORE the first tick,
        # not one poll later: every restart wrote STOP, and the engine then
        # traded a startup's worth of bars while being told to stop. It is
        # reported after the adoption lines, so "exited without closing" and
        # "adopted ticket …" appear together and can be read as one fact.
        stopped_at_startup = (self.state_dir / "STOP").exists()
        if stopped_at_startup:
            # Adopt first (so the ticket is named), then leave without a tick.
            for p in self.our_positions():
                self.log(f"startup: own position found ticket={p.get('ticket')} "
                         f"side={p.get('type')} vol={p.get('volume')} "
                         f"price={p.get('price_open')} sl={p.get('sl')} -> not closed, "
                         f"adopted below")
            self.adopt_unknown_own_positions()
            return self.stop_and_exit("STOP file found at startup")
        self.log("startup: reading the first tick…")
        tick = self.mt5.tick(self.symbol)
        self.last_bid, self.last_ask = float(tick["bid"]), float(tick["ask"])
        self.last_tick_ts = self.tick_utc(tick)
        # v1.02: never close own positions on startup. A restart used to
        # flatten them (BTC ticket 413942828 was closed on 2026-12-11, 15:01
        # broker / 13:01 UTC: a sell from the 09:01Z signal, wiped by the very
        # restart that deployed the fix). Positions found at startup are not
        # closed — they are adopted and managed (no log line, so a user grep for
        # "CLOSED" never sees it; the log says ADOPTED).
        for p in self.our_positions():
            self.log(f"startup: own position found ticket={p.get('ticket')} "
                     f"side={p.get('type')} vol={p.get('volume')} "
                     f"price={p.get('price_open')} sl={p.get('sl')} -> not closed, adopted below")
        self.adopt_unknown_own_positions()
        self.log("startup: warming up the engine…")
        self.do_warmup()
        # AFTER the warmup: do_warmup() clears eng.positions, so an adopted
        # ticket seeded earlier would be dropped and never managed.
        self.seed_adopted_strategy()
        self.log(f"LIVE on {self.symbol} (demo). poll={self.a.poll}s "
                 f"dry_run={self.a.dry_run} chain={'OFF' if getattr(self.a, 'no_chain', False) else 'ON'}. STOP file: "
                 f"{self.state_dir / 'STOP'}")
        while not self.stop_requested:
            self._loops += 1
            if self._ea_down_since is not None and time.time() - self._ea_down_since > 30.0:
                # A silent EA is not fixed by hammering it: wait for the
                # heartbeat instead of logging one traceback per poll (2026-12-11
                # filler: 00:31-08:17 UTC was ~1 000 identical loop errors).
                st = self.mt5.status() if hasattr(self.mt5, "status") else {}
                if not st.get("ea_connected"):
                    if time.time() - self._ea_notice_at > 60.0:
                        self._ea_notice_at = time.time()
                        self.log(f"WARN EA still not answering "
                                 f"(down {int(time.time() - self._ea_down_since)}s, "
                                 f"age={st.get('age_seconds')}s) -> waiting, no orders")
                    time.sleep(min(5.0, float(self.a.poll) * 5))
                    continue
            if (self.state_dir / "STOP").exists():
                # A stop is not a market event. Closing on the way out turned
                # every restart into a forced close of whatever was open
                # (ETHEREUM_i 414139519 at 15:28, "flatten (stop requested)").
                return self.stop_and_exit("STOP file found")
            try:
                tick = self.mt5.tick(self.symbol)
                self.last_bid, self.last_ask = float(tick["bid"]), float(tick["ask"])
                self.last_tick_ts = self.tick_utc(tick)
                self._track_feed(tick)
                if getattr(self, "_pos_fail", 0):
                    self.log(f"positions() answered again after "
                             f"{self._pos_fail} failed attempt(s)")
                    self._pos_fail = 0
                if self._ea_down_since is not None:
                    self.log(f"EA answered again after "
                             f"{int(time.time() - self._ea_down_since)}s down")
                    self._ea_down_since = None
                evs = self.eng.on_tick(bid=self.last_bid, ask=self.last_ask,
                                       ts=self.last_tick_ts)
                self.handle_events(evs)
                rows = self.mt5.candles(self.symbol, "M1", count=4)
                now = self.last_tick_ts
                for b in self.rates_to_bars(rows):
                    if b[0] + 60 <= now:
                        self.feed_m1_bar(b)
                if time.time() - self._last_reconcile > 15:
                    self._last_reconcile = time.time()
                    self.reconcile()
                # The Studio reads feed/engine_snapshot from state.json; write it
                # on a slow cadence so a quiet engine is still explainable.
                if time.time() - self._last_status_persist > 10.0:
                    self._last_status_persist = time.time()
                    self._persist_status()
            except SystemExit:
                raise
            except Exception as e:
                if getattr(e, "code", "") == "ea_timeout" or "no answer for" in str(e):
                    # Connectivity, not a trade event: first line + a reminder
                    # every minute, then quiet until the heartbeat returns.
                    if self._ea_down_since is None:
                        self._ea_down_since = time.time()
                        self._ea_notice_at = time.time()
                        self.log(f"WARN loop error: {type(e).__name__}: {e} "
                                 f"-> EA down, waiting for its heartbeat "
                                 f"(further identical errors are not logged)")
                    elif time.time() - self._ea_notice_at > 60.0:
                        self._ea_notice_at = time.time()
                        self.log(f"WARN EA still down "
                                 f"({int(time.time() - self._ea_down_since)}s)")
                else:
                    self.log(f"WARN loop error: {type(e).__name__}: {e}")
            if max_loops and self._loops >= max_loops:
                return 0
            time.sleep(float(self.a.poll))
        if self.stop_requested:
            # A signal is an operator action, not an exit signal for the trade.
            # Closing here is what killed ETHEREUM_i 414139519 on 2026-12-11.
            self.stop_and_exit("stop requested")
        self.log("stopped by request.")
        return 0


# ------------------------------------------------- embedded bridge client --
class BridgeError(Exception):
    pass


class FileMT5:
    """Minimal self-contained client for the TradeMCPFile EA bridge.

    Wire protocol (identical to src/trade_mcp/bridge/file.py):
      request : MQL5/Files/trade-mcp/in/<id>.json  {"id","cmd","params"}
      response: MQL5/Files/trade-mcp/out/<id>.json {"ok","data","error"}
    """

    def __init__(self, files_dir, timeout=20.0, poll=0.02):
        self.root = Path(files_dir).expanduser() / "trade-mcp"
        self.inbox = self.root / "in"
        self.outbox = self.root / "out"
        self.status_file = self.root / "status.json"
        self.timeout = float(timeout)
        self.poll = float(poll)
        self.inbox.mkdir(parents=True, exist_ok=True)
        self.outbox.mkdir(parents=True, exist_ok=True)

    def _atomic_write(self, path, text):
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)

    def status(self):
        try:
            data = json.loads(self.status_file.read_text(
                encoding="utf-8-sig", errors="replace"))
        except Exception:
            return {"ea_connected": False,
                    "reason": "no status.json - is TradeMCPFile.mq5 attached?"}
        age = time.time() - float(data.get("updated_at") or 0)
        if age < -5 or age > 3600:
            try:
                age = time.time() - self.status_file.stat().st_mtime
            except OSError:
                age = 9999.0
        return {"ea_connected": bool(data.get("alive", True)) and age <= 8.0,
                "age_seconds": round(max(0.0, age), 2), "ea_hello": data}

    def request(self, cmd, **params):
        req_id = uuid.uuid4().hex[:12]
        req_path = self.inbox / f"{req_id}.json"
        res_path = self.outbox / f"{req_id}.json"
        self._atomic_write(req_path, json.dumps(
            {"id": req_id, "cmd": cmd, "params": params}, ensure_ascii=False))
        deadline = time.monotonic() + self.timeout
        first_seen = None
        data = None
        while time.monotonic() < deadline:
            try:
                text = res_path.read_text(
                    encoding="utf-8-sig", errors="replace").strip()
            except OSError:
                time.sleep(self.poll)
                continue
            if not text:
                time.sleep(self.poll)
                continue
            if first_seen is None:
                first_seen = time.monotonic()
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                if time.monotonic() - first_seen > 0.75:
                    self._cleanup(req_path, res_path)
                    raise BridgeError("EA wrote a response that is not valid JSON")
                time.sleep(self.poll)
                continue
            if isinstance(parsed, dict):
                data = parsed
                break
            time.sleep(self.poll)
        if data is None:
            self._cleanup(req_path, res_path)
            st = self.status()
            extra = "" if st.get("ea_connected") else \
                f" ({st.get('reason') or 'no heartbeat from the EA'})"
            raise BridgeError(
                f"no answer for '{cmd}' within {self.timeout:.0f}s{extra}. "
                "Is TradeMCPFile.mq5 attached to a chart with algorithmic "
                "trading on?")
        self._cleanup(req_path, res_path)
        if not data.get("ok", False):
            err = data.get("error") or {}
            msg = err.get("message") if isinstance(err, dict) else str(err)
            raise BridgeError(f"EA error on '{cmd}': {msg}")
        return data.get("data")

    @staticmethod
    def _cleanup(*paths):
        for p in paths:
            try:
                p.unlink()
            except OSError:
                pass

    # --- typed helpers (same shapes the trader uses) ---
    def account_info(self):
        return self.request("account_info")

    def symbol_info(self, symbol):
        return self.request("symbol_info", symbol=symbol)

    def tick(self, symbol):
        return self.request("tick", symbol=symbol)

    def candles(self, symbol, timeframe="M1", count=300):
        data = self.request("rates", symbol=symbol, timeframe=timeframe,
                            count=int(count))
        rates = data.get("rates") if isinstance(data, dict) else data
        return list(rates or [])

    def positions(self):
        return list(self.request("positions") or [])

    def open_order(self, symbol, side, volume, sl=0.0, tp=0.0, comment="",
                   magic=0, deviation=30):
        return self.request("trade_open", symbol=symbol, side=side,
                            volume=float(volume), sl=float(sl or 0),
                            tp=float(tp or 0), comment=comment,
                            magic=int(magic), deviation=int(deviation))

    def modify_position(self, ticket, sl=0.0, tp=0.0):
        return self.request("trade_modify", ticket=int(ticket),
                            sl=float(sl or 0), tp=float(tp or 0))

    def close_position(self, ticket, volume=0.0, deviation=30):
        return self.request("trade_close", ticket=int(ticket),
                            volume=float(volume or 0), deviation=int(deviation))


# ------------------------------------------------------------------- main --
def build_mt5(a):
    files_dir = a.files_dir or os.environ.get("TRADE_MCP_FILES_DIR", "")
    if not files_dir:
        raise SystemExit("STOP: pass --files-dir pointing at the terminal's "
                         "MQL5/Files folder.")
    if not Path(files_dir).expanduser().is_dir():
        raise SystemExit(f"STOP: files dir not found: {files_dir}")
    mt5 = FileMT5(files_dir)
    st = mt5.status()
    print(f"bridge: files_dir={files_dir} status={st}", flush=True)
    if not st.get("ea_connected"):
        print("WARNING: EA heartbeat not fresh yet - requests will fail "
              "until TradeMCPFile is attached and algo trading is on.",
              flush=True)
    return mt5


def main(argv=None):
    ap = argparse.ArgumentParser(description="Champions live trader (demo only)")
    ap.add_argument("--files-dir", default="",
                    help="path to MQL5/Files (auto-discovered if omitted)")
    ap.add_argument("--symbol", default="XAUUSD_i")
    ap.add_argument("--history-csv", default="",
                    help="M1 CSV exported by ExportSymbolsM1.mq5 (for layout)")
    ap.add_argument("--layout-file", default="",
                    help="default: <state-dir>/layout.json")
    ap.add_argument("--refresh-layout", action="store_true")
    ap.add_argument("--layout-only", action="store_true",
                    help="compute/load layout and exit (no trading)")
    ap.add_argument("--state-dir", default=str(ROOT / "live_state"))
    ap.add_argument("--worker-name", default="",
                    help="Studio live-worker name (gold_demo/...); when set, the "
                         "same advisory lock the Studio probes is taken, so the "
                         "Studio sees a real 'running' worker instead of 'failed'")
    ap.add_argument("--risk", type=float, default=1.5)
    ap.add_argument("--capital", type=float, default=0.0,
                    help="engine capital USD; 0 = account balance")
    ap.add_argument("--commission", type=float, default=7.0)
    ap.add_argument("--min-h1-atr", type=float, default=0.0,
                    help="H1 ATR gate in price units; 0 = auto (gold 5.0, "
                         "other symbols 0.15%% of price, same rule as the "
                         "offline audits)")
    ap.add_argument("--no-chain", action="store_true",
                    help="disable the 3-loss chain cooldown filter "
                         "(bad-hour filter stays on)")
    ap.add_argument("--warmup-bars", type=int, default=5000)
    ap.add_argument("--poll", type=float, default=1.0)
    ap.add_argument("--magic-mother", type=int, default=770101)
    ap.add_argument("--magic-child", type=int, default=770102)
    ap.add_argument("--max-spread", type=float, default=0.0,
                    help="skip mother entries above this spread (0=off)")
    ap.add_argument("--dry-run", action="store_true",
                    help="no orders; log everything")
    ap.add_argument("--max-loops", type=int, default=0,
                    help="stop after N poll loops (0 = run forever; testing)")
    ap.add_argument("--ea-wait", type=float, default=180.0,
                    help="seconds to wait for the EA heartbeat at startup")
    a = ap.parse_args(argv)

    mt5 = build_mt5(a)
    trader = LiveTrader(mt5, a)
    if not a.worker_name:
        try:
            return trader.run(max_loops=a.max_loops or None)
        except BridgeError as e:
            print(f"STOP: bridge error: {e}", flush=True)
            return 2
    # Live worker: hold the Studio's advisory lock for the whole run. The
    # Studio's start_worker() waits for the READY line that this prints, so the
    # engine is either honestly "running" or honestly "failed" — never a
    # false failure because the layout load took longer than 5 seconds.
    with live_worker_lock(ROOT, a.worker_name):
        try:
            return trader.run(max_loops=a.max_loops or None)
        except BridgeError as e:
            print(f"STOP: bridge error: {e}", flush=True)
            return 2


if __name__ == "__main__":
    raise SystemExit(main())
