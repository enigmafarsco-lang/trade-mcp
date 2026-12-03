#!/bin/bash
# چرا نصب editable مسیر SATA را نوشت؟
#
# اگر pyproject.toml یا src/ در پوشه‌ی زنده سم‌لینک باشد، pip مسیر واقعی مقصد را
# می‌نویسد — نه مسیر پوشه‌ی زنده. آن‌وقت هر بار import از کلون SATA می‌آید و هر
# کپی‌ای در trade-mcp-live بی‌اثر است.
#
#   bash check_symlinks.sh
#
# فقط می‌خواند. هیچ چیزی را عوض نمی‌کند.

LIVE="${HOME}/trade-mcp-live"
FOUND=""

echo "================================================================"
echo "1) آیا اجزای پروژه در پوشه‌ی زنده سم‌لینک‌اند؟"
echo "================================================================"
for rel in pyproject.toml setup.py setup.cfg MANIFEST.in PACKAGE.json src src/trade_mcp .venv; do
    p="$LIVE/$rel"
    if [ -L "$p" ]; then
        echo "  ★ سم‌لینک: $rel"
        echo "      -> $(readlink "$p")"
        echo "      -> $(readlink -f "$p")"
        FOUND="$FOUND $rel"
    elif [ -e "$p" ]; then
        echo "    عادی   : $rel"
    else
        echo "    نیست   : $rel"
    fi
done

echo
echo "================================================================"
echo "2) فایل .pth که pip نوشت چه می‌گوید؟"
echo "================================================================"
PTH=$(ls "$LIVE"/.venv/lib/python*/site-packages/__editable__*trade*mcp*.pth 2>/dev/null | head -1)
if [ -n "$PTH" ]; then
    echo "  $(basename "$PTH")"
    echo "  محتوا: $(head -1 "$PTH")"
else
    echo "  (هیچ .pth پیدا نشد)"
fi
DIST=$(ls "$LIVE"/.venv/lib/python*/site-packages/ | grep -i "trade_mcp" | head -5)
if [ -n "$DIST" ]; then
    echo "  در site-packages:"
    echo "$DIST" | sed 's/^/    /'
fi

echo
echo "================================================================"
echo "3) آیا یک کپی واقعی (نه editable) سایه انداخته؟"
echo "================================================================"
REAL="$LIVE/.venv/lib/python"*/site-packages/trade_mcp
for r in $REAL; do
    [ -d "$r" ] || continue
    echo "  ★ کپی واقعی هست: $r"
    n=$(grep -c -- '"peak_favorable"' "$r/m5_candle_trend_engine.py" 2>/dev/null || true)
    echo "      peak_favorable = ${n:-0}"
done
[ -z "$(ls -d $REAL 2>/dev/null)" ] && echo "  (کپی واقعی نیست — خوب است)"

echo
echo "================================================================"
echo "4) حکم"
echo "================================================================"
if [ -n "$FOUND" ]; then
    echo "  ★ علت پیدا شد: این اجزا سم‌لینک‌اند:$FOUND"
    echo "    pip مسیر واقعی مقصد را نصب کرد، یعنی کلون SATA."
    echo "    تا سم‌لینک باشد، هر کپی در trade-mcp-live بی‌اثر است."
    echo
    echo "    راه حل (بدون دست‌زدن به کلون SATA):"
    echo "      cd $LIVE"
    echo "      mv pyproject.toml pyproject.toml.symlink-backup   # اگر سم‌لینک بود"
    echo "      cp ~/trade-mcp-live-new/../trade-mcp-live/pyproject.toml . # اگر فایل عادی داری"
    echo "    یا ساده‌تر: خروجی این اسکریپت را بفرست تا دقیق بگویم."
else
    echo "  هیچ سم‌لینکی پیدا نشد."
    echo "  اگر .pth هنوز به SATA اشاره می‌کند، احتمالاً یک کپی نصب‌شده‌ی قبلی"
    echo "  یا یک فایل .pth دیگر در site-packages سایه انداخته — بخش ۲ و ۳ را بفرست."
fi

echo
echo "  هیچ چیزی تغییر نکرد."
