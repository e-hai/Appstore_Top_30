#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"
mkdir -p logs

DB_ARGS=()
if [[ -n "${DB_PATH:-}" ]]; then
  DB_ARGS=(--db "$DB_PATH")
fi

# 每一段都套 timeout：单段超时宁可带着当天已采到的部分继续导出发布，
# 也不能让整条 job 撞上 GitHub 的 6 小时硬上限——那样 docs 不提交、Pages 不更新，
# 当天数据等于白采（2026-12-10 已经这样丢过一次）。
# 预算：iOS 3h20m + Play 1h20m + 元数据 10m + 导出，留出提交与部署的余量。
# SKIP_COLLECT=1 时跳过采集与元数据补全（分片流水线仅对 30 天热库导出 Pages）。
if [[ "${SKIP_COLLECT:-0}" != "1" ]]; then
  timeout 12000 python3 -m appstore_top30 ${DB_ARGS[@]+"${DB_ARGS[@]}"} run "$@" >> logs/daily.log 2>&1 \
    || echo "[warn] iOS 采集未在 3h20m 内跑完，带着已采部分继续"
  timeout 4800 python3 -m appstore_top30 ${DB_ARGS[@]+"${DB_ARGS[@]}"} play "$@" >> logs/daily.log 2>&1 \
    || echo "[warn] Play 采集未在 1h20m 内跑完，带着已采部分继续"
  timeout 600 python3 -m appstore_top30 ${DB_ARGS[@]+"${DB_ARGS[@]}"} fetch-drivers "$@" >> logs/daily.log 2>&1 \
    || echo "[warn] 元数据补全未在 10 分钟内跑完，跳过"
fi

# 导出失败必须让流水线失败，不能静默沿用旧页面
python3 -m appstore_top30 ${DB_ARGS[@]+"${DB_ARGS[@]}"} export-pages --out docs --days 1 --keep-days 7 >> logs/daily.log 2>&1
