"""Export what the terminal already has, so nobody has to copy-paste it.

Why this exists
---------------
Nine days of fills sat inside MetaTrader the whole time. The bridge could
already ask for them -- `history_deals` is implemented in the EA and
`MT5.deals()` reads it -- but there was no way to get them OUT of the terminal
into a file, so every analysis round started with a screenshot.

This writes two things:

  deals.csv    every closed deal, one row, flat -- the audit trail
  trades.csv   one row per POSITION (entry paired with exit), which is the
               only unit that means anything: a deal is half a trade, and a
               P&L per deal is not a P&L.

The pairing matters. A round trip is two deals with the same position_id, one
DEAL_ENTRY_IN and one DEAL_ENTRY_OUT. Summing deals individually and calling
each one a trade inflates the count and halves every average.

Read-only. No orders are placed. ORDERS=0.
"""

from __future__ import annotations

import csv
import time
from pathlib import Path
from typing import Any

DEAL_FIELDS = ["ticket", "position_id", "order_id", "symbol", "type", "entry",
               "volume", "price", "profit", "swap", "commission", "magic",
               "time", "comment"]

TRADE_FIELDS = ["position_id", "symbol", "side", "volume", "open_time",
                "open_price", "close_time", "close_price",
                "points", "profit", "swap", "commission", "net", "magic",
                "comment", "duration_min", "mfe_points", "mae_points"]


