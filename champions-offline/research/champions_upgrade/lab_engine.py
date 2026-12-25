"""Lab subclass of ChampionsPaperEngine with default-off research knobs.

Pristine equivalence: with all lab_* knobs at their defaults the trade stream is
byte-identical to the vendored base engine (verified by test_pristine.py).
Research only; production engine is untouched. ORDERS=0.
"""
from __future__ import annotations
import math
from typing import Any
from trade_mcp.champions_paper_engine import ChampionsPaperEngine, _iso_utc
from trade_mcp.m1_momentum import (
    LONDON_NY_BLOCKED_UTC_HOURS, atr_series, build_htf_index, detect_m1_impulse,
    htf_allows_signal, lookup_htf,
)


class LabChampions(ChampionsPaperEngine):
    def __init__(self, *, lab_h1_adx_max: float | None = 35.0, lab_h1_adx_min: float = 20.0,
                 lab_trail_arm_r: float = 0.8, lab_trail_buf: float = 0.15,
                 lab_trail_mode: str = "bar_low", lab_chandelier_atr: float = 2.5,
                 lab_fast_cut: bool = True, lab_giveback_atr: float = 0.0,
                 lab_giveback_min_peak_r: float = 0.0, lab_never_green_bars: int = 0,
                 lab_never_green_max_r: float = 0.10, lab_time_stop_bars: int = 0,
                 lab_cooldown_bars: int = 0, lab_pyr_step_r: float = 0.0,
                 lab_pyr_frac: float = 1.0, lab_pyr_max_legs: int = 1,
                 lab_daily_loss_pct: float = 0.0,
                 lab_consec_loss_n: int = 0, lab_consec_pause_hours: float = 24.0,
                 lab_regime_er_min: float = 0.0, lab_regime_er_n: int = 24,
                 lab_chop_max: float = 0.0, lab_chop_n: int = 14,
                 lab_m5_sess_start: int = -1, lab_m5_sess_end: int = -1,
                 lab_disable_h1: bool = False, lab_xexit: bool = False,
                 lab_xsame: bool = False, lab_pyr_true_pnl: bool = False,
                 lab_kids_max: int = 0, lab_kids_step_r: float = 1.0,
                 lab_kids_frac: float = 1.0, lab_kids_stop_mode: str = "mother", **kw):
        super().__init__(**kw)
        # Feed-conditional engine switch (default off): skip H1_DONCHIAN50_LONDON
        # entries entirely. M5 alignment still uses H1 bars; only H1 entries vetoed.
        self.lab_disable_h1 = bool(lab_disable_h1)
        self.lab_h1_blocks = 0
        # Cross-engine early exit (default off): when one engine opens a NEW position
        # OPPOSITE to the other engine's already-open position and that position is
        # underwater (floating net <= 0), close it at market. Prospective form of the
        # "big losing outer trade with a winning inner trade" observation — decided at
        # signal time, never by deleting losers after the fact.
        self.lab_xexit = bool(lab_xexit)
        self.lab_xexits = 0
        # Same-direction handover (default off): a fresh SAME-side entry on one engine
        # closes the other engine's open position while it is underwater — the tight
        # engine "takes over" the direction. Tests the user's big-loser/inner-winner idea.
        self.lab_xsame = bool(lab_xsame)
        self.lab_xsames = 0
        # Honest pyramid accounting (default off = legacy behaviour). The base engine marks
        # every added leg at the ORIGINAL entry, overstating P&L. When on, realize the
        # volume-weighted (true) gross instead, so equity compounds on real money.
        self.lab_pyr_true_pnl = bool(lab_pyr_true_pnl)
        # Separate-children mode (default off): when a mother trade is in profit by
        # >= lab_kids_step_r * k R, open child k as a SEPARATE same-direction position
        # with its OWN entry, a 1R stop from that entry, and its own P&L. Children live
        # inside the mother: they close when the mother closes (any reason) or at their
        # own stop. Honest by construction — each child is marked at its OWN entry.
        self.lab_kids_max = int(lab_kids_max)
        self.lab_kids_step_r = float(lab_kids_step_r)
        self.lab_kids_frac = float(lab_kids_frac)
        # 'mother' = child stop mirrors the mother's (trailing) stop -> children ride
        # inside her and exit with her; 'own1r' = fixed 1R stop from the child's own
        # entry (gets whipsawed on normal pullbacks — kept for evidence).
        self.lab_kids_stop_mode = str(lab_kids_stop_mode)
        self.lab_kids_born = 0
        self.lab_kids_closed = 0
        # Literature-grounded regime gates (default off): Kaufman ER veto, CHOP veto,
        # gold session window. ER/CHOP computed on CLOSED H1 bars, gate both engines;
        # session window gates M5 only (H1 engine is already London 08-16).
        self.lab_regime_er_min = float(lab_regime_er_min)
        self.lab_regime_er_n = int(lab_regime_er_n)
        self.lab_chop_max = float(lab_chop_max)
        self.lab_chop_n = int(lab_chop_n)
        self.lab_m5_sess_start = int(lab_m5_sess_start)
        self.lab_m5_sess_end = int(lab_m5_sess_end)
        self._lab_er_h1 = None
        self._lab_chop_h1 = None
        self.lab_regime_blocks = 0
        self.lab_sess_blocks = 0
        self.lab_daily_loss_pct = float(lab_daily_loss_pct)
        self._lab_day = -1
        self._lab_day_start_eq = 0.0
        self.lab_daily_loss_blocks = 0
        self.lab_consec_loss_n = int(lab_consec_loss_n)
        self.lab_consec_pause_hours = float(lab_consec_pause_hours)
        self._lab_consec_losses = 0
        self._lab_pause_until_ts = 0.0
        self.lab_consec_pauses = 0
        self.lab_h1_adx_max = lab_h1_adx_max
        self.lab_h1_adx_min = lab_h1_adx_min
        self.lab_trail_arm_r = lab_trail_arm_r
        self.lab_trail_buf = lab_trail_buf
        self.lab_trail_mode = lab_trail_mode
        self.lab_chandelier_atr = lab_chandelier_atr
        self.lab_fast_cut = lab_fast_cut
        self.lab_giveback_atr = lab_giveback_atr
        self.lab_giveback_min_peak_r = lab_giveback_min_peak_r
        self.lab_never_green_bars = lab_never_green_bars
        self.lab_never_green_max_r = lab_never_green_max_r
        self.lab_time_stop_bars = lab_time_stop_bars
        self.lab_cooldown_bars = lab_cooldown_bars
        self.lab_cooldown_until_ts = 0.0
        self.lab_pyr_step_r = lab_pyr_step_r
        self.lab_pyr_frac = lab_pyr_frac
        self.lab_pyr_max_legs = lab_pyr_max_legs
        self.lab_last_atr_m5 = 0.0

    def _close_position(self, **kw):
        # Research accounting probe (records only, never changes behaviour): the base
        # engine marks EVERY pyramid leg at the ORIGINAL entry, so added legs (filled at
        # progressively better prices) overstate P&L. Capture per-leg fills to compute the
        # honest volume-weighted gross alongside the modelled number.
        pos = self.positions.get(kw.get("engine"))
        legs = list(pos.get("lab_legs") or []) if pos else []
        rec = super()._close_position(**kw)
        if pos and pos.get("lab_kid_of"):
            rec["lab_kid_of"] = pos["lab_kid_of"]
            rec["lab_kid_index"] = int(pos.get("lab_kid_index", 0))
            rec["lab_mother_trade_id"] = pos.get("lab_mother_trade_id")
            self.lab_kids_closed += 1
        if legs:
            ex = float(rec["exit"]); side = rec["side"]
            true_gross = sum(((ex - l["entry"]) if side == "buy" else (l["entry"] - ex))
                             * l["volume"] * self.multiplier for l in legs)
            rec["lab_true_gross_usd"] = round(true_gross, 4)
            rec["lab_modelled_gross_usd"] = rec.get("net_pnl_usd")
            rec["lab_legs"] = legs
            if self.lab_pyr_true_pnl:
                # Correct the realized money to the honest weighted figure so that the
                # equity path (and every later position size) compounds on real P&L.
                delta = true_gross - float(rec.get("net_pnl_usd", 0.0))
                self.realized_pnl_usd = round(self.realized_pnl_usd + delta, 4)
                rec["net_pnl_usd"] = round(true_gross, 4)
                rec["equity_after_usd"] = round(self.initial_capital_usd + self.realized_pnl_usd, 4)
        if kw.get("engine") == self.ENGINE_M5 and self.lab_cooldown_bars > 0:
            self.lab_cooldown_until_ts = float(kw["ts"]) + self.lab_cooldown_bars * 300
        # Consecutive-loss pause: after N losing trades in a row, pause new entries.
        if self.lab_consec_loss_n > 0:
            if float(rec.get("net_pnl_usd", 0.0)) <= 0:
                self._lab_consec_losses += 1
                if self._lab_consec_losses >= self.lab_consec_loss_n:
                    self._lab_pause_until_ts = float(kw["ts"]) + self.lab_consec_pause_hours * 3600.0
                    self.lab_consec_pauses += 1
                    self._lab_consec_losses = 0
            else:
                self._lab_consec_losses = 0
        return rec

    def on_bars(self, **kw):
        # Track UTC day boundary + day-start realized equity for the daily-loss breaker.
        ts = float(kw.get("server_now_ts", 0.0))
        day = int(ts // 86400)
        if day != self._lab_day:
            self._lab_day = day
            self._lab_day_start_eq = self.initial_capital_usd + self.realized_pnl_usd
        if self.lab_regime_er_min > 0 or self.lab_chop_max > 0:
            h1 = kw.get("h1_bars") or []
            closed = h1[:-1] if (h1 and float(h1[-1][0]) + 3600.0 > ts) else h1
            self._lab_regime_update(closed)
        events = super().on_bars(**kw)
        events = self._lab_xexit_scan(events, float(kw.get("bid", 0.0)),
                                      float(kw.get("ask", 0.0)), ts)
        return self._lab_kids_after(events, float(kw.get("bid", 0.0)),
                                    float(kw.get("ask", 0.0)), ts)

    def _lab_xexit_scan(self, events: list, bid: float, ask: float, ts: float) -> list:
        """After any bar/tick: a fresh entry on one engine may close the OTHER engine's
        already-open position, but only while that position is losing (floating net<=0).
        lab_xexit: fires on OPPOSITE-side entries (contradiction cut).
        lab_xsame: fires on SAME-side entries (tight engine takes over the direction).
        Decided at signal time from information available then — never hindsight."""
        if (not self.lab_xexit and not self.lab_xsame) or not events or bid <= 0 or ask <= 0:
            return events
        for ev in list(events):
            if ev.get("type") != "OPEN":
                continue
            p = ev.get("position") or {}
            if p.get("lab_kid_of"):
                continue  # children never trigger cross-engine cuts
            eng = p.get("engine")
            other = self.ENGINE_H1 if eng == self.ENGINE_M5 else self.ENGINE_M5
            op = self.positions.get(other)
            if op is None:
                continue
            same = op["side"] == p.get("side")
            if same and not self.lab_xsame:
                continue
            if not same and not self.lab_xexit:
                continue
            if float(op["opened_at"]) >= ts:
                continue  # both opened at this same instant — no "older" position to cut
            ex = bid if op["side"] == "buy" else ask
            net = ((ex - op["entry"]) if op["side"] == "buy" else (op["entry"] - ex)) \
                * op["volume"] * self.multiplier
            if net <= 0.0:
                reason = "lab_xsame" if same else "lab_xexit"
                closed = self._close_position(engine=other, exit_px=ex, ts=ts, reason=reason)
                events.append({"type": "CLOSE", "trade": closed})
                if same:
                    self.lab_xsames += 1
                else:
                    self.lab_xexits += 1
        return events

    def _lab_regime_update(self, closed_h1: list) -> None:
        # Kaufman Efficiency Ratio over N closed H1 bars: |net| / sum|deltas|.
        n = self.lab_regime_er_n
        if self.lab_regime_er_min > 0 and len(closed_h1) >= n + 1:
            closes = [float(b[4]) for b in closed_h1[-(n + 1):]]
            vol = sum(abs(closes[i] - closes[i - 1]) for i in range(1, len(closes)))
            self._lab_er_h1 = (abs(closes[-1] - closes[0]) / vol) if vol > 0 else 0.0
        # Choppiness Index over N closed H1 bars: 100*log10(sumTR/range)/log10(N).
        m = self.lab_chop_n
        if self.lab_chop_max > 0 and len(closed_h1) >= m + 1:
            seg = closed_h1[-(m + 1):]
            trs = []
            for i in range(1, len(seg)):
                h, low, pc = float(seg[i][2]), float(seg[i][3]), float(seg[i - 1][4])
                trs.append(max(h - low, abs(h - pc), abs(low - pc)))
            hh = max(float(b[2]) for b in seg[1:])
            ll = min(float(b[3]) for b in seg[1:])
            rng, str_ = hh - ll, sum(trs)
            if rng > 0 and str_ > 0:
                self._lab_chop_h1 = 100.0 * math.log10(str_ / rng) / math.log10(m)

    def _open_position(self, **kw):
        # Feed-conditional: veto H1 entries (wide-spread feeds where H1 edge dies).
        if self.lab_disable_h1 and kw.get("engine") == self.ENGINE_H1:
            self.lab_h1_blocks += 1
            return None
        # Regime vetoes (literature-grounded): stand down on NEW entries in chop.
        if self.lab_regime_er_min > 0 and self._lab_er_h1 is not None \
                and self._lab_er_h1 < self.lab_regime_er_min:
            self.lab_regime_blocks += 1
            return None
        if self.lab_chop_max > 0 and self._lab_chop_h1 is not None \
                and self._lab_chop_h1 > self.lab_chop_max:
            self.lab_regime_blocks += 1
            return None
        if self.lab_m5_sess_start >= 0 and kw.get("engine") == self.ENGINE_M5:
            hour = int(float(kw.get("ts", 0.0)) // 3600) % 24
            if not (self.lab_m5_sess_start <= hour < self.lab_m5_sess_end):
                self.lab_sess_blocks += 1
                return None
        # Consecutive-loss pause: block NEW entries while paused (open positions still manage).
        if self.lab_consec_loss_n > 0 and float(kw.get("ts", 0.0)) < self._lab_pause_until_ts:
            return None
        # Daily-loss circuit breaker: stop opening NEW positions once realized equity
        # falls lab_daily_loss_pct below the day's start. Open positions still manage.
        if self.lab_daily_loss_pct > 0 and self._lab_day_start_eq > 0:
            cur = self.initial_capital_usd + self.realized_pnl_usd
            if cur <= self._lab_day_start_eq * (1.0 - self.lab_daily_loss_pct / 100.0):
                self.lab_daily_loss_blocks += 1
                return None
        return super()._open_position(**kw)

    def on_tick(self, *, bid: float, ask: float, ts: float) -> list[dict[str, Any]]:
        events = super().on_tick(bid=bid, ask=ask, ts=ts)
        if self.lab_giveback_atr > 0 and self.ENGINE_M5 in self.positions:
            pos = self.positions[self.ENGINE_M5]
            atr = self.lab_last_atr_m5 or float(pos["initial_stop_dist_price"])
            sdist = float(pos["initial_stop_dist_price"]); side = pos["side"]
            peak_price = (pos["best_px"] - pos["entry"]) if side == "buy" else (pos["entry"] - pos["best_px"])
            cur_price = (bid - pos["entry"]) if side == "buy" else (pos["entry"] - ask)
            if (cur_price > 0 and peak_price >= self.lab_giveback_min_peak_r * sdist
                    and (peak_price - cur_price) >= self.lab_giveback_atr * atr):
                ex = bid if side == "buy" else ask
                closed = self._close_position(engine=self.ENGINE_M5, exit_px=ex, ts=ts, reason="lab_giveback")
                events.append({"type": "CLOSE", "trade": closed})
        events = self._lab_xexit_scan(events, bid, ask, ts)
        return self._lab_kids_after(events, bid, ask, ts)

    def _lab_kids_after(self, events: list, bid: float, ask: float, ts: float) -> list:
        """Separate-children mode (default off). After mothers are managed each tick/bar:
        1) a mother that just closed takes her surviving children with her (same price);
        2) a mother in profit >= step_r * k R births child k as a SEPARATE same-direction
        position with its own entry and a 1R stop from that entry. Each child is a real
        position, so the base engine marks its P&L at its OWN entry — honest by construction.
        """
        if self.lab_kids_max <= 0 or bid <= 0 or ask <= 0:
            return events
        # 0) mirror the mother's protective stop onto her children (they ride inside her)
        if self.lab_kids_stop_mode == "mother":
            for meng in (self.ENGINE_M5, self.ENGINE_H1):
                m = self.positions.get(meng)
                if m is None:
                    continue
                for kp in self.positions.values():
                    if kp.get("lab_kid_of") == meng:
                        kp["stop"] = m["stop"]
                        kp["trailed"] = m["trailed"]
        # 1) cascade: mother closed -> close her children at the mother's exit price
        for ev in list(events):
            if ev.get("type") != "CLOSE":
                continue
            t = ev.get("trade") or {}
            meng = t.get("engine")
            if meng not in (self.ENGINE_M5, self.ENGINE_H1):
                continue
            kid_keys = [k for k, p in self.positions.items() if p.get("lab_kid_of") == meng]
            for kk in kid_keys:
                closed = self._close_position(engine=kk, exit_px=float(t["exit"]),
                                              ts=float(t["closed_at"]),
                                              reason="with_mother:" + str(t.get("exit_reason")))
                events.append({"type": "CLOSE", "trade": closed})
        # 2) spawn: next child when the mother's floating profit reaches step_r * k R
        for meng in (self.ENGINE_M5, self.ENGINE_H1):
            pos = self.positions.get(meng)
            if pos is None:
                continue
            born = int(pos.get("lab_kids_born", 0))
            k = born + 1
            if k > self.lab_kids_max:
                continue
            side = pos["side"]
            ex = bid if side == "buy" else ask
            net_usd = ((ex - pos["entry"]) if side == "buy" else (pos["entry"] - ex)) \
                * pos["volume"] * self.multiplier
            risk0 = float(pos["initial_risk_usd"])
            if risk0 <= 0 or net_usd < self.lab_kids_step_r * risk0 * k:
                continue
            entry_px = ask if side == "buy" else bid
            if self.lab_kids_stop_mode == "mother":
                mstop = float(pos["stop"])
                sdist = (entry_px - mstop) if side == "buy" else (mstop - entry_px)
                sdist = max(sdist, self.tick_size)
            else:
                sdist = float(pos["initial_stop_dist_price"])
            child = self._open_position(
                engine=f"{meng}#KID{k}", side=side, entry_px=entry_px,
                stop_dist_price=sdist, ts=ts, bid=bid, ask=ask,
                fixed_volume_override=pos["volume"] * self.lab_kids_frac,
                extra={"lab_kid_of": meng, "lab_kid_index": k,
                       "lab_mother_trade_id": pos["trade_id"], "entry_mode": "lab_child"},
            )
            if child is not None:
                pos["lab_kids_born"] = k
                self.lab_kids_born += 1
                events.append({"type": "OPEN", "position": dict(child)})
        return events

    def _process_closed_m5(
        self,
        *,
        closed_m5: list[list[float]],
        closed_m15: list[list[float]],
        closed_h1: list[list[float]],
        closed_h4: list[list[float]],
        bid: float,
        ask: float,
        spread: float,
        server_now_ts: float,
        allow_new_entry: bool,
        is_warmup_first: bool,
    ) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        last_bar = closed_m5[-1]
        bar_open_ts = int(last_bar[0])
        eval_ts = bar_open_ts + 300
        atr_list = atr_series(closed_m5[-40:], period=14)
        atr_now = float(atr_list[-1] or max(last_bar[2] - last_bar[3], self.tick_size))
        self.lab_last_atr_m5 = atr_now

        # 1) Manage open M5 position on bar close (fast invalidation cut + monotonic trail_only)
        if self.ENGINE_M5 in self.positions:
            pos = self.positions[self.ENGINE_M5]
            pos["bars_held"] += 1
            side = pos["side"]
            o, h, low, c = last_bar[1], last_bar[2], last_bar[3], last_bar[4]
            close_exit = bid if side == "buy" else ask
            net_now = ((close_exit - pos["entry"]) if side == "buy" else (pos["entry"] - close_exit)) * pos["volume"] * self.multiplier

            # 1a) Fast invalidation cut (first 2 bars, in loss, opposing bar closes past impulse_mid)
            imp_mid = pos.get("impulse_mid")
            if self.lab_fast_cut and (
                pos["bars_held"] <= 2
                and net_now < 0
                and imp_mid is not None
                and ((side == "buy" and c < o and c < float(imp_mid)) or (side == "sell" and c > o and c > float(imp_mid)))
            ):
                closed = self._close_position(engine=self.ENGINE_M5, exit_px=close_exit, ts=server_now_ts, reason="fast_invalidation_cut")
                events.append({"type": "CLOSE", "trade": closed})
            else:
                # 1b) Monotonic trail_only armed at +0.8R
                arm_usd = self.lab_trail_arm_r * float(pos["initial_risk_usd"])
                if net_now >= arm_usd - 1e-9:
                    trail_buf = self.lab_trail_buf * atr_now
                    if side == "buy":
                        be_stop = pos["entry"] + max(self.tick_size, 0.05)
                        if self.lab_trail_mode == "chandelier":
                            cand = max(pos["stop"], be_stop, pos["best_px"] - self.lab_chandelier_atr * atr_now)
                        else:
                            cand = min(c - self.tick_size, max(pos["stop"], be_stop, low - trail_buf))
                        if cand > pos["stop"]:
                            pos["stop"] = round(cand, 4)
                            pos["trailed"] = True
                            events.append({"type": "TRAIL", "engine": self.ENGINE_M5, "new_stop": pos["stop"]})
                    else:
                        be_stop = pos["entry"] - max(self.tick_size, 0.05)
                        if self.lab_trail_mode == "chandelier":
                            cand = min(pos["stop"], be_stop, pos["best_px"] + spread + self.lab_chandelier_atr * atr_now)
                        else:
                            cand = max(c + spread + self.tick_size, min(pos["stop"], be_stop, h + spread + trail_buf))
                        if cand < pos["stop"]:
                            pos["stop"] = round(cand, 4)
                            pos["trailed"] = True
                            events.append({"type": "TRAIL", "engine": self.ENGINE_M5, "new_stop": pos["stop"]})

        # --- LAB extra M5 management (default knobs = no-op) ---
        if self.ENGINE_M5 in self.positions:
            pos = self.positions[self.ENGINE_M5]
            side = pos["side"]; sdist = float(pos["initial_stop_dist_price"])
            ex = bid if side == "buy" else ask
            net_price = (ex - pos["entry"]) if side == "buy" else (pos["entry"] - ex)
            peak_price = (pos["best_px"] - pos["entry"]) if side == "buy" else (pos["entry"] - pos["best_px"])
            peak_r = peak_price / sdist if sdist > 0 else 0.0
            if self.lab_never_green_bars > 0 and pos["bars_held"] >= self.lab_never_green_bars and peak_r < self.lab_never_green_max_r:
                closed = self._close_position(engine=self.ENGINE_M5, exit_px=ex, ts=server_now_ts, reason="lab_never_green")
                events.append({"type": "CLOSE", "trade": closed})
            elif self.lab_time_stop_bars > 0 and pos["bars_held"] >= self.lab_time_stop_bars:
                closed = self._close_position(engine=self.ENGINE_M5, exit_px=ex, ts=server_now_ts, reason="lab_time_stop")
                events.append({"type": "CLOSE", "trade": closed})
            elif self.lab_pyr_step_r > 0 and int(pos.get("legs_count", 1)) < self.lab_pyr_max_legs:
                legs = int(pos.get("legs_count", 1))
                risk0 = float(pos["initial_risk_usd"])
                net_usd = net_price * pos["volume"] * self.multiplier
                if risk0 > 0 and net_usd >= self.lab_pyr_step_r * risk0 * legs:
                    add_vol = round(max(self.min_lot, float(pos.get("lab_base_vol", pos["volume"])) * self.lab_pyr_frac), 2)
                    add_px = ask if side == "buy" else bid
                    eq = self.current_equity_usd(bid, ask)
                    open_margin = sum(p["volume"] * self.contract_size * add_px / self.leverage for p in self.positions.values())
                    add_margin = add_vol * self.contract_size * add_px / self.leverage
                    if eq > 20.0 and (open_margin + add_margin) <= eq * 0.50:
                        pos.setdefault("lab_base_vol", pos["volume"])
                        if "lab_legs" not in pos:
                            pos["lab_legs"] = [{"entry": pos["entry"], "volume": pos["lab_base_vol"]}]
                        pos["lab_legs"].append({"entry": add_px, "volume": add_vol})
                        pos["volume"] = round(pos["volume"] + add_vol, 2)
                        pos["legs_count"] = legs + 1
                        lock_mult = 0.05 if legs == 1 else 0.45 * (legs - 1)
                        if side == "buy":
                            pos["stop"] = round(max(pos["stop"], pos["entry"] + lock_mult * sdist), 4)
                        else:
                            pos["stop"] = round(min(pos["stop"], pos["entry"] - lock_mult * sdist), 4)
                        pos["trailed"] = True
                        events.append({"type": "LAB_PYRAMID", "engine": self.ENGINE_M5, "legs": legs + 1, "add_vol": add_vol})

        # 2) Expire any leftover pullback from previous bar
        if self.pending_m5_pullback is not None and eval_ts >= self.pending_m5_pullback["expires_at"]:
            self.pending_unfilled_pb_bar_ts = int(self.pending_m5_pullback["signal_bar_ts"])
            self.pending_m5_pullback = None

        # 3) Check new M5 signal (skip opening on a stale historical bar right at startup if bar is >90s old)
        m15_idx = build_htf_index(closed_m15, period_seconds=900, ema_fast=9, ema_slow=21)
        h1_idx = build_htf_index(closed_h1, period_seconds=3600, ema_fast=9, ema_slow=21)
        h4_idx = build_htf_index(closed_h4, period_seconds=14400, ema_fast=20, ema_slow=50)
        m15_c = lookup_htf(m15_idx[0], m15_idx[1], eval_ts)
        h1_c = lookup_htf(h1_idx[0], h1_idx[1], eval_ts)
        h4_c = lookup_htf(h4_idx[0], h4_idx[1], eval_ts)

        utc_hour = (eval_ts // 3600) % 24
        in_session = utc_hour not in LONDON_NY_BLOCKED_UTC_HOURS

        seg = closed_m5[-40:] + [[float(eval_ts), last_bar[4], last_bar[4], last_bar[4], last_bar[4], 0.0]]
        seg_atr = atr_series(seg, period=14)
        idx_now = len(seg) - 1

        sig: dict[str, Any] | None = None
        if self.pending_unfilled_pb_bar_ts is not None and len(seg) >= 3 and self.pending_unfilled_pb_bar_ts == int(seg[-3][0]):
            sig = detect_m1_impulse(seg, seg_atr, idx_now, entry_mode="impulse_2bar", spread_price=spread)
        self.pending_unfilled_pb_bar_ts = None
        if sig is None:
            sig = detect_m1_impulse(seg, seg_atr, idx_now, entry_mode="impulse_pullback", spread_price=spread)

        m5_status = "flat_no_signal"
        bar_age_sec = max(0.0, server_now_ts - float(eval_ts))
        fresh_for_entry = (not is_warmup_first) or (bar_age_sec <= 90.0)

        if sig is not None:
            if not in_session:
                m5_status = f"blocked_hour_{utc_hour}utc"
            else:
                ok_htf, deny = htf_allows_signal(
                    side=sig["side"], htf_filter="m15_h1_h4", m5=m15_c, m15=h1_c, h1=h4_c,
                    min_m5_adx=18.0, min_mid_adx=self.lab_h1_adx_min, max_mid_adx=self.lab_h1_adx_max,
                )
                if not ok_htf:
                    m5_status = f"htf_denied:{deny}"
                elif self.ENGINE_M5 in self.positions:
                    m5_status = "position_already_open"
                elif server_now_ts < self.lab_cooldown_until_ts:
                    m5_status = "lab_cooldown"
                elif not allow_new_entry or not fresh_for_entry:
                    m5_status = "startup_bar_stale_skipped"
                elif sig["limit_trigger_bid"] is not None:
                    # Arm 1-bar pullback limit watch (checked immediately against live bid!)
                    trig = float(sig["limit_trigger_bid"])
                    touched_now = (bid <= trig) if sig["side"] == "buy" else (bid >= trig)
                    if touched_now:
                        entry_px = ask if sig["side"] == "buy" else bid
                        sdist = self._m5_stop_distance(sig, entry_px=entry_px, spread_price=spread)
                        pos = self._open_position(
                            engine=self.ENGINE_M5, side=sig["side"], entry_px=entry_px,
                            stop_dist_price=sdist, ts=server_now_ts, bid=bid, ask=ask,
                            extra={
                                "entry_mode": "impulse_pullback",
                                "impulse_mid": sig["impulse_mid"],
                                "impulse_body": sig["impulse_body"],
                                "opened_bar_ts": eval_ts,
                            },
                        )
                        if pos is not None:
                            events.append({"type": "OPEN", "position": dict(pos)})
                            m5_status = f"opened_{sig['side']}_pullback"
                    else:
                        self.pending_m5_pullback = {
                            "side": sig["side"],
                            "limit_trigger_bid": round(trig, 4),
                            "impulse_low": float(sig["impulse_low"]),
                            "impulse_high": float(sig["impulse_high"]),
                            "impulse_range": float(sig["impulse_range"]),
                            "impulse_mid": float(sig["impulse_mid"]),
                            "impulse_body": float(sig["impulse_body"]),
                            "atr_m1": float(sig["atr_m1"]),
                            "signal_bar_ts": int(sig["bar_time"]),
                            "active_bar_ts": eval_ts,
                            "expires_at": float(eval_ts + 300),
                        }
                        events.append({"type": "ARM_PULLBACK", "engine": self.ENGINE_M5, "side": sig["side"], "trigger_bid": round(trig, 4)})
                        m5_status = f"armed_pullback_{sig['side']}@{trig:.2f}"
                else:
                    entry_px = ask if sig["side"] == "buy" else bid
                    sdist = self._m5_stop_distance(sig, entry_px=entry_px, spread_price=spread)
                    pos = self._open_position(
                        engine=self.ENGINE_M5, side=sig["side"], entry_px=entry_px,
                        stop_dist_price=sdist, ts=server_now_ts, bid=bid, ask=ask,
                        extra={
                            "entry_mode": "impulse_2bar",
                            "impulse_mid": sig["impulse_mid"],
                            "impulse_body": sig["impulse_body"],
                            "opened_bar_ts": eval_ts,
                        },
                    )
                    if pos is not None:
                        events.append({"type": "OPEN", "position": dict(pos)})
                        m5_status = f"opened_{sig['side']}_2bar"

        self.last_snapshot["m5"] = {
            "bar_ts": bar_open_ts,
            "bar_utc": _iso_utc(bar_open_ts),
            "utc_hour": utc_hour,
            "in_session": in_session,
            "atr_m5": round(atr_now, 3),
            "m15_adx": round(m15_c.adx, 2) if (m15_c and m15_c.adx is not None) else None,
            "h1_adx": round(h1_c.adx, 2) if (h1_c and h1_c.adx is not None) else None,
            "status": m5_status,
        }
        return events

