import csv
import math
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta
from io import StringIO
from unittest.mock import patch

import forecast
import fetch_market_data


class ForecastTests(unittest.TestCase):
    def test_store_history_forecast_and_unchanged_baseline_backtest(self):
        start = date(2026, 1, 1)
        rates = [
            ((start + timedelta(days=i)).isoformat(), 10000 * math.exp(0.001 * i))
            for i in range(40)
        ]

        result = forecast.forecast_horizon(rates, {}, 1)

        self.assertEqual(result["status"], "experimental")
        self.assertEqual(result["model_source"], "store_history")
        self.assertEqual(result["direction"], "up")
        self.assertGreater(result["expected_rate"], rates[-1][1])
        self.assertEqual(result["backtest"]["samples"], 27)
        self.assertTrue(result["backtest"]["beats_unchanged"])

    def test_uses_market_beta_when_enough_aligned_history_exists(self):
        start = date(2026, 1, 1)
        market = []
        rates = []
        market_level = 10000.0
        rate_level = 12000.0
        for i in range(40):
            if i:
                market_return = 0.0005 + ((i % 5) - 2) * 0.0001
                market_level *= math.exp(market_return)
                rate_level *= math.exp(0.0002 + 1.5 * market_return)
            day = (start + timedelta(days=i)).isoformat()
            market.append((day, market_level))
            rates.append((day, rate_level))

        result = forecast.forecast_horizon(rates, forecast.log_returns(market), 5)

        self.assertEqual(result["model_source"], "store_and_market")
        self.assertGreaterEqual(result["market_pairs"], forecast.MIN_MARKET_PAIRS)
        self.assertLessEqual(result["range_80_low"], result["expected_rate"])
        self.assertGreaterEqual(result["range_80_high"], result["expected_rate"])

    def test_requires_minimum_store_history(self):
        rates = [(f"2026-01-{i:02d}", 10000 + i) for i in range(1, 10)]

        result = forecast.forecast_horizon(rates, {}, 5)

        self.assertEqual(result["status"], "collecting_history")
        self.assertEqual(result["history_days"], 9)

    def test_market_levels_convert_spot_to_inr_per_gram(self):
        rows = [{
            "fetched_at": "2026-01-01 10:00:00",
            "gold_usd_per_oz": "2400",
            "silver_usd_per_oz": "30",
            "usd_inr": "90",
        }]

        gold = forecast.market_levels(rows, "gold")[0][1]
        silver = forecast.market_levels(rows, "silver")[0][1]

        self.assertAlmostEqual(gold, 2400 * 90 / forecast.TROY_OUNCE_GRAMS * 22 / 24)
        self.assertAlmostEqual(silver, 30 * 90 / forecast.TROY_OUNCE_GRAMS)

    @patch("fetch_market_data.get_json")
    def test_market_snapshot_records_verified_sources(self, get_json):
        get_json.side_effect = [
            {"symbol": "XAU", "price": "2400", "updatedAt": "2026-01-01T00:00:00Z"},
            {"symbol": "XAG", "price": "30", "updatedAt": "2026-01-01T00:00:00Z"},
            {
                "result": "success",
                "rates": {"INR": 90},
                "time_last_update_utc": "Thu, 01 Jan 2026 00:00:00 +0000",
            },
        ]

        snapshot = fetch_market_data.fetch_snapshot()

        self.assertEqual(snapshot["gold_usd_per_oz"], 2400)
        self.assertEqual(snapshot["silver_usd_per_oz"], 30)
        self.assertEqual(snapshot["usd_inr"], 90)
        self.assertEqual(get_json.call_count, 3)

    def test_market_collector_creates_history_on_first_run(self):
        snapshot = {
            "fetched_at": "2026-01-01 10:00:00",
            "gold_usd_per_oz": 2400.0,
            "gold_updated_at": "2026-01-01T00:00:00Z",
            "silver_usd_per_oz": 30.0,
            "silver_updated_at": "2026-01-01T00:00:00Z",
            "usd_inr": 90.0,
            "fx_updated_at": "Thu, 01 Jan 2026 00:00:00 +0000",
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            path = os.path.join(temp_dir, "market_history.csv")
            with patch.object(fetch_market_data.stores, "MARKET_HISTORY_PATH", path), \
                    patch.object(fetch_market_data, "fetch_snapshot", return_value=snapshot), \
                    redirect_stdout(StringIO()):
                fetch_market_data.main()

            with open(path, newline="", encoding="utf-8") as f:
                rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 1)
        self.assertEqual(float(rows[0]["usd_inr"]), 90.0)

    def test_forecast_payload_is_overall_consensus_not_per_store(self):
        today = datetime.now(forecast.IST).date()
        start = today - timedelta(days=34)
        rates_a = [((start + timedelta(days=i)).isoformat(), 10000 + i) for i in range(35)]
        rates_b = [((start + timedelta(days=i)).isoformat(), 11000 + i) for i in range(35)]
        store_a = {"key": "sample-a", "label": "Sample A"}
        store_b = {"key": "sample-b", "label": "Sample B"}

        result = forecast.forecast_metal(
            [(store_a, {}, rates_a), (store_b, {}, rates_b)], [], "gold"
        )

        self.assertEqual(result["market_context"]["status"], "collecting")
        self.assertEqual(result["stores_included"], 2)
        self.assertEqual(result["current_rate"], 10534.0)
        self.assertNotIn("stores", result)
        self.assertEqual(result["horizons"]["1"]["status"], "experimental")
        self.assertEqual(result["horizons"]["5"]["horizon_days"], 5)

    def test_withholds_forecast_when_store_history_is_stale(self):
        today = datetime.now(forecast.IST).date()
        start = today - timedelta(days=34)
        rates = [
            ((start + timedelta(days=i)).isoformat(), 10000 + i)
            for i in range(31)
        ]
        store = {"key": "sample-store", "label": "Sample Store"}

        result = forecast.forecast_metal([(store, {}, rates)], [], "gold")

        self.assertEqual(result["status"], "stale_history")
        self.assertEqual(result["horizons"]["1"]["status"], "stale_history")
        self.assertEqual(result["horizons"]["5"]["status"], "stale_history")


if __name__ == "__main__":
    unittest.main()
