"""Tests for daily partitioned JSONL.zst storage, hydration, splitting, and monthly archive."""

import gzip
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import archive_month  # noqa: E402
import daily_io  # noqa: E402
import hydrate_window_db  # noqa: E402
import pack_daily  # noqa: E402
import split_db_to_daily  # noqa: E402
from appstore_top30 import db, export_static  # noqa: E402


def _make_ios_rows(start_id: int, count: int = 3) -> list[dict]:
    return [
        {
            "app_id": start_id + i,
            "rank": i + 1,
            "name": f"iOS App {start_id + i}",
            "developer": f"Dev {i}",
            "bundle_id": f"com.ios.app{start_id + i}",
            "icon_url": f"https://example.com/ios_{start_id + i}.png",
            "price_amount": 0.0,
            "currency": "USD",
            "rating": 4.5,
            "rating_count": 100 + i,
        }
        for i in range(count)
    ]


def _make_play_rows(prefix: str, count: int = 3) -> list[dict]:
    return [
        {
            "app_id": f"com.play.{prefix}.{i}",
            "rank": i + 1,
            "name": f"Play App {prefix} {i}",
            "developer": f"Play Dev {i}",
            "icon_url": f"https://example.com/play_{prefix}_{i}.png",
            "price_amount": 0.0 if i else 1.99,
            "currency": "USD",
            "rating": 4.2,
            "rating_count": 200 + i,
        }
        for i in range(count)
    ]


