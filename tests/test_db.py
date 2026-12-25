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

    def test_upsert_canonical_app_metadata_priority_and_self_heal(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.db"
            db.init_db(db_path)
            conn = db.connect(db_path)
            try:
                with conn:
                    # First write from jp (includes seller_url)
                    db.upsert_canonical_app_metadata(
                        conn,
                        {
                            "app_id": "1001",
                            "store": "app_store",
                            "name": "日本語名",
                            "bundle_id": "com.example.one",
                            "artist_id": "555",
                            "artist_name": "Dev JP",
                            "seller_name": "Dev Corp",
                            "seller_url": "https://example.com",
                            "description": "日本語の説明",
                            "release_date": "2024-01-01T00:00:00Z",
                            "current_version_release_date": "2026-12-20T00:00:00Z",
                            "version": "1.0",
                            "release_notes": "更新内容",
                            "content_advisory_rating": "17+",
                            "primary_genre_name": "ゲーム",
                            "genres": ["ゲーム"],
                            "genre_ids": ["6014"],
                            "source_country": "jp",
                            "snapshot_date": "2026-12-25",
                            "updated_at": "2026-12-25T01:00:00Z",
                        },
                    )
                    # Same day from us (missing seller_url) -> us wins localized fields, heals seller_url from jp
                    db.upsert_canonical_app_metadata(
                        conn,
                        {
                            "app_id": "1001",
                            "store": "app_store",
                            "name": "English Name",
                            "bundle_id": "com.example.one",
                            "artist_id": "555",
                            "artist_name": "Dev US",
                            "seller_name": "Dev Corp",
                            "seller_url": "",
                            "description": "English description",
                            "release_date": "2024-01-01T00:00:00Z",
                            "current_version_release_date": "2026-12-20T00:00:00Z",
                            "version": "1.0",
                            "release_notes": "Bug fixes",
                            "content_advisory_rating": "17+",
                            "primary_genre_name": "Games",
                            "genres": ["Games", "Casino"],
                            "genre_ids": ["6014", "7006"],
                            "source_country": "us",
                            "snapshot_date": "2026-12-25",
                            "updated_at": "2026-12-25T02:00:00Z",
                        },
                    )
                meta = db.get_app_metadata(conn, "1001")
                self.assertEqual(meta["source_country"], "us")
                self.assertEqual(meta["name"], "English Name")
                self.assertEqual(meta["description"], "English description")
                self.assertEqual(meta["seller_url"], "https://example.com")
                self.assertEqual(meta["genres"], ["Games", "Casino"])
                self.assertEqual(meta["genre_ids"], ["6014", "7006"])

                # Newer date updates version & name even from non-us country
                with conn:
                    db.upsert_canonical_app_metadata(
                        conn,
                        {
                            "app_id": "1001",
                            "store": "app_store",
                            "name": "New Version Name",
                            "version": "2.0",
                            "description": "Updated desc",
                            "source_country": "jp",
                            "snapshot_date": "2026-12-26",
                            "updated_at": "2026-12-26T01:00:00Z",
                        },
                    )
                meta2 = db.get_app_metadata(conn, "1001")
                self.assertEqual(meta2["snapshot_date"], "2026-12-26")
                self.assertEqual(meta2["version"], "2.0")
                self.assertEqual(meta2["name"], "New Version Name")
                self.assertEqual(meta2["seller_url"], "https://example.com")
            finally:
                conn.close()

    def test_init_db_migrates_legacy_app_metadata_table(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "legacy.db"
            conn = db.connect(db_path)
            conn.execute(
                """
                CREATE TABLE app_metadata (
                    app_id TEXT PRIMARY KEY,
                    store TEXT NOT NULL,
                    version TEXT,
                    release_date TEXT,
                    release_notes TEXT,
                    seller_name TEXT,
                    primary_genre TEXT,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "INSERT INTO app_metadata VALUES ('9', 'app_store', '1.0', '2025-01-01', 'notes', 'Seller', 'Games', 't0')"
            )
            conn.commit()
            conn.close()

            db.init_db(db_path)
            conn = db.connect(db_path)
            try:
                meta = db.get_app_metadata(conn, "9")
                self.assertEqual(meta["version"], "1.0")
                self.assertEqual(meta["seller_name"], "Seller")
                self.assertEqual(meta["artist_id"], None)
                self.assertEqual(meta["genres"], [])
                self.assertEqual(meta["genre_ids"], [])
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
