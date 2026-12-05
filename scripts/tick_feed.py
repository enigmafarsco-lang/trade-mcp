"""فید تیک فقط-خواندنی، با فهرست مجاز خودش.

`ReadOnlyNativeFeed` عمداً فقط ۴ ابزار دارد و `get_chart_ticks_history`
جزوشان نیست. این فید همان گاردها را دارد ولی یک ابزار مجاز است —
و فقط یکی:

    get_chart_ticks_history

نه سفارش، نه تغییر، نه چیز دیگر. `unsafe_operation_excluded` برای هر
نامی غیر از این یکی.

دور زدن گارد نیست؛ **مجوز برای یک خواندن اضافه** است، با همان
loopback-only و همان NoRedirect.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from daytrade_m1_paper_window import NoRedirect, build_opener, ProxyHandler
from daytrade_mt5_readonly_check import Blocked, local_terminal_url
from trade_mcp.mcpclient import McpHttpClient

ALLOWED_TICK_TOOLS = frozenset({"get_chart_ticks_history"})


class ReadOnlyTickFeed:
    """فقط get_chart_ticks_history. هیچ چیز دیگر."""

    def __init__(self, url: str, token: str, symbol: str, timeout: float = 60.0):
        if not local_terminal_url(url) or not token:
            raise Blocked("client_unavailable")
        self.symbol = symbol
        self.client = McpHttpClient(url, token, timeout=timeout)
        self.client._opener = build_opener(ProxyHandler({}), NoRedirect())
        self.tool_calls: dict[str, int] = {k: 0 for k in ALLOWED_TICK_TOOLS}

    def _call(self, name: str, args: dict[str, Any]) -> Any:
        if name not in ALLOWED_TICK_TOOLS:
            raise Blocked("unsafe_operation_excluded")
        self.tool_calls[name] += 1
        res = self.client.call_tool(name, args)
        body = McpHttpClient.structured_content(res)
        if not isinstance(res, dict) or res.get("isError"):
            raise Blocked("tool_error")
        if isinstance(body, dict) and (body.get("ok") is False or bool(body.get("error"))):
            raise Blocked("tool_error")
        if not isinstance(body, (dict, list)):
            raise Blocked("invalid_data")
        return body

    def ticks(self, start, end, limit: int = 200000) -> list[dict[str, Any]]:
        raw = self._call("get_chart_ticks_history", {
            "symbol": self.symbol,
            "datetime_from": start.isoformat(timespec="seconds"),
            "datetime_to": end.isoformat(timespec="seconds"),
            "limit": int(limit),
        })
        return extract_ticks(raw)


def extract_ticks(raw: Any) -> list[dict[str, Any]]:
    """لیست تیک را از هر شکلی که ابزار می‌دهد بیرون بکش."""
    if isinstance(raw, list):
        return [t for t in raw if isinstance(t, dict)]
    if isinstance(raw, dict):
        for k in ("ticks", "data", "items", "result", "history", "rows"):
            v = raw.get(k)
            if isinstance(v, list):
                return [t for t in v if isinstance(t, dict)]
            if isinstance(v, dict):
                for k2 in ("ticks", "data", "items", "rows"):
                    v2 = v.get(k2)
                    if isinstance(v2, list):
                        return [t for t in v2 if isinstance(t, dict)]
    return []


def tick_time(t: dict[str, Any]) -> float | None:
    """زمان تیک به epoch ثانیه.

    بروکر با کلید `time_ms` یک رشته‌ی ISO با میلی‌ثانیه می‌دهد:
        {"time_ms": "2026-12-04T07:00:00.088", "bid": ..., "ask": ...}
    این را نادیده می‌گرفتم و `None` می‌گرفتم. حالا همه‌ی شکل‌ها را می‌پذیرد.
    """
    from datetime import datetime
    for k in ("time_ms", "time", "timestamp", "datetime", "time_msc", "ms"):
        v = t.get(k)
        if v is None:
            continue
        if isinstance(v, (int, float)):
            v = float(v)
            # میلی‌ثانیه یا میکروثانیه
            if v > 1e14:
                return v / 1e6
            if v > 1e11:
                return v / 1e3
            return v
        if isinstance(v, str):
            txt = v.strip()
            if txt.endswith("Z"):
                txt = txt[:-1] + "+00:00"
            # بروکر تاریخ را بدون منطقه می‌دهد و منظورش وقت خودش است.
            # datetime.timestamp() روی تاریخ بدون منطقه، منطقه‌ی *محلی* را
            # فرض می‌کند. روی این ماشین (تهران، +3:30) هر تیک ۳:۳۰ ساعت
            # عقب می‌افتاد و ساعت‌ها با درخواست نمی‌خواند.
            # پس هر تاریخِ بدون منطقه را UTC می‌گیریم.
            try:
                dt = datetime.fromisoformat(txt)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                return dt.timestamp()
            except Exception:
                pass
            for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S",
                        "%Y.%m.%d %H:%M:%S.%f", "%Y.%m.%d %H:%M:%S"):
                try:
                    dt = datetime.strptime(txt, fmt).replace(tzinfo=timezone.utc)
                    return dt.timestamp()
                except Exception:
                    continue
    return None


def tick_price(t: dict[str, Any]) -> tuple[float, float] | None:
    """(bid, ask) یا (mid, mid) اگر bid/ask نبود."""
    b = t.get("bid")
    a = t.get("ask")
    try:
        if b is not None and a is not None:
            bf, af = float(b), float(a)
            if bf > 0 and af > 0:
                return bf, af
        if b is not None:
            bf = float(b)
            return (bf, bf) if bf > 0 else None
        for k in ("price", "last", "mid"):
            if t.get(k) is not None:
                pf = float(t[k])
                return (pf, pf) if pf > 0 else None
    except (TypeError, ValueError):
        return None
    return None


# ────────────────────────── یافتن اسپایک ──────────────────────────

def load_ticks(feed, start, end, chunk_minutes: int = 5,
               progress=None) -> list[dict[str, Any]]:
    """تیک‌ها را تیکه‌تیکه بگیر و مرتب کن.

    هر فراخوانی ۵ دقیقه است چون ۱۶۴ تیک در دقیقه ≈ ۲۰٬۰۰۰ در ساعت.
    """
    from datetime import timedelta
    out: list[dict[str, Any]] = []
    cur = start
    while cur < end:
        step = min(cur + timedelta(minutes=chunk_minutes), end)
        try:
            batch = feed.ticks(cur, step, limit=200000)
        except Exception:
            batch = []
        for t in batch:
            ts = tick_time(t)
            px = tick_price(t)
            if ts is None or px is None:
                continue
            out.append({"ts": ts, "bid": px[0], "ask": px[1]})
        if progress:
            progress(cur, step, len(out))
        cur = step
    out.sort(key=lambda t: t["ts"])
    # تکراری‌ها
    seen, uniq = set(), []
    for t in out:
        k = round(t["ts"], 3)
        if k in seen:
            continue
        seen.add(k)
        uniq.append(t)
    return uniq


def find_spikes(ticks: list[dict[str, Any]], window_sec: float = 60.0,
                min_mult: float = 4.0) -> list[dict[str, Any]]:
    """ران‌های زمانی که قیمت در `window_sec` ثانیه بیش از `min_mult`×حد حرکت کرد.

    «حد» = دامنه‌ی pohyb در یک دقیقه‌ی معمولی (میانه‌ی مطلق تغییرات ۶۰ ثانیه).
    این تعریف عمداً ساده است: یک اسپایک = حرکت زیاد در زمان کم.
    """
    if len(ticks) < 50:
        return []
    mids = [0.5 * (t["bid"] + t["ask"]) for t in ticks]
    ts = [t["ts"] for t in ticks]

    # معیار معمول: میانه‌ی |تغییر| در هر ۶۰ ثانیه
    import statistics
    span_moves = []
    j = 0
    for i in range(len(ts)):
        while j < len(ts) and ts[j] - ts[i] < window_sec:
            j += 1
        if j >= len(ts):
            break
        span_moves.append(abs(mids[j] - mids[i]))
    if not span_moves:
        return []
    typical = statistics.median(span_moves)
    if typical <= 0:
        return []
    thresh = min_mult * typical

    spikes = []
    i = 0
    while i < len(ts) - 1:
        j = i
        while j < len(ts) and ts[j] - ts[i] <= 600 and abs(mids[j] - mids[i]) < thresh:
            j += 1
        if j < len(ts) and abs(mids[j] - mids[i]) >= thresh:
            # جایی که آستانه شکست، شروع حرکت است نه آخرش.
            # تا وقتی حرکت در همان جهت بزرگ‌تر می‌شود ادامه بده،
            # و بیشترین نقطه را گزارش کن. قبلاً روی اولین عبور
            # می‌ایستاد و یک اسپایک ۳۶ دلاری را ۰.۶۰ می‌گفت.
            d = 1 if mids[j] > mids[i] else -1
            best_j, best_mv = j, mids[j] - mids[i]
            k = j
            while k < len(ts) and ts[k] - ts[i] <= 900:
                mv = mids[k] - mids[i]
                if d * mv > d * best_mv:
                    best_j, best_mv = k, mv
                if d * mv < d * best_mv * 0.5 and best_j > j:
                    break          # نصف حرکت برگشت → موج تمام شد
                k += 1
            spikes.append({
                "start_ts": ts[i], "end_ts": ts[best_j],
                "dur_sec": round(ts[best_j] - ts[i], 1),
                "move": round(best_mv, 3),
                "mult": round(abs(best_mv) / typical, 1),
            })
            i = best_j + 1
        else:
            i += 1
    return spikes
