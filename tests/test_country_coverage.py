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
