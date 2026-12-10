"""Regression tests: day-over-day comparison must work without a populated database."""

import json
import tempfile
import unittest
from pathlib import Path

from appstore_top30 import export_static


def _write_snapshot(root: Path, store: str, country: str, chart: str, date: str, rows: list[dict]) -> None:
    rankings = root / "api" / "rankings"
    rankings.mkdir(parents=True, exist_ok=True)
    payload = {"date": date, "store": store, "country": country, "chart": chart, "rows": rows}
    (rankings / f"{store}_{country}_{chart}_{date}.json").write_text(
        json.dumps(payload), encoding="utf-8"
    )


def _row(app_id: str, rank: int) -> dict:
    return {
        "app_id": app_id,
        "name": f"App {app_id}",
        "developer": "Dev",
        "genre_id": "36",
        "genre_name": "总榜",
        "curr_rank": rank,
        "price_amount": 0.0,
        "price_currency": "USD",
        "rating": 4.5,
        "rating_count": 1000,
    }


class PublishedSnapshotIndexTest(unittest.TestCase):
    def test_finds_newest_earlier_date_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_snapshot(root, "app_store", "us", "grossing", "2026-12-05", [_row("1", 1)])
            _write_snapshot(root, "app_store", "us", "grossing", "2026-12-07", [_row("1", 1)])
            _write_snapshot(root, "app_store", "us", "grossing", "2026-12-09", [_row("1", 1)])

            index = export_static.build_export_index(root / "api" / "rankings")

            self.assertEqual(
                export_static.find_previous_export_date(index, "app_store", "2026-12-09"),
                "2026-12-07",
            )
            self.assertIsNone(
                export_static.find_previous_export_date(index, "app_store", "2026-12-05")
            )

    def test_rebuilds_comparable_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_snapshot(root, "app_store", "us", "grossing", "2026-12-08", [_row("1", 1), _row("2", 5)])

            index = export_static.build_export_index(root / "api" / "rankings")
            grouped = export_static.load_exported_day(index, "app_store", "2026-12-08")

            rows = grouped[("us", "grossing", "_overall")]
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0]["rank_no"], 1)
            self.assertEqual(rows[1]["app_id"], "2")
            self.assertEqual(rows[0]["currency"], "USD")


class QuantFactorsTest(unittest.TestCase):
    def test_unknown_history_is_null_not_fabricated(self):
        items = [{"app_id": "1", "curr_rank": 3, "status": "same"}]
        export_static.attach_quant_factors(items, {}, export_static.QUANT_WINDOW)

        self.assertIsNone(items[0]["std_dev"])
        self.assertIsNone(items[0]["sharpe_ratio"])
        self.assertIsNone(items[0]["avg_rank"])
        self.assertEqual(items[0]["quant_window_days"], 0)

    def test_statistics_come_from_the_series(self):
        items = [{"app_id": "1", "curr_rank": 2, "status": "same"}]
        series = {"1": [1, 2, 3, 4]}
        export_static.attach_quant_factors(items, series, export_static.QUANT_WINDOW)

        self.assertEqual(items[0]["avg_rank"], 2.5)
        self.assertGreater(items[0]["std_dev"], 0)
        self.assertIsNotNone(items[0]["sharpe_ratio"])
        self.assertEqual(items[0]["quant_window_days"], 4)

    def test_volatility_is_measured_not_hardcoded(self):
        items = [{"std_dev": 1.0}, {"std_dev": 3.0}, {"std_dev": None}]
        summary = export_static.build_quant_summary(items, {"rising_apps": [1], "stable_apps": [], "new_apps": []})

        self.assertEqual(summary["avg_volatility"], 2.0)
        self.assertEqual(summary["volatility_sample"], 2)

    def test_no_summary_when_nothing_measured(self):
        summary = export_static.build_quant_summary([{"std_dev": None}], {})
        self.assertIsNone(summary["avg_volatility"])


class AttributionWordingTest(unittest.TestCase):
    def test_counts_are_not_truncated_to_three(self):
        items = [{"app_id": str(i), "name": f"App {i}", "curr_rank": i, "rank_change": 1, "status": "up"} for i in range(1, 8)]
        attribution = export_static.build_rich_attribution(items, "2026-12-09", "us", "美国", "grossing")

        self.assertEqual(len(attribution["rising_apps"]), 3)
        self.assertIn("7 款排名上升", attribution["exec_summary"])

    def test_no_baseline_is_stated_honestly(self):
        items = [{"app_id": str(i), "name": f"App {i}", "curr_rank": i, "rank_change": None, "status": "new"} for i in range(1, 31)]
        attribution = export_static.build_rich_attribution(items, "2026-12-09", "us", "美国", "grossing")

        self.assertIn("缺少可比前一日的数据", attribution["exec_summary"])
        self.assertNotIn("头部维持稳定", attribution["exec_summary"])


if __name__ == "__main__":
    unittest.main()
