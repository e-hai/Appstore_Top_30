"""分片采集的往返一致性：shard → JSONL → 合并进主库后数据必须一模一样。"""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from appstore_top30 import cli, config, db

ROOT = Path(__file__).resolve().parent.parent


def _rows(base: int) -> list[dict]:
    return [
        dict(
            app_id=base + i,
            rank=i + 1,
            name=f"App {i}",
            developer="Dev",
            bundle_id=f"b{base + i}",
            icon_url=f"https://example.com/icon_{base + i}.png",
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
                    "SELECT r.name, a.bundle_id, a.icon_url "
                    "FROM rankings r JOIN snapshots s ON s.id = r.snapshot_id "
                    "JOIN apps a ON a.app_id = r.app_id "
                    "WHERE s.date='2026-12-10' AND s.country='pl' ORDER BY r.rank_no"
                ).fetchall()
                play_rows = conn.execute(
                    "SELECT r.name, a.icon_url "
                    "FROM play_rankings r JOIN play_snapshots s ON s.id = r.snapshot_id "
                    "JOIN play_apps a ON a.package_name = r.package_name "
                    "WHERE s.date='2026-12-10' AND s.country='pl' ORDER BY r.rank_no"
                ).fetchall()
            finally:
                conn.close()

            self.assertEqual(len(app_rows), 30)
            self.assertEqual([r["name"] for r in app_rows][:2], ["App 0", "App 1"])
            self.assertEqual(app_rows[0]["bundle_id"], "b1000")
            self.assertEqual(app_rows[0]["icon_url"], "https://example.com/icon_1000.png")
            self.assertEqual(len(play_rows), 30)
            self.assertEqual(play_rows[0]["icon_url"], "https://example.com/icon_2000.png")

    def test_replace_snapshot_self_heals_missing_icons_without_clobbering(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "heal.db"
            db.init_db(db_path)
            conn = db.connect(db_path)
            try:
                empty_ios = [{"app_id": 1, "rank": 1, "name": "One", "developer": "Dev", "bundle_id": None, "icon_url": None}]
                valid_ios = [{"app_id": 1, "rank": 1, "name": "One", "developer": "Dev", "bundle_id": "com.one", "icon_url": "https://img/1.png"}]
                empty_play = [{"app_id": "com.one", "rank": 1, "name": "One", "developer": "Dev", "icon_url": None}]
                valid_play = [{"app_id": "com.one", "rank": 1, "name": "One", "developer": "Dev", "icon_url": "https://img/p1.png"}]

                db.replace_snapshot(conn, "2026-12-10", "europe", "pl", "free", "36", "总榜", empty_ios, "t1")
                db.replace_snapshot(conn, "2026-12-11", "europe", "pl", "free", "36", "总榜", valid_ios, "t2")
                db.replace_snapshot(conn, "2026-12-12", "europe", "pl", "free", "36", "总榜", empty_ios, "t3")

                app_row = conn.execute("SELECT bundle_id, icon_url FROM apps WHERE app_id = 1").fetchone()
                self.assertEqual(app_row["bundle_id"], "com.one")
                self.assertEqual(app_row["icon_url"], "https://img/1.png")

                db.replace_play_snapshot(conn, "2026-12-10", "europe", "pl", "free", "all", "总榜", empty_play, "t1")
                db.replace_play_snapshot(conn, "2026-12-11", "europe", "pl", "free", "all", "总榜", valid_play, "t2")
                db.replace_play_snapshot(conn, "2026-12-12", "europe", "pl", "free", "all", "总榜", empty_play, "t3")

                play_row = conn.execute("SELECT icon_url FROM play_apps WHERE package_name = 'com.one'").fetchone()
                self.assertEqual(play_row["icon_url"], "https://img/p1.png")
            finally:
                conn.close()


class CliShardingTest(unittest.TestCase):
    def test_fetch_run_and_play_pass_disjoint_country_batches(self):
        expected = config.country_batches(3)
        stub_stats = {
            "countries": 1,
            "feeds_ok": 1,
            "feeds_total": 1,
            "feeds_failed": [],
            "entries_total": 0,
            "saved_snapshots": 0,
        }
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "cli.db"
            with patch("appstore_top30.cli.scraper.fetch_day", return_value=stub_stats) as mock_fetch:
                rc = cli.main(["--db", str(db_path), "fetch", "-d", "2026-12-10", "--batch", "0", "--batches", "3"])
                self.assertEqual(rc, 0)
                self.assertEqual(mock_fetch.call_args.kwargs["country_codes"], expected[0])

            with patch("appstore_top30.cli.scraper.fetch_day", return_value=stub_stats) as mock_run, \
                 patch("appstore_top30.cli.report.generate_report", return_value=Path(tmp) / "r.html"), \
                 patch("appstore_top30.analyze.sync_all_app_metadata", return_value=0):
                rc = cli.main(["--db", str(db_path), "run", "-d", "2026-12-10", "--batch", "1", "--batches", "3"])
                self.assertEqual(rc, 0)
                self.assertEqual(mock_run.call_args.kwargs["country_codes"], expected[1])

            with patch("appstore_top30.cli.play_scraper.fetch_day", return_value=stub_stats) as mock_play:
                rc = cli.main(["--db", str(db_path), "play", "-d", "2026-12-10", "--batch", "2", "--batches", "3"])
                self.assertEqual(rc, 0)
                self.assertEqual(mock_play.call_args.kwargs["country_codes"], expected[2])


if __name__ == "__main__":
    unittest.main()
