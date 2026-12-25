"""Merge shard JSONL files (see dump_batch.py) into the main database."""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from appstore_top30 import db  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Import shard JSONL into the main DB")
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("inputs", nargs="+", type=Path)
    args = parser.parse_args()

    db.init_db(args.db)
    conn = db.connect(args.db)
    app_store = play = app_meta = 0
    entries = 0
    try:
        for path in args.inputs:
            if not path.exists():
                print(f"[skip] {path} 不存在")
                continue
            with path.open(encoding="utf-8") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    block = json.loads(line)
                    if block.get("record_type") == "app_meta":
                        if block.get("app_id"):
                            with conn:
                                db.upsert_canonical_app_metadata(conn, block)
                            app_meta += 1
                        continue
                    rows = block.get("rows") or []
                    if not rows:
                        continue
                    if block["store"] == "play":
                        db.replace_play_snapshot(
                            conn,
                            block["date"],
                            block["region"],
                            block["country"],
                            block["chart_type"],
                            block["category_id"],
                            block["category_name"],
                            rows,
                            block["fetched_at"],
                        )
                        play += 1
                    else:
                        db.replace_snapshot(
                            conn,
                            block["date"],
                            block["region"],
                            block["country"],
                            block["chart_type"],
                            block["genre_id"],
                            block["genre_name"],
                            rows,
                            block["fetched_at"],
                        )
                        app_store += 1
                    entries += len(rows)
    finally:
        conn.close()

    print(f"合并完成：App Store {app_store} 条榜单、Play {play} 条榜单、{entries} 条明细")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
