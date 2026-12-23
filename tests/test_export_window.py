"""Rolling-window tests: the site must only publish what it still serves."""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from appstore_top30 import db, export_static


def _make_db(path: Path, dates: list[str]) -> None:
    db.init_db(path)
    conn = db.connect(path)
    try:
        for rank in (1, 2, 3):
            conn.execute(
                "INSERT OR IGNORE INTO apps (app_id, name, developer, first_seen) VALUES (?, ?, 'Dev', ?)",
                (1000 + rank, f"App {rank}", dates[0]),
            )
        for date in dates:
            cur = conn.execute(
                """
                INSERT INTO snapshots (date, region, country, chart_type, genre_id, genre_name, fetched_at)
                VALUES (?, 'us', 'us', 'free', '36', '总榜', ?)
                """,
                (date, f"{date}T00:00:00Z"),
            )
            snapshot_id = cur.lastrowid
            for rank in (1, 2, 3):
                conn.execute(
                    """
                    INSERT INTO rankings (snapshot_id, rank_no, app_id, name, developer,
                                          price_amount, currency, rating, rating_count)
                    VALUES (?, ?, ?, ?, 'Dev', 0.0, 'USD', 4.5, 1000)
                    """,
                    (snapshot_id, rank, 1000 + rank, f"App {rank}"),
                )
        conn.commit()
    finally:
        conn.close()


