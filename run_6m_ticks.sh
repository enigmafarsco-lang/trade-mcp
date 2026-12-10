#!/usr/bin/env bash
# یک دستور: تشخیص داده + گزارش ۶ ماهه تیک واقعی (هر نماد، هر ماه، ساعت‌به‌ساعت)
#
#   bash run_6m_ticks.sh                 # هر سه نماد
#   bash run_6m_ticks.sh NAS100_i        # فقط یک نماد
#
# پیش‌نیاز: data_ticks/ با فایل‌های *.jsonl.gz از scripts/export_bridge_ticks.py
set -euo pipefail
cd "$(dirname "$0")"

if [ "$#" -gt 0 ]; then
  SYMBOLS=("$@")
else
  SYMBOLS=(NAS100_i "MICRON TECH CFD_i" CRUDEF7_i)
fi

mkdir -p out

echo "=== ۱/۲  تشخیص داده (پوشش، روزهای خالی، کیفیت ردیف، آفست/DST) ==="
PYTHONPATH=src python3 scripts/audit_tick_data.py \
  --data-dir data_ticks \
  --symbols "${SYMBOLS[@]}" \
  --md out/DATA-AUDIT-FA.md \
  --json out/data_audit.json

echo
echo "=== ۲/۲  ری‌پلی تیک + گزارش ماه/ساعت ==="
PYTHONPATH=src python3 scripts/ticks_6m_report.py \
  --data-dir data_ticks \
  --symbols "${SYMBOLS[@]}" \
  --audit-json out/data_audit.json \
  --md out/TICKS-6M-FA.md \
  --json out/ticks_6m.json \
  --waves-json out/ticks_6m_waves.json

echo
echo "گزارش‌ها:"
echo "  out/DATA-AUDIT-FA.md   (وضعیت داده)"
echo "  out/TICKS-6M-FA.md     (گزارش اصلی)"
echo "  out/ticks_6m.json      (داده خام گزارش)"
