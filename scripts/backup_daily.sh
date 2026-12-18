#!/usr/bin/env bash
set -euo pipefail

REMOTE="${RCLONE_REMOTE:-gdrive:appstore-top30}"
PACKED_DIR=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --packed-dir) PACKED_DIR="$2"; shift 2 ;;
    -h|--help)
      cat <<'EOF'
Usage: backup_daily.sh --packed-dir <dir>
  Uploads <dir>/<YYYY-MM-DD>/*.jsonl.zst to $REMOTE/daily/<YYYY-MM-DD>/
EOF
      exit 0
      ;;
    *)
      echo "Unknown argument: $1" >&2
      exit 2
      ;;
  esac
done

if [[ -z "$PACKED_DIR" || ! -d "$PACKED_DIR" ]]; then
  echo "Packed directory not found: ${PACKED_DIR:-<unset>}" >&2
  exit 1
fi

CONFIG_ARGS=()
if [[ -n "${RCLONE_CONFIG:-}" ]]; then
  CONFIG_ARGS=(--config "$RCLONE_CONFIG")
fi

# 保守限速参数：单日仅 2 个 ~5 MB 文件，低并发+长重试避免触发 Google 429
RCLONE_FLAGS=(
  --transfers 1
  --checkers 2
  --tpslimit 2
  --tpslimit-burst 2
  --drive-chunk-size 64M
  --retries 5
  --retries-sleep 30s
  --low-level-retries 10
  --stats 60s
  --stats-one-line
)

UPLOADED=0
for day_dir in "$PACKED_DIR"/*; do
  [[ -d "$day_dir" ]] || continue
  d=$(basename "$day_dir")
  if ! [[ "$d" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]]; then
    continue
  fi

  DAY_FILES=0
  for file in "$day_dir"/*.jsonl.zst; do
    [[ -f "$file" ]] || continue
    fname=$(basename "$file")
    sz=$(du -h "$file" | cut -f1)
    echo "Uploading $d/$fname ($sz) -> $REMOTE/daily/$d/$fname"
    rclone ${CONFIG_ARGS[@]+"${CONFIG_ARGS[@]}"} "${RCLONE_FLAGS[@]}" copyto --ignore-times "$file" "$REMOTE/daily/$d/$fname"
    if ! rclone ${CONFIG_ARGS[@]+"${CONFIG_ARGS[@]}"} "${RCLONE_FLAGS[@]}" lsf "$REMOTE/daily/$d/" | grep -Fxq "$fname"; then
      echo "Verification failed: $REMOTE/daily/$d/$fname missing after upload" >&2
      exit 1
    fi
    DAY_FILES=$((DAY_FILES + 1))
    UPLOADED=$((UPLOADED + 1))
  done

  if [[ "$DAY_FILES" -eq 0 ]]; then
    echo "No .jsonl.zst files found in $day_dir" >&2
    exit 1
  fi
done

if [[ "$UPLOADED" -eq 0 ]]; then
  echo "No daily partition files uploaded from $PACKED_DIR" >&2
  exit 1
fi

echo "Google Drive daily backup complete: $UPLOADED file(s) uploaded and verified"
