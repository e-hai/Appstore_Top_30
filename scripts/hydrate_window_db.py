#!/usr/bin/env python3
"""Hydrate a fast ephemeral window SQLite database from daily `.jsonl.zst` files.

Builds a clean, minimal-index SQLite database containing only the requested date
window (default 30 days) so `export-pages` and `dashboard` run without rewriting
any SQL queries.
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import daily_io  # noqa: E402
from appstore_top30 import db  # noqa: E402

BATCH_SIZE = 50_000

BASE_TABLES_SQL = """
CREATE TABLE apps (
    app_id INTEGER PRIMARY KEY,
    bundle_id TEXT,
    name TEXT NOT NULL,
    developer TEXT,
    icon_url TEXT,
    first_seen TEXT NOT NULL
);

CREATE TABLE snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT NOT NULL,
    region TEXT NOT NULL,
    country TEXT NOT NULL,
    chart_type TEXT NOT NULL,
    genre_id TEXT NOT NULL,
    genre_name TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    UNIQUE(date, region, country, chart_type, genre_id)
);

CREATE TABLE rankings (
    snapshot_id INTEGER NOT NULL,
    rank_no INTEGER NOT NULL,
    app_id INTEGER NOT NULL,
    name TEXT,
    developer TEXT,
    price_amount REAL,
    currency TEXT,
    rating REAL,
    rating_count INTEGER,
    PRIMARY KEY (snapshot_id, rank_no),
    FOREIGN KEY (snapshot_id) REFERENCES snapshots(id) ON DELETE CASCADE,
    FOREIGN KEY (app_id) REFERENCES apps(app_id)
);

CREATE TABLE play_apps (
    package_name TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    developer TEXT,
    icon_url TEXT,
    first_seen TEXT NOT NULL
);

CREATE TABLE play_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT NOT NULL,
    region TEXT NOT NULL,
    country TEXT NOT NULL,
    chart_type TEXT NOT NULL,
    category_id TEXT NOT NULL,
    category_name TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    UNIQUE(date, region, country, chart_type, category_id)
);

CREATE TABLE play_rankings (
    snapshot_id INTEGER NOT NULL,
    rank_no INTEGER NOT NULL,
    package_name TEXT NOT NULL,
    name TEXT,
    developer TEXT,
    price_amount REAL,
    currency TEXT,
    rating REAL,
    rating_count INTEGER,
    PRIMARY KEY (snapshot_id, rank_no),
    FOREIGN KEY (snapshot_id) REFERENCES play_snapshots(id) ON DELETE CASCADE,
    FOREIGN KEY (package_name) REFERENCES play_apps(package_name)
);

