#!/usr/bin/env python3
"""Amir Starter: learns ONLY first entries (from flat) from MT5 ReportHistory."""
import argparse, bisect, pickle, random
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta

import numpy as np

DATE_FORMATS = [
    "%Y.%m.%d %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M",
    "%Y/%m/%d %H:%M:%S", "%d.%m.%Y %H:%M:%S", "%d/%m/%Y %H:%M:%S",
    "%Y-%m-%dT%H:%M:%S",
]

FEATURES = [
    "hour", "minute", "dow", "is_asia", "is_london", "is_ny",
    "body_ratio", "close_pos", "upper_wick_ratio", "lower_wick_ratio",
    "range_atr", "ret1_atr", "ret3_atr", "ret12_atr",
    "ema20_dist_atr", "ema50_dist_atr", "ema_spread_atr", "rsi_norm",
    "atr_ratio", "dist_prev_high20_atr", "dist_prev_low20_atr",
    "breakout_up", "breakout_down", "day_pos", "consec_dir",
]


@dataclass
class Position:
    ticket: str
    direction: str          # BUY / SELL
    open_time: datetime
    close_time: datetime
    open_price: float
    close_price: float
    volume: float
    profit: float
    sl: float = None
    tp: float = None


def parse_time(s):
    s = s.strip()
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            pass
    try:
        return datetime.fromisoformat(s.replace("Z", ""))
    except ValueError:
        return None


def parse_float(s, default=None):
    try:
        t = str(s).strip().replace(" ", "").replace("\xa0", "")
        if not t:
            return default
        return float(t.replace(",", "."))
    except Exception:
        return default


def split_row(line):
    if "\t" in line:
        return [p.strip() for p in line.split("\t")]
    if ";" in line:
        return [p.strip() for p in line.split(";")]
    return [p.strip() for p in line.split(",")]


def read_text(path):
    data = open(path, "rb").read()
    if data.startswith(b"\xff\xfe") or data.startswith(b"\xfe\xff"):
        return data.decode("utf-16", errors="replace")
    try:
        return data.decode("utf-8-sig")
    except Exception:
        return data.decode("cp1256", errors="replace")


def parse_mt5_report(path):
    lines = read_text(path).splitlines()
    for i, line in enumerate(lines):
        hdr = split_row(line)
        low = [h.lower() for h in hdr]
        if "open time" in low and "close time" in low and "type" in low:
            return parse_positions(lines, i, hdr, low)
    # CPTMarkets / MT5 CSV Positions format:
    # Time,Position,Symbol,Type,Volume,Price,S / L,T / P,Time,Price,Commission,Swap,Profit
    for i, line in enumerate(lines):
        hdr = split_row(line)
        low = [h.lower() for h in hdr]
        if low.count("time") >= 2 and "position" in low and "type" in low and "profit" in low:
            return parse_positions_mt5_csv(lines, i, low)
    for i, line in enumerate(lines):
        hdr = split_row(line)
        low = [h.lower() for h in hdr]
        if "position" in low and "time" in low and "type" in low:
            return parse_deals(lines, i, hdr, low)
    raise ValueError("Neither Positions nor Deals section found in report")


def parse_positions_mt5_csv(lines, start, low):
    t_idxs = [idx for idx, h in enumerate(low) if h == "time"]
    p_idxs = [idx for idx, h in enumerate(low) if h == "price"]
    ot_i, ct_i = t_idxs[0], t_idxs[1]
    op_i, cp_i = p_idxs[0], p_idxs[1]
    pos_i = low.index("position")
    typ_i = low.index("type")
    vol_i = low.index("volume")
    sl_i = low.index("s / l") if "s / l" in low else None
    tp_i = low.index("t / p") if "t / p" in low else None
    prof_i = low.index("profit")
    out = []
    for line in lines[start + 1:]:
        if not line.strip() or line.startswith("Orders") or line.startswith("Deals"):
            break
        p = split_row(line)
        if len(p) <= max(ot_i, ct_i, op_i, cp_i, pos_i, typ_i, vol_i, prof_i):
            continue
        typ = p[typ_i].lower()
        direction = "BUY" if typ == "buy" else "SELL" if typ == "sell" else None
        if not direction:
            continue
        vol = parse_float(p[vol_i], 0.0)
        if not vol or vol <= 0:
            continue
        ot, ct = parse_time(p[ot_i]), parse_time(p[ct_i])
        if not ot or not ct:
            continue
        out.append(Position(
            ticket=p[pos_i],
            direction=direction,
            open_time=ot,
            close_time=ct,
            open_price=parse_float(p[op_i], 0.0),
            close_price=parse_float(p[cp_i], 0.0),
            volume=vol,
            profit=parse_float(p[prof_i], 0.0),
            sl=parse_float(p[sl_i]) if sl_i is not None else None,
            tp=parse_float(p[tp_i]) if tp_i is not None else None,
        ))
    return sorted(out, key=lambda x: x.open_time)


