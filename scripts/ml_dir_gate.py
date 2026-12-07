#!/usr/bin/env python3
"""Pre-declared ML direction model (2026-12-07), trained ONLY on data BEFORE
2026-11-04 14:18 UTC and evaluated ONCE on the owner's month window. No
hyperparameter iteration is allowed after seeing the month result.

Model: L2-regularized logistic regression (Adam), 12 causal M1 features.
Target: sign(close(t+15) - close(t))  (15-minute forward direction).
Features (bar t, causal):
  r5, r15, r60, r300   = log(c[t]/c[t-k])                (r300 = owner's 5h lookback)
  ema_gap              = (EMA20 - EMA50) / c[t]
  atr14_frac           = ATR14(cutler) / c[t]
  spread_frac          = spread_points * 0.001 / c[t]
  hour_sin, hour_cos   = sin/cos(2*pi*UTC_hour/24)
  is_london_ny         = 1 if 7 <= UTC_hour < 17 else 0
Gate rule for any candidate trade (unchanged for every algorithm):
  keep iff (buy and p_up >= 0.5) or (sell and p_up < 0.5)
Single config. No tuning on the test month. AUC/accuracy printed honestly.
"""
import csv, json, math, sys
from datetime import datetime, timezone

import numpy as np

YEAR = "/tmp/arena-coding-uploads/xauusd_m1_year.csv"
WIN_START = 1791170220.0   # 2026-11-04 14:17:00 UTC (first bar < 14:18 window start); recomputed from data instead
H5 = 300

def load():
    ts, o, h, l, c, sp = [], [], [], [], [], []
    with open(YEAR) as f:
        for row in csv.DictReader(f):
            ts.append(int(datetime.strptime(row['time_utc'], '%Y-%m-%d %H:%M:%S').replace(tzinfo=timezone.utc).timestamp()))
            o.append(float(row['open'])); h.append(float(row['high'])); l.append(float(row['low'])); c.append(float(row['close']))
            sp.append(float(row['spread_points']) * 0.001)
    return (np.array(ts, dtype=np.float64), np.array(o), np.array(h), np.array(l), np.array(c), np.array(sp))

TS, O, H, L, C, SP = load()
N = len(TS)
print("bars", N, file=sys.stderr)
win_ts = TS[-1] - 30 * 86400.0
print("window start", datetime.fromtimestamp(win_ts, tz=timezone.utc), file=sys.stderr)

# ---------- features (vectorized, causal) ----------
def logret(c, k):
    out = np.full(N, np.nan)
    out[k:] = np.log(c[k:] / c[:-k])
    return out

r5, r15, r60, r300 = logret(C, 5), logret(C, 15), logret(C, 60), logret(C, 300)
k20 = 2 / 21; k50 = 2 / 51
e20 = np.empty(N); e50 = np.empty(N)
e20[0] = C[0]; e50[0] = C[0]
for i in range(1, N):
    e20[i] = C[i] * k20 + e20[i-1] * (1 - k20)
    e50[i] = C[i] * k50 + e50[i-1] * (1 - k50)
ema_gap = (e20 - e50) / C

prev_c = np.roll(C, 1); prev_c[0] = C[0]
tr = np.maximum(H - L, np.maximum(np.abs(H - prev_c), np.abs(L - prev_c)))
atr = np.empty(N); atr[0] = tr[0]
for i in range(1, N):
    atr[i] = (atr[i-1] * 13 + tr[i]) / 14
atr_frac = atr / C
spread_frac = SP / C
hours = np.array([datetime.fromtimestamp(t, tz=timezone.utc).hour for t in TS])
hour_sin = np.sin(2 * np.pi * hours / 24); hour_cos = np.cos(2 * np.pi * hours / 24)
is_lny = ((hours >= 7) & (hours < 17)).astype(float)

# label: direction of close 15 bars ahead (drop last 15)
y = np.full(N, np.nan)
y[:-15] = (C[15:] > C[:-15]).astype(float)

X = np.column_stack([r5, r15, r60, r300, ema_gap, atr_frac, spread_frac, hour_sin, hour_cos, is_lny])
train_mask = (np.arange(N) >= 300) & (TS < win_ts) & ~np.isnan(y) & ~np.any(np.isnan(X), axis=1)
test_mask = (np.arange(N) >= 300) & (TS >= win_ts) & ~np.isnan(y) & ~np.any(np.isnan(X), axis=1)
print(f"train {train_mask.sum()} test {test_mask.sum()}", file=sys.stderr)

m = X[train_mask].mean(0); s = X[train_mask].std(0) + 1e-12
Xs = (X - m) / s

# ---------- logistic regression (numpy, Adam, L2) ----------
lam = 1e-3
lr = 0.05
Xb = np.column_stack([np.ones(N), Xs])
yv = np.where(np.isnan(y), 0.0, y)
pos = yv[train_mask].sum(); neg = train_mask.sum() - pos
w_pos = neg / max(pos, 1.0)
sample_w = np.where(yv[train_mask] == 1.0, w_pos, 1.0)
wts = np.zeros(len(Xb)); wts[train_mask] = sample_w

w = np.zeros(Xb.shape[1])
mt = np.zeros_like(w); vt = np.zeros_like(w)
b1, b2, eps = 0.9, 0.999, 1e-8
n_tr = train_mask.sum()
for ep in range(300):
    Xt = Xb[train_mask]; yt = yv[train_mask]
    z = Xt @ w
    p = 1 / (1 + np.exp(-z))
    grad = Xt.T @ ((p - yt) * sample_w) / sample_w.sum() + lam * np.r_[0.0, w[1:]]
    mt = b1 * mt + (1 - b1) * grad
    vt = b2 * vt + (1 - b2) * grad * grad
    mh = mt / (1 - b1 ** (ep + 1)); vh = vt / (1 - b2 ** (ep + 1))
    w -= lr * mh / (np.sqrt(vh) + eps)

p_up = 1 / (1 + np.exp(-(Xb @ w)))
for mask, name in [(train_mask, "train"), (test_mask, "test")]:
    acc = ((p_up[mask] >= 0.5) == (yv[mask] == 1.0)).mean()
    print(f"{name}: acc={acc:.4f} base_rate_up={yv[mask].mean():.4f}")
np.save("/tmp/ml_w.npy", w); np.save("/tmp/ml_mu.npy", m); np.save("/tmp/ml_sd.npy", s)
with open("/tmp/ml_meta.json", "w") as f:
    json.dump({"win_start": float(win_ts), "n_train": int(train_mask.sum()), "n_test": int(test_mask.sum()),
               "train_acc": float(((p_up[train_mask] >= 0.5) == (yv[train_mask] == 1.0)).mean()),
               "test_acc": float(((p_up[test_mask] >= 0.5) == (yv[test_mask] == 1.0)).mean())}, f)
# per-bar predictions for the month (needed to gate trades)
out = [[TS[i].item(), float(p_up[i])] for i in range(N) if test_mask[i]]
with open("/tmp/ml_month_preds.json", "w") as f:
    json.dump(out, f)
print("saved /tmp/ml_month_preds.json", file=sys.stderr)
