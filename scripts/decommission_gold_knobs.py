#!/usr/bin/env python3
"""Decommission the two gold-Demo Demo knobs — safely, with backups, dry-run first.

Owner decision (evidence pack §17-8, «بله» 2026-12-02): remove
    TRADE_MCP_GOLD_M5_COUNTER_STREAK
    TRADE_MCP_GOLD_M5_ATR_LEN
from every launcher/crontab that sets them for the Studio. The engine code keeps its
OFF-by-default env hook (unset env => byte-identical defaults); this script never
touches *.py / *.md / git content — it only edits shell-startup/autostart/crontab
assignments.

What it does:
  default (no flags): SCAN ONLY — reports every place the two vars are set,
                      plus any RUNNING process carrying them in /proc/<pid>/environ.
  --yes:              apply: backups first (<file>.decom-<ts>.bak), then
                      * systemd/autostart lines containing Environment=...VAR=  → line commented out with '#'
                      * other files: the assignment tokens are stripped from the line;
                        if the line becomes empty/whitespace it is removed
                      * *.py / *.md / .git / binaries are NEVER edited (reported as manual)
  --crontab:          also process `crontab -l` → crontab - (backup to
                      $HOME/crontab-before-decom-<ts>.bak). Off by default.
  /etc is never written (reported as MANUAL instead).

It NEVER restarts Studio/MT5, never places orders, never deletes anything (only
comments/token-strip + backups). After --yes you must restart Studio yourself and
confirm:
    pgrep -af studio | head -3
    tr '\0' '\n' < /proc/<new_studio_pid>/environ | grep TRADE_MCP_GOLD
which must print nothing.

Usage (on YOUR machine, after git pull):
    python3 scripts/decommission_gold_knobs.py                 # scan only
    python3 scripts/decommission_gold_knobs.py --yes             # apply to files it scanned
    python3 scripts/decommission_gold_knobs.py --yes --crontab   # also fix your crontab
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import time
from pathlib import Path

VARS = ("TRADE_MCP_GOLD_M5_COUNTER_STREAK", "TRADE_MCP_GOLD_M5_ATR_LEN")
TOKEN_RX = re.compile(r"\s*(export\s+)?TRADE_MCP_GOLD_M5_(COUNTER_STREAK|ATR_LEN)\s*=\s*[^\s]*")
SKIP_SUFFIX = {".py", ".md", ".pyc", ".so", ".png", ".jpg", ".gz", ".parquet", ".zip"}
SKIP_DIRS = {".git", "node_modules", "__pycache__", "dist", "build", ".venv", ".cache",
             "logs", "recordings", "backups", "archive", "archives"}
MAX_FILE_BYTES = 2_000_000  # لاگ/فایل بزرگ: فقط اولین ۲MB برای ردیابی متغیرها خوانده می‌شود
# دامنهٔ هدفمند: فقط جاهایی که واقعاً استارت/پیکربندی ابزارها نوشته می‌شود؛ نه کل خانه.
DEFAULT_ROOTS = [
    "~/trade-mcp-live", "~/scripts", "~/bin", "~/.config", "~/Desktop",
    "~/.bashrc", "~/.bash_profile", "~/.profile", "~/.bash_aliases",
    "~/.zshrc", "~/.zprofile", "~/.xprofile", "~/.env",
    "/etc/cron.d", "/etc/cron.hourly", "/etc/cron.daily", "/etc/crontab",
]
# این‌ها فقط گزارش می‌شوند؛ هرگز ویرایش نمی‌شوند (تاریخچه، فایل منبع، مستندات):
REPORT_ONLY_NAMES = {".bash_history", ".zsh_history", ".python_history", ".node_repl_history"}


def is_binary(p: Path, sniff: int = 4096) -> bool:
    try:
        with p.open("rb") as fh:
            chunk = fh.read(sniff)
        return b"\x00" in chunk
    except OSError:
        return True


def scan_file(p: Path) -> list[tuple[int, str]]:
    try:
        size = p.stat().st_size
    except OSError:
        return []
    try:
        with p.open("rb") as fh:
            chunk = fh.read(MAX_FILE_BYTES if size > MAX_FILE_BYTES else -1)
        text = chunk.decode("utf-8", errors="ignore")
    except OSError:
        return []
    hits = []
    for i, line in enumerate(text.splitlines(), 1):
        if any(v in line for v in VARS):
            hits.append((i, line))
    return hits


def line_is_systemd_env(line: str) -> bool:
    return "Environment=" in line


def apply_to_file(p: Path, hits: list[tuple[int, str]], stamp: str) -> str:
    try:
        if p.stat().st_size > MAX_FILE_BYTES:
            return "skipped (فایل بزرگ‌تر از ۲ مگابایت — دستی ویرایشش کن)"
    except OSError:
        return "skipped (غیرقابل‌دسترسی)"
    text = p.read_text(encoding="utf-8", errors="ignore")
    lines = text.splitlines(keepends=True)
    changed = False
    out: list[str] = []
    for i, raw in enumerate(lines, 1):
        stripped = raw.rstrip("\n")
        if not any(v in stripped for v in VARS):
            out.append(raw)
            continue
        if line_is_systemd_env(stripped):
            if stripped.lstrip().startswith("#"):
                out.append(raw)
                continue
            new = ("# DECOM Knob removed by owner 'بله' 2026-12-02: " + stripped + "\n")
            out.append(new)
            changed = True
            continue
        new_line = TOKEN_RX.sub(" ", stripped).rstrip()
        # collapse leftover 'export' / 'env' with no assignment right after them is fine;
        # if nothing else remains on the line, drop it.
        residue = new_line.strip()
        if residue in ("", "export", "env"):
            changed = True  # drop line entirely
            continue
        if residue != stripped:
            new_line = re.sub(r"^\s+", "", new_line)
            out.append(new_line + "\n")
            changed = True
        else:
            out.append(raw)  # unknown shape — leave untouched (manual)
    if not changed:
        return "unchanged (nothing matched cleanly)"
    bak = p.with_suffix(p.suffix + f".decom-{stamp}.bak") if p.suffix else Path(str(p) + f".decom-{stamp}.bak")
    shutil.copy2(p, bak)
    p.write_text("".join(out), encoding="utf-8")
    return f"edited (backup: {bak})"


def proc_environ_hits() -> list[tuple[int, str, str]]:
    hits: list[tuple[int, str, str]] = []
    proc = Path("/proc")
    if not proc.is_dir():
        return hits
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            env = (entry / "environ").read_bytes().decode("utf-8", errors="ignore")
        except (OSError, PermissionError):
            continue
        if any(v in env for v in VARS):
            try:
                cmd = (entry / "cmdline").read_bytes().replace(b"\x00", b" ").decode("utf-8", errors="ignore").strip()
            except OSError:
                cmd = "?"
            hits.append((int(entry.name), cmd[:120], "TRADE_MCP_GOLD set in environ"))
    return hits


def main() -> int:
    ap = argparse.ArgumentParser(description="Scan/remove the two gold-Demo knob env vars (owner-approved decommission).")
    ap.add_argument("--roots", nargs="*", default=DEFAULT_ROOTS,
                    help="directories/files to scan (default: $HOME + /etc/cron*)")
    ap.add_argument("--yes", action="store_true", help="apply edits (default: scan only)")
    ap.add_argument("--crontab", action="store_true", help="also process the user crontab (backup kept)")
    args = ap.parse_args()

    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    roots: list[Path] = []
    for r in args.roots:
        p = Path(r).expanduser()
        roots.append(p)

    print(f"== decommission gold knobs — mode: {'APPLY' if args.yes else 'SCAN ONLY'} ==\n")
    print("دامنهٔ اسکن:")
    for r in roots:
        print(f"    {r}")
    print()

    findings: list[tuple[Path, list[tuple[int, str]]]] = []
    skipped_manual: list[tuple[Path, list[tuple[int, str]]]] = []

    def walk(p: Path):
        if p.is_file():
            candidates = [p]
        elif p.is_dir():
            candidates = []
            for dirpath, dirnames, filenames in os.walk(p, followlinks=False):
                dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
                for fn in filenames:
                    candidates.append(Path(dirpath) / fn)
        else:
            return []
        for f in candidates:
            if not f.is_file():
                continue  # فقط فایل‌های عادی؛ نام‌پَیپ/اسپیشال فایل‌ها خارج
            if f.name in REPORT_ONLY_NAMES or ".bak" in f.name.lower() or ".decom-" in f.name.lower():
                # بک‌آپ‌های decommission و تاریخچهٔ شل: فقط گزارش، هرگز ویرایش نشود
                hits = scan_file(f)
                if hits:
                    skipped_manual.append((f, hits))
                continue
            sfx = f.suffix.lower()
            if sfx in SKIP_SUFFIX:
                hits = scan_file(f)
                if hits:
                    skipped_manual.append((f, hits))
                continue
            if str(f).startswith("/etc"):
                hits = scan_file(f)
                if hits:
                    skipped_manual.append((f, hits))
                continue
            if is_binary(f):
                continue
            hits = scan_file(f)
            if hits:
                findings.append((f, hits))
        return

    for r in roots:
        walk(r)

    started = time.time()
    if not findings and not skipped_manual:
        print("هیچ جا تنظیمی برای دو متغیر پیدا نشد — چیزی برای حذف نیست.\n")
    print(f"(اسکن در {time.time() - started:.1f} ثانیه تمام شد؛ {len(findings) + len(skipped_manual)} فایل با رد/اشاره پیدا شد)\n")
    for f, hits in findings:
        print(f"--- {f}")
        for ln, line in hits:
            print(f"    L{ln:4d}: {line[:200]}")
        if args.yes:
            print(f"    -> {apply_to_file(f, hits, stamp)}")
        else:
            cls = "systemd/autostart → comment" if any(line_is_systemd_env(l) for _, l in hits) else "assignment → strip tokens / drop emptied line"
            print(f"    -> would: {cls}")
    for f, hits in skipped_manual:
        print(f"--- MANUAL (not edited): {f}")
        for ln, line in hits:
            print(f"    L{ln:4d}: {line[:200]}")

    if args.crontab:
        import subprocess
        try:
            cur = subprocess.run(["crontab", "-l"], capture_output=True, text=True, check=False)
        except OSError as e:
            print(f"crontab: cannot run ({e})")
        else:
            crontab_text = cur.stdout
            lines = crontab_text.splitlines(keepends=True)
            if any(v in l for v in VARS for l in lines):
                print("--- crontab -l:")
                new_lines = []
                changed = False
                for i, line in enumerate(lines, 1):
                    if any(v in line for v in VARS):
                        stripped = line.rstrip("\n")
                        new_line = TOKEN_RX.sub(" ", stripped).rstrip()
                        print(f"    L{i:4d}: {stripped[:200]}")
                        if new_line.strip() in ("", "export", "env"):
                            changed = True
                            continue
                        if new_line != stripped:
                            new_lines.append(re.sub(r"^\s+", "", new_line) + "\n")
                            changed = True
                        else:
                            new_lines.append(line)
                    else:
                        new_lines.append(line)
                if args.yes and changed:
                    bak = Path.home() / f"crontab-before-decom-{stamp}.bak"
                    bak.write_text(crontab_text, encoding="utf-8")
                    subprocess.run(["crontab", "-"], input="".join(new_lines), text=True, check=True)
                    print(f"    -> crontab updated (backup: {bak})")
                elif changed:
                    print("    -> would modify user crontab (run with --yes --crontab)")
            else:
                print("crontab -l: دو متغیر در آن نیست.")

    print("\n== فرآیندهای در حال اجرا که دو متغیر را دارند ==")
    procs = proc_environ_hits()
    if procs:
        for pid, cmd, note in procs:
            print(f"pid {pid}: {cmd}")
        print(">>> ری‌استارت استودیو (و فقط استودیو) لازم است؛ بعد از ری‌استارت دوباره همین اسکریپت را اجرا کن — این لیست باید خالی شود.")
    else:
        print("هیچ پروسهٔ جاری دو متغیر را ندارد (یا اسکن /proc مجاز نبود). ری‌استارت همچنان لازم است تا تغییرات اعمال شوند.")

    print("\nتأیید نهایی بعد از ری‌استارت:")
    print("  pgrep -af studio | head -3")
    print("  tr '\\0' '\\n' < /proc/<pid>/environ | grep TRADE_MCP_GOLD   # باید هیچی ندهد")
    print("\nاین اسکریپت هیچ چیزی deploy/restart نمی‌کند؛ فقط فایل‌ها/کرون‌تب را ویرایش می‌کند (با بک‌آپ).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
