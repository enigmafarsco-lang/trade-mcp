#!/usr/bin/env bash
# Owner-side, opt-in public Git handoff, NOT a recorder hook. No access to the live installation.
set -euo pipefail
umask 077
die() { printf '%s\n' "$1" >&2; exit 2; }
if [[ $# -lt 2 || $# -gt 3 || ( $1 != --desktop && $1 != --push-public ) ]]; then
    die 'Usage: bash share_owner_reports.sh {--desktop|--push-public} inventory.json.gz [owner-regimes-DAY-REV.json.gz] (either alone or both)'
fi
mode=$1; shift
inputs=()
for f in "$@"; do
    [[ -f "$f" && ! -L "$f" ]] || die 'Report missing or not a regular file. Use the saved INVENTORY/REPORT paths, never the logs directory.'
    inputs+=("$(realpath -e -- "$f")")
done
branch=arena/5607d66c-trade-mcp
url=https://github.com/enigmafarsco-lang/trade-mcp.git
clone="$HOME/trade-mcp-report-share"
printf 'PUBLIC research: file coverage, symbols/dates and (if supplied) modeled USD results. Mode: %s\n' "$mode"
unset GIT_DIR GIT_COMMON_DIR GIT_INDEX_FILE GIT_WORK_TREE CDPATH
[[ ! -L "$clone" ]] || die 'Report checkout cannot be a symlink.'
if [[ ! -e "$clone" ]]; then
    git clone --depth 1 --no-tags --single-branch --branch "$branch" "$url" "$clone"
fi
cd -- "$clone"
[[ -d .git && ! -L .git && $(git rev-parse --show-toplevel) == "$(pwd -P)" ]] || die 'Not the dedicated report checkout.'
[[ $(git branch --show-current) == "$branch" ]] || die 'Unexpected report branch; no branch was switched.'
for flag in '' --push; do
    case "$(git remote get-url --all ${flag:+"$flag"} origin)" in
        "$url"|git@github.com:enigmafarsco-lang/trade-mcp.git) ;;
        *) die 'Unexpected origin in report checkout; stopped before fetch or push.' ;;
    esac
done
[[ $(git config --bool --get remote.origin.mirror || :) != true ]] || die 'Refusing mirror remote.'
pending=$(git status --porcelain=v1 --untracked-files=all)
[[ -z $pending ]] || die 'Report checkout has pending changes; review/finish them first. Nothing was stashed or cleared.'
for marker in MERGE_HEAD CHERRY_PICK_HEAD REVERT_HEAD rebase-merge rebase-apply; do
    [[ ! -e ".git/$marker" ]] || die 'Report checkout has an unfinished Git operation.'
done
git fetch --no-tags origin "$branch"
upstream=$(git rev-parse --verify 'FETCH_HEAD^{commit}')
git merge-base --is-ancestor HEAD "$upstream" || die 'Unpushed or diverged local history. Review the report checkout in Desktop; do not force-push.'
git merge --ff-only --no-overwrite-ignore "$upstream"

stage=$(mktemp -d)
trap 'rm -rf -- "$stage"' EXIT
key=$(python3 -I -S -B scripts/export_owner_handoff.py "$stage" "${inputs[@]}")
[[ $key =~ ^(inventory|[0-9]{4}-[0-9]{2}-[0-9]{2})-[0-9a-f]{16}$ ]] || die 'Invalid export ID.'
parent=reports/research/owner-handoffs
[[ $(realpath -e -- "$parent") == "$(pwd -P)/$parent" ]] || die 'Unexpected report destination.'
dest="$parent/$key"
# Explicit pathspecs only; never recursively stage the directory, even in a fresh clone.
names=()
for f in "${inputs[@]}"; do
    case "${f##*/}" in
        inventory.json.gz) names+=(coverage.jsonl) ;;
        owner-regimes-*.json.gz) names+=(comparisons.tsv model-summary.jsonl) ;;
        *) die 'Unsupported input.' ;;
    esac
done
paths=(); for n in "${names[@]}"; do paths+=("$dest/$n"); done
if [[ -e "$dest" || -L "$dest" ]]; then
    [[ -d "$dest" && ! -L "$dest" ]] && diff --no-dereference -qr -- "$stage" "$dest" >/dev/null || die 'Existing bundle differs. Nothing overwritten.'
    git ls-files --error-unmatch -- "${paths[@]}" >/dev/null
    printf 'Already on origin. REPORT_COMMIT=%s\n' "$(git log -1 --format=%H -- "$dest")"
    exit 0
fi
mkdir -- "$dest"
for n in "${names[@]}"; do cp -- "$stage/$n" "$dest/$n"; done
[[ $(git rev-parse HEAD) == "$upstream" ]] || die 'Report checkout advanced; review before committing.'
git add -- "${paths[@]}"
git --no-pager diff --cached --stat -- "${paths[@]}"
printf 'CHECKOUT=%s\nBUNDLE=%s\nBRANCH=%s\n' "$clone" "$dest" "$branch"
if [[ $mode == --desktop ]]; then
    printf 'Prepared only (NOT pushed). Add this local checkout to Desktop, review the listed files, Commit, then Push origin.\n'
    exit 0
fi
# `git show ... | bash -s -- ...` uses stdin for code: confirm via the terminal instead.
# If no terminal is available, leave only a staged bundle, same as --desktop.
printf 'Review in another terminal: git -C %q diff --cached -- %q\n' "$clone" "$dest"
printf 'Type PUSH to publish these files to the PUBLIC branch. Anything else leaves them for Desktop: '
if ! { IFS= read -r answer </dev/tty; } 2>/dev/null || [[ $answer != PUSH ]]; then
    printf '\nPrepared only; nothing committed or pushed.\n'; exit 0
fi
# Recheck what will be committed after review. --only excludes other staged files.
[[ $(git branch --show-current) == "$branch" && $(git rev-parse HEAD) == "$upstream" ]] || die 'Branch changed during review; nothing pushed.'
diff --no-dereference -qr -- "$stage" "$dest" >/dev/null || die 'Public files changed during review; stopped.'
git commit --only -m "Share offline owner research summary $key" -- "${paths[@]}"
commit=$(git rev-parse HEAD)
if git -c push.followTags=false push origin "refs/heads/$branch:refs/heads/$branch"; then
    printf 'PUSHED_COMMIT=%s\n' "$commit"
else
    rc=$?; printf 'Push failed; LOCAL_COMMIT=%s retained in %s. Check origin access in Desktop. Do not force-push.\n' "$commit" "$clone" >&2
    exit "$rc"
fi
