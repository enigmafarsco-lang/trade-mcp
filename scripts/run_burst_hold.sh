#!/usr/bin/env bash
# ============================================================================
#  موج، بعد نگه‌داری — روی ۹ روز لاگ خودت + یک سال داده متاتریدر
#
#  چیست: تا حالا همه‌چیز با نگه‌داری ۲.۵ تا ۳۰ ثانیه تست شده بود.
#  روش تو نگه‌داری دقیقه‌ها تا ساعت‌هاست. این بلوک همان را می‌سنجد.
#
#  چه می‌کند:
#    ۱. تیک‌های ۹ روز را به کندل ۱ دقیقه‌ای تبدیل می‌کند
#    ۲. ۳۶ ترکیب «تیغه» را تست می‌کند، و هر کدام را روز به روز می‌شکند
#    ۳. راهنمای گرفتن داده یک‌ساله از متاتریدر را چاپ می‌کند
#
#  فقط می‌خواند. هیچ سفارشی نمی‌فرستد. ORDERS=0.
# ============================================================================
set -u
REPO="enigmafarsco-lang/trade-mcp"
DIR="$HOME/lat-audit/burst-hold"
LOGS="$HOME/trade-mcp-live/logs"

echo "=============================================================="
echo " آماده‌سازی در $DIR"
echo "=============================================================="
mkdir -p "$DIR" && cd "$DIR" || exit 1

# --- آخرین کامیت شاخه را بگیر (نه یک SHA ثابت که کهنه شود) --------------
echo "پیدا کردن آخرین نسخه..."
SHA=$(curl -fsSL "https://api.github.com/repos/$REPO/commits/arena/0128583f-trade-mcp" \
      | python3 -c 'import sys,json;print(json.load(sys.stdin)["sha"])' 2>/dev/null)

if [ -z "${SHA:-}" ]; then
  echo "!! api.github.com جواب نداد، از SHA شناخته‌شده استفاده می‌کنم"
  SHA="5b0d978c"
fi
echo "  SHA = $SHA"

curl -sSLo a.tgz --retry 3 "https://codeload.github.com/$REPO/tar.gz/$SHA" || {
  echo "!! دانلود نشد"; exit 1; }
rm -rf scripts && mkdir -p scripts
tar -xzf a.tgz --strip-components=1 --wildcards '*/scripts/*.py' 2>/dev/null
mv -f scripts/*.py . 2>/dev/null || true
rm -rf scripts a.tgz

for f in burst_hold.py audit_owner_tick_wave.py; do
  [ -f "$f" ] || { echo "!! $f پیدا نشد"; exit 1; }
done
echo "  فایل‌ها آماده: $(ls *.py | tr '\n' ' ')"
echo

# --- خودآزمون: ابزار باید لبهٔ واقعی را از نویز تشخیص بدهد ----------------
echo "=============================================================="
echo " خودآزمون ابزار (اگر FAIL بدهد، جواب‌ها را باور نکن)"
echo "=============================================================="
python3 burst_hold.py --selftest || { echo "!! خودآزمون رد شد"; exit 1; }
echo

# --- چند روز لاگ داری؟ --------------------------------------------------
echo "=============================================================="
echo " لاگ‌های پیدا شده"
echo "=============================================================="
if [ -d "$LOGS" ]; then
  echo "  مسیر: $LOGS"
  echo "  تعداد فایل تیک: $(ls "$LOGS"/s1_ticks_*.jsonl 2>/dev/null | wc -l)"
  echo "  طلا: $(ls "$LOGS"/s1_ticks_XAUUSD_i_*.jsonl 2>/dev/null | wc -l) فایل"
  echo "  روزها:"
  ls "$LOGS"/s1_ticks_XAUUSD_i_*.jsonl 2>/dev/null \
    | sed 's/.*_\([0-9]\{8\}\)\.jsonl/    \1/' | sort -u
else
  echo "  !! $LOGS وجود ندارد"
fi
echo

# --- اصلی: موج بعد نگه‌داری، روز به روز --------------------------------
echo "=============================================================="
echo " آزمون اصلی — روی همهٔ روزهایی که داری"
echo "=============================================================="
python3 burst_hold.py \
  --logs-dir "$LOGS" \
  --symbol XAUUSD_i \
  --spread 0.42 \
  --trigger 1.5 2.0 2.5 3.0 \
  --hold 1 2 3 5 10 15 30 60 \
  --trail 0.5 1.0 1.5 2.0 3.0 \
  --sleep 0.3 0.5 \
  2>&1 | tail -80

echo
echo "=============================================================="
echo " قدم بعد: یک سال داده ۱ دقیقه‌ای از متاتریدر"
echo "=============================================================="
cat <<'HELP'
  در متاتریدر ۵ (همان حسابی که گزارشش را دادی):

   ۱. ابزار  →  مرکز تاریخچه  (Tools → History Center)
   ۲. روی «XAUUSD_i» دوبار کلیک کن
   ۳. بازهٔ زمانی: «۱ دقیقه (M1)»
   ۴. «دانلود» را بزن. صبر کن تا تمام شود (ممکن است چند دقیقه طول بکشد)
   ۵. از منوی «صادر کردن» → «صادر کردن به CSV» → نام: xauusd_m1.csv
   ۶. مسیر ذخیره را یادداشت کن (معمولاً .../MQL5/Files یا پوشهٔ خودت)

  یا از خود متاتریدر، در پنجرهٔ ترمینال، این را در تب Experts بگذار
  (Ctrl+E برای باز کردن تب):

    // ---- در MetaEditor یک اسکریپت بساز و این را داخلش بگذار ----
    void OnStart()
    {
      MqlRates r[];
      int n = CopyRates("XAUUSD_i", PERIOD_M1, 0, 400000, r);
      int h = FileOpen("xauusd_m1.csv", FILE_WRITE|FILE_CSV|FILE_ANSI, ',');
      if(h == INVALID_HANDLE) { Print("cannot open file"); return; }
      for(int i = 0; i < n; i++)
        FileWrite(h, TimeToString(r[i].time, TIME_DATE|TIME_MINUTES),
                     DoubleToString(r[i].open,3),  DoubleToString(r[i].high,3),
                     DoubleToString(r[i].low,3),   DoubleToString(r[i].close,3));
      FileClose(h);
      PrintFormat("wrote %d bars", n);
    }
    // ---------------------------------------------------------------

  بعد روی همان فایل:

HELP
echo "    python3 burst_hold.py --m1 ~/path/to/xauusd_m1.csv --spread 0.42"
echo
echo "  (اگر مسیر را پیدا نکردی، اسم فایل را از «مرکز تاریخچه» بردار،"
echo "   و اگر CSV با تب جدا شده بود هم مشکلی نیست — خودش می‌فهمد.)"
echo
echo "=============================================================="
echo " تمام. خروجی را کپی کن."
echo "=============================================================="