def parse_positions(lines, start, hdr, low):
    def col(*names):
        for n in names:
            if n in low:
                return low.index(n)
        return None

    ci = {k: col(k) for k in
          ["ticket", "type", "open time", "open price", "s/l", "t/p",
           "close time", "close price", "volume", "profit"]}
    out = []
    for line in lines[start + 1:]:
        if not line.strip() or line.startswith("Deals") or "Ticket" in line:
            break
        p = split_row(line)
        if len(p) <= max(v for v in ci.values() if v is not None):
            continue
        ot, ct = parse_time(p[ci["open time"]]), parse_time(p[ci["close time"]])
        if not ot or not ct or ci["type"] is None:
            continue
        typ = p[ci["type"]].lower()
        direction = "BUY" if "buy" in typ else "SELL" if "sell" in typ else None
        if not direction:
            continue
        out.append(Position(
            ticket=p[ci["ticket"]] if ci["ticket"] is not None else str(len(out)),
            direction=direction, open_time=ot, close_time=ct,
            open_price=parse_float(p[ci["open price"]], 0.0),
            close_price=parse_float(p[ci["close price"]], 0.0),
            volume=parse_float(p[ci["volume"]], 0.0),
            profit=parse_float(p[ci["profit"]], 0.0),
            sl=parse_float(p[ci["s/l"]]) if ci["s/l"] is not None else None,
            tp=parse_float(p[ci["t/p"]]) if ci["t/p"] is not None else None,
        ))
    return sorted(out, key=lambda x: x.open_time)


def parse_deals(lines, start, hdr, low):
    def col(*names):
        for n in names:
            if n in low:
                return low.index(n)
        return None

    ci = {"time": col("time"), "type": col("type"), "position": col("position"),
          "volume": col("volume"), "price": col("price"), "profit": col("profit")}
    groups = defaultdict(list)
    for line in lines[start + 1:]:
        if not line.strip():
            break
        p = split_row(line)
        if len(p) <= max(ci.values()):
            continue
        t = parse_time(p[ci["time"]])
        if not t:
            continue
        groups[p[ci["position"]]].append((t, p[ci["type"]].lower(),
                                          parse_float(p[ci["volume"]], 0.0),
                                          parse_float(p[ci["price"]], 0.0),
                                          parse_float(p[ci["profit"]], 0.0)))
    out = []
    for pos_id, deals in groups.items():
        if len(deals) < 2:
            continue
        deals.sort()
        first, last = deals[0], deals[-1]
        direction = "BUY" if "buy" in first[1] else "SELL"
        out.append(Position(str(pos_id), direction, first[0], last[0],
                            first[3], last[3], first[2],
                            sum(d[4] for d in deals)))
    return sorted(out, key=lambda x: x.open_time)


def parse_candles(path):
    lines = [l for l in read_text(path).splitlines() if l.strip()]
    hdr = [h.lower() for h in split_row(lines[0])]
    idx = {k: hdr.index(k) for k in ("time", "open", "high", "low", "close") if k in hdr}
    vi = hdr.index("volume") if "volume" in hdr else None
    rows = []
    for line in lines[1:]:
        p = split_row(line)
        t = parse_time(p[idx["time"]])
        if not t:
            continue
        rows.append((t, parse_float(p[idx["open"]]), parse_float(p[idx["high"]]),
                     parse_float(p[idx["low"]]), parse_float(p[idx["close"]]),
                     parse_float(p[vi], 0.0) if vi is not None else 0.0))
    rows.sort(key=lambda r: r[0])
    return rows


