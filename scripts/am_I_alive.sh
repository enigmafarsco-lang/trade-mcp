#!/bin/bash
# آیا راننده زنده است و ردیف سالم جمع می‌کند؟
#
#   bash am_I_alive.sh
#
# فقط می‌خواند. ORDERS=0.
#
# سه چیز را از هم جدا می‌داند:
#   ۱) راننده زنده و دارد ردیف می‌بندد        → فقط صبر
#   ۲) راننده زنده ولی ردیفِ پس از استارت بدون stop_initial → کد نو در حافظه نیست
#   ۳) راننده مرده

set -u
LIVE="${HOME}/trade-mcp-live"
LOG="$LIVE/logs/multi_symbol_aw_v5_trades.jsonl"

echo "== راننده =="
DRIVERS=$(ps -eo pid,etime,args --no-headers \
    | awk '$3 ~ /python/ && $0 ~ /daytrade_(multi_symbol|gold_demo)_live/')
DRIVER_PID=""
if [ -n "$DRIVERS" ]; then
    echo "$DRIVERS" | sed 's/^/  /'
    DRIVER_PID=$(echo "$DRIVERS" | awk 'NR==1{print $1}')
else
    echo "  ✗ هیچ راننده‌ای زنده نیست."
fi

DRIVER_PID="$DRIVER_PID" LOG="$LOG" python3 - <<'PY'
import json, os, pathlib, time

log = pathlib.Path(os.environ["LOG"])
pid = os.environ.get("DRIVER_PID") or ""

# ── عمر راننده ────────────────────────────────────────────────────────────
uptime_s = None
if pid:
    try:
        with open(f"/proc/{pid}/stat") as fh:
            start_ticks = int(fh.read().rsplit(")", 1)[1].split()[19])
        with open("/proc/uptime") as fh:
            up = float(fh.read().split()[0])
        uptime_s = up - start_ticks / os.sysconf("SC_CLK_TCK")
    except Exception:
        pass

print()
print("== لاگ ==")
if not log.exists():
    print(f"  ✗ لاگ نیست: {log}")
    raise SystemExit(0)

age = time.time() - log.stat().st_mtime
print(f"  آخرین نوشتن: {time.strftime('%H:%M:%S', time.localtime(log.stat().st_mtime))}"
      f"   ({age/60:.0f} دقیقه پیش)")
if uptime_s is not None and age > 900 and uptime_s > 900:
    print("  ⚠ بیش از ۱۵ دقیقه است چیزی نوشته نشده. راننده زنده است ولی خروجی نمی‌دهد.")

# ── ردیف‌ها ───────────────────────────────────────────────────────────────
start_epoch = time.time() - uptime_s if uptime_s else None
clean = legacy = 0
clean_since = legacy_since = 0
for line in log.open(encoding="utf-8", errors="replace"):
    line = line.strip()
    if not line or line.startswith("#"):
        continue
    try:
        r = json.loads(line)
    except Exception:
        continue
    if not isinstance(r, dict) or r.get("event") not in (None, "TRADE_CLOSED"):
        continue
    if r.get("avg_entry") is None and r.get("stop_initial") is None:
        continue
    is_clean = r.get("stop_initial") is not None
    clean += is_clean
    legacy += not is_clean

    ts = r.get("closed_at") or r.get("closed_utc") or 0
    try:
        ts = float(ts)
    except (TypeError, ValueError):
        ts = 0.0
    if ts > 1e12:
        ts /= 1000.0
    if start_epoch and ts >= start_epoch - 5:
        clean_since += is_clean
        legacy_since += not is_clean

print()
print("== ردیف ==")
print(f"  کل: سالم (stop_initial) {clean}   قدیمی {legacy}")
if uptime_s is not None:
    print(f"  عمر راننده: {uptime_s/60:.0f} دقیقه")
    print(f"  پس از استارت راننده: سالم {clean_since}   قدیمی {legacy_since}")

# ── حکم ──────────────────────────────────────────────────────────────────
print()
print("== حکم ==")

if legacy_since:
    print(f"  ✗ {legacy_since} ردیف پس از استارت راننده بسته شد ولی stop_initial ندارد.")
    print("    ⇒ کد نو در حافظه‌ی این پروسه نیست. صبر کردن فایده ندارد.")
    print("    ⇒ راننده را ببند، verify_live_fixes.sh را بزن، دوباره استارت کن.")
    raise SystemExit(0)

if clean >= 30:
    print(f"  ✓✓ {clean} ردیف سالم — تحلیل پهنای استاپ حالا معنی دارد.")
    raise SystemExit(0)

if uptime_s is not None and uptime_s < 900:
    print(f"  ~ راننده {uptime_s/60:.0f} دقیقه است بالا آمده. هنوز وقت نبوده.")
    print(f"  {30-clean} ردیف سالم لازم است. بعد از ۷ ساعت برگرد و همین را بزن.")
    raise SystemExit(0)

if clean_since == 0 and (uptime_s or 0) > 7200:
    print("  ⚠ دو ساعت گذشته و یک ردیف هم بسته نشده — بازار یا راننده را چک کن.")
    raise SystemExit(0)

if clean_since:
    rate = (clean_since + legacy_since) / max(uptime_s / 3600, 0.25)
    left = 30 - clean
    print(f"  ✓ راننده دارد ردیف می‌بندد: {rate:.1f} در ساعت")
    print(f"  {left} ردیف سالم مانده ≈ {left/max(rate,0.5):.1f} ساعت")
else:
    print("  ✓ راننده زنده و کد نو در حافظه است، ولی هنوز معامله‌ای نبسته.")
    print("    صبر کن — این حالت طبیعی است.")
PY
