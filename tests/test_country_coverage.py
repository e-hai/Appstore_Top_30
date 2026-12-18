"""Country coverage: core markets keep categories, long-tail markets are overall-only."""

import tempfile
import unittest
from pathlib import Path

from appstore_top30 import config, db


class CountryListTest(unittest.TestCase):
    def test_core_markets_are_flagged(self):
        countries = config.iter_countries()
        core = [c for c in countries if c.core]
        self.assertEqual(len(core), 39)
        self.assertEqual({c.code for c in core}, config.CORE_COUNTRY_CODES)

    def test_long_tail_markets_are_present_but_not_core(self):
        by_code = {c.code: c for c in config.iter_countries()}
        self.assertFalse(by_code["pl"].core)
        self.assertEqual(by_code["pl"].name, "波兰")
        self.assertEqual(by_code["pl"].region, "europe")
        self.assertTrue(by_code["us"].core)

    def test_core_only_filter(self):
        codes = {c.code for c in config.iter_countries(core_only=True)}
        self.assertEqual(len(codes), 39)
        self.assertNotIn("pl", codes)

    def test_no_duplicate_storefronts(self):
        codes = [c.code for c in config.iter_countries()]
        self.assertEqual(len(codes), len(set(codes)))

    def test_every_country_has_a_name(self):
        for country in config.iter_countries():
            self.assertTrue(country.name)
            self.assertNotEqual(country.name, country.code)

    def test_every_country_has_play_language_mapping(self):
        configured_codes = {country.code for country in config.iter_countries()}
        self.assertEqual(len(configured_codes), 145)
        self.assertEqual(set(config.COUNTRY_PLAY_LANG.keys()), configured_codes)
        for code in configured_codes:
            lang = config.play_language(code)
            self.assertTrue(lang and isinstance(lang, str))


class CoverageQueryTest(unittest.TestCase):
    def test_counts_distinct_country_chart_pairs(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.db"
            db.init_db(path)
            conn = db.connect(path)
            try:
                conn.execute(
                    "INSERT INTO snapshots (date, region, country, chart_type, genre_id, genre_name, fetched_at)"
                    " VALUES ('2026-12-10','europe','pl','free','36','总榜','x')"
                )
                conn.execute(
                    "INSERT INTO snapshots (date, region, country, chart_type, genre_id, genre_name, fetched_at)"
                    " VALUES ('2026-12-10','europe','pl','grossing','36','总榜','x')"
                )
                conn.commit()
                covered = db.count_covered_country_charts(
                    conn, "2026-12-10", ["pl", "se"], ["free", "grossing", "paid"], store="app_store"
                )
            finally:
                conn.close()
            self.assertEqual(covered, 2)


if __name__ == "__main__":
    unittest.main()


class DeadStorefrontTest(unittest.TestCase):
    def test_dead_storefronts_are_skipped_for_collection(self):
        all_codes = [c.code for c in config.iter_countries()]
        collected = {c.code for c in config.iter_countries(skip_dead=True)}
        for code in config.SKIP_STOREFRONTS:
            self.assertNotIn(code, collected)
        self.assertEqual(len(all_codes), len(collected) + len(config.SKIP_STOREFRONTS))

    def test_export_still_walks_every_country(self):
        # 导出不能跳过死店面，否则它们的历史 JSON 会被裁掉
        exported = {c.code for c in config.iter_countries()}
        for code in config.SKIP_STOREFRONTS:
            self.assertIn(code, exported)


class MetadataBudgetTest(unittest.TestCase):
    def test_metadata_sync_respects_cache_and_budget(self):
        import appstore_top30.analyze as analyze

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.db"
            db.init_db(path)
            conn = db.connect(path)
            calls = []
            original = analyze.fetch_empirical_app_metadata

            def fake_fetch(app_id, conn=None, force_fetch=False):
                calls.append(app_id)
                return {"has_empirical": True, "app_id": app_id, "version": "1.0", "seller_name": "S"}

            analyze.fetch_empirical_app_metadata = fake_fetch
            try:
                with conn:
                    for i in range(12):
                        conn.execute(
                            "INSERT INTO apps (app_id, name, first_seen) VALUES (?, ?, '2026-12-10')",
                            (1000 + i, f"App{i}"),
                        )
                # 已经缓存过的 2 个不该再发请求
                db.save_app_metadata(
                    conn, {"app_id": "1000", "store": "app_store", "version": "2.0", "seller_name": "Cached"}
                )
                conn.commit()
                served = analyze.sync_all_app_metadata(conn, budget=4, workers=2)
                conn.close()
            finally:
                analyze.fetch_empirical_app_metadata = original

            self.assertEqual(len(calls), 4)
            self.assertNotIn("1000", calls)
            self.assertEqual(served, 5)
