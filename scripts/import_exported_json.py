#!/usr/bin/env python3
"""Import published /api/rankings/*.json snapshots back into SQLite.

Used to rescue missing dates (e.g. when Google Drive backup failed) from
published GitHub Pages JSON artifacts or git history.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from appstore_top30 import config, db  # noqa: E402

RANK_FILE_RE = re.compile(
    r"^(?P<store>app_store|play)_(?P<country>[a-z]{2})_"
    r"(?P<chart>free|paid|grossing)(?:_(?P<genre>[A-Za-z0-9]+))?_"
    r"(?P<date>\d{4}-\d{2}-\d{2})\.json$"
)


def _country_region_map() -> dict[str, str]:
    return {c.code: c.region for c in config.iter_countries()}


def _normalize_row(row: dict, store: str) -> dict | None:
    rank = row.get("curr_rank")
    app_id = row.get("app_id")
    if rank is None or app_id is None:
        return None
    if store == "app_store":
        try:
            norm_id: int | str = int(app_id)
        except (TypeError, ValueError):
            return None
    else:
        norm_id = str(app_id)
    return {
        "rank": int(rank),
        "app_id": norm_id,
        "name": row.get("name"),
        "developer": row.get("developer"),
        "icon_url": row.get("icon_url"),
        "price_amount": row.get("price_amount"),
        "currency": row.get("price_currency") if "price_currency" in row else row.get("currency"),
        "rating": row.get("rating"),
        "rating_count": row.get("rating_count"),
    }


def import_rankings_dir(
    db_path: Path,
    rankings_dir: Path,
    dates: set[str] | None = None,
    skip_existing_dates: bool = False,
) -> dict[str, int]:
    """Import matching ranking JSON files from ``rankings_dir`` into ``db_path``."""
    db.init_db(db_path)
    region_by_country = _country_region_map()
    files = sorted(rankings_dir.glob("*.json"))

    conn = db.connect(db_path)
    existing_dates: dict[str, set[str]] = {}
    if skip_existing_dates:
        existing_dates = {
            "app_store": set(db.list_dates(conn, store="app_store")),
            "play": set(db.list_dates(conn, store="play")),
        }

    stats = {"files": 0, "app_store": 0, "play": 0, "entries": 0, "skipped": 0}
    try:
        for path in files:
            match = RANK_FILE_RE.match(path.name)
            if not match:
                continue
            store = match.group("store")
            country = match.group("country")
            chart = match.group("chart")
            genre_from_name = match.group("genre")
            snap_date = match.group("date")

            if dates is not None and snap_date not in dates:
                continue
            if skip_existing_dates and snap_date in existing_dates.get(store, set()):
                stats["skipped"] += 1
                continue

            payload = json.loads(path.read_text(encoding="utf-8"))
            raw_rows = payload.get("rows") or []
            rows = [
                norm
                for r in raw_rows
                if (norm := _normalize_row(r, store)) is not None
            ]
            if not rows:
                continue

            default_genre = "all" if store == "play" else config.GENRE_ROOT_ID
            genre_id = str(
                payload.get("genre_id") or genre_from_name or default_genre
            )
            first_genre_name = raw_rows[0].get("genre_name") if raw_rows else None
            region = region_by_country.get(country, "unknown")
            fetched_at = f"{snap_date}T00:00:00+00:00"

            if store == "play":
                category_name = config.play_category_display_name(
                    genre_id, first_genre_name
                )
                db.replace_play_snapshot(
                    conn,
                    snap_date,
                    region,
                    country,
                    chart,
                    genre_id,
                    category_name,
                    rows,
                    fetched_at,
                )
                stats["play"] += 1
            else:
                genre_name = config.genre_display_name(genre_id, first_genre_name)
                db.replace_snapshot(
                    conn,
                    snap_date,
                    region,
                    country,
                    chart,
                    genre_id,
                    genre_name,
                    rows,
                    fetched_at,
                )
                stats["app_store"] += 1

            stats["files"] += 1
            stats["entries"] += len(rows)
    finally:
        conn.close()
    return stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Import published ranking JSON files into SQLite"
    )
    parser.add_argument("--db", type=Path, required=True, help="Target SQLite DB path")
    parser.add_argument(
        "--rankings-dir",
        type=Path,
        required=True,
        help="Directory containing {store}_{country}_{chart}[_{genre}]_{date}.json",
    )
    parser.add_argument(
        "--dates",
        default="",
        help="Comma-separated YYYY-MM-DD dates to import (default: all)",
    )
    parser.add_argument(
        "--skip-existing-dates",
        action="store_true",
        help="Skip dates that already exist for a store in DB",
    )
    args = parser.parse_args(argv)
    dates = {d.strip() for d in args.dates.split(",") if d.strip()} or None
    stats = import_rankings_dir(
        args.db,
        args.rankings_dir,
        dates=dates,
        skip_existing_dates=args.skip_existing_dates,
    )
    print(
        f"Imported {stats['files']} files "
        f"(app_store={stats['app_store']}, play={stats['play']}, "
        f"entries={stats['entries']}, skipped={stats['skipped']})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