def ema_array(vals, period):
    out = np.full(len(vals), np.nan)
    if len(vals) < period:
        return out
    k = 2 / (period + 1)
    out[period - 1] = vals[:period].mean()
    for i in range(period, len(vals)):
        out[i] = vals[i] * k + out[i - 1] * (1 - k)
    return out


def rsi_array(closes, period=14):
    out = np.full(len(closes), np.nan)
    if len(closes) <= period:
        return out
    gains = np.zeros(len(closes))
    losses = np.zeros(len(closes))
    d = np.diff(closes)
    gains[1:] = np.maximum(d, 0)
    losses[1:] = np.maximum(-d, 0)
    avg_g, avg_l = gains[1:period + 1].mean(), losses[1:period + 1].mean()
    for i in range(period, len(closes)):
        if i > period:
            avg_g = (avg_g * (period - 1) + gains[i]) / period
            avg_l = (avg_l * (period - 1) + losses[i]) / period
        out[i] = 100.0 if avg_l == 0 else 100 - 100 / (1 + avg_g / avg_l)
    return out


def atr_array(candles, period=14):
    tr = np.array([candles[0][2] - candles[0][3]] +
                  [max(c[2] - c[3], abs(c[2] - c[4]), abs(c[3] - c[4]))
                   for c in candles[1:]])
    out = np.full(len(candles), np.nan)
    if len(candles) < period:
        return out
    out[period - 1] = tr[:period].mean()
    for i in range(period, len(candles)):
        out[i] = (out[i - 1] * (period - 1) + tr[i]) / period
    return out


def build_series(candles):
    closes = np.array([c[4] for c in candles], dtype=float)
    return (ema_array(closes, 20), ema_array(closes, 50),
            rsi_array(closes), atr_array(candles, 14), atr_array(candles, 50))


def features_at(idx, candles, series):
    ema20, ema50, rsi, atr14, atr50 = series
    if idx < 60 or np.isnan(atr14[idx]) or np.isnan(ema50[idx]) or np.isnan(rsi[idx]):
        return None
    t, o, h, l, c, _ = candles[idx]
    rng = h - l
    if rng <= 0:
        return None
    atr = atr14[idx]
    prev_high = max(x[2] for x in candles[idx - 20:idx])
    prev_low = min(x[3] for x in candles[idx - 20:idx])
    day_high, day_low = h, l
    for j in range(idx - 1, -1, -1):
        if candles[j][0].date() != t.date():
            break
        day_high = max(day_high, candles[j][2])
        day_low = min(day_low, candles[j][3])
    consec, sign = 0, 1 if c > o else -1 if c < o else 0
    for j in range(idx, -1, -1):
        s = 1 if candles[j][4] > candles[j][1] else -1 if candles[j][4] < candles[j][1] else 0
        if s != sign or s == 0:
            break
        consec += 1
    return [
        t.hour, t.minute, t.weekday(), float(t.hour < 7), float(7 <= t.hour < 16), float(13 <= t.hour < 21),
        abs(c - o) / rng, (c - l) / rng, (h - max(o, c)) / rng, (min(o, c) - l) / rng,
        rng / atr, (c - candles[idx - 1][4]) / atr, (c - candles[idx - 3][4]) / atr,
        (c - candles[idx - 12][4]) / atr,
        (c - ema20[idx]) / atr, (c - ema50[idx]) / atr, (ema20[idx] - ema50[idx]) / atr, rsi[idx] / 100,
        atr / atr50[idx] if not np.isnan(atr50[idx]) and atr50[idx] else 1.0,
        (prev_high - h) / atr, (l - prev_low) / atr,
        float(c > prev_high), float(c < prev_low),
        (c - day_low) / (day_high - day_low + 1e-12), float(consec),
    ]


def split_starters(positions):
    starters, addons = [], []
    prev_close = None
    for p in sorted(positions, key=lambda x: x.open_time):
        if prev_close is not None and (p.open_time - prev_close).total_seconds() < 600:
            addons.append(p)
        else:
            starters.append(p)
        prev_close = max(prev_close, p.close_time) if prev_close else p.close_time
    return starters, addons


