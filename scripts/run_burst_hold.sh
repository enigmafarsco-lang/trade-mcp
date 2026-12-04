#!/usr/bin/env bash
# ============================================================================
#  پنج مرحله، به ترتیب. هیچ مرحله‌ای بدون خروجیِ واقعیِ مرحلهٔ قبل اجرا نمی‌شود.
#
#     ۱  MKDIR   پوشه بساز
#     ۲  FIND    لاگ‌ها را پیدا کن
#     ۳  COPY    کپی کن به data/raw   (منبع دست نمی‌خورد)
#     ۴  READ    بخوان → کندل ۱ دقیقه‌ای در data/m1
#     ۵  TEST    الگوریتم را تست کن → نتیجه در data/out
#
#  فقط می‌خواند. هیچ سفارشی نمی‌فرستد. ORDERS=0.
# ============================================================================
set -u
REPO="enigmafarsco-lang/trade-mcp"
BRANCH="arena/0128583f-trade-mcp"
DIR="$HOME/lat-audit/burst-hold"

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [ -f "$HERE/burst_hold.py" ] && [ -f "$HERE/pipeline.py" ]; then
  echo "=============================================================="
  echo " استفاده از فایل‌های کنار همین اسکریپت (بدون دانلود)"
  echo "=============================================================="
  DIR="$HERE"
  cd "$DIR" || exit 1
else

echo "=============================================================="
echo " گرفتن آخرین نسخه"
echo "=============================================================="
mkdir -p "$DIR" && cd "$DIR" || exit 1

SHA=$(curl -fsSL "https://api.github.com/repos/$REPO/commits/$BRANCH" \
      | python3 -c 'import sys,json;print(json.load(sys.stdin)["sha"])' 2>/dev/null)
[ -z "${SHA:-}" ] && { echo "  api جواب نداد، از شاخه مستقیم می‌خوانم"; SHA="$BRANCH"; }
echo "  $SHA"

curl -sSLo a.tgz --retry 3 "https://codeload.github.com/$REPO/tar.gz/$SHA" || {
  echo "  !! دانلود نشد"; exit 1; }
