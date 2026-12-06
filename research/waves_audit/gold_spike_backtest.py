#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
بازبینی آفلاین «همان روشی که مالک در ۲۰۲۶-۱۲-۰۴ ساعت ۱۳:۳۰ زد» روی کندل‌های M1.

قواعد (دقیقاً از experts/GoldSpikePyramid.mq5):
  ۱) سطح = بالاترین High / پایین‌ترین Low از ۲۴۰ کندل بستهٔ قبل (۴ ساعت، نه کندل جاری)
  ۲) میانهٔ رنج ۶۰ کندل بستهٔ قبل؛ «کندل سریع» = رنج کندل جاری ≥ ۲× آن میانه
  ۳) اگر کندل بسته داخل ساعت‌های مجاز UTC باز شود و قیمت سطح را بشکند → ورود
  ۴) پایهٔ اول در قیمت شکست؛ هر ۱ دلار حرکت در جهت سود، پایهٔ بعدی (حد ۱۰ پایه × ۰.۱ لات)
  ۵) خروج: دادن ۱ دلار از قله | بسته‌نشدن قلهٔ جدید در یک کندل (جایگزینِ «۲۰ ثانیه بدون قله»)
     | یا ۱۵۰ ثانیه (جایگزینِ «زیر ۲۰ کندل M1»)

محدودیت‌های صادقانه:
  * تیک ۲ ثانیه‌ای نداریم → شرط «شتاب $۰.۴ در ۲ ثانیه» قابل بازخوانی نیست.
    این بک‌تست فقط «شکست سطح + کندل سریع» را شبیه‌سازی می‌کند؛ یعنی سیگنال‌های
    بیشتری از EA می‌دهد و بغضاً ضعیف‌تر — پس اگر اینجا هم سود نداد، با تیک بدتر می‌شود.
  * مسیر درون‌کندل نامعلوم است. دو مدل ورود گزارش می‌شود:
      model=level  : ورود در قیمت سطح (بهتر از واقعیت — سقف خوشبینانه)
      model=grow   : ورود در open + sign×(۲×میانه) — «لحظهٔ برآورده شدن شرط کندل سریع»
  * خروج «شتاب خوابید» با دقت کندلی تقریب زده شده (کندلی که قلهٔ جدید نسازد → خروج در close).
  * کارمزد/اسپرد: ناموجود در دیتاست. دو ستون گزارش می‌شود: gros و net با فرضِ
    ۰.۴ دلار به ازای هر پایه (رفت‌وبرگشت) و net با ۰.۲ دلار.
  * این بک‌تست تضمین نیست؛ فقط می‌گوید روی داده‌های همین ۱۰۸ هزار کندل چه اتفاقی
    می‌افتاد. «واحد آماری = روز» است، نه تکان.

اجرا:
  python3 research/waves_audit/gold_spike_backtest.py