def amir_report(positions, starters, addons):
    wins = [p for p in positions if p.profit > 0]
    holds = [(p.close_time - p.open_time).total_seconds() / 60 for p in positions]
    print("\n=== رفتار امیر (از CSV) ===")
    print(f"کل پوزیشن‌ها: {len(positions)} | استارتر: {len(starters)} | افزوده روی پوزیشن باز: {len(addons)}")
    print(f"خرید: {sum(p.direction=='BUY' for p in positions)} | فروش: {sum(p.direction=='SELL' for p in positions)}")
    print(f"نرخ برد: {len(wins)/max(len(positions),1):.1%} | سود کل: {sum(p.profit for p in positions):.2f} | میانگین هر پوزیشن: {np.mean([p.profit for p in positions]) if positions else 0:.2f}")
    print(f"مدت نگهداری میانه: {np.median(holds) if holds else 0:.0f} دقیقه")
    print("حجم‌ها:", Counter(p.volume for p in positions).most_common(8))
    print(f"با SL ثبت‌شده: {sum(p.sl not in (None, 0.0) for p in positions)} | با TP ثبت‌شده: {sum(p.tp not in (None, 0.0) for p in positions)}")
    vol_up_after_loss = sum(1 for a, b in zip(positions, positions[1:]) if a.profit < 0 and b.volume > a.volume)
    print(f"افزایش حجم بلافاصله بعد از ضرر: {vol_up_after_loss} بار")


def do_learn(positions, candles, out_model="/tmp/amir_starter_model.pkl"):
    if len(positions) < 60:
        print("STOP: کمتر از ۶۰ پوزیشن. نمونه کافی نیست.")
        return None
    starters, addons = split_starters(positions)
    amir_report(positions, starters, addons)
    if len(starters) < 60:
        print(f"STOP: فقط {len(starters)} استارتر. حداقل ۶۰ لازم است.")
        return None

    times = [c[0] for c in candles]
    series = build_series(candles)
    positives, skipped = [], 0
    for p in starters:
        i = bisect.bisect_right(times, p.open_time) - 1
        if i < 60 or (p.open_time - candles[i][0]).total_seconds() > 3600:
            skipped += 1
            continue
        positives.append((i, 1 if p.direction == "BUY" else 2))
    print(f"استارترهای منطبق با کندل: {len(positives)} | ردشده (احتمال اختلاف ساعت): {skipped}")
    if len(positives) < 60 or skipped > 0.3 * len(starters):
        print("STOP: تطابق زمانی ضعیف است. ساعت سرور و کندل‌ها را هم‌زمان کنید.")
        return None

    entry_set = {i for i, _ in positives}
    cand_neg = [i for i in range(60, len(candles)) if all(abs(i - e) > 3 for e in entry_set)]
    rng = random.Random(42)
    rng.shuffle(cand_neg)
    negatives = [(i, 0) for i in cand_neg[:4 * len(positives)]]

    samples = sorted(positives + negatives)
    X = np.array([features_at(i, candles, series) for i, _ in samples], dtype=float)
    y = np.array([lab for _, lab in samples])
    ok = ~np.isnan(X).any(axis=1)
    X, y, samples = X[ok], y[ok], [s for s, k in zip(samples, ok) if k]

    split = int(0.8 * len(X))
    from sklearn.ensemble import RandomForestClassifier
    model = RandomForestClassifier(n_estimators=300, min_samples_leaf=5,
                                   class_weight="balanced_subsample", n_jobs=-1, random_state=42)
    model.fit(X[:split], y[:split])
    pred = model.predict(X[split:])
    yte = y[split:]
    entries = yte > 0
    flag_rate = float(np.mean(pred > 0))
    precision = float(np.mean(yte[pred > 0] > 0)) if np.any(pred > 0) else 0.0
    recall_any = float(np.mean(pred[entries] > 0)) if entries.any() else 0.0
    recall_strict = float(np.mean(pred[entries] == yte[entries])) if entries.any() else 0.0
    lift = recall_any / flag_rate if flag_rate else 0.0

    print("\n=== تست روی ۲۰٪ آخر (دیده‌نشده) ===")
    print(f"ورودی واقعی در تست: {entries.sum()} | نرخ پرچم مدل: {flag_rate:.1%} | دقت: {precision:.1%}")
    print(f"بازتولید جهت درست: {recall_strict:.1%} | بازتولید هر ورودی: {recall_any:.1%} | Lift: {lift:.2f}")
    passed = entries.sum() >= 20 and lift >= 1.8 and recall_strict >= 0.25
    print("نتیجه:", "PASS - شبیه‌سازی استارتر قابل استفاده برای بک‌تست است (نه تضمین سود)" if passed else "FAIL - ورود امیر از این ویژگی‌ها قابل بازتولید نیست")
    if not passed:
        print("مدل ذخیره نشد. ویژگی/داده را عوض کنید، نه اینکه پارامتر را دستی بچرخانید.")
        return None
    pickle.dump({"model": model, "features": FEATURES, "threshold": 0.4}, open(out_model, "wb"))
    print("مدل ذخیره شد:", out_model)
    return model


