"""Dump one day's snapshots from a shard database into JSONL for merging.

分片采集用：每个批次在自己的小库里采完，把当天数据倒成 JSONL 上传 artifact，
由汇总 job 用 import_batch.py 合并进主库。走 JSONL 而不是直接合并 SQLite 文件，
是为了复用 db.replace_snapshot / replace_play_snapshot 这套已验证的写入逻辑，
避免手工处理 snapshot_id 外键。
"""

import argparse
import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from appstore_top30 import db  # noqa: E402

APP_STORE_SQL = """
SELECT s.id, s.date, s.region, s.country, s.chart_type, s.genre_id, s.genre_name, s.fetched_at,
       r.rank_no, r.app_id, r.name, r.developer, r.price_amount, r.currency, r.rating, r.rating_count,
       a.bundle_id, a.icon_url
FROM snapshots s
JOIN rankings r ON r.snapshot_id = s.id
LEFT JOIN apps a ON a.app_id = r.app_id
WHERE s.date = ?
ORDER BY s.id, r.rank_no
"""

PLAY_SQL = """
SELECT s.id, s.date, s.region, s.country, s.chart_type, s.category_id, s.category_name, s.fetched_at,
       r.rank_no, r.package_name, r.name, r.developer, r.price_amount, r.currency, r.rating, r.rating_count,
       a.icon_url
FROM play_snapshots s
JOIN play_rankings r ON r.snapshot_id = s.id
LEFT JOIN play_apps a ON a.package_name = r.package_name
WHERE s.date = ?
ORDER BY s.id, r.rank_no
"""


def _collect(conn: sqlite3.Connection, sql: str, date: str, store: str) -> list[dict]:
    blocks: list[dict] = []
    current: dict | None = None
    for row in conn.execute(sql, (date,)):
        key = row[0]
        if current is None or current["_id"] != key:
            if current is not None:
                blocks.append(current)
            current = {
                "_id": key,
                "store": store,
                "date": row[1],
                "region": row[2],
                "country": row[3],
                "chart_type": row[4],
                "genre_id" if store == "app_store" else "category_id": row[5],
                "genre_name" if store == "app_store" else "category_name": row[6],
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
        blocks.append(current)
    for block in blocks:
        block.pop("_id", None)
    return blocks


def _collect_app_meta(conn: sqlite3.Connection, date: str) -> list[dict]:
    cols = db.APP_METADATA_COLUMNS
    try:
        rows = conn.execute(
            f"""
            SELECT {", ".join(cols)}
            FROM app_metadata
            WHERE snapshot_date = ?
            ORDER BY store, app_id
            """,
            (date,),
        ).fetchall()
    except sqlite3.OperationalError:
        return []

    blocks: list[dict] = []
    for row in rows:
        raw = dict(zip(cols, row))
        rec = db.normalize_app_meta_record(raw)
        blocks.append(db.meta_record_to_block(rec))
    return blocks


def main() -> int:
    parser = argparse.ArgumentParser(description="Dump one day of a shard DB to JSONL")
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--date", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    conn = sqlite3.connect(str(args.db))
    try:
        blocks = _collect(conn, APP_STORE_SQL, args.date, "app_store")
        blocks += _collect(conn, PLAY_SQL, args.date, "play")
        meta_blocks = _collect_app_meta(conn, args.date)
    finally:
        conn.close()

    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", encoding="utf-8") as handle:
        for block in blocks:
            handle.write(json.dumps(block, ensure_ascii=False) + "\n")
        for block in meta_blocks:
            handle.write(json.dumps(block, ensure_ascii=False) + "\n")

    entries = sum(len(b["rows"]) for b in blocks)
    if meta_blocks:
        print(f"{args.out}: {len(blocks)} snapshots, {entries} entries, {len(meta_blocks)} app_meta")
    else:
        print(f"{args.out}: {len(blocks)} snapshots, {entries} entries")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
