#!/usr/bin/env python3
"""Split a monolithic SQLite DB into immutable per-day `.jsonl.zst` partitions.

Reproduces the exact JSONL contract of `dump_batch.py`, skips empty snapshots
(where `rankings`/`play_rankings` has 0 rows), and performs strict per-day
reconciliation by re-reading every written `.jsonl.zst` archive and verifying
both snapshot count and entry count match SQLite exactly.
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import daily_io  # noqa: E402

APP_STORE_SQL = """
SELECT s.id, s.date, s.region, s.country, s.chart_type, s.genre_id, s.genre_name, s.fetched_at,
       r.rank_no, r.app_id, r.name, r.developer, r.price_amount, r.currency, r.rating, r.rating_count,
       a.bundle_id, a.icon_url
FROM snapshots s
JOIN rankings r ON r.snapshot_id = s.id
LEFT JOIN apps a ON a.app_id = r.app_id
WHERE s.date = ?
ORDER BY s.country, s.chart_type, s.genre_id, s.id, r.rank_no
"""

PLAY_SQL = """
SELECT s.id, s.date, s.region, s.country, s.chart_type, s.category_id, s.category_name, s.fetched_at,
       r.rank_no, r.package_name, r.name, r.developer, r.price_amount, r.currency, r.rating, r.rating_count,
       a.icon_url