tar -xzf a.tgz --strip-components=1 --wildcards '*/scripts/*.py' 2>/dev/null
mv -f scripts/*.py . 2>/dev/null
rm -rf scripts a.tgz

for f in pipeline.py burst_hold.py oos_check.py walkforward.py day_bias_check.py bet_count.py shape_check.py wave_census.py wave_gate.py audit_owner_tick_wave.py; do
  [ -f "$f" ] || { echo "  !! $f نیامد"; exit 1; }
done
echo "  ✓ $(ls *.py | tr '\n' ' ')"
echo

fi

# ---- اگر لاگ‌ها جای دیگری هستند، آدرس را بده ---------------------------
LOGS_ARG=""
if [ -d "$HOME/trade-mcp-live/logs" ]; then
  LOGS_ARG="--logs-dir $HOME/trade-mcp-live/logs"
fi
if [ $# -ge 1 ]; then LOGS_ARG="--logs-dir $1"; fi

# ---- پنج مرحله --------------------------------------------------------
python3 pipeline.py --stage 2 2>&1 | head -5    # فقط سربرگ‌ها، پوشه‌ها را چک می‌کند
# --force on the read stage: never trust bars left over from an older run
python3 pipeline.py --stage 1 $LOGS_ARG --force
RC=$?
echo

echo "=============================================================="
echo " نتیجه‌ها در: $DIR/data/out"
echo "=============================================================="
ls -la "$DIR/data/out" 2>/dev/null
# ---- گیت بیرون‌نمونه: تصمیم واقعی --------------------------------
echo
echo "=============================================================="
echo " گیت بیرون‌نمونه — انتخاب روی روزهای اول، آزمون روی بقیه"
echo "=============================================================="
echo "  (انتخابِ بهترین از ۳۶ ترکیب روی همان روزهایی که سنجیده شود،"
echo "   روی نویز خالص هم «۳ از ۵ روز مثبت» می‌دهد. این گیت آن را می‌بندد.)"
echo
if [ -f "$DIR/oos_check.py" ]; then
  python3 "$DIR/oos_check.py" --m1-dir "$DIR/data/m1" --split 3 2>&1 | tail -30
else
  echo "  !! oos_check.py نیامد"
fi

echo
echo "=============================================================="
echo " گیت دوم: چند شکن غلتان"
echo "=============================================================="
echo "  (یک شکن می‌تواند شانسی باز شود. این همهٔ شکن‌ها را می‌آزماید.)"
echo
if [ -f "$DIR/walkforward.py" ]; then
  python3 "$DIR/walkforward.py" --m1-dir "$DIR/data/m1" --train 3 2>&1 | tail -35
else
  echo "  !! walkforward.py نیامد"
fi

echo
echo "=============================================================="
echo " گیت سوم: آیا سود از موج است یا از جهت روز؟"
echo "=============================================================="
echo "  (اگر جواب آن ✅ها از «نگه‌داری تا آخر روز» آمده باشد،)"
echo "  (معامله عملاً یک شرط روی جهت روز است، نه موج‌سواری.)"
echo
if [ -f "$DIR/day_bias_check.py" ] && [ -f "$DIR/data/m1/XAUUSD_i_m1.jsonl" ]; then
  python3 "$DIR/day_bias_check.py" --m1 "$DIR/data/m1/XAUUSD_i_m1.jsonl"           --spread 0.42 --trigger 1.5 --stop 4 2>&1 | tail -22
else
  echo "  (طلا در data/m1 نیست، رد شد)"
fi

echo
echo "=============================================================="
echo " گیت چهارم: چند «شرط» واقعی در آن اعداد هست؟"
echo "=============================================================="
echo "  (وقتی خروج «تا آخر روز» است، همهٔ معامله‌های یک روز با یک قیمت"
echo "   بسته می‌شوند. آن n=1345، ۱۳۴۵ شرط نیست؛ ۹ روز است.)"
echo
if [ -f "$DIR/bet_count.py" ]; then
  python3 "$DIR/bet_count.py" --m1-dir "$DIR/data/m1" --train 3 2>&1 | tail -48
else
  echo "  !! bet_count.py نیامد"
fi

echo
echo "=============================================================="
echo " گیت پنجم: سود از جهت است، یا از شکلِ حد ضرر؟"
echo "=============================================================="
echo "  (هر معامله را برگردان. اگر سود از جهت می‌آمد، باید منفی شود."
echo "   اگر هر دو سود بدهند، آن سود در بازار نیست، در حد ضرر است.)"
echo
if [ -f "$DIR/shape_check.py" ]; then
  python3 "$DIR/shape_check.py" --m1-dir "$DIR/data/m1" --trigger 1.5 2.5 --stop 0 4 8 2>&1 | head -60
else
  echo "  !! shape_check.py نیامد"
fi

echo
echo "=============================================================="
echo " سرشماری موج: موج‌های بزرگ واقعی، نه جرقهٔ یک کندلی"
echo "=============================================================="
echo "  (تست‌های قبلی «موج» را یک کندل ۱ دقیقه‌ای می‌گرفتند. آن موج نیست.)"
echo
if [ -f "$DIR/wave_census.py" ]; then
  python3 "$DIR/wave_census.py" --m1-dir "$DIR/data/m1"           --look 5 15 30 --thresh 1.0 2.0 4.0 8.0 --hold 15 30 60 120 2>&1 | tail -65
else
  echo "  !! wave_census.py نیامد"
fi

echo
echo "=============================================================="
echo " گیت ششم: آن منطقهٔ سبز در جدول موج، واقعی است؟"
echo "=============================================================="
echo "  (انتخاب روی روزهای اول، آزمون روی بقیه — و کنترل جهت روز.)"
echo
if [ -f "$DIR/wave_gate.py" ]; then
  python3 "$DIR/wave_gate.py" --m1-dir "$DIR/data/m1" 2>&1 | tail -80
else
  echo "  !! wave_gate.py نیامد"
fi

echo
echo "  اگر خواستی فقط وضعیت را ببینی:"
echo "     python3 $DIR/pipeline.py --check"
echo
echo "  اگر لاگ‌ها جای دیگری است:"
echo "     bash run_burst_hold.sh /مسیر/لاگ‌ها"
echo
echo "  برای یک سال داده متاتریدر، فایل CSV را بده:"
echo "     python3 $DIR/burst_hold.py --m1 /مسیر/xauusd_m1.csv --spread 0.42"
echo "=============================================================="
exit $RC
