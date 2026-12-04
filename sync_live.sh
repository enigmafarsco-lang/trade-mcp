#!/bin/bash
# کد تازه را به ~/trade-mcp-live ببر، بدون دست زدن به logs/ و .venv/.
#
#   bash sync_live.sh            # فقط نشان بده چه چیزی عوض می‌شود
#   bash sync_live.sh --apply    # واقعاً کپی کن (با بکاپ)
#
# چرا لازم است: ~/lat-audit و ~/trade-mcp-live دو پوشه‌ی جدا هستند. هر چیزی
# که در lat-audit دانلود می‌کنی، در trade-mcp-live وجود ندارد. راننده از
# trade-mcp-live اجرا می‌شود، پس اسکریپت‌ها و کد باید آن‌جا هم باشند.

set -u

SRC="$(cd "$(dirname "$0")" && pwd)"
LIVE="${HOME}/trade-mcp-live"
STAMP="$(date +%Y%m%d-%H%M)"
BAK="${HOME}/trade-mcp-live-backup-${STAMP}"
APPLY=0
[ "${1:-}" = "--apply" ] && APPLY=1

echo "================================================================"
echo "SYNC  —  $SRC  →  $LIVE"
echo "================================================================"

if [ ! -d "$LIVE" ]; then
    echo "  ✗ $LIVE نیست. متوقف شد."
    exit 1
fi
if [ ! -d "$LIVE/src/trade_mcp" ]; then
    echo "  ✗ $LIVE/src/trade_mcp نیست — ساختار زنده عجیب است. متوقف شد."
    exit 1
fi

echo "  منبع : $SRC"
echo "  زنده : $LIVE"
echo
echo "  چه چیزی کپی می‌شود:"
echo "    scripts/*.py  scripts/*.sh   کد و ابزارها"
echo "    src/trade_mcp/*.py           موتور"
echo "    docs/*.md                    یادداشت‌ها"
echo "  چه چیزی دست نمی‌خورد:"
echo "    logs/  reports/  .venv/  a.tgz"
echo

# diff خلاصه
CHANGED=0
for d in scripts src/trade_mcp docs; do
    [ -d "$SRC/$d" ] || continue
    while IFS= read -r f; do
        rel="${f#$SRC/}"
        case "$rel" in *.py|*.sh|*.md) ;; *) continue ;; esac
        if [ ! -f "$LIVE/$rel" ]; then
            echo "  + $rel (در زنده نیست)"
            CHANGED=$((CHANGED+1))
        elif ! cmp -s "$f" "$LIVE/$rel"; then
            echo "  ~ $rel"
            CHANGED=$((CHANGED+1))
        fi
    done < <(find "$SRC/$d" -maxdepth 1 -type f 2>/dev/null)
done

echo
if [ "$CHANGED" -eq 0 ]; then
    echo "  ✓ زنده از قبل به‌روز است."
    exit 0
fi
echo "  $CHANGED فایل متفاوت است."
echo

if [ "$APPLY" -eq 0 ]; then
    echo "  این فقط نمایش بود. هیچ چیزی کپی نشد."
    echo "  برای کپی واقعی (با بکاپ):"
    echo "      bash sync_live.sh --apply"
    exit 0
fi

echo "  بکاپ در: $BAK"
mkdir -p "$BAK"
cp -a "$LIVE/src" "$BAK/src" 2>/dev/null || true
cp -a "$LIVE/scripts" "$BAK/scripts" 2>/dev/null || true
echo "  ✓ بکاپ گرفته شد."
echo

for d in scripts src/trade_mcp docs; do
    [ -d "$SRC/$d" ] || continue
    mkdir -p "$LIVE/$d"
    while IFS= read -r f; do
        rel="${f#$SRC/}"
        case "$rel" in *.py|*.sh|*.md) ;; *) continue ;; esac
        cp -f "$f" "$LIVE/$rel"
    done < <(find "$SRC/$d" -maxdepth 1 -type f 2>/dev/null)
done
chmod +x "$LIVE"/scripts/*.sh 2>/dev/null || true

echo "  ✓ کپی شد."
echo
echo "  حالا بررسی کن:"
echo "      cd ~/trade-mcp-live"
echo "      grep -c exclude scripts/restart_live_drivers.sh"
echo "  باید عددی بزرگ‌تر از صفر بدهد."
echo
echo "  و برای ری‌استارت:"
echo "      bash scripts/restart_live_drivers.sh --stop"
echo "      bash scripts/restart_live_drivers.sh --exclude AUDJPY_i US30_i"
