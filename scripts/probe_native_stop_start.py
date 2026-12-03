#!/usr/bin/env python3
"""Offline invariant probes of the V5 engine/worker paths. Invented quotes, no broker or orders."""

from __future__ import annotations

import argparse
import copy
import json
import sys
import tempfile
from pathlib import Path

root = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(root / "scripts"), str(root / "src")]
import daytrade_multi_symbol_live as multi  # noqa: E402
from daytrade_gold_demo_live import _StatefulMockDemoBroker  # noqa: E402

from trade_mcp.all_weather_paper import AllWeatherPaperSuite  # noqa: E402
from trade_mcp.aw_demo_executor import AllWeatherDemoExecutor, DemoExecutionConfig, TrackedTicket  # noqa: E402
from trade_mcp.m5_candle_trend_engine import M5CandleTrendEngine  # noqa: E402
from trade_mcp.multi_symbol_aw_v4 import NormalizedAllWeatherV5  # noqa: E402

T = 1_800_000_000  # M5 boundary; the date/price of a real trade is irrelevant


def prefix(now):
    return [[now + i * 60, 100, 101, 99, 100.1, 1] for i in range(-150, 0)]


def hybrid(paper):
    return (
        NormalizedAllWeatherV5(
            "NAS100_i", price_scale=1, usd_per_price_unit=100, wave_model="v5_m5_pullback"
        )
        if paper
        else AllWeatherPaperSuite(wave_model="v5_m5_pullback")
    )


