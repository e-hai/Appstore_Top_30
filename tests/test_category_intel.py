import tempfile
import unittest
from pathlib import Path

from appstore_top30 import category_intel, db


def _ios_row(app_id: int, rank: int, name: str) -> dict:
    return {
        "app_id": app_id,
        "rank": rank,
        "name": name,
        "developer": "Dev",
        "price_amount": 0.0,
        "currency": "USD",
        "rating": 4.5,
        "rating_count": 100,
    }


def _play_row(pkg: str, rank: int, name: str) -> dict:
    return {
        "app_id": pkg,
        "rank": rank,
        "name": name,
        "developer": "Dev",
        "price_amount": 0.0,
        "currency": "USD",
        "rating": 4.5,
        "rating_count": None,
    }


class CategoryIntelTest(unittest.TestCase):
    def test_app_store_rising_and_declining_categories(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.db"
            db.init_db(db_path)
            conn = db.connect(db_path)
            try:
                with conn:
                    # Day 1: 2026-08-05
                    db.replace_snapshot(
                        conn, "2026-08-05", "north_america", "us", "free", "36", "总榜",
                        [
                            _ios_row(1, 20, "Social Alpha"),
                            _ios_row(2, 1, "Prod One"),
                            _ios_row(3, 5, "Prod Two"),
                            _ios_row(4, 10, "Casual Game"),
                        ],
                        "2026-08-05T00:00:00Z",
                    )
                    db.replace_snapshot(
                        conn, "2026-08-05", "north_america", "us", "free", "6005", "Social Networking",
                        [_ios_row(1, 1, "Social Alpha"), _ios_row(5, 2, "Social Beta")],
                        "2026-08-05T00:00:00Z",
                    )
                    db.replace_snapshot(
                        conn, "2026-08-05", "north_america", "us", "free", "6007", "Productivity",
                        [_ios_row(2, 1, "Prod One"), _ios_row(3, 2, "Prod Two")],
                        "2026-08-05T00:00:00Z",
                    )
                    # Game 4 appears in both parent 6014 and leaf 7003 (leaf must win)
                    db.replace_snapshot(
                        conn, "2026-08-05", "north_america", "us", "free", "6014", "Games",
                        [_ios_row(4, 1, "Casual Game")],
                        "2026-08-05T00:00:00Z",
                    )
                    db.replace_snapshot(
                        conn, "2026-08-05", "north_america", "us", "free", "7003", "Casual",
                        [_ios_row(4, 1, "Casual Game")],
                        "2026-08-05T00:00:00Z",
                    )

                    # Day 2: 2026-08-06
                    db.replace_snapshot(
                        conn, "2026-08-06", "north_america", "us", "free", "36", "总榜",
                        [
                            _ios_row(1, 5, "Social Alpha"),   # 20 -> 5 (+15)
                            _ios_row(5, 10, "Social Beta"),   # new (+21)
                            _ios_row(2, 15, "Prod One"),      # 1 -> 15 (-14)
                            # Prod Two left (-26)
                            _ios_row(4, 8, "Casual Game"),    # 10 -> 8 (+2)
                        ],
                        "2026-08-06T00:00:00Z",
                    )
                    db.replace_snapshot(
                        conn, "2026-08-06", "north_america", "us", "free", "6005", "Social Networking",
                        [_ios_row(1, 1, "Social Alpha"), _ios_row(5, 2, "Social Beta")],
                        "2026-08-06T00:00:00Z",
                    )
                    db.replace_snapshot(
                        conn, "2026-08-06", "north_america", "us", "free", "6007", "Productivity",
                        [_ios_row(2, 1, "Prod One"), _ios_row(3, 2, "Prod Two")],
                        "2026-08-06T00:00:00Z",
                    )
                    db.replace_snapshot(
                        conn, "2026-08-06", "north_america", "us", "free", "6014", "Games",
                        [_ios_row(4, 1, "Casual Game")],
                        "2026-08-06T00:00:00Z",
                    )
                    db.replace_snapshot(
                        conn, "2026-08-06", "north_america", "us", "free", "7003", "Casual",
                        [_ios_row(4, 1, "Casual Game")],
                        "2026-08-06T00:00:00Z",
                    )

                res = category_intel.analyze_category_trends(conn, "2026-08-06", country="us", store="app_store")

                self.assertEqual(res["prev_date"], "2026-08-05")
                self.assertEqual(res["country_display"], "美国 (US)")

                rising_ids = [c["category_id"] for c in res["rising_categories"]]
                self.assertEqual(rising_ids, ["6005", "7003"])
                self.assertNotIn("6014", rising_ids)

                top_rising = res["rising_categories"][0]
                self.assertEqual(top_rising["category_name"], "社交")
                self.assertEqual(top_rising["heat_delta"], 36)
                self.assertEqual(top_rising["seats_delta"], 1)
                self.assertEqual(top_rising["badge_cls"], "up")
                self.assertEqual(top_rising["news_reports"], [])
                self.assertEqual(top_rising["representative_apps"], ["Social Beta", "Social Alpha"])

                declining_ids = [c["category_id"] for c in res["declining_categories"]]
                self.assertEqual(declining_ids, ["6007"])
                top_declining = res["declining_categories"][0]
                self.assertEqual(top_declining["category_name"], "效率")
                self.assertEqual(top_declining["heat_delta"], -40)
                self.assertEqual(top_declining["seats_delta"], -1)
                self.assertEqual(top_declining["badge_cls"], "down")
                self.assertEqual(top_declining["news_reports"], [])
                self.assertEqual(top_declining["representative_apps"], ["Prod Two", "Prod One"])
            finally:
                conn.close()

    def test_play_store_category_trends_and_country_display(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.db"
            db.init_db(db_path)
            conn = db.connect(db_path)
            try:
                with conn:
                    # Day 1: 2026-08-05
                    db.replace_play_snapshot(
                        conn, "2026-08-05", "asean", "sg", "free", "all", "总榜",
                        [
                            _play_row("com.social.one", 15, "SG Social"),
                            _play_row("com.prod.one", 3, "SG Prod"),
                            _play_row("com.game.onlyparent", 20, "Parent Game"),
                            _play_row("com.game.casual", 10, "Leaf Casual"),
                        ],
                        "2026-08-05T00:00:00Z",
                    )
                    db.replace_play_snapshot(
                        conn, "2026-08-05", "asean", "sg", "free", "SOCIAL", "Social",
                        [_play_row("com.social.one", 1, "SG Social")],
                        "2026-08-05T00:00:00Z",
                    )
                    db.replace_play_snapshot(
                        conn, "2026-08-05", "asean", "sg", "free", "PRODUCTIVITY", "Productivity",
                        [_play_row("com.prod.one", 1, "SG Prod")],
                        "2026-08-05T00:00:00Z",
                    )
                    db.replace_play_snapshot(
                        conn, "2026-08-05", "asean", "sg", "free", "GAME", "Games",
                        [
                            _play_row("com.game.onlyparent", 1, "Parent Game"),
                            _play_row("com.game.casual", 2, "Leaf Casual"),
                        ],
                        "2026-08-05T00:00:00Z",
                    )
                    db.replace_play_snapshot(
                        conn, "2026-08-05", "asean", "sg", "free", "GAME_CASUAL", "Casual",
                        [_play_row("com.game.casual", 1, "Leaf Casual")],
                        "2026-08-05T00:00:00Z",
                    )

                    # Day 2: 2026-08-06
                    db.replace_play_snapshot(
                        conn, "2026-08-06", "asean", "sg", "free", "all", "总榜",
                        [
                            _play_row("com.social.one", 5, "SG Social"),          # +10
                            _play_row("com.prod.one", 12, "SG Prod"),             # -9
                            _play_row("com.game.onlyparent", 15, "Parent Game"),  # +5 (falls back to GAME)
                            _play_row("com.game.casual", 10, "Leaf Casual"),      # 0
                        ],
                        "2026-08-06T00:00:00Z",
                    )
                    db.replace_play_snapshot(
                        conn, "2026-08-06", "asean", "sg", "free", "SOCIAL", "Social",
                        [_play_row("com.social.one", 1, "SG Social")],
                        "2026-08-06T00:00:00Z",
                    )
                    db.replace_play_snapshot(
                        conn, "2026-08-06", "asean", "sg", "free", "PRODUCTIVITY", "Productivity",
                        [_play_row("com.prod.one", 1, "SG Prod")],
                        "2026-08-06T00:00:00Z",
                    )
                    db.replace_play_snapshot(
                        conn, "2026-08-06", "asean", "sg", "free", "GAME", "Games",
                        [
                            _play_row("com.game.onlyparent", 1, "Parent Game"),
                            _play_row("com.game.casual", 2, "Leaf Casual"),
                        ],
                        "2026-08-06T00:00:00Z",
                    )
                    db.replace_play_snapshot(
                        conn, "2026-08-06", "asean", "sg", "free", "GAME_CASUAL", "Casual",
                        [_play_row("com.game.casual", 1, "Leaf Casual")],
                        "2026-08-06T00:00:00Z",
                    )

                res = category_intel.analyze_category_trends(conn, "2026-08-06", country="sg", store="play")
                self.assertEqual(res["country_display"], "新加坡 (SG)")
                self.assertEqual(res["rising_categories"][0]["category_name"], "社交")
                self.assertEqual(res["rising_categories"][0]["heat_delta"], 10)
                self.assertEqual(res["rising_categories"][1]["category_id"], "GAME")
                self.assertEqual(res["rising_categories"][1]["category_name"], "游戏")
                self.assertEqual(res["rising_categories"][1]["heat_delta"], 5)
                self.assertEqual(res["declining_categories"][0]["category_name"], "效率")
                self.assertEqual(res["declining_categories"][0]["heat_delta"], -9)
            finally:
                conn.close()

    def test_missing_baseline_or_none_conn_returns_empty(self):
        empty = category_intel.analyze_category_trends(None, "2026-08-06", country="us", store="app_store")
        self.assertIsNone(empty["prev_date"])
        self.assertEqual(empty["rising_categories"], [])
        self.assertEqual(empty["declining_categories"], [])

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.db"
            db.init_db(db_path)
            conn = db.connect(db_path)
            try:
                with conn:
                    db.replace_snapshot(
                        conn, "2026-08-06", "north_america", "us", "free", "36", "总榜",
                        [_ios_row(1, 1, "Solo App")],
                        "2026-08-06T00:00:00Z",
                    )
                res = category_intel.analyze_category_trends(conn, "2026-08-06", country="us", store="app_store")
                self.assertIsNone(res["prev_date"])
                self.assertEqual(res["rising_categories"], [])
                self.assertEqual(res["declining_categories"], [])
            finally:
                conn.close()

    def test_ignores_non_overlapping_chart_types(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.db"
            db.init_db(db_path)
            conn = db.connect(db_path)
            try:
                with conn:
                    # Day 1 has only free
                    db.replace_snapshot(
                        conn, "2026-08-05", "north_america", "us", "free", "36", "总榜",
                        [_ios_row(1, 10, "Steady App")],
                        "2026-08-05T00:00:00Z",
                    )
                    db.replace_snapshot(
                        conn, "2026-08-05", "north_america", "us", "free", "6005", "Social",
                        [_ios_row(1, 1, "Steady App")],
                        "2026-08-05T00:00:00Z",
                    )
                    # Day 2 has free (unchanged) + paid (new chart only on Day 2)
                    db.replace_snapshot(
                        conn, "2026-08-06", "north_america", "us", "free", "36", "总榜",
                        [_ios_row(1, 10, "Steady App")],
                        "2026-08-06T00:00:00Z",
                    )
                    db.replace_snapshot(
                        conn, "2026-08-06", "north_america", "us", "free", "6005", "Social",
                        [_ios_row(1, 1, "Steady App")],
                        "2026-08-06T00:00:00Z",
                    )
                    db.replace_snapshot(
                        conn, "2026-08-06", "north_america", "us", "paid", "36", "总榜",
                        [_ios_row(2, 1, "Paid Only App")],
                        "2026-08-06T00:00:00Z",
                    )
                    db.replace_snapshot(
                        conn, "2026-08-06", "north_america", "us", "paid", "6007", "Productivity",
                        [_ios_row(2, 1, "Paid Only App")],
                        "2026-08-06T00:00:00Z",
                    )

                res = category_intel.analyze_category_trends(conn, "2026-08-06", country="us", store="app_store")
                self.assertEqual(res["prev_date"], "2026-08-05")
                self.assertEqual(res["rising_categories"], [])
                self.assertEqual(res["declining_categories"], [])
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