class PruneTest(unittest.TestCase):
    def _touch(self, folder: Path, name: str) -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / name
        path.write_text("{}", encoding="utf-8")
        return path

    def test_removes_files_outside_window_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            api = Path(tmp) / "api"
            keep = self._touch(api / "rankings", "app_store_us_free_2026-12-09.json")
            edge = self._touch(api / "rankings", "app_store_us_free_2026-12-08.json")
            drop = self._touch(api / "rankings", "app_store_us_free_2026-12-03.json")
            summary_keep = self._touch(api / "summary", "app_store_2026-12-09.json")
            summary_drop = self._touch(api / "summary", "app_store_2026-12-03.json")
            trend = self._touch(api / "trend", "app_store_us_free.json")

            removed = export_static.prune_old_exports(api, keep_days=2)

            self.assertEqual(removed, 2)
            self.assertTrue(keep.exists())
            self.assertTrue(edge.exists())
            self.assertFalse(drop.exists())
            self.assertTrue(summary_keep.exists())
            self.assertFalse(summary_drop.exists())
            self.assertTrue(trend.exists())

    def test_zero_keeps_everything(self):
        with tempfile.TemporaryDirectory() as tmp:
            api = Path(tmp) / "api"
            old = self._touch(api / "rankings", "app_store_us_free_2026-01-01.json")

            self.assertEqual(export_static.prune_old_exports(api, keep_days=0), 0)
            self.assertTrue(old.exists())

    def test_empty_directory_is_safe(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(export_static.prune_old_exports(Path(tmp) / "api", keep_days=7), 0)


class DatesJsonWindowTest(unittest.TestCase):
    def test_dates_json_only_lists_served_days(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.db"
            _make_db(path, ["2026-12-06", "2026-12-07", "2026-12-08", "2026-12-09"])
            conn = db.connect(path)
            try:
                full = export_static.generate_dates_json(conn)
                windowed = export_static.generate_dates_json(conn, keep_since="2026-12-08")
            finally:
                conn.close()

            self.assertEqual(len(full["dates"]), 4)
            self.assertEqual([d["date"] for d in windowed["dates"]], ["2026-12-08", "2026-12-09"])


class TrendCapTest(unittest.TestCase):
    def test_keeps_most_recent_points(self):
        trends = {
            "1": [{"date": f"2026-12-0{i}", "best_rank": i} for i in range(1, 8)],
            "2": [{"date": "2026-12-09", "best_rank": 3}],
        }
        capped = export_static.cap_trend_points(trends, limit=3)

        self.assertEqual(len(capped["1"]), 3)
        self.assertEqual([p["date"] for p in capped["1"]], ["2026-12-05", "2026-12-06", "2026-12-07"])
        self.assertEqual(len(capped["2"]), 1)

    def test_untouched_when_under_limit(self):
        trends = {"1": [{"date": "2026-12-09", "best_rank": 1}]}
        self.assertEqual(len(export_static.cap_trend_points(trends, limit=90)["1"]), 1)


class TrendPruneTest(unittest.TestCase):
    def test_prunes_stale_apps_and_strips_genres(self):
        trends = {
            "stale": [{"date": "2026-09-10", "best_rank": 5, "genres": "游戏", "name": "Old"}],
            "recent": [{"date": "2026-12-01", "best_rank": 3, "genres": "社交", "name": "Keep"}],
            "empty": [],
        }
        pruned = export_static.prune_trend_entries(
            trends, latest_date="2026-12-09", stale_days=30, max_apps=100
        )
        self.assertNotIn("stale", pruned)
        self.assertNotIn("empty", pruned)
        self.assertIn("recent", pruned)
        self.assertNotIn("genres", pruned["recent"][0])
        self.assertEqual(pruned["recent"][0]["name"], "Keep")

    def test_caps_max_apps_prioritizing_active_ids(self):
        trends = {
            "active_b": [{"date": "2026-12-01", "best_rank": 10, "name": "B"}],
            "older_1": [{"date": "2026-12-05", "best_rank": 1, "name": "O1"}],
            "newer_2": [{"date": "2026-12-09", "best_rank": 2, "name": "N2"}],
            "newer_3": [{"date": "2026-12-08", "best_rank": 3, "name": "N3"}],
        }
        pruned = export_static.prune_trend_entries(
            trends,
            latest_date="2026-12-09",
            stale_days=30,
            max_apps=2,
            active_ids=["active_b"],
        )
        self.assertEqual(list(pruned.keys()), ["active_b", "newer_2"])


class ExportWindowIntegrationTest(unittest.TestCase):
    def test_export_prunes_and_filters_dates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "test.db"
            _make_db(db_path, ["2026-12-07", "2026-12-08", "2026-12-09"])
            out = root / "docs"
            stale = out / "api" / "rankings" / "app_store_us_free_2026-11-01.json"
            stale.parent.mkdir(parents=True)
            stale.write_text("{}", encoding="utf-8")

            export_static.export_static_site(db_path, out, dates_limit=2, keep_days=2)

            served = sorted(p.name for p in (out / "api" / "rankings").glob("*.json"))
            self.assertIn("app_store_us_free_2026-12-09.json", served)
            self.assertIn("app_store_us_free_2026-12-08.json", served)
            self.assertNotIn("app_store_us_free_2026-12-07.json", served)
            self.assertFalse(stale.exists())

            dates = json.loads((out / "api" / "dates.json").read_text(encoding="utf-8"))["dates"]
            self.assertEqual([d["date"] for d in dates], ["2026-12-08", "2026-12-09"])

    def test_series_cache_advances_quant_window_across_dates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "test.db"
            _make_db(db_path, ["2026-12-07", "2026-12-08", "2026-12-09"])
            # Add a new app (1004) appearing only on 12-08 and 12-09
            conn = db.connect(db_path)
            try:
                conn.execute(
                    "INSERT INTO apps (app_id, name, developer, first_seen) VALUES (1004, 'App 4', 'Dev', '2026-12-08')"
                )
                for date, rank in (("2026-12-08", 4), ("2026-12-09", 5)):
                    sid = conn.execute(
                        "SELECT id FROM snapshots WHERE date = ? AND country = 'us' AND chart_type = 'free' AND genre_id = '36'",
                        (date,),
                    ).fetchone()["id"]
                    conn.execute(
                        "INSERT INTO rankings (snapshot_id, rank_no, app_id, name, developer, price_amount, currency, rating, rating_count) "
                        "VALUES (?, ?, 1004, 'App 4', 'Dev', 0.0, 'USD', 4.5, 100)",
                        (sid, rank),
                    )
                conn.commit()
            finally:
                conn.close()

            out = root / "docs"
            export_static.export_static_site(db_path, out, dates_limit=3, keep_days=3)

            day3 = json.loads((out / "api" / "rankings" / "app_store_us_free_2026-12-09.json").read_text(encoding="utf-8"))
            by_id = {row["app_id"]: row for row in day3["rows"]}
            self.assertEqual(by_id["1001"]["quant_window_days"], 3)
            self.assertEqual(by_id["1004"]["quant_window_days"], 2)
            self.assertEqual(by_id["1004"]["avg_rank"], 4.5)
            self.assertGreater(by_id["1004"]["std_dev"], 0)

    def test_import_exported_json_round_trip(self):
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
        import import_exported_json

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rankings_dir = root / "rankings"
            rankings_dir.mkdir()
            (rankings_dir / "app_store_us_free_2026-12-10.json").write_text(
                json.dumps({
                    "date": "2026-12-10",
                    "country": "us",
                    "chart": "free",
                    "store": "app_store",
                    "rows": [
                        {
                            "curr_rank": 1,
                            "app_id": "12345",
                            "name": "Test iOS",
                            "developer": "Dev",
                            "icon_url": "https://img/ios.png",
                            "genre_id": "36",
                            "genre_name": "总榜",
                            "price_amount": 0.0,
                            "price_currency": "USD",
                            "rating": 4.8,
                            "rating_count": 500,
                        }
                    ],
                }),
                encoding="utf-8",
            )
            (rankings_dir / "play_us_grossing_GAME_2026-12-10.json").write_text(
                json.dumps({
                    "date": "2026-12-10",
                    "country": "us",
                    "chart": "grossing",
                    "store": "play",
                    "genre_id": "GAME",
                    "rows": [
                        {
                            "curr_rank": 1,
                            "app_id": "com.test.game",
                            "name": "Test Play",
                            "developer": "PlayDev",
                            "icon_url": "https://img/play.png",
                            "genre_id": "GAME",
                            "genre_name": "游戏",
                            "price_amount": 0.0,
                            "price_currency": "USD",
                            "rating": 4.6,
                            "rating_count": None,
                        }
                    ],
                }),
                encoding="utf-8",
            )
            db_path = root / "rescued.db"
            stats = import_exported_json.import_rankings_dir(db_path, rankings_dir, dates={"2026-12-10"})
            self.assertEqual(stats["app_store"], 1)
            self.assertEqual(stats["play"], 1)

            conn = db.connect(db_path)
            try:
                ios_app = conn.execute("SELECT icon_url FROM apps WHERE app_id = 12345").fetchone()
                play_app = conn.execute("SELECT icon_url FROM play_apps WHERE package_name = 'com.test.game'").fetchone()
                self.assertEqual(ios_app["icon_url"], "https://img/ios.png")
                self.assertEqual(play_app["icon_url"], "https://img/play.png")
            finally:
                conn.close()

    def test_dates_json_does_not_downgrade_existing_full_counts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "partial.db"
            _make_db(db_path, ["2026-12-11"])

            dates_path = root / "dates.json"
            existing = {
                "dates": [
                    {
                        "date": "2026-12-11",
                        "stores": {
                            "app_store": {"countries": 139, "snapshots": 5234, "entries": 152562},
                            "play": {"countries": 145, "snapshots": 5887, "entries": 149012},
                        },
                        "countries": 145,
                        "snapshots": 11121,
                        "entries": 301574,
                    }
                ]
            }
            dates_path.write_text(json.dumps(existing), encoding="utf-8")

            conn = db.connect(db_path)
            try:
                merged = export_static.generate_dates_json(conn, existing_dates_path=dates_path)
            finally:
                conn.close()

            self.assertEqual(len(merged["dates"]), 1)
            day = merged["dates"][0]
            self.assertEqual(day["snapshots"], 11121)
            self.assertEqual(day["entries"], 301574)
            self.assertEqual(day["countries"], 145)
            self.assertEqual(day["stores"]["app_store"]["snapshots"], 5234)
            self.assertEqual(day["stores"]["play"]["snapshots"], 5887)

    def test_export_days_1_keep_days_7_preserves_window_and_prunes_older(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "test.db"
            _make_db(db_path, ["2026-12-11", "2026-12-17"])
            out = root / "docs"
            api = out / "api"
            (api / "rankings").mkdir(parents=True)
            (api / "summary").mkdir(parents=True)

            # Seed 8 days on disk (12-10 .. 12-17); 12-10 should be pruned, 12-11..16 preserved.
            for day in range(10, 17):
                d = f"2026-12-{day:02d}"
                (api / "rankings" / f"app_store_us_free_{d}.json").write_text(
                    json.dumps({"date": d, "preserved": True, "rows": []}), encoding="utf-8"
                )
                (api / "summary" / f"app_store_{d}.json").write_text(
                    json.dumps({"date": d, "preserved": True}), encoding="utf-8"
                )
            (api / "dates.json").write_text(
                json.dumps({
                    "dates": [
                        {
                            "date": "2026-12-11",
                            "stores": {
                                "app_store": {"countries": 139, "snapshots": 5234, "entries": 152562},
                                "play": {"countries": 145, "snapshots": 5887, "entries": 149012},
                            },
                            "countries": 145,
                            "snapshots": 11121,
                            "entries": 301574,
                        }
                    ]
                }),
                encoding="utf-8",
            )

            export_static.export_static_site(db_path, out, dates_limit=1, keep_days=7)

            served = sorted(p.name for p in (api / "rankings").glob("*.json"))
            self.assertNotIn("app_store_us_free_2026-12-10.json", served)
            self.assertIn("app_store_us_free_2026-12-11.json", served)
            self.assertIn("app_store_us_free_2026-12-16.json", served)
            self.assertIn("app_store_us_free_2026-12-17.json", served)

            # Preserved historical file was not overwritten by partial DB export.
            preserved_11 = json.loads((api / "rankings" / "app_store_us_free_2026-12-11.json").read_text(encoding="utf-8"))
            self.assertTrue(preserved_11.get("preserved"))

            dates = json.loads((api / "dates.json").read_text(encoding="utf-8"))["dates"]
            by_date = {d["date"]: d for d in dates}
            self.assertIn("2026-12-11", by_date)
            self.assertIn("2026-12-17", by_date)
            self.assertEqual(by_date["2026-12-11"]["snapshots"], 11121)

    def test_export_generates_footprint_index_for_both_stores(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            db_path = tmp_path / "fp.db"
            out = tmp_path / "docs"
            db.init_db(db_path)
            conn = db.connect(db_path)
            try:
                with conn:
                    ios_us = [dict(app_id=101, rank=2, name="App 101", developer="Dev", bundle_id="b101", icon_url="u1", price_amount=0.0, currency="USD", rating=4.5, rating_count=10)]
                    ios_sa = [dict(app_id=101, rank=1, name="App 101", developer="Dev", bundle_id="b101", icon_url="u1", price_amount=0.0, currency="SAR", rating=4.5, rating_count=10)]
                    ios_sub = [dict(app_id=101, rank=1, name="App 101", developer="Dev", bundle_id="b101", icon_url="u1", price_amount=0.0, currency="USD", rating=4.5, rating_count=10)]
                    db.replace_snapshot(conn, "2026-12-18", "north_america", "us", "free", "36", "总榜", ios_us, "t1")
                    db.replace_snapshot(conn, "2026-12-18", "middle_east", "sa", "free", "6014", "游戏", ios_sa, "t1")
                    # Non-overall/non-game genre (6015) should be excluded from compact footprint index
                    db.replace_snapshot(conn, "2026-12-18", "north_america", "us", "free", "6015", "娱乐", ios_sub, "t1")

                    play_rows = [dict(app_id="com.one", rank=1, name="Play One", developer="PDev", icon_url="p1", price_amount=0.0, currency="USD", rating=4.6, rating_count=20)]
                    db.replace_play_snapshot(conn, "2026-12-18", "north_america", "us", "free", "all", "总榜", play_rows, "t2")
            finally:
                conn.close()

            export_static.export_static_site(db_path, out, dates_limit=1, keep_days=7)

            ios_fp = json.loads((out / "api" / "footprint" / "app_store.json").read_text(encoding="utf-8"))
            play_fp = json.loads((out / "api" / "footprint" / "play.json").read_text(encoding="utf-8"))

            self.assertEqual(ios_fp["store"], "app_store")
            self.assertEqual(ios_fp["date"], "2026-12-18")
            # Sorted by rank asc, excludes _overall duplicate and genre 6015
            self.assertEqual(
                ios_fp["apps"]["101"],
                [["sa", "free", "6014", 1], ["us", "free", "36", 2]],
            )
            self.assertEqual(ios_fp["meta"]["101"], ["App 101", "Dev", "u1"])
            self.assertEqual(play_fp["apps"]["com.one"], [["us", "free", "all", 1]])
            self.assertEqual(play_fp["meta"]["com.one"], ["Play One", "PDev", "p1"])

    def test_export_prunes_stale_trend_apps_and_writes_compact_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "test.db"
            _make_db(db_path, ["2026-12-09"])
            out = root / "docs"
            trend_file = out / "api" / "trend" / "app_store_us_free.json"
            trend_file.parent.mkdir(parents=True, exist_ok=True)
            trend_file.write_text(
                json.dumps(
                    {
                        "app_ids": ["9999", "8888"],
                        "store": "app_store",
                        "country": "us",
                        "chart": "free",
                        "trends": {
                            "9999": [{"date": "2026-09-10", "best_rank": 1, "genres": "总榜", "name": "Stale App"}],
                            "8888": [{"date": "2026-12-08", "best_rank": 2, "genres": "总榜", "name": "Recent App"}],
                        },
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            export_static.export_static_site(db_path, out, dates_limit=1, keep_days=7)

            raw_trend = trend_file.read_text(encoding="utf-8")
            self.assertNotIn(", ", raw_trend)
            trend_data = json.loads(raw_trend)
            self.assertNotIn("9999", trend_data["trends"])
            self.assertIn("8888", trend_data["trends"])
            self.assertIn("1001", trend_data["trends"])
            for pts in trend_data["trends"].values():
                for pt in pts:
                    self.assertNotIn("genres", pt)

            raw_rank = (out / "api" / "rankings" / "app_store_us_free_2026-12-09.json").read_text(encoding="utf-8")
            self.assertNotIn(", ", raw_rank)


if __name__ == "__main__":
    unittest.main()