"""
import csv, sys, json, statistics, datetime
from collections import defaultdict

CSV_PATH = "data/gold_m1_3month.csv"
LOOKBACK = 240          # 4 ساعت M1
MED60    = 60
BARX     = 2.0
LEG_STEP = 1.0
MAX_LEGS = 10
LOT      = 0.1
GIVEBACK = 1.0
MAXHOLD_SEC = 150
COOLDOWN_SEC = 20
SESSIONS_OWNER = {13, 14, 15, 1, 2}   # ساعت‌های UTC مالک (ورودی EA)
COST_RT = [0.2, 0.4]                  # فرضِ رفت‌وبرگشت به ازای هر پایه (دلار)

def parse_csv(path):
    bars = []
    with open(path) as f:
        for row in list(csv.reader(f))[1:]:
            bars.append({
                "ts": int(row[0]),
                "open": float(row[3]), "high": float(row[4]),
                "low": float(row[5]),  "close": float(row[6]),
            })
    bars.sort(key=lambda b: b["ts"])
    return bars

def median(xs):
    return statistics.median(xs)

def simulate(bars, session_hours, entry_model):
    """یک پاس کامل. برمی‌گرداند: لیستِ تکان‌ها + آمار ساعت‌ها."""
    trades = []
    n = len(bars)
    cooldown_until = 0
    i = LOOKBACK + MED60 + 1
    while i < n:
        b = bars[i]
        t = b["ts"]
        if t < cooldown_until:
            i += 1
            continue
        hour = datetime.datetime.fromtimestamp(t, datetime.timezone.utc).hour
        if session_hours is not None and hour not in session_hours:
            i += 1
            continue
        # سطح و میانه — فقط کندل‌های بسته (تا i-1)
        closed = bars[i - LOOKBACK:i]
        lvl_hi = max(x["high"] for x in closed)
        lvl_lo = min(x["low"] for x in closed)
        med = median([x["high"] - x["low"] for x in bars[i - MED60:i]])
        rng = b["high"] - b["low"]
        if med <= 0:
            i += 1
            continue
        fast_bar = rng >= BARX * med
        side = 0
        if b["high"] > lvl_hi:
            side = 1
        elif b["low"] < lvl_lo:
            side = -1
        if not fast_bar or side == 0:
            i += 1
            continue

        # --- مدل ورود ---
        if entry_model == "level":
            entry = lvl_hi if side > 0 else lvl_lo
        else:  # grow: لحظهٔ برآورده شدن شرط کندل سریع (مسیر یک‌جهت فرض می‌شود)
            grow_leg = BARX * med
            entry = b["open"] + side * grow_leg
            # ورود نمی‌تواند بیرون از رنج واقعی کندل باشد
            entry = min(max(entry, b["low"]), b["high"])
            # و نمی‌تواند قبل از شکستن سطح باشد
            if side > 0:
                entry = max(entry, lvl_hi)
            else:
                entry = min(entry, lvl_lo)

        # --- مسیر تکان: ورود تا برگشت/خواب/۱۵۰ ثانیه ---
        leg_prices = [entry]
        peak = entry
        peak_ts = t
        last_leg = entry
        exit_px = None
        exit_reason = None
        exit_ts = None
        j = i
        while j < n:
            bj = bars[j]
            if side > 0:
                if bj["high"] > peak:
                    peak = bj["high"]
                    peak_ts = bj["ts"]
                # پایه‌های جدید (همه در همین کندل اگر رنج رسید)
                while len(leg_prices) < MAX_LEGS and bj["high"] >= last_leg + LEG_STEP:
                    last_leg += LEG_STEP
                    leg_prices.append(last_leg)
                if j > i and bj["low"] <= peak - GIVEBACK:  # کندلِ ورود: مسیر داخل‌کندلی معلوم نیست — توقف از کندلِ بعد
                    exit_px = peak - GIVEBACK
                    exit_reason = "برگشت از قله ($۱)"
                    exit_ts = bj["ts"]
                    break
                if j > i and bj["high"] < peak:   # کندل بسته قلهٔ جدید نساخت → شتاب خوابید
                    exit_px = bj["close"]
                    exit_reason = "شتاب خوابید (تقریب کندلی)"
                    exit_ts = bj["ts"]
                    break
            else:
                if bj["low"] < peak:   # برای شورت: قله = کف
                    peak = bj["low"]
                    peak_ts = bj["ts"]
                while len(leg_prices) < MAX_LEGS and bj["low"] <= last_leg - LEG_STEP:
                    last_leg -= LEG_STEP
                    leg_prices.append(last_leg)
                if j > i and bj["high"] >= peak + GIVEBACK:  # کندلِ ورود: توقف از کندلِ بعد
                    exit_px = peak + GIVEBACK
                    exit_reason = "برگشت از کف ($۱)"
                    exit_ts = bj["ts"]
                    break
                if j > i and bj["low"] > peak:
                    exit_px = bj["close"]
                    exit_reason = "شتاب خوابید (تقریب کندلی)"
                    exit_ts = bj["ts"]
                    break
            if bj["ts"] - t >= MAXHOLD_SEC:
                exit_px = bj["close"]
                exit_reason = "۱۵۰ ثانیه نگهداری"
                exit_ts = bj["ts"]
                break
            if j - i >= 20:
                exit_px = bj["close"]
                exit_reason = "۲۰ کندل"
                exit_ts = bj["ts"]
                break
            j += 1
        if exit_px is None:
            exit_px = bars[-1]["close"]; exit_reason = "پایان داده"; exit_ts = bars[-1]["ts"]

        legs = len(leg_prices)
        pnl_gross = sum(side * (exit_px - p) for p in leg_prices) * 100.0 * LOT
        pnl_leg1  = side * (exit_px - leg_prices[0]) * 100.0 * LOT
        trades.append({
            "ts": t,
            "hour": hour,
            "date": datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime("%Y-%m-%d"),
            "side": "خرید" if side > 0 else "فروش",
            "entry": round(entry, 2), "exit": round(exit_px, 2),
            "peak": round(peak, 2), "legs": legs,
            "reason": exit_reason,
            "secs": int(exit_ts - t),
            "pnl_gross": round(pnl_gross, 2),
            "pnl_leg1": round(pnl_leg1, 2),
            "pnl_net_0.2": round(pnl_gross - legs * COST_RT[0], 2),
            "pnl_net_0.4": round(pnl_gross - legs * COST_RT[1], 2),
        })
        cooldown_until = exit_ts + COOLDOWN_SEC
        # از کندل خروج جلوتر نرویم؛ کندل خروج را می‌شود دوباره برای تکان بعدی دید ولی تمیزتر است ردش کنیم
        i = j + 1
    return trades

def summarize(trades, cost_key):
    if not trades:
        return {"n": 0}
    pnls = [t[cost_key] for t in trades]
    wins = sum(1 for p in pnls if p > 0)
    by_hour = defaultdict(lambda: [0, 0.0])
    by_day  = defaultdict(float)
    leg1_sum = sum(t["pnl_leg1"] for t in trades)
    for t in trades:
        by_hour[t["hour"]][0] += 1
        by_hour[t["hour"]][1] += t[cost_key]
        by_day[t["date"]] += t[cost_key]
    cum = 0.0; peak_c = 0.0; max_dd = 0.0
    for p in pnls:
        cum += p; peak_c = max(peak_c, cum); max_dd = max(max_dd, peak_c - cum)
    day_pnls = sorted(by_day.items(), key=lambda kv: kv[1], reverse=True)
    top3 = sum(v for _, v in day_pnls[:3])
    day_count = len(by_day)
    split = max(1, day_count // 2)
    days_sorted = sorted(by_day)
    oos_first = sum(by_day[d] for d in days_sorted[:split])
    oos_second = sum(by_day[d] for d in days_sorted[split:])
    pnl_h13 = by_hour.get(13, [0, 0.0])[1]
    return {
        "n": len(trades),
        "days_traded": day_count,
        "win_rate_pct": round(100.0 * wins / len(pnls), 1),
        "sum_pnl": round(sum(pnls), 2),
        "avg_pnl": round(statistics.mean(pnls), 2),
        "best": round(max(pnls), 2), "worst": round(min(pnls), 2),
        "max_drawdown": round(max_dd, 2),
        "gross_profit": round(sum(p for p in pnls if p > 0), 2),
        "gross_loss": round(sum(p for p in pnls if p < 0), 2),
        "by_hour": {h: {"n": v[0], "pnl": round(v[1], 2)} for h, v in sorted(by_hour.items())},
        "worst_day": round(min(by_day.values()), 2),
        "best_day": day_pnls[0][1] if day_pnls else 0.0,
        "best_day_date": day_pnls[0][0] if day_pnls else None,
        "top3_days_pnl": round(top3, 2),
        "top3_days_share_pct": round(100.0 * top3 / sum(pnls), 1) if sum(pnls) else None,
        "sum_without_top3_days": round(sum(pnls) - top3, 2),
        "oos_first_half_pnl": round(oos_first, 2),
        "oos_second_half_pnl": round(oos_second, 2),
        "pnl_from_hour13": round(pnl_h13, 2),
        "hour13_share_pct": round(100.0 * pnl_h13 / sum(pnls), 1) if sum(pnls) else None,
        "leg1_only_pnl": round(leg1_sum, 2),
        "pyramid_extra_pnl": round(sum(pnls) - leg1_sum, 2),
    }

def main():
    bars = parse_csv(CSV_PATH)
    print(f"کندل‌ها: {len(bars)} | از {datetime.datetime.fromtimestamp(bars[0]['ts'], datetime.timezone.utc).date()} "
          f"تا {datetime.datetime.fromtimestamp(bars[-1]['ts'], datetime.timezone.utc).date()}")
    print("=" * 78)
    out = {}
    for label, hours in [("همهٔ ساعات (UTC)", None), ("ساعت‌های مالک 13,14,15,1,2 (UTC)", SESSIONS_OWNER)]:
        for model in ["level", "grow"]:
            trades = simulate(bars, hours, model)
            s = summarize(trades, "pnl_net_0.4")
            s_gross = summarize(trades, "pnl_gross")
            key = f"{label} | ورود={model}"
            out[key] = {"net0.4": s, "gross": s_gross}
            print(f"\n### {key}")
            print(f"تکان‌ها: {s['n']} روی {s['days_traded']} روز | برد: {s['win_rate_pct']}% | "
                  f"خالص(۰.۴$/پایه): {s['sum_pnl']}$ | میانگین: {s['avg_pnl']}$ | "
                  f"بهترین: {s['best']}$ | بدترین: {s['worst']}$ | حداکثر افت: {s['max_drawdown']}$")
            print(f"ناخالص: {s_gross['sum_pnl']}$ | PF = {round(s['gross_profit']/abs(s['gross_loss']),2) if s['gross_loss'] else '∞'}")
            print(f"پایهٔ اول به‌تنهایی: {s['leg1_only_pnl']}$ | سودِ پایهٔ ۲ تا ۱۰: {s['pyramid_extra_pnl']}$")
            print(f"۳ روزِ بهترین: {s['top3_days_pnl']}$ ({s['top3_days_share_pct']}% کل سود) | بدون آن‌ها: {s['sum_without_top3_days']}$")
            print(f"نیمهٔ اول دوره: {s['oos_first_half_pnl']}$ | نیمهٔ دوم: {s['oos_second_half_pnl']}$ | سهم ساعت ۱۳:۰۰: {s['hour13_share_pct']}%")
            print("به تفکیک ساعت UTC:")
            for h, v in s["by_hour"].items():
                print(f"   {h:02d}:00  n={v['n']:3d}  pnl={v['pnl']:+.2f}$")
    # تکان ۱۳:۳۰ روز ۴ دسامبر را جدا نشان بده (راستی‌آزمایی روشت)
    trades = simulate(bars, SESSIONS_OWNER, "level")
    dec4 = [t for t in trades if t["date"] == "2026-12-04"]
    print("\n" + "=" * 78)
    print("راستی‌آزمایی روز خودت — ۲۰۲۶-۱۲-۰۴ (ساعت‌های مالک، ورود=level):")
    for t in dec4:
        print(json.dumps(t, ensure_ascii=False))
    with open("research/waves_audit/gold_spike_backtest_result.json", "w") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print("\nنتیجهٔ کامل در research/waves_audit/gold_spike_backtest_result.json")

if __name__ == "__main__":
    main()
