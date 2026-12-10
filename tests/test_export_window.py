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


if __name__ == "__main__":
    unittest.main()
