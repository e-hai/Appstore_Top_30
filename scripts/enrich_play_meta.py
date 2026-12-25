#!/usr/bin/env python3
"""Incrementally enrich Google Play app metadata and write daily app_meta_play.jsonl.zst."""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import daily_io  # noqa: E402
from appstore_top30 import db, play_scraper  # noqa: E402


def _atomic_copy(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f".{dst.name}.tmp.{os.getpid()}")
    try:
        shutil.copy2(src, tmp)
        os.replace(tmp, dst)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def _resolve_date(conn, explicit_date: str | None, dates_file: Path | None) -> str | None:
    if explicit_date:
        return explicit_date.strip()
    if dates_file and dates_file.is_file():
        lines = [line.strip() for line in dates_file.read_text(encoding="utf-8").splitlines() if line.strip()]
        if lines:
            return lines[-1]
    return db.get_latest_date(conn, store="play")


def enrich_and_write(
    db_path: Path,
    packed_dir: Path,
    date: str | None = None,
    dates_file: Path | None = None,
    cache_dir: Path | None = None,
    budget: int = 1200,
    stale_days: int = 7,
    workers: int = 2,
    max_seconds: float = 540.0,
) -> dict:
    db.init_db(db_path)
    conn = db.connect(db_path)
    try:
        target_date = _resolve_date(conn, date, dates_file)
        if not target_date:
            return {"date": None, "count": 0, "size_mb": 0.0, "output": None}
        enriched = play_scraper.enrich_play_metadata(
            conn,
            date=target_date,
            budget=budget,
            stale_days=stale_days,
            workers=workers,
            max_seconds=max_seconds,
        )
    finally:
        conn.close()

    if not enriched:
        return {"date": target_date, "count": 0, "size_mb": 0.0, "output": None}

    target_file = packed_dir / target_date / "app_meta_play.jsonl.zst"
    merged_map: dict[str, dict] = {}
    if target_file.is_file():
        for block in daily_io.iter_jsonl(target_file):
            aid = str(block.get("app_id") or "")
            if aid:
                merged_map[aid] = db.merge_canonical_app_metadata(merged_map.get(aid), block)
    for rec in enriched:
        aid = rec["app_id"]
        merged_map[aid] = db.merge_canonical_app_metadata(merged_map.get(aid), rec)

    blocks = [db.meta_record_to_block(merged_map[aid]) for aid in sorted(merged_map)]
    daily_io.write_jsonl_atomic(target_file, blocks)
    if cache_dir is not None:
        _atomic_copy(target_file, cache_dir / target_date / "app_meta_play.jsonl.zst")

    return {
        "date": target_date,
        "count": len(blocks),
        "size_mb": target_file.stat().st_size / 1024 / 1024,
        "output": str(target_file),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Incrementally enrich Google Play app metadata")
    parser.add_argument("--db", type=Path, required=True, help="SQLite hot DB path")
    parser.add_argument("--date", default=None, help="Target date YYYY-MM-DD (defaults to dates-file or latest play date)")
    parser.add_argument("--dates-file", type=Path, default=None, help="Optional packed_daily/dates.txt path")
    parser.add_argument("--packed-dir", type=Path, required=True, help="Output directory for packed daily partitions")
    parser.add_argument("--cache-dir", type=Path, default=None, help="Optional daily cache directory to update")
    parser.add_argument("--budget", type=int, default=1200, help="Max Play packages to fetch per run")
    parser.add_argument("--stale-days", type=int, default=7, help="Refresh packages older than N days")
    parser.add_argument("--workers", type=int, default=2, help="Concurrent detail workers")
    parser.add_argument("--max-seconds", type=float, default=540.0, help="Soft wall-clock budget in seconds")
    args = parser.parse_args(argv)

    stats = enrich_and_write(
        db_path=args.db,
        packed_dir=args.packed_dir,
        date=args.date,
        dates_file=args.dates_file,
        cache_dir=args.cache_dir,
        budget=args.budget,
        stale_days=args.stale_days,
        workers=args.workers,
        max_seconds=args.max_seconds,
    )
    print(
        f"Enriched Play metadata for {stats['date']}: "
        f"{stats['count']} apps written ({stats['size_mb']:.2f} MB)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