CREATE TABLE app_metadata (
    app_id TEXT PRIMARY KEY,
    store TEXT NOT NULL,
    name TEXT,
    bundle_id TEXT,
    artist_id TEXT,
    artist_name TEXT,
    seller_name TEXT,
    seller_url TEXT,
    short_description TEXT,
    description TEXT,
    support_email TEXT,
    privacy_policy_url TEXT,
    rating_count INTEGER,
    histogram TEXT,
    installs TEXT,
    real_installs INTEGER,
    iap_range TEXT,
    ad_supported INTEGER,
    release_date TEXT,
    current_version_release_date TEXT,
    version TEXT,
    release_notes TEXT,
    content_advisory_rating TEXT,
    primary_genre TEXT,
    genres TEXT,
    genre_ids TEXT,
    source_country TEXT,
    snapshot_date TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE review_summaries (
    store TEXT NOT NULL,
    app_id TEXT NOT NULL,
    country TEXT NOT NULL,
    fetched_date TEXT NOT NULL,
    sample_count INTEGER NOT NULL,
    avg_rating REAL,
    star_counts TEXT,
    negative_count INTEGER NOT NULL,
    negative_ratio REAL,
    one_star_ratio REAL,
    positive_ratio REAL,
    latest_review_at TEXT,
    seen_review_ids TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (store, app_id, country)
);
"""

EXPORT_INDEXES_SQL = """
CREATE INDEX idx_snapshots_lookup ON snapshots(date, country, chart_type, genre_id);
CREATE INDEX idx_play_snapshots_lookup ON play_snapshots(date, country, chart_type, category_id);
CREATE INDEX idx_snapshots_date_country ON snapshots(date, country, chart_type);
CREATE INDEX idx_play_snapshots_date_country ON play_snapshots(date, country, chart_type);
CREATE INDEX idx_snapshots_series ON snapshots(country, chart_type, genre_id, date);
CREATE INDEX idx_play_snapshots_series ON play_snapshots(country, chart_type, category_id, date);
"""

APP_INDEXES_SQL = """
CREATE INDEX idx_rankings_app_lookup ON rankings(app_id, snapshot_id);
CREATE INDEX idx_play_rankings_app_lookup ON play_rankings(package_name, snapshot_id);
"""


def select_dates(
    daily_dir: Path,
    days: int = 30,
    date_from: str | None = None,
    date_to: str | None = None,
) -> list[str]:
    dates = daily_io.list_daily_dates(daily_dir)
    if date_from:
        dates = [d for d in dates if d >= date_from]
    if date_to:
        dates = [d for d in dates if d <= date_to]
    if days and days > 0 and len(dates) > days:
        dates = dates[-days:]
    return dates


def _flush_batch(conn: sqlite3.Connection, sql: str, buf: list[tuple]) -> None:
    if buf:
        conn.executemany(sql, buf)
        buf.clear()


def _upsert_ios_app(
    apps: dict[int, list],
    app_id: int,
    bundle_id: str | None,
    name: str,
    developer: str | None,
    icon_url: str | None,
    date: str,
) -> None:
    rec = apps.get(app_id)
    if rec is None:
        apps[app_id] = [bundle_id or None, name, developer, icon_url or None, date]
        return
    if bundle_id:
        rec[0] = bundle_id
    if name:
        rec[1] = name
    if developer:
        rec[2] = developer
    if icon_url:
        rec[3] = icon_url
    if date < rec[4]:
        rec[4] = date


def _upsert_play_app(
    apps: dict[str, list],
    package_name: str,
    name: str,
    developer: str | None,
    icon_url: str | None,
    date: str,
) -> None:
    rec = apps.get(package_name)
    if rec is None:
        apps[package_name] = [name, developer, icon_url or None, date]
        return
    if name:
        rec[0] = name
    if developer:
        rec[1] = developer
    if icon_url:
        rec[2] = icon_url
    if date < rec[3]:
        rec[3] = date


def hydrate_window(
    daily_dir: Path,
    out_db: Path,
    days: int = 30,
    date_from: str | None = None,
    date_to: str | None = None,
    with_app_indexes: bool = False,
) -> dict:
    t0 = time.monotonic()
    selected = select_dates(daily_dir, days=days, date_from=date_from, date_to=date_to)
    if not selected:
        raise RuntimeError(f"No daily partitions found in {daily_dir} matching filters")

    out_db.parent.mkdir(parents=True, exist_ok=True)
    tmp_db = out_db.with_name(f".{out_db.name}.tmp.{os.getpid()}")
    for p in (tmp_db, Path(f"{tmp_db}-wal"), Path(f"{tmp_db}-shm")):
        p.unlink(missing_ok=True)

    ios_apps: dict[int, list] = {}
    play_apps: dict[str, list] = {}
    app_meta_map: dict[str, dict] = {}
    review_summary_map: dict[tuple[str, str, str], dict] = {}
    ios_snaps = ios_rows = play_snaps = play_rows = 0
    ios_snap_id = 0
    play_snap_id = 0

    ios_snap_sql = (
        "INSERT INTO snapshots (id, date, region, country, chart_type, genre_id, genre_name, fetched_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
    )
    ios_rank_sql = (
        "INSERT INTO rankings (snapshot_id, rank_no, app_id, name, developer, price_amount, currency, rating, rating_count) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
    )
    play_snap_sql = (
        "INSERT INTO play_snapshots (id, date, region, country, chart_type, category_id, category_name, fetched_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
    )
    play_rank_sql = (
        "INSERT INTO play_rankings (snapshot_id, rank_no, package_name, name, developer, price_amount, currency, rating, rating_count) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
    )

    conn = sqlite3.connect(str(tmp_db))
    try:
        conn.execute("PRAGMA synchronous = OFF")
        conn.execute("PRAGMA journal_mode = OFF")
        conn.execute("PRAGMA temp_store = MEMORY")
        conn.execute("PRAGMA cache_size = -131072")
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.executescript(BASE_TABLES_SQL)

        ios_snap_buf: list[tuple] = []
        ios_rank_buf: list[tuple] = []
        play_snap_buf: list[tuple] = []
        play_rank_buf: list[tuple] = []

        conn.execute("BEGIN")
        for d in selected:
            day_dir = daily_dir / d

            ios_file = daily_io.find_store_file(day_dir, "app_store")
            if ios_file is not None:
                day_blocks: dict[tuple[str, str, str, str], dict] = {}
                for block in daily_io.iter_jsonl(ios_file):
                    rows = block.get("rows") or []
                    if not rows:
                        continue
                    nat = (
                        str(block["region"]),
                        str(block["country"]),
                        str(block["chart_type"]),
                        str(block["genre_id"]),
                    )
                    prev = day_blocks.get(nat)
                    if prev is None or str(block.get("fetched_at") or "") >= str(prev.get("fetched_at") or ""):
                        day_blocks[nat] = block
                for nat, block in day_blocks.items():
                    ios_snap_id += 1
                    ios_snaps += 1
                    region, country, chart_type, genre_id = nat
                    ios_snap_buf.append(
                        (ios_snap_id, d, region, country, chart_type, genre_id, block["genre_name"], block["fetched_at"])
                    )
                    by_rank: dict[int, dict] = {}
                    for r in block["rows"]:
                        by_rank[int(r["rank"])] = r
                    for rank_no in sorted(by_rank):
                        r = by_rank[rank_no]
                        aid = int(r["app_id"])
                        name = str(r.get("name") or "")
                        dev = r.get("developer")
                        _upsert_ios_app(ios_apps, aid, r.get("bundle_id"), name, dev, r.get("icon_url"), d)
                        ios_rank_buf.append(
                            (
                                ios_snap_id,
                                rank_no,
                                aid,
                                name,
                                dev,
                                r.get("price_amount"),
                                r.get("currency"),
                                r.get("rating"),
                                r.get("rating_count"),
                            )
                        )
                        ios_rows += 1
                    if len(ios_snap_buf) >= BATCH_SIZE:
                        _flush_batch(conn, ios_snap_sql, ios_snap_buf)
                    if len(ios_rank_buf) >= BATCH_SIZE:
                        _flush_batch(conn, ios_rank_sql, ios_rank_buf)

            play_file = daily_io.find_store_file(day_dir, "play")
            if play_file is not None:
                day_blocks = {}
                for block in daily_io.iter_jsonl(play_file):
                    rows = block.get("rows") or []
                    if not rows:
                        continue
                    nat = (
                        str(block["region"]),
                        str(block["country"]),
                        str(block["chart_type"]),
                        str(block["category_id"]),
                    )
                    prev = day_blocks.get(nat)
                    if prev is None or str(block.get("fetched_at") or "") >= str(prev.get("fetched_at") or ""):
                        day_blocks[nat] = block
                for nat, block in day_blocks.items():
                    play_snap_id += 1
                    play_snaps += 1
                    region, country, chart_type, category_id = nat
                    play_snap_buf.append(
                        (play_snap_id, d, region, country, chart_type, category_id, block["category_name"], block["fetched_at"])
                    )
                    by_rank = {}
                    for r in block["rows"]:
                        by_rank[int(r["rank"])] = r
                    for rank_no in sorted(by_rank):
                        r = by_rank[rank_no]
                        pkg = str(r["app_id"])
                        name = str(r.get("name") or "")
                        dev = r.get("developer")
                        _upsert_play_app(play_apps, pkg, name, dev, r.get("icon_url"), d)
                        play_rank_buf.append(
                            (
                                play_snap_id,
                                rank_no,
                                pkg,
                                name,
                                dev,
                                r.get("price_amount"),
                                r.get("currency"),
                                r.get("rating"),
                                r.get("rating_count"),
                            )
                        )
                        play_rows += 1
                    if len(play_snap_buf) >= BATCH_SIZE:
                        _flush_batch(conn, play_snap_sql, play_snap_buf)
                    if len(play_rank_buf) >= BATCH_SIZE:
                        _flush_batch(conn, play_rank_sql, play_rank_buf)

        _flush_batch(conn, ios_snap_sql, ios_snap_buf)
        _flush_batch(conn, ios_rank_sql, ios_rank_buf)
        _flush_batch(conn, play_snap_sql, play_snap_buf)
        _flush_batch(conn, play_rank_sql, play_rank_buf)

        for d in selected:
            day_dir = daily_dir / d
            for store in ("app_store", "play"):
                meta_file = daily_io.find_meta_file(day_dir, store)
                if meta_file is None:
                    continue
                for block in daily_io.iter_jsonl(meta_file):
                    aid = str(block.get("app_id") or "")
                    if not aid:
                        continue
                    record = dict(block)
                    record.setdefault("store", store)
                    record.setdefault("snapshot_date", d)
                    app_meta_map[aid] = db.merge_canonical_app_metadata(app_meta_map.get(aid), record)

        for d in selected:
            day_dir = daily_dir / d
            for store in ("app_store", "play"):
                rev_file = daily_io.find_reviews_file(day_dir, store)
                if rev_file is None:
                    continue
                for block in daily_io.iter_jsonl(rev_file):
                    if block.get("record_type") != "review_summary":
                        continue
                    aid = str(block.get("app_id") or "")
                    cc = str(block.get("country") or "").lower()
                    if not aid or not cc:
                        continue
                    key = (store, aid, cc)
                    fetched_date = str(block.get("fetched_date") or d)
                    updated_at = str(block.get("updated_at") or "")
                    prev = review_summary_map.get(key)
                    if prev is None or (fetched_date, updated_at) >= (
                        str(prev.get("fetched_date") or ""),
                        str(prev.get("updated_at") or ""),
                    ):
                        item = dict(block)
                        item["store"] = store
                        item["app_id"] = aid
                        item["country"] = cc
                        item["fetched_date"] = fetched_date
                        review_summary_map[key] = item

        conn.executemany(
            "INSERT INTO apps (app_id, bundle_id, name, developer, icon_url, first_seen) VALUES (?, ?, ?, ?, ?, ?)",
            ((aid, rec[0], rec[1], rec[2], rec[3], rec[4]) for aid, rec in ios_apps.items()),
        )
        conn.executemany(
            "INSERT INTO play_apps (package_name, name, developer, icon_url, first_seen) VALUES (?, ?, ?, ?, ?)",
            ((pkg, rec[0], rec[1], rec[2], rec[3]) for pkg, rec in play_apps.items()),
        )
        if app_meta_map:
            cols = db.APP_METADATA_COLUMNS
            placeholders = ", ".join("?" for _ in cols)
            conn.executemany(
                f"INSERT INTO app_metadata ({', '.join(cols)}) VALUES ({placeholders})",
                (db._meta_sql_params(app_meta_map[k]) for k in sorted(app_meta_map)),
            )
        if review_summary_map:
            conn.executemany(
                """
                INSERT INTO review_summaries (
                    store, app_id, country, fetched_date, sample_count, avg_rating,
                    star_counts, negative_count, negative_ratio, one_star_ratio,
                    positive_ratio, latest_review_at, seen_review_ids, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    (
                        rec["store"],
                        rec["app_id"],
                        rec["country"],
                        rec["fetched_date"],
                        int(rec.get("sample_count") or 0),
                        rec.get("avg_rating"),
                        db._encode_meta_int_list(rec.get("star_counts")),
                        int(rec.get("negative_count") or 0),
                        rec.get("negative_ratio"),
                        rec.get("one_star_ratio"),
                        rec.get("positive_ratio"),
                        str(rec.get("latest_review_at") or ""),
                        db._encode_meta_list(rec.get("seen_review_ids")),
                        str(rec.get("updated_at") or ""),
                    )
                    for rec in (review_summary_map[k] for k in sorted(review_summary_map))
                ),
            )

        conn.executescript(EXPORT_INDEXES_SQL)
        if with_app_indexes:
            conn.executescript(APP_INDEXES_SQL)
        conn.commit()
        conn.execute("PRAGMA journal_mode = DELETE")
    except Exception:
        conn.close()
        for p in (tmp_db, Path(f"{tmp_db}-wal"), Path(f"{tmp_db}-shm")):
            p.unlink(missing_ok=True)
        raise
    else:
        conn.close()

    for sidecar in (Path(f"{out_db}-wal"), Path(f"{out_db}-shm")):
        sidecar.unlink(missing_ok=True)
    os.replace(tmp_db, out_db)

    elapsed = time.monotonic() - t0
    return {
        "dates": selected,
        "ios_snapshots": ios_snaps,
        "ios_entries": ios_rows,
        "play_snapshots": play_snaps,
        "play_entries": play_rows,
        "app_meta": len(app_meta_map),
        "review_summaries": len(review_summary_map),
        "size_mb": out_db.stat().st_size / 1024 / 1024,
        "elapsed": elapsed,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Hydrate a window SQLite DB from daily .jsonl.zst partitions")
    parser.add_argument("--daily-dir", type=Path, required=True, help="Root daily cache directory")
    parser.add_argument("--out", type=Path, required=True, help="Output SQLite DB path")
    parser.add_argument("--days", type=int, default=30, help="Newest N available days to load (0 = all)")
    parser.add_argument("--from", dest="date_from", default=None, help="Inclusive start date YYYY-MM-DD")
    parser.add_argument("--to", dest="date_to", default=None, help="Inclusive end date YYYY-MM-DD")
    parser.add_argument(
        "--with-app-indexes",
        action="store_true",
        help="Also create per-app lookup indexes (recommended for local dashboard/analyze)",
    )
    args = parser.parse_args(argv)

    stats = hydrate_window(
        daily_dir=args.daily_dir,
        out_db=args.out,
        days=args.days,
        date_from=args.date_from,
        date_to=args.date_to,
        with_app_indexes=args.with_app_indexes,
    )
    dates = stats["dates"]
    print(
        f"Hydrated {args.out}: {len(dates)} days ({dates[0]} .. {dates[-1]}), "
        f"iOS {stats['ios_snapshots']} snaps/{stats['ios_entries']} rows, "
        f"Play {stats['play_snapshots']} snaps/{stats['play_entries']} rows, "
        f"{stats['size_mb']:.1f} MB in {stats['elapsed']:.1f}s"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
