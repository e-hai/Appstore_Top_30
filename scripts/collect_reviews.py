#!/usr/bin/env python3
"""Collect targeted incremental user reviews and write daily reviews_{store}.jsonl.zst."""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import daily_io  # noqa: E402
from appstore_top30 import db, reviews  # noqa: E402


def _atomic_copy(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f".{dst.name}.tmp.{os.getpid()}")
    try:
        shutil.copy2(src, tmp)
        os.replace(tmp, dst)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def _resolve_date(conn, store: str, explicit_date: str | None, dates_file: Path | None) -> str | None:
    if explicit_date:
        return explicit_date.strip()
    if dates_file and dates_file.is_file():
        lines = [line.strip() for line in dates_file.read_text(encoding="utf-8").splitlines() if line.strip()]
        if lines:
            return lines[-1]
    return db.get_latest_date(conn, store=store)


def collect_and_write(
    db_path: Path,
    packed_dir: Path,
    date: str | None = None,
    dates_file: Path | None = None,
    cache_dir: Path | None = None,
    stores: list[str] | None = None,
    budget: int = 300,
    stale_days: int = 7,
    limit: int = 50,
    workers: int = 2,
    max_seconds: float = 240.0,
) -> dict[str, dict]:
    db.init_db(db_path)
    target_stores = stores or ["app_store", "play"]
    results: dict[str, dict] = {}

    conn = db.connect(db_path)
    try:
        for store in target_stores:
            target_date = _resolve_date(conn, store, date, dates_file)
            if not target_date:
                results[store] = {"date": None, "summaries": 0, "new_reviews": 0, "size_mb": 0.0}
                continue

            summaries, new_revs = reviews.collect_store_reviews(
                conn,
                store=store,
                date=target_date,
                budget=budget,
                stale_days=stale_days,
                limit=limit,
                workers=workers,
                max_seconds=max_seconds,
            )
            if not summaries and not new_revs:
                results[store] = {"date": target_date, "summaries": 0, "new_reviews": 0, "size_mb": 0.0}
                continue

            target_file = packed_dir / target_date / f"reviews_{store}.jsonl.zst"
            merged_summaries: dict[tuple[str, str], dict] = {}
            merged_reviews: dict[tuple[str, str, str], dict] = {}

            if target_file.is_file():
                for block in daily_io.iter_jsonl(target_file):
                    rtype = block.get("record_type")
                    if rtype == "review_summary":
                        k = (str(block.get("app_id") or ""), str(block.get("country") or "").lower())
                        if k[0] and k[1]:
                            merged_summaries[k] = block
                    elif rtype == "review":
                        k3 = (
                            str(block.get("app_id") or ""),
                            str(block.get("country") or "").lower(),
                            str(block.get("review_id") or ""),
                        )
                        if all(k3):
                            merged_reviews[k3] = block

            for s in summaries:
                merged_summaries[(s["app_id"], s["country"])] = s
            for r in new_revs:
                merged_reviews[(r["app_id"], r["country"], r["review_id"])] = r

            ordered_blocks = [merged_summaries[k] for k in sorted(merged_summaries)]
            ordered_blocks.extend(merged_reviews[k] for k in sorted(merged_reviews))

            daily_io.write_jsonl_atomic(target_file, ordered_blocks)
            if cache_dir is not None:
                _atomic_copy(target_file, cache_dir / target_date / f"reviews_{store}.jsonl.zst")

            results[store] = {
                "date": target_date,
                "summaries": len(merged_summaries),
                "new_reviews": len(merged_reviews),
                "size_mb": target_file.stat().st_size / 1024 / 1024,
            }
    finally:
        conn.close()

    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Collect targeted incremental user reviews")
    parser.add_argument("--db", type=Path, required=True, help="SQLite hot DB path")
    parser.add_argument("--date", default=None, help="Target date YYYY-MM-DD (defaults to dates-file or latest DB date)")
    parser.add_argument("--dates-file", type=Path, default=None, help="Optional packed_daily/dates.txt path")
    parser.add_argument("--packed-dir", type=Path, required=True, help="Output directory for packed daily partitions")
    parser.add_argument("--cache-dir", type=Path, default=None, help="Optional daily cache directory to update")
    parser.add_argument("--stores", default="app_store,play", help="Comma-separated stores (default: app_store,play)")
    parser.add_argument("--budget", type=int, default=300, help="Max (app, country) pairs per store per run")
    parser.add_argument("--stale-days", type=int, default=7, help="Refresh non-moving targets older than N days")
    parser.add_argument("--limit", type=int, default=50, help="Newest reviews fetched per (app, country)")
    parser.add_argument("--workers", type=int, default=2, help="Concurrent review workers per store")
    parser.add_argument("--max-seconds", type=float, default=240.0, help="Soft wall-clock budget per store (seconds)")
    args = parser.parse_args(argv)

    stores = [s.strip() for s in args.stores.split(",") if s.strip()]
    results = collect_and_write(
        db_path=args.db,
        packed_dir=args.packed_dir,
        date=args.date,
        dates_file=args.dates_file,
        cache_dir=args.cache_dir,
        stores=stores,
        budget=args.budget,
        stale_days=args.stale_days,
        limit=args.limit,
        workers=args.workers,
        max_seconds=args.max_seconds,
    )
    for store, stats in results.items():
        print(
            f"Collected {store} reviews for {stats['date']}: "
            f"{stats['summaries']} summaries, {stats['new_reviews']} new reviews ({stats['size_mb']:.2f} MB)"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
