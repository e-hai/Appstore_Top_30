#!/usr/bin/env python3
"""Pack one month of rankings into a single gzipped JSON bundle.

The Pages site only serves a rolling window (default 7 days), and old JSON files
are pruned to keep the repository small. The full history still lives in the
SQLite database on Google Drive; this script turns a month of it into one small
downloadable file that is attached to a GitHub Release, so the archive stays
public without costing any storage quota.

Usage:
    python3 scripts/archive_month.py --db data/appstore_top30.db --month 2026-11 --out dist
"""

from __future__ import annotations

import argparse
import gzip
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

COLUMNS = [
    "rank_no",
    "id",
    "name",
    "developer",
    "price_amount",
    "currency",
    "rating",
    "rating_count",
]

APP_STORE_SQL = """
SELECT s.date, s.country, s.chart_type, s.genre_id,
       r.rank_no, r.app_id, r.name, r.developer,
       r.price_amount, r.currency, r.rating, r.rating_count
FROM snapshots s
JOIN rankings r ON r.snapshot_id = s.id
WHERE s.date >= ? AND s.date < ?
ORDER BY s.date, s.country, s.chart_type, s.genre_id, r.rank_no
"""

PLAY_SQL = """
SELECT s.date, s.country, s.chart_type, s.category_id,
       r.rank_no, r.package_name, r.name, r.developer,
       r.price_amount, r.currency, r.rating, r.rating_count
FROM play_snapshots s
JOIN play_rankings r ON r.snapshot_id = s.id
WHERE s.date >= ? AND s.date < ?
ORDER BY s.date, s.country, s.chart_type, s.category_id, r.rank_no
"""


def month_bounds(month: str) -> tuple[str, str]:
    year, mon = (int(x) for x in month.split("-"))
    start = f"{year:04d}-{mon:02d}-01"
    if mon == 12:
        end = f"{year + 1:04d}-01-01"
    else:
        end = f"{year:04d}-{mon + 1:02d}-01"
    # exclusive upper bound expressed as a month string comparison
    return start, end


def collect(conn: sqlite3.Connection, sql: str, start: str, end: str) -> dict:
    """Return {date: {country: {chart: {list_id: [rows]}}}}."""
    out: dict[str, dict] = {}
    for row in conn.execute(sql, (start, end)):
        date, country, chart, list_id = row[0], row[1], row[2], row[3]
        values = list(row[4:])
        out.setdefault(date, {}).setdefault(country, {}).setdefault(chart, {}).setdefault(
            str(list_id), []
        ).append(values)
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Archive one month of rankings to a .json.gz bundle")
    parser.add_argument("--db", type=Path, required=True, help="Path to appstore_top30.db")
    parser.add_argument("--month", required=True, help="Month in YYYY-MM form")
    parser.add_argument("--out", type=Path, default=Path("dist"), help="Output directory")
    args = parser.parse_args(argv)

    if not args.db.is_file():
        print(f"database not found: {args.db}", file=sys.stderr)
        return 2

    start, end = month_bounds(args.month)
    conn = sqlite3.connect(str(args.db))
    try:
        payload = {
            "month": args.month,
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "columns": COLUMNS,
            "notes": (
                "rows are positional and match the `columns` list; "
                "id is app_id for app_store and package_name for play"
            ),
            "app_store": collect(conn, APP_STORE_SQL, start, end),
            "play": collect(conn, PLAY_SQL, start, end),
        }
    finally:
        conn.close()

    days = len(set(payload["app_store"]) | set(payload["play"]))
    if days == 0:
        print(f"no data for {args.month} in {args.db}", file=sys.stderr)
        return 3

    args.out.mkdir(parents=True, exist_ok=True)
    target = args.out / f"{args.month}.json.gz"
    with gzip.open(target, "wt", encoding="utf-8", compresslevel=9) as fh:
        json.dump(payload, fh, ensure_ascii=False, separators=(",", ":"))

    size_mb = target.stat().st_size / 1024 / 1024
    entries = sum(
        len(rows)
        for country in payload["app_store"].values()
        for chart in country.values()
        for rows in chart.values()
    ) + sum(
        len(rows)
        for country in payload["play"].values()
        for chart in country.values()
        for rows in chart.values()
    )
    print(f"wrote {target} ({size_mb:.1f} MB, {days} days, {entries} entries)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