def _f(x, default=0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def _digits_for(symbol: str, price: float) -> int:
    # gold and indices quote in points; FX in 10^-5. Derive from magnitude
    # rather than a symbol table, because every broker names them differently.
    if price >= 100:
        return 2
    if price >= 1:
        return 2
    return 5


def pair_positions(deals: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Collapse deals into round-trip positions.

    A position may be closed in pieces (partial fills), so the exits are
    summed by volume-weighted price rather than picked.
    """
    by_pos: dict[Any, dict[str, list[dict]]] = {}
    for d in deals:
        pid = d.get("position_id") or d.get("order_id") or d.get("ticket")
        if pid is None:
            continue
        by_pos.setdefault(pid, {"in": [], "out": []})[
            "in" if str(d.get("entry")) == "in" else "out"
        ].append(d)

    out = []
    for pid, sides in by_pos.items():
        ins, outs = sides["in"], sides["out"]
        if not ins or not outs:
            continue                                   # still open, or half-filled
        v_in = sum(_f(d.get("volume")) for d in ins) or 1e-9
        v_out = sum(_f(d.get("volume")) for d in outs) or 1e-9
        px_in = sum(_f(d.get("volume")) * _f(d.get("price")) for d in ins) / v_in
        px_out = sum(_f(d.get("volume")) * _f(d.get("price")) for d in outs) / v_out
        t_in = min(int(_f(d.get("time"))) for d in ins)
        t_out = max(int(_f(d.get("time"))) for d in outs)
        symbol = (ins[0].get("symbol") or outs[0].get("symbol") or "")
        # the entry deal's type is the position's side
        side = "buy" if str(ins[0].get("type")).lower() == "buy" else "sell"
        dg = _digits_for(symbol, px_in)
        # "points" is a count in 10^-dg units, the same unit as mfe_points below.
        # It used to hold the raw price difference, so a 4.00 gold move printed
        # as 4 while MFE printed 400 -- two units, two adjacent columns.
        point = 10.0 ** (-dg)
        move = (px_out - px_in) if side == "buy" else (px_in - px_out)
        points = move / point
        profit = sum(_f(d.get("profit")) for d in ins + outs)
        swap = sum(_f(d.get("swap")) for d in ins + outs)
        comm = sum(_f(d.get("commission")) for d in ins + outs)
        out.append({
            "position_id": pid,
            "symbol": symbol,
            "side": side,
            "volume": round(v_in, 4),
            "open_time": t_in,
            "open_price": round(px_in, dg),
            "close_time": t_out,
            "close_price": round(px_out, dg),
            "points": round(points, 1),
            "profit": round(profit, 2),
            "swap": round(swap, 2),
            "commission": round(comm, 2),
            "net": round(profit + swap + comm, 2),
            "magic": ins[0].get("magic"),
            "comment": ins[0].get("comment") or "",
            "duration_min": round((t_out - t_in) / 60.0, 1),
        })
    out.sort(key=lambda r: r["open_time"])
    return out


def write_csv(path: Path, rows: list[dict[str, Any]], fields: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)


def summary(trades: list[dict[str, Any]], days: float) -> dict[str, Any]:
    if not trades:
        return {"trades": 0}
    nets = [t["net"] for t in trades]
    wins = [n for n in nets if n > 0]
    losses = [n for n in nets if n <= 0]
    gross_win = sum(wins)
    gross_loss = -sum(losses)
    by_day: dict[str, float] = {}
    for t in trades:
        day = time.strftime("%Y%m%d", time.gmtime(t["open_time"]))
        by_day[day] = by_day.get(day, 0.0) + t["net"]
    return {
        "trades": len(trades),
        "net": round(sum(nets), 2),
        "win_rate": round(100.0 * len(wins) / len(nets), 1),
        "profit_factor": round(gross_win / gross_loss, 2) if gross_loss else None,
        "avg_win": round(sum(wins) / len(wins), 2) if wins else 0.0,
        "avg_loss": round(sum(losses) / len(losses), 2) if losses else 0.0,
        "best": round(max(nets), 2),
        "worst": round(min(nets), 2),
        "days": len(by_day),
        "per_day": round(sum(nets) / max(1, len(by_day)), 2),
        "plus_days": sum(1 for v in by_day.values() if v > 0),
    }


def export(mt5, out_dir: Path, days: int = 365, enrich: bool = False) -> dict[str, Any]:
    """Pull every deal from the terminal and write the two files.

    With ``enrich`` the excursions are measured from tick history before the
    CSV is written, so mfe_points / mae_points are populated for every trade
    the terminal still has ticks for -- and left blank for the rest.
    """
    now = int(time.time())
    deals = mt5.deals(now - int(days) * 86400, now + 86400)
    trades = pair_positions(deals)
    why: list = []
    measured = enrich_excursions(mt5, trades, why=why) if (enrich and trades) else 0
    out_dir = Path(out_dir).expanduser()
    write_csv(out_dir / "deals.csv", deals, DEAL_FIELDS)
    write_csv(out_dir / "trades.csv", trades, TRADE_FIELDS)
    return {"deals": len(deals), "trades": len(trades),
            "measured": measured, "measure_error": (why[0] if why else None),
            "dir": str(out_dir), "stats": summary(trades, days)}


def enrich_excursions(mt5, trades: list[dict[str, Any]], pad_s: int = 60,
                      max_ticks: int = 100000, why: list | None = None) -> int:
    """Fill mfe_points / mae_points from the ticks inside each trade's life.

    Gate 5 of the audit asks whether the stop loss was doing anything. A stop
    only matters if price actually went against the position far enough to
    reach it. Without MFE/MAE that question can only be guessed at, and the
    guess has been wrong before ("the stop costs nothing" was an assertion, not
    a measurement). This measures it: for every trade, the best and worst
    excursion while it was open, in points.

    Returns how many trades got measured. A trade the terminal has no ticks for
    is left blank rather than filled with a zero -- a missing measurement and a
    measured flat trade are not the same thing.

    If `why` is a list, the first real failure is appended to it. This used to
    be `except Exception: continue` with no record, so a run that measured 0 of
    412 said only "0" -- it could not tell a missing EA command from missing
    tick data from a timeout, and those need three different fixes.
    """
    done = 0
    for t in trades:
        dg = _digits_for(t["symbol"], t["open_price"])
        point = 10.0 ** (-dg)
        try:
            r = mt5.ticks_history(t["symbol"], int(t["open_time"]) - pad_s,
                                  int(t["close_time"]) + pad_s, max_ticks)
        except Exception as exc:               # noqa: BLE001 - reported, not hidden
            if why is not None and not why:
                why.append(f"{type(exc).__name__}: {exc}")
            continue
        ticks = r.get("ticks") or []
        if not ticks:
            if why is not None and not why:
                why.append(
                    f"the EA answered but had no ticks for {t['symbol']} "
                    f"around {int(t['open_time'])}. The terminal only keeps "
                    "ticks it has downloaded -- open that chart and scroll back."
                )
            continue
        buy = t["side"] == "buy"
        best = worst = 0.0
        for q in ticks:
            px = _f(q.get("bid")) if buy else _f(q.get("ask"))
            if px <= 0:
                continue
            move = (px - t["open_price"]) if buy else (t["open_price"] - px)
            best = max(best, move)
            worst = min(worst, move)
        t["mfe_points"] = round(best / point, 1)
        t["mae_points"] = round(worst / point, 1)   # negative = against you
        done += 1
    return done