def cmd_signals(candles_path, model_path, out_path, threshold=0.4, cooldown=12):
    d = pickle.load(open(model_path, "rb"))
    model, threshold = d["model"], d.get("threshold", threshold)
    candles = parse_candles(candles_path)
    series = build_series(candles)
    last = -10 ** 9
    rows = []
    for i in range(60, len(candles)):
        if i - last < cooldown:
            continue
        f = features_at(i, candles, series)
        if not f:
            continue
        probs = dict(zip(model.classes_, model.predict_proba([f])[0]))
        pb, ps, pn = probs.get(1, 0), probs.get(2, 0), probs.get(0, 0)
        action = "BUY" if pb >= threshold and pb >= ps and pb > pn else \
                 "SELL" if ps >= threshold and ps >= pb and ps > pn else None
        if action:
            rows.append((candles[i][0].isoformat(), action, candles[i][4], round(pb, 3), round(ps, 3), round(pn, 3)))
            last = i
    with open(out_path, "w", newline="") as fh:
        fh.write("time,action,trigger_close,prob_buy,prob_sell,prob_no\n")
        for r in rows:
            fh.write(",".join(map(str, r)) + "\n")
    print(f"{len(rows)} سیگنال استارتر در {out_path} نوشته شد.")


def cmd_demo():
    rng = random.Random(7)
    candles, price, drift = [], 2400.0, 0.0
    for i in range(20000):
        if i % 400 == 0:
            drift = rng.choice([-0.25, 0.0, 0.25])
        o = price
        c = o + drift + rng.gauss(0, 0.30)
        candles.append((datetime(2025, 1, 1) + timedelta(minutes=5 * i), o,
                        max(o, c) + abs(rng.gauss(0, 0.12)), min(o, c) - abs(rng.gauss(0, 0.12)), c, 0.0))
        price = c
    series = build_series(candles)
    trades = []
    for i in range(100, len(candles) - 1):
        f = features_at(i, candles, series)
        if not f:
            continue
        hour, body, close_pos, ema_spread = f[0], f[6], f[7], f[16]
        if 7 <= hour < 21 and rng.random() < 0.10:
            if ema_spread > 0 and body > 0.6 and close_pos > 0.7 and rng.random() < 0.85:
                d = "BUY"
            elif ema_spread < 0 and body > 0.6 and close_pos < 0.3 and rng.random() < 0.85:
                d = "SELL"
            else:
                d = rng.choice(["BUY", "SELL"])
            trades.append(Position(str(i), d, candles[i][0] + timedelta(minutes=1),
                                   candles[i][0] + timedelta(minutes=45),
                                   candles[i][4], candles[i][4] + rng.gauss(0, 0.5),
                                   0.01, rng.gauss(0, 1)))
    print(f"دیتای مصنوعی: {len(candles)} کندل، {len(trades)} معامله")
    do_learn(trades, candles, out_model="/tmp/demo_model.pkl")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("learn")
    p.add_argument("--report", required=True)
    p.add_argument("--candles", required=True)
    p.add_argument("--symbol", default="XAUUSD")
    p.add_argument("--out-model", default="/tmp/amir_starter_model.pkl")
    p = sub.add_parser("signals")
    p.add_argument("--candles", required=True)
    p.add_argument("--model", required=True)
    p.add_argument("--out", default="/tmp/signals.csv")
    p.add_argument("--threshold", type=float, default=0.4)
    p.add_argument("--cooldown", type=int, default=12)
    sub.add_parser("demo")
    a = ap.parse_args()
    if a.cmd == "learn":
        do_learn(parse_mt5_report(a.report), parse_candles(a.candles), a.out_model)
    elif a.cmd == "signals":
        cmd_signals(a.candles, a.model, a.out, a.threshold, a.cooldown)
    else:
        cmd_demo()
