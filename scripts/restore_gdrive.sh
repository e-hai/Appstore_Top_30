#!/usr/bin/env bash
set -euo pipefail

REMOTE="${RCLONE_REMOTE:-gdrive:appstore-top30}"
DB_PATH="${DB_PATH:-data/appstore_top30.db}"
CONFIG_ARGS=()
if [[ -n "${RCLONE_CONFIG:-}" ]]; then
  CONFIG_ARGS=(--config "$RCLONE_CONFIG")
fi

# 保守限速参数，避免触发 Google 429 反自动化拦截
RCLONE_FLAGS=(
  --transfers 1
  --checkers 2
  --tpslimit 2
  --tpslimit-burst 2
  --retries 5
  --retries-sleep 15s
  --low-level-retries 10
  --stats 60s
  --stats-one-line
)

mkdir -p "$(dirname "$DB_PATH")"

restore_zst() {
  if ! command -v zstd >/dev/null 2>&1; then
    return 1
  fi
  local tmp_zst="${DB_PATH}.zst"
  if rclone ${CONFIG_ARGS[@]+"${CONFIG_ARGS[@]}"} "${RCLONE_FLAGS[@]}" copyto "$REMOTE/data/appstore_top30.db.zst" "$tmp_zst" 2>/dev/null; then
    zstd -d -f -T0 "$tmp_zst" -o "$DB_PATH"
    rm -f "$tmp_zst"
    return 0
  fi
  rm -f "$tmp_zst"
  return 1
}

restore_gz() {
  local tmp_gz="${DB_PATH}.gz"
  if rclone ${CONFIG_ARGS[@]+"${CONFIG_ARGS[@]}"} "${RCLONE_FLAGS[@]}" copyto "$REMOTE/data/appstore_top30.db.gz" "$tmp_gz" 2>/dev/null; then
    gzip -dc "$tmp_gz" > "$DB_PATH"
    rm -f "$tmp_gz"
    return 0
  fi
  rm -f "$tmp_gz"
  return 1
}

echo "Downloading database from Google Drive ($REMOTE/data/)..."
if restore_zst; then
  echo "Restored compressed database (.db.zst)"
elif restore_gz; then
  echo "Restored compressed database (.db.gz)"
else
  echo "Compressed backup not found, falling back to legacy appstore_top30.db..."
  rclone ${CONFIG_ARGS[@]+"${CONFIG_ARGS[@]}"} "${RCLONE_FLAGS[@]}" copyto "$REMOTE/data/appstore_top30.db" "$DB_PATH"
fi

if [[ ! -s "$DB_PATH" ]]; then
  echo "Restored database is missing or empty: $DB_PATH" >&2
  exit 1
fi

echo "Google Drive restore complete: $DB_PATH ($(du -h "$DB_PATH" | cut -f1))"