FROM play_snapshots s
JOIN play_rankings r ON r.snapshot_id = s.id
LEFT JOIN play_apps a ON a.package_name = r.package_name
WHERE s.date = ?
ORDER BY s.country, s.chart_type, s.category_id, s.id, r.rank_no
"""


def _iter_store_blocks(conn: sqlite3.Connection, date: str, store: str):
    sql = APP_STORE_SQL if store == "app_store" else PLAY_SQL
    list_id_key = "genre_id" if store == "app_store" else "category_id"
    list_name_key = "genre_name" if store == "app_store" else "category_name"
    current: dict | None = None
    current_id = None

    for row in conn.execute(sql, (date,)):
        snap_id = row[0]
        if current is None or snap_id != current_id:
            if current is not None:
                yield current
            current_id = snap_id
            current = {
                "store": store,
                "date": row[1],
                "region": row[2],
                "country": row[3],
                "chart_type": row[4],
                list_id_key: row[5],
                list_name_key: row[6],
                "fetched_at": row[7],
                "rows": [],
            }
        item = {
            "rank": row[8],
            "app_id": str(row[9]),
            "name": row[10],
            "developer": row[11],
            "price_amount": row[12],
            "currency": row[13],
            "rating": row[14],
            "rating_count": row[15],
        }
        if store == "app_store":
            item["bundle_id"] = row[16]
            item["icon_url"] = row[17]
        else:
            item["icon_url"] = row[16]
        current["rows"].append(item)

    if current is not None:
        yield current


def _expected_counts(conn: sqlite3.Connection, date: str, store: str) -> tuple[int, int, int]:
    """Return `(non_empty_snapshots, entries, empty_snapshots)` for `date` and `store`."""
    if store == "app_store":
        snap_table, rank_table = "snapshots", "rankings"
    else:
        snap_table, rank_table = "play_snapshots", "play_rankings"
    total_snaps = conn.execute(
        f"SELECT COUNT(*) FROM {snap_table} WHERE date = ?", (date,)
    ).fetchone()[0]
    row = conn.execute(
        f"SELECT COUNT(DISTINCT r.snapshot_id), COUNT(*) "
        f"FROM {rank_table} r JOIN {snap_table} s ON s.id = r.snapshot_id "
        f"WHERE s.date = ?",
        (date,),
    ).fetchone()
    non_empty_snaps = int(row[0] or 0)
    entries = int(row[1] or 0)
    empty_snaps = int(total_snaps) - non_empty_snaps
    return non_empty_snaps, entries, empty_snaps


def _verify_archive(path: Path, expected_snaps: int, expected_entries: int) -> None:
    actual_snaps = 0
    actual_entries = 0
    for block in daily_io.iter_jsonl(path):
        actual_snaps += 1
        actual_entries += len(block.get("rows") or [])
    if actual_snaps != expected_snaps or actual_entries != expected_entries:
        raise RuntimeError(
            f"Reconciliation mismatch for {path}: "
            f"expected {expected_snaps} snapshots / {expected_entries} entries, "
            f"got {actual_snaps} snapshots / {actual_entries} entries"
        )


def split_db_to_daily(
    db_path: Path,
    out_dir: Path,
    date_from: str | None = None,
    date_to: str | None = None,
    only_dates: set[str] | None = None,
) -> dict:
    t0 = time.monotonic()
    if not db_path.is_file():
        raise FileNotFoundError(f"Database not found: {db_path}")

    uri = f"file:{db_path.resolve()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        dates = [
            row[0]
            for row in conn.execute(
                "SELECT DISTINCT date FROM snapshots UNION SELECT DISTINCT date FROM play_snapshots ORDER BY date"
            ).fetchall()
        ]
        if date_from:
            dates = [d for d in dates if d >= date_from]
        if date_to:
            dates = [d for d in dates if d <= date_to]
        if only_dates is not None:
            dates = [d for d in dates if d in only_dates]
        if not dates:
            raise RuntimeError("No matching dates found in SQLite database")

        total_files = 0
        total_snaps = 0
        total_entries = 0
        total_empty = 0
        total_bytes = 0

        for d in dates:
            day_parts = []
            for store in ("app_store", "play"):
                exp_snaps, exp_entries, empty_snaps = _expected_counts(conn, d, store)
                total_empty += empty_snaps
                if exp_entries == 0:
                    continue
                target = out_dir / d / f"{store}.jsonl.zst"
                written_snaps = daily_io.write_jsonl_atomic(target, _iter_store_blocks(conn, d, store))
                if written_snaps != exp_snaps:
                    raise RuntimeError(
                        f"Write count mismatch for {target}: expected {exp_snaps} snapshots, wrote {written_snaps}"
                    )
                _verify_archive(target, exp_snaps, exp_entries)
                sz = target.stat().st_size
                total_files += 1
                total_snaps += exp_snaps
                total_entries += exp_entries
                total_bytes += sz
                extra = f", skipped {empty_snaps} empty" if empty_snaps else ""
                day_parts.append(f"{store}: {exp_snaps}/{exp_entries}{extra} ({sz / 1024 / 1024:.2f} MB)")
            print(f"[{d}] " + ("; ".join(day_parts) if day_parts else "empty"))
    finally:
        conn.close()

    return {
        "dates": len(dates),
        "files": total_files,
        "snapshots": total_snaps,
        "entries": total_entries,
        "empty_snapshots_skipped": total_empty,
        "total_mb": total_bytes / 1024 / 1024,
        "elapsed": time.monotonic() - t0,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Split legacy SQLite DB into daily .jsonl.zst partitions")
    parser.add_argument("--db", type=Path, required=True, help="Source SQLite DB path")
    parser.add_argument("--out-dir", type=Path, required=True, help="Destination root directory for YYYY-MM-DD folders")
    parser.add_argument("--from", dest="date_from", default=None, help="Inclusive start date YYYY-MM-DD")
    parser.add_argument("--to", dest="date_to", default=None, help="Inclusive end date YYYY-MM-DD")
    parser.add_argument("--dates", default=None, help="Optional comma-separated YYYY-MM-DD list")
    args = parser.parse_args(argv)

    only_dates = {d.strip() for d in args.dates.split(",") if d.strip()} if args.dates else None
    stats = split_db_to_daily(
        db_path=args.db,
        out_dir=args.out_dir,
        date_from=args.date_from,
        date_to=args.date_to,
        only_dates=only_dates,
    )
    print(
        f"Split complete: {stats['dates']} days, {stats['files']} files, "
        f"{stats['snapshots']} snapshots, {stats['entries']} entries, "
        f"{stats['empty_snapshots_skipped']} empty snapshots skipped, "
        f"{stats['total_mb']:.1f} MB total in {stats['elapsed']:.1f}s"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
