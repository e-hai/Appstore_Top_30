#!/usr/bin/env python3
"""Pack one month of rankings into a single gzipped JSON bundle.

Supports two input sources:
  1. `--daily-dir <dir>` (preferred): streams `YYYY-MM-*/*.jsonl.zst` partitions.
  2. `--db <path>` (legacy fallback): queries a SQLite database.

Usage:
    python3 scripts/archive_month.py --daily-dir data/daily_cache --month 2026-11 --out dist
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

sys.path.insert(0, str(Path(__file__).resolve().parent))
import daily_io  # noqa: E402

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
    return start, end


def collect(conn: sqlite3.Connection, sql: str, start: str, end: str) -> dict:
    """Return `{date: {country: {chart: {list_id: [rows]}}}}` from SQLite."""
    out: dict[str, dict] = {}
    for row in conn.execute(sql, (start, end)):
        date, country, chart, list_id = row[0], row[1], row[2], row[3]
        values = list(row[4:])
        out.setdefault(date, {}).setdefault(country, {}).setdefault(chart, {}).setdefault(
            str(list_id), []
        ).append(values)
    return out


def collect_from_daily_dir(daily_dir: Path, month: str) -> tuple[dict, dict]:
    """Return `(app_store_map, play_map)` for `month` from daily `.jsonl.zst` partitions."""
    prefix = f"{month}-"
    dates = [d for d in daily_io.list_daily_dates(daily_dir) if d.startswith(prefix)]
    result: dict[str, dict] = {"app_store": {}, "play": {}}

    for d in dates:
        day_dir = daily_dir / d
        for store in ("app_store", "play"):
            src = daily_io.find_store_file(day_dir, store)
            if src is None:
                continue
            list_key = "genre_id" if store == "app_store" else "category_id"
            # Deduplicate per snapshot key keeping latest fetched_at
            snap_map: dict[tuple[str, str, str], tuple[str, list[list]]] = {}
            for block in daily_io.iter_jsonl(src):
                rows = block.get("rows") or []
                if not rows:
                    continue
                country = str(block["country"])
                chart = str(block["chart_type"])
                list_id = str(block[list_key])
                fetched_at = str(block.get("fetched_at") or "")
                norm_rows = []
                for r in sorted(rows, key=lambda x: int(x["rank"])):
                    aid = str(r["app_id"])
                    cast_id = int(aid) if (store == "app_store" and aid.isdigit()) else aid
                    norm_rows.append([
                        int(r["rank"]),
                        cast_id,
                        r.get("name"),
                        r.get("developer"),
                        r.get("price_amount"),
                        r.get("currency"),
                        r.get("rating"),
                        r.get("rating_count"),
                    ])
                k = (country, chart, list_id)
                prev = snap_map.get(k)
                if prev is None or fetched_at >= prev[0]:
                    snap_map[k] = (fetched_at, norm_rows)

            if snap_map:
                day_out = result[store].setdefault(d, {})
                for (country, chart, list_id) in sorted(snap_map):
                    day_out.setdefault(country, {}).setdefault(chart, {})[list_id] = snap_map[(country, chart, list_id)][1]

    return result["app_store"], result["play"]


def _count_entries(payload: dict) -> int:
    return sum(
        len(rows)
        for store_key in ("app_store", "play")
        for day_map in payload[store_key].values()
        for country_map in day_map.values()
        for chart_map in country_map.values()
        for rows in chart_map.values()
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Archive one month of rankings to a .json.gz bundle")
    src_group = parser.add_mutually_exclusive_group(required=True)
    src_group.add_argument("--db", type=Path, help="Path to appstore_top30.db")
    src_group.add_argument("--daily-dir", type=Path, help="Path to daily partition cache directory")
    parser.add_argument("--month", required=True, help="Month in YYYY-MM form")
    parser.add_argument("--out", type=Path, default=Path("dist"), help="Output directory")
    args = parser.parse_args(argv)

    if args.db is not None:
        if not args.db.is_file():
            print(f"database not found: {args.db}", file=sys.stderr)
            return 2
        start, end = month_bounds(args.month)
        conn = sqlite3.connect(str(args.db))
        try:
            app_store_data = collect(conn, APP_STORE_SQL, start, end)
            play_data = collect(conn, PLAY_SQL, start, end)
        finally:
            conn.close()
    else:
        if not args.daily_dir.is_dir():
            print(f"daily directory not found: {args.daily_dir}", file=sys.stderr)
            return 2
        app_store_data, play_data = collect_from_daily_dir(args.daily_dir, args.month)

    payload = {
        "month": args.month,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "columns": COLUMNS,
        "notes": (
            "rows are positional and match the `columns` list; "
            "id is app_id for app_store and package_name for play"
        ),
        "app_store": app_store_data,
        "play": play_data,
    }

    days = len(set(payload["app_store"]) | set(payload["play"]))
    if days == 0:
        src_desc = args.db or args.daily_dir
        print(f"no data for {args.month} in {src_desc}", file=sys.stderr)
        return 3

    args.out.mkdir(parents=True, exist_ok=True)
    target = args.out / f"{args.month}.json.gz"
    with gzip.open(target, "wt", encoding="utf-8", compresslevel=9) as fh:
        json.dump(payload, fh, ensure_ascii=False, separators=(",", ":"))

    size_mb = target.stat().st_size / 1024 / 1024
    entries = _count_entries(payload)
    print(f"wrote {target} ({size_mb:.1f} MB, {days} days, {entries} entries)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