def reseed(paper):
    sym = "NAS100_i"
    router = hybrid(paper)
    counts = {sym: 0}

    def deliver(asof):
        data = prefix(asof // 60 * 60)
        if paper:
            multi._apply_m1_updates(
                {sym: ({}, data, asof)}, {sym: router}, {sym: {"ref_spread": 0.1}}, {}, counts
            )
        elif router.seeded_m1_bars == 0:  # same predicate as Gold quote loop (no MT5 in the probe)
            router.seed_m1_bars(data, server_now_ts=asof, spread=0.1)

    def current():
        return router.m5_engine if paper else router.m5_trend_engine

    deliver(T)
    before = len(current()._bars)
    for dt, bid in [*((d, 100) for d in range(0, 301, 20)), (301, 100.01)]:
        router.on_tick(ts=T + dt, bid=bid, ask=bid + 0.1, m1_context={})
    deliver(T + 360)
    observed = len(current()._bars)
    latch = counts[sym] if paper else router.seeded_m1_bars
    # Positive control: identical available prefix on a copy; don't repair the treatment.
    ctl = copy.deepcopy(router)
    ctl.seed_m1_bars(prefix(T + 360), server_now_ts=T + 360, spread=0.1)
    direct = len((ctl.m5_engine if paper else ctl.m5_trend_engine)._bars)
    until = router._reopen_block_until - T
    warm_state = None
    first_ready = None
    for dt in range(361, 7202, 20):
        bid = 100 + (dt // 20 % 2) * 0.02
        router.on_tick(ts=T + dt, bid=bid, ask=bid + 0.1, m1_context={})
        ready = current().radar_info()["m5_ready"]
        if dt == until:
            warm_state = ready
        if ready and first_ready is None:
            first_ready = dt - 301
        if dt >= until and first_ready is not None:
            break

    return dict(
        probe="reseed_" + ("PAPER" if paper else "Gold_shadow"),
        warm_before=before,
        reopen=router.reopen_resets,
        reported_seed_m1=latch,
        after_history_delivery=observed,
        direct_seed_control=direct,
        entry_block_s=until - 301,
        ready_at_block_end=warm_state,
        first_ready_s_from_thaw=first_ready,
        violated=observed < 21 <= direct,
    )


def clock_roll(backwards):
    e = M5CandleTrendEngine()
    e.seed_m1_bars(prefix(T), server_now_ts=T)

    def tick(dt):
        e.on_tick(ts=T + dt, bid=100, ask=100.1, external_has_open=True)

    tick(298)
    # Only arrange the common open position. Bar management & clock handling are production.
    assert e._open_position(
        ts=T + 298, bid=100, ask=100.1, side="buy", sl_dist=3.2, trigger="fixture"
    )
    n = len(e._bars)
    for dt in [299.8, 300.1, 299.9 if backwards else 300.15, 300.2]:
        tick(dt)
    stamps = [b[0] - T for b in e._bars[n:]]
    return dict(
        probe="M5_clock_" + ("reanchor" if backwards else "ordered_control"),
        closed_bucket_starts=stamps,
        bars_held=e.basket["bars_held"],
        violated=stamps != [0],
    )


def safety_block(paper, jump):
    """Real Z-score entry, no pending or fake OPEN events. One 6-point bad tick and return."""
    r = hybrid(paper)
    closes = [3600 + (0.55 if i % 2 else -0.55) for i in range(59)] + [3604.2]
    bars = [[T + (i - 60) * 60, p, p + 0.3, p - 0.3, p, 1] for i, p in enumerate(closes)]
    r.seed_m1_bars(bars, server_now_ts=T, spread=0.1)
    opens = []
    for sec in range(61):
        px = 3609.8 if jump and sec == 10 else 3603.8
        events = r.on_tick(ts=T + sec, bid=px, ask=px + 0.1, m1_context={})
        opens.extend([sec, e["engine"], e["side"]] for e in events if e["type"] == "OPEN_L1")
    blocked_until = max(0, r._teleport_block_until - T)
    triggered = r.teleport_blocks
    # Separate control: while held, a jump through SL must STILL reach the risk path.
    exits = [
        e["wave"]["exit_reason"]
        for e in r.on_tick(ts=T + 61, bid=3609.8, ask=3609.9, m1_context={})
        if e["type"] == "CLOSE_ALL"
    ]
    return dict(
        probe="entry_block_"
        + ("PAPER" if paper else "Gold_shadow")
        + ("_jump" if jump else "_control"),
        teleports=triggered,
        blocked_until_s=blocked_until,
        opens=opens,
        following_stop_reasons=exits,
        violated=any(sec < blocked_until for sec, _, _ in opens),
    )


def equity_drawdown(paper):
    r = hybrid(paper)
    m = r.m5_engine if paper else r.m5_trend_engine
    r.on_tick(ts=T, bid=100, ask=100.1, m1_context={})
    assert m._open_position(ts=T, bid=100, ask=100.1, sl_dist=3.2, side="buy", trigger="fixture")
    r.on_tick(ts=T + 1, bid=99.1, ask=99.2, m1_context={})
    a = r.account_summary(99.1, 99.2)
    drop = r.initial_capital_usd - a["equity_usd"]
    return dict(
        probe="equity_dd_" + ("PAPER_aux" if paper else "Gold_control"),
        equity=a["equity_usd"],
        floating=a["floating_pnl_usd"],
        closed_dd=a["max_dd_usd"],
        marked_dd=a["equity_max_dd_usd"],
        observed_drop=drop,
        violated=drop > a["equity_max_dd_usd"] + 0.005,
    )


def restart_lot_cap():
    """Restart with the SAME private checkpoint + in-memory hedging broker still holding a ticket."""
    broker = _StatefulMockDemoBroker(netting=False)

    def gross():
        return round(sum(p["volume"] for p in broker.positions()), 4)

    with tempfile.TemporaryDirectory(prefix="mock-checkpoint.") as scratch:
        cfg = DemoExecutionConfig(
            dry_run=False, state_path=Path(scratch) / "fixture.json", max_total_lot=0.02
        )

        def process():
            ex = AllWeatherDemoExecutor(bridge=broker, cfg=cfg)
            return ex, ex.initialize(), hybrid(False)

        def offer(ex, suite, engine, wid):
            ex.handle_events(
                [
                    dict(
                        type="OPEN_L1",
                        engine=engine,
                        leg_lot=0.02,
                        side="buy",
                        stop=3497,
                        wave_id=wid,
                    )
                ],
                suite=suite,
                bid=broker.bid,
                ask=broker.ask,
                ts=T + wid,
            )

        ex, _, suite = process()
        offer(ex, suite, "M5_EMA_PULLBACK_PRO", 1)
        before = gross()
        offer(ex, suite, "SHOCK10_DYN_RUN", 2)
        control = gross()
        checkpoint = bool(json.loads(cfg.state_path.read_text())["tracked"])
        ex, pre, suite = process()  # new run, not an in-process reconnect
        restored = ex.total_tracked_volume()
        offer(
            ex, suite, "SHOCK10_DYN_RUN", 2
        )  # identical signal/quote/size, before vs after restart
        after = gross()
        return dict(
            probe="Gold_process_restart_mock_hedging",
            lot_cap=cfg.max_total_lot,
            before=before,
            after_offer_same_process=control,
            checkpoint_had_ticket=checkpoint,
            existing_seen_by_preflight=pre["owned_open_count"],
            tracked_lots_after_init=restored,
            mock_broker_lots_after_offer=after,
            violated=after > cfg.max_total_lot + 1e-9,
        )


def partial_stop(side):
    # A stale but geometrically valid stop on a partial. This tests the receiver's
    # invariant, NOT a claim the strategy normally produces out-of-order events.
    bid, ask, prior, stale = (105, 105.1, 102, 100.5) if side == "buy" else (95, 95.1, 98, 99.5)
    ex = AllWeatherDemoExecutor(bridge=None, cfg=DemoExecutionConfig(dry_run=True))
    name = "VSNAP6_24H"

    def ticket(i, role):
        return TrackedTicket(i, name, 4, role, side, 0.01, 100, prior, "fixture", 1, 1)

    r = ticket(2, "runner")
    ex.engine_tickets[name] = [ticket(1, "tp50"), r]
    ordinary = ex._modify_ticket_sl(r, stale, bid=bid, ask=ask, ts=30)
    ex.handle_events(
        [
            dict(
                type="PARTIAL_TP",
                engine=name,
                wave_id=4,
                closed_volume=0.01,
                remaining_volume=0.01,
                stop=stale,
            )
        ],
        suite=AllWeatherPaperSuite(),
        bid=bid,
        ask=ask,
        ts=30,
    )
    return dict(
        probe="partial_stop_" + side,
        prior=prior,
        ordinary_accepted=ordinary,
        after_partial=r.last_sl,
        violated=(r.last_sl - prior) * (1 if side == "buy" else -1) < 0,
    )


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--strict", action="store_true")
    a = p.parse_args(argv)
    results = [
        reseed(True),
        reseed(False),
        *(safety_block(paper, jump) for paper in (True, False) for jump in (False, True)),
        equity_drawdown(False),
        equity_drawdown(True),
        clock_roll(False),
        clock_roll(True),
        restart_lot_cap(),
        partial_stop("buy"),
        partial_stop("sell"),
    ]
    print(
        "BEGIN NATIVE_PROBES invented quotes / dry or in-memory mock broker only / no broker orders"
    )
    for r in results:
        print(json.dumps(r, sort_keys=True))
    print("END NATIVE_PROBES")
    return int(a.strict and any(r["violated"] for r in results))


if __name__ == "__main__":
    raise SystemExit(main())
