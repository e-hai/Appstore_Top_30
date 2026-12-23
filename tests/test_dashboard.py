import json
import tempfile
import threading
import unittest
import urllib.request
from contextlib import contextmanager
from pathlib import Path

from appstore_top30 import dashboard, db


def _ios_row(app_id: int, rank: int, name: str = "App One", developer: str = "Dev") -> dict:
    return {
        "app_id": app_id,
        "rank": rank,
        "name": name,
        "developer": developer,
        "price_amount": 0.0,
        "currency": "USD",
        "rating": 4.5,
        "rating_count": 100,
    }


def _play_row(pkg: str, rank: int, name: str = "Play One", developer: str = "Dev") -> dict:
    return {
        "app_id": pkg,
        "rank": rank,
        "name": name,
        "developer": developer,
        "price_amount": 0.0,
        "currency": "USD",
        "rating": 4.5,
        "rating_count": None,
    }


@contextmanager
def _start_test_server(db_path: Path):
    handler_cls = type(
        "TestDashboardHandler",
        (dashboard.DashboardHandler,),
        {"db_path": db_path},
    )
    server = dashboard.DashboardServer(("127.0.0.1", 0), handler_cls)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    try:
        yield f"http://{host}:{port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _get_json(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=5) as resp:
        return json.loads(resp.read().decode("utf-8"))


class DashboardApiTest(unittest.TestCase):
    def _seed_db(self, db_path: Path) -> None:
        db.init_db(db_path)
        conn = db.connect(db_path)
        try:
            with conn:
                db.replace_snapshot(
                    conn,
                    "2026-08-05",
                    "north_america",
                    "us",
                    "free",
                    "6014",
                    "Games",
                    [_ios_row(1, 2)],
                    "2026-08-05T00:00:00+08:00",
                )
                db.replace_snapshot(
                    conn,
                    "2026-08-07",
                    "north_america",
                    "us",
                    "free",
                    "6014",
                    "Games",
                    [_ios_row(1, 1)],
                    "2026-08-07T00:00:00+08:00",
                )
                db.replace_play_snapshot(
                    conn,
                    "2026-08-06",
                    "north_america",
                    "us",
                    "free",
                    "GAME_ACTION",
                    "Action",
                    [_play_row("com.example.one", 2)],
                    "2026-08-06T00:00:00+08:00",
                )
                db.replace_play_snapshot(
                    conn,
                    "2026-08-08",
                    "north_america",
                    "us",
                    "free",
                    "GAME_ACTION",
                    "Action",
                    [_play_row("com.example.one", 1)],
                    "2026-08-08T00:00:00+08:00",
                )
        finally:
            conn.close()

    def test_api_publisher_maps_genre_ids_to_zh_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.db"
            self._seed_db(db_path)
            with _start_test_server(db_path) as base_url:
                ios_data = _get_json(
                    f"{base_url}/api/publisher?developer=Dev&date=2026-08-07&store=app_store"
                )
                self.assertEqual(len(ios_data["apps"]), 1)
                ios_entry = ios_data["apps"][0]["entries"][0]
                self.assertEqual(ios_entry["genre_id"], "6014")
                self.assertEqual(ios_entry["genre"], "游戏")

                play_data = _get_json(
                    f"{base_url}/api/publisher?developer=Dev&date=2026-08-08&store=play"
                )
                self.assertEqual(len(play_data["apps"]), 1)
                play_entry = play_data["apps"][0]["entries"][0]
                self.assertEqual(play_entry["genre_id"], "GAME_ACTION")
                self.assertEqual(play_entry["genre"], "动作")

    def test_api_default_latest_date_endpoints(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.db"
            self._seed_db(db_path)
            with _start_test_server(db_path) as base_url:
                fp_data = _get_json(
                    f"{base_url}/api/app-footprint?app_id=1&store=app_store"
                )
                self.assertEqual(fp_data["date"], "2026-08-07")
                self.assertIn(["us", "free", "6014", 1], fp_data["entries"])

                trends_data = _get_json(
                    f"{base_url}/api/category-trends?country=us&store=app_store"
                )
                self.assertEqual(trends_data["date"], "2026-08-07")


if __name__ == "__main__":
    unittest.main()
