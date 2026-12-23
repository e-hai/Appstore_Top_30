import tempfile
import unittest
from pathlib import Path

from appstore_top30 import db


def _row(app_id, rank):
    return {
        "app_id": app_id,
        "rank": rank,
        "name": f"App {app_id}",
        "developer": "Dev",
        "price_amount": 0.0,
        "currency": "USD",
        "rating": 4.0,
        "rating_count": 10,
        "genre_id": "36",
        "genre_name": "总榜",
    }


class DbTest(unittest.TestCase):
    def test_clear_snapshots_ignores_old_region_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.db"
            db.init_db(db_path)
            conn = db.connect(db_path)
            try:
                with conn:
                    db.replace_snapshot(
                        conn,
                        "2026-08-05",
                        "us",
                        "us",
                        "free",
                        "36",
                        "总榜",
                        [_row(1, 1)],
                        "2026-08-05T00:00:00+08:00",
                    )
                    db.replace_snapshot(
                        conn,
                        "2026-08-05",
                        "north_america",
                        "us",
                        "free",
                        "36",
                        "总榜",
                        [_row(1, 1)],
                        "2026-08-05T00:00:00+08:00",
                    )
                db.clear_snapshots(conn, "2026-08-05", ["us"], ["free"])
                count = conn.execute(
                    "SELECT COUNT(*) FROM snapshots WHERE date = '2026-08-05' AND country = 'us'"
                ).fetchone()[0]
                self.assertEqual(count, 0)
            finally:
                conn.close()

    def test_play_snapshot_helpers(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.db"
            db.init_db(db_path)
            conn = db.connect(db_path)
            try:
                row = {
                    "app_id": "com.example.one",
                    "rank": 1,
                    "name": "One",
                    "developer": "Dev",
                    "price_amount": 0.0,
                    "currency": "USD",
                    "rating": 4.5,
                    "rating_count": None,
                }
                with conn:
                    db.replace_play_snapshot(
                        conn,
                        "2026-08-05",
                        "north_america",
                        "us",
                        "free",
                        "GAME",
                        "游戏",
                        [row],
                        "2026-08-05T00:00:00+08:00",
                    )
                self.assertEqual(db.get_previous_date(conn, "2026-08-06", store="play"), "2026-08-05")
                self.assertEqual(db.snapshot_counts(conn, "2026-08-05", store="play")["entries"], 1)
                with conn:
                    db.clear_play_snapshots(conn, "2026-08-05", ["us"], ["free"])
                self.assertEqual(db.snapshot_counts(conn, "2026-08-05", store="play")["snapshots"], 0)
            finally:
                conn.close()

    def test_get_latest_date(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.db"
            db.init_db(db_path)
            conn = db.connect(db_path)
            try:
                self.assertIsNone(db.get_latest_date(conn, store="app_store"))
                self.assertIsNone(db.get_latest_date(conn, store="play"))

                with conn:
                    db.replace_snapshot(
                        conn,
                        "2026-08-05",
                        "north_america",
                        "us",
                        "free",
                        "36",
                        "总榜",
                        [_row(1, 1)],
                        "2026-08-05T00:00:00+08:00",
                    )
                    db.replace_snapshot(
                        conn,
                        "2026-08-07",
                        "north_america",
                        "us",
                        "free",
                        "36",
                        "总榜",
                        [_row(2, 1)],
                        "2026-08-07T00:00:00+08:00",
                    )
                self.assertEqual(db.get_latest_date(conn), "2026-08-07")
                self.assertIsNone(db.get_latest_date(conn, store="play"))

                play_row = {
                    "app_id": "com.example.one",
                    "rank": 1,
                    "name": "One",
                    "developer": "Dev",
                    "price_amount": 0.0,
                    "currency": "USD",
                    "rating": 4.5,
                    "rating_count": None,
                }
                with conn:
                    db.replace_play_snapshot(
                        conn,
                        "2026-08-06",
                        "north_america",
                        "us",
                        "free",
                        "GAME",
                        "游戏",
                        [play_row],
                        "2026-08-06T00:00:00+08:00",
                    )
                    db.replace_play_snapshot(
                        conn,
                        "2026-08-08",
                        "north_america",
                        "us",
                        "free",
                        "GAME",
                        "游戏",
                        [play_row],
                        "2026-08-08T00:00:00+08:00",
                    )
                self.assertEqual(db.get_latest_date(conn, store="play"), "2026-08-08")
                self.assertEqual(db.get_latest_date(conn, store="app_store"), "2026-08-07")
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
