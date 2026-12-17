#!/usr/bin/env bash
set -euo pipefail

REMOTE="${RCLONE_REMOTE:-gdrive:appstore-top30}"
DB_PATH="${DB_PATH:-data/appstore_top30.db}"
CONFIG_ARGS=()
if [[ -n "${RCLONE_CONFIG:-}" ]]; then
  CONFIG_ARGS=(--config "$RCLONE_CONFIG")
fi

# 保守限速参数：降低并发避免触发 Google 429 反自动化拦截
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

if [[ ! -s "$DB_PATH" ]]; then
  echo "Database not found or empty: $DB_PATH" >&2
  exit 1
fi

# 备份前将 WAL 合并回主文件并截断 WAL，确保单文件备份一致
python3 - "$DB_PATH" <<'PY'
import sqlite3
import sys

conn = sqlite3.connect(sys.argv[1])
try:
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
finally:
    conn.close()
PY

RAW_SIZE=$(du -h "$DB_PATH" | cut -f1)
if command -v zstd >/dev/null 2>&1; then
  ARCHIVE_PATH="${DB_PATH}.zst"
  REMOTE_NAME="appstore_top30.db.zst"
  zstd -T0 -3 -f "$DB_PATH" -o "$ARCHIVE_PATH"
else
  ARCHIVE_PATH="${DB_PATH}.gz"
  REMOTE_NAME="appstore_top30.db.gz"
  gzip -6 -c "$DB_PATH" > "$ARCHIVE_PATH"
fi

COMP_SIZE=$(du -h "$ARCHIVE_PATH" | cut -f1)
echo "Compressed database: $RAW_SIZE -> $COMP_SIZE ($ARCHIVE_PATH)"

rclone ${CONFIG_ARGS[@]+"${CONFIG_ARGS[@]}"} "${RCLONE_FLAGS[@]}" copyto "$ARCHIVE_PATH" "$REMOTE/data/$REMOTE_NAME"
echo "Google Drive backup complete: $REMOTE/data/$REMOTE_NAME"