class DailyStorageTests(unittest.TestCase):
    def test_pack_daily_merges_dedups_and_sorts(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            shard0 = tmp_path / "shard-0.jsonl"
            shard1 = tmp_path / "shard-1.jsonl"
            packed = tmp_path / "packed"
            cache = tmp_path / "cache"
            dates_out = tmp_path / "dates.txt"

            older = {
                "store": "app_store",
                "date": "2026-12-17",
                "region": "north_america",
                "country": "us",
                "chart_type": "free",
                "genre_id": "36",
                "genre_name": "总榜",
                "fetched_at": "2026-12-17T01:00:00+00:00",
                "rows": [
                    {"rank": 2, "app_id": "20", "name": "Old 2", "developer": "D", "bundle_id": "b20", "icon_url": "u20"},
                    {"rank": 1, "app_id": "10", "name": "Old 1", "developer": "D", "bundle_id": "b10", "icon_url": "u10"},
                ],
            }
            newer = {
                "store": "app_store",
                "date": "2026-12-17",
                "region": "north_america",
                "country": "us",
                "chart_type": "free",
                "genre_id": "36",
                "genre_name": "总榜",
                "fetched_at": "2026-12-17T02:00:00+00:00",
                "rows": [
                    {"rank": 2, "app_id": "22", "name": "New 2", "developer": "D", "bundle_id": "b22", "icon_url": "u22"},
                    {"rank": 1, "app_id": "11", "name": "New 1", "developer": "D", "bundle_id": "b11", "icon_url": "u11"},
                ],
            }
            empty_block = {
                "store": "app_store",
                "date": "2026-12-17",
                "region": "europe",
                "country": "de",
                "chart_type": "free",
                "genre_id": "36",
                "genre_name": "总榜",
                "fetched_at": "2026-12-17T02:00:00+00:00",
                "rows": [],
            }
            play_block = {
                "store": "play",
                "date": "2026-12-17",
                "region": "asia",
                "country": "jp",
                "chart_type": "grossing",
                "category_id": "all",
                "category_name": "总榜",
                "fetched_at": "2026-12-17T03:00:00+00:00",
                "rows": [{"rank": 1, "app_id": "com.jp.top", "name": "JP Top", "developer": "JPDev", "icon_url": "u1"}],
            }

            shard0.write_text(json.dumps(newer) + "\n" + json.dumps(empty_block) + "\n", encoding="utf-8")
            shard1.write_text(json.dumps(older) + "\n" + json.dumps(play_block) + "\n", encoding="utf-8")

            summary = pack_daily.pack_shards([shard0, shard1], packed, cache_dir=cache, dates_out=dates_out)
            self.assertIn("2026-12-17", summary)
            self.assertEqual(summary["2026-12-17"]["app_store"][:2], (1, 2))
            self.assertEqual(summary["2026-12-17"]["play"][:2], (1, 1))
            self.assertEqual(dates_out.read_text(encoding="utf-8").strip(), "2026-12-17")
            self.assertTrue((cache / "2026-12-17" / ".synced").is_file())

            ios_blocks = list(daily_io.iter_jsonl(packed / "2026-12-17" / "app_store.jsonl.zst"))
            self.assertEqual(len(ios_blocks), 1)
            self.assertEqual([r["app_id"] for r in ios_blocks[0]["rows"]], ["11", "22"])
            self.assertEqual([r["rank"] for r in ios_blocks[0]["rows"]], [1, 2])

    def test_split_db_to_daily_reconciliation_handles_empty_snapshots(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            src_db = tmp_path / "src.db"
            out_dir = tmp_path / "daily_out"
            db.init_db(src_db)
            conn = db.connect(src_db)
            try:
                with conn:
                    # Day 1: iOS only (no Play), plus an empty iOS snapshot with 0 rows
                    db.replace_snapshot(conn, "2026-08-04", "north_america", "us", "free", "36", "总榜", _make_ios_rows(100), "t1")
                    conn.execute(
                        "INSERT INTO snapshots (date, region, country, chart_type, genre_id, genre_name, fetched_at) "
                        "VALUES ('2026-08-04', 'europe', 'gb', 'paid', '36', '总榜', 't1')"
                    )
                    # Day 2: both iOS and Play
                    db.replace_snapshot(conn, "2026-08-06", "north_america", "us", "free", "36", "总榜", _make_ios_rows(200), "t2")
                    db.replace_play_snapshot(conn, "2026-08-06", "north_america", "us", "free", "all", "总榜", _make_play_rows("us", 4), "t2")
            finally:
                conn.close()

            stats = split_db_to_daily.split_db_to_daily(src_db, out_dir)
            self.assertEqual(stats["dates"], 2)
            self.assertEqual(stats["files"], 3)
            self.assertEqual(stats["empty_snapshots_skipped"], 1)
            self.assertTrue((out_dir / "2026-08-04" / "app_store.jsonl.zst").is_file())
            self.assertFalse((out_dir / "2026-08-04" / "play.jsonl.zst").exists())
            self.assertTrue((out_dir / "2026-08-06" / "app_store.jsonl.zst").is_file())
            self.assertTrue((out_dir / "2026-08-06" / "play.jsonl.zst").is_file())

    def test_hydrate_window_db_roundtrip_and_export_parity(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            orig_db = tmp_path / "orig.db"
            daily_dir = tmp_path / "daily"
            hot_db = tmp_path / "hot.db"
            out_orig = tmp_path / "site_orig"
            out_hot = tmp_path / "site_hot"

            db.init_db(orig_db)
            conn = db.connect(orig_db)
            try:
                with conn:
                    for day, shift in (("2026-12-15", 0), ("2026-12-16", 1), ("2026-12-17", 0)):
                        ios_rows = _make_ios_rows(500 + shift, 5)
                        play_rows = _make_play_rows(f"d{shift}", 5)
                        db.replace_snapshot(conn, day, "north_america", "us", "free", "36", "总榜", ios_rows, f"{day}T02:00:00Z")
                        db.replace_snapshot(conn, day, "north_america", "us", "free", "6014", "游戏", ios_rows, f"{day}T02:00:00Z")
                        db.replace_play_snapshot(conn, day, "north_america", "us", "free", "all", "总榜", play_rows, f"{day}T03:00:00Z")
                        db.replace_play_snapshot(conn, day, "north_america", "us", "free", "GAME", "游戏", play_rows, f"{day}T03:00:00Z")
            finally:
                conn.close()

            split_db_to_daily.split_db_to_daily(orig_db, daily_dir)
            hydrate_window_db.hydrate_window(daily_dir, hot_db, days=30)

            export_static.export_static_site(orig_db, out_orig, dates_limit=1, keep_days=7)
            export_static.export_static_site(hot_db, out_hot, dates_limit=1, keep_days=7)

            for rel in (
                "api/dates.json",
                "api/meta_app_store.json",
                "api/meta_play.json",
                "api/summary/app_store_2026-12-17.json",
                "api/summary/play_2026-12-17.json",
                "api/rankings/app_store_us_free_2026-12-17.json",
                "api/rankings/app_store_us_free_6014_2026-12-17.json",
                "api/rankings/play_us_free_2026-12-17.json",
                "api/rankings/play_us_free_GAME_2026-12-17.json",
            ):
                orig_json = json.loads((out_orig / rel).read_text(encoding="utf-8"))
                hot_json = json.loads((out_hot / rel).read_text(encoding="utf-8"))
                self.assertEqual(orig_json, hot_json, f"Export mismatch in {rel}")

    def test_hydrate_window_db_window_slicing(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            daily_dir = tmp_path / "daily"
            for day in ("2026-12-11", "2026-12-12", "2026-12-13", "2026-12-14", "2026-12-15"):
                daily_io.write_jsonl_atomic(
                    daily_dir / day / "app_store.jsonl.zst",
                    [{
                        "store": "app_store",
                        "date": day,
                        "region": "north_america",
                        "country": "us",
                        "chart_type": "free",
                        "genre_id": "36",
                        "genre_name": "总榜",
                        "fetched_at": f"{day}T01:00:00Z",
                        "rows": _make_ios_rows(100, 2),
                    }],
                )

            hot_3d = tmp_path / "hot3.db"
            stats = hydrate_window_db.hydrate_window(daily_dir, hot_3d, days=3, with_app_indexes=True)
            self.assertEqual(stats["dates"], ["2026-12-13", "2026-12-14", "2026-12-15"])

            conn = sqlite3.connect(str(hot_3d))
            try:
                dates = [r[0] for r in conn.execute("SELECT DISTINCT date FROM snapshots ORDER BY date").fetchall()]
                self.assertEqual(dates, ["2026-12-13", "2026-12-14", "2026-12-15"])
                idx_names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()}
                self.assertIn("idx_rankings_app_lookup", idx_names)
                self.assertIn("idx_play_rankings_app_lookup", idx_names)
            finally:
                conn.close()

            hot_range = tmp_path / "hot_range.db"
            stats_range = hydrate_window_db.hydrate_window(
                daily_dir, hot_range, days=0, date_from="2026-12-12", date_to="2026-12-14"
            )
            self.assertEqual(stats_range["dates"], ["2026-12-12", "2026-12-13", "2026-12-14"])

    def test_archive_month_daily_dir_matches_db_and_fixes_entry_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            src_db = tmp_path / "src.db"
            daily_dir = tmp_path / "daily"
            out_db = tmp_path / "dist_db"
            out_daily = tmp_path / "dist_daily"

            db.init_db(src_db)
            conn = db.connect(src_db)
            try:
                with conn:
                    db.replace_snapshot(conn, "2026-11-30", "north_america", "us", "free", "36", "总榜", _make_ios_rows(10, 3), "t1")
                    db.replace_play_snapshot(conn, "2026-11-30", "north_america", "us", "free", "all", "总榜", _make_play_rows("nov", 4), "t1")
                    db.replace_snapshot(conn, "2026-12-01", "north_america", "us", "free", "36", "总榜", _make_ios_rows(20, 3), "t2")
            finally:
                conn.close()

            split_db_to_daily.split_db_to_daily(src_db, daily_dir)

            rc1 = archive_month.main(["--db", str(src_db), "--month", "2026-11", "--out", str(out_db)])
            rc2 = archive_month.main(["--daily-dir", str(daily_dir), "--month", "2026-11", "--out", str(out_daily)])
            self.assertEqual(rc1, 0)
            self.assertEqual(rc2, 0)

            p1 = json.loads(gzip.decompress((out_db / "2026-11.json.gz").read_bytes()).decode("utf-8"))
            p2 = json.loads(gzip.decompress((out_daily / "2026-11.json.gz").read_bytes()).decode("utf-8"))

            self.assertEqual(p1["columns"], p2["columns"])
            self.assertEqual(p1["app_store"], p2["app_store"])
            self.assertEqual(p1["play"], p2["play"])
            # 3 iOS rows + 4 Play rows = 7 (previously bug counted 2 instead of 7)
            self.assertEqual(archive_month._count_entries(p2), 7)

            # Verify CLI invocation succeeds via subprocess
            proc = subprocess.run(
                [sys.executable, str(ROOT / "scripts/archive_month.py"), "--daily-dir", str(daily_dir), "--month", "2026-11", "--out", str(tmp_path / "dist_cli")],
                capture_output=True, text=True, check=True,
            )
            self.assertIn("1 days, 7 entries", proc.stdout)


if __name__ == "__main__":
    unittest.main()
