"""分片采集的往返一致性：shard → JSONL → 合并进主库后数据必须一模一样。"""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from appstore_top30 import config, db

ROOT = Path(__file__).resolve().parent.parent


def _rows(base: int) -> list[dict]:
    return [
        dict(
            app_id=base + i,
            rank=i + 1,
            name=f"App {i}",
            developer="Dev",
            bundle_id=f"b{base + i}",
            icon_url="",
            price_amount=0.0,
            currency="USD",
            rating=4.5,
            rating_count=1000,
        )
        for i in range(30)
    ]


class ShardRoundTripTest(unittest.TestCase):
    def test_batches_are_disjoint_and_complete(self):
        shards = config.country_batches(3)
        union = set().union(*shards)
        self.assertEqual(sum(len(s) for s in shards), len(union))
        # 分片必须覆盖全部国家：iOS 的死店面在 Play 侧还要采
        self.assertEqual(union, {c.code for c in config.iter_countries()})
        # iOS 采集仍会把这 6 国过滤掉，但不影响它们落在某个分片里
        self.assertTrue(set(config.SKIP_STOREFRONTS) <= union)
        self.assertEqual(len(union) - len(config.SKIP_STOREFRONTS),
                         len(config.iter_countries(skip_dead=True)))

    def test_shard_jsonl_merges_into_main_db(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            shard_db = tmp / "shard.db"
            main_db = tmp / "main.db"
            out = tmp / "shard-0.jsonl"

            db.init_db(shard_db)
            conn = db.connect(shard_db)
            with conn:
                db.replace_snapshot(conn, "2026-12-10", "europe", "pl", "free", "36", "总榜", _rows(1000), "t")
                db.replace_play_snapshot(conn, "2026-12-10", "europe", "pl", "free", "all", "总榜", _rows(2000), "t")
            conn.close()

            subprocess.run(
                [sys.executable, str(ROOT / "scripts/dump_batch.py"),
                 "--db", str(shard_db), "--date", "2026-12-10", "--out", str(out)],
                check=True, capture_output=True,
            )
            self.assertEqual(len(out.read_text().strip().splitlines()), 2)

            db.init_db(main_db)
            subprocess.run(
                [sys.executable, str(ROOT / "scripts/import_batch.py"), "--db", str(main_db), str(out)],
                check=True, capture_output=True,
            )

            conn = db.connect(main_db)
            try:
                app_rows = conn.execute(
                    "SELECT name FROM rankings r JOIN snapshots s ON s.id = r.snapshot_id"
                    " WHERE s.date='2026-12-10' AND s.country='pl' ORDER BY r.rank_no"
                ).fetchall()
                play_rows = conn.execute(
                    "SELECT name FROM play_rankings r JOIN play_snapshots s ON s.id = r.snapshot_id"
                    " WHERE s.date='2026-12-10' AND s.country='pl' ORDER BY r.rank_no"
                ).fetchall()
            finally:
                conn.close()

            self.assertEqual(len(app_rows), 30)
            self.assertEqual([r["name"] for r in app_rows][:2], ["App 0", "App 1"])
            self.assertEqual(len(play_rows), 30)


if __name__ == "__main__":
    unittest.main()
