#!/usr/bin/env bash
set -euo pipefail

REMOTE="${RCLONE_REMOTE:-gdrive:appstore-top30}"
CACHE_DIR="${DAILY_CACHE_DIR:-data/daily_cache}"
DAYS=30
KEEP_DAYS=0
DATE_FROM=""
DATE_TO=""
MONTH=""
SKIP_DATES_FILE=""
HYDRATE_DB=""
ALLOW_EMPTY=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --cache-dir) CACHE_DIR="$2"; shift 2 ;;
    --days) DAYS="$2"; shift 2 ;;
    --keep-days) KEEP_DAYS="$2"; shift 2 ;;
    --from) DATE_FROM="$2"; shift 2 ;;
    --to) DATE_TO="$2"; shift 2 ;;
    --month) MONTH="$2"; shift 2 ;;
    --skip-dates-file) SKIP_DATES_FILE="$2"; shift 2 ;;
    --hydrate) HYDRATE_DB="$2"; shift 2 ;;
    --allow-empty) ALLOW_EMPTY=1; shift ;;
    -h|--help)
      cat <<'EOF'
Usage: sync_daily.sh [options]
  --cache-dir <dir>         Local daily cache directory (default: data/daily_cache)
  --days <N>                Newest N remote dates to sync (default: 30, 0 = all matching)
  --keep-days <N>           Prune local cache dirs older than newest N dates (default: 0)
  --from <YYYY-MM-DD>       Inclusive start date
  --to <YYYY-MM-DD>         Inclusive end date
  --month <YYYY-MM>         Sync all dates in month YYYY-MM
  --skip-dates-file <file>  Dates already fresh locally (do not overwrite/prune)
  --hydrate <db_path>       Run hydrate_window_db.py --with-app-indexes after sync
  --allow-empty             Exit 0 if remote daily/ directory does not exist or has no dates
EOF
      exit 0
      ;;
    *)
      echo "Unknown argument: $1" >&2
      exit 2
      ;;
  esac
done

CONFIG_ARGS=()
if [[ -n "${RCLONE_CONFIG:-}" ]]; then
  CONFIG_ARGS=(--config "$RCLONE_CONFIG")
fi

RCLONE_FLAGS=(
  --transfers 2
  --checkers 4
  --tpslimit 2
  --tpslimit-burst 2
  --retries 5
  --retries-sleep 15s
  --low-level-retries 10
  --stats 60s
  --stats-one-line
)

mkdir -p "$CACHE_DIR"

REMOTE_LIST=""
if ! REMOTE_LIST=$(rclone ${CONFIG_ARGS[@]+"${CONFIG_ARGS[@]}"} "${RCLONE_FLAGS[@]}" lsf --dirs-only "$REMOTE/daily/" 2>&1); then
  if [[ "$ALLOW_EMPTY" -eq 1 ]]; then
    echo "[warn] Remote $REMOTE/daily/ unavailable; skipping sync (--allow-empty)"
    exit 0
  fi
  echo "Failed to list remote $REMOTE/daily/: $REMOTE_LIST" >&2
  exit 1
fi

MISSING_DATES=$(REMOTE_LIST="$REMOTE_LIST" python3 - "$CACHE_DIR" "$DAYS" "$DATE_FROM" "$DATE_TO" "$MONTH" "$SKIP_DATES_FILE" <<'PY'
import os, pathlib, re, sys

cache_dir = pathlib.Path(sys.argv[1])
days = int(sys.argv[2])
date_from = sys.argv[3]
date_to = sys.argv[4]
month = sys.argv[5]
skip_file = sys.argv[6]

skip_dates = set()
if skip_file and pathlib.Path(skip_file).is_file():
    for line in pathlib.Path(skip_file).read_text(encoding="utf-8").splitlines():
        d = line.strip()
        if d:
            skip_dates.add(d)

remote_dates = sorted({
    line.strip().rstrip("/")
    for line in os.environ.get("REMOTE_LIST", "").splitlines()
    if re.match(r"^\d{4}-\d{2}-\d{2}/?$", line.strip())
})

if month:
    remote_dates = [d for d in remote_dates if d.startswith(month + "-")]
if date_from:
    remote_dates = [d for d in remote_dates if d >= date_from]
if date_to:
    remote_dates = [d for d in remote_dates if d <= date_to]
if not month and not date_from and not date_to and days > 0 and len(remote_dates) > days:
    remote_dates = remote_dates[-days:]

missing = []
for d in remote_dates:
    if d in skip_dates:
        continue
    day_dir = cache_dir / d
    has_marker = (day_dir / ".synced").is_file()
    has_file = any(
        (day_dir / f"{store}{suffix}").is_file()
        for store in ("app_store", "play")
        for suffix in (".jsonl.zst", ".jsonl.gz", ".jsonl")
    )
    if not (has_marker and has_file):
        missing.append(d)

print(" ".join(missing))
PY
)

if [[ -z "$MISSING_DATES" ]]; then
  echo "Daily cache up to date ($CACHE_DIR)"
else
  TOTAL_MISSING=$(echo "$MISSING_DATES" | wc -w | tr -d ' ')
  echo "Syncing $TOTAL_MISSING missing date(s) from $REMOTE/daily/ into $CACHE_DIR..."
  for d in $MISSING_DATES; do
    mkdir -p "$CACHE_DIR/$d"
    rclone ${CONFIG_ARGS[@]+"${CONFIG_ARGS[@]}"} "${RCLONE_FLAGS[@]}" copy "$REMOTE/daily/$d/" "$CACHE_DIR/$d/"
    touch "$CACHE_DIR/$d/.synced"
  done
  echo "Synced $TOTAL_MISSING date(s) from $REMOTE/daily/"
fi

if [[ "$KEEP_DAYS" -gt 0 ]]; then
  python3 - "$CACHE_DIR" "$KEEP_DAYS" "$SKIP_DATES_FILE" <<'PY'
import pathlib, re, shutil, sys

cache_dir = pathlib.Path(sys.argv[1])
keep_days = int(sys.argv[2])
skip_file = sys.argv[3]

skip_dates = set()
if skip_file and pathlib.Path(skip_file).is_file():
    for line in pathlib.Path(skip_file).read_text(encoding="utf-8").splitlines():
        d = line.strip()
        if d:
            skip_dates.add(d)

dates = sorted(
    p.name for p in cache_dir.iterdir()
    if p.is_dir() and re.match(r"^\d{4}-\d{2}-\d{2}$", p.name)
)
if len(dates) > keep_days:
    keep = set(dates[-keep_days:]) | skip_dates
    removed = 0
    for d in dates:
        if d not in keep:
            shutil.rmtree(cache_dir / d)
            removed += 1
    if removed:
        print(f"Pruned {removed} old cached date(s) from {cache_dir}")
PY
fi

if [[ -n "$HYDRATE_DB" ]]; then
  HYDRATE_ARGS=(--daily-dir "$CACHE_DIR" --out "$HYDRATE_DB" --days "$DAYS" --with-app-indexes)
  if [[ -n "$DATE_FROM" ]]; then
    HYDRATE_ARGS+=(--from "$DATE_FROM")
  fi
  if [[ -n "$DATE_TO" ]]; then
    HYDRATE_ARGS+=(--to "$DATE_TO")
  fi
  python3 scripts/hydrate_window_db.py "${HYDRATE_ARGS[@]}"
fi
