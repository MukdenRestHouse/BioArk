import os
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from resource_registry import price_archive


class PriceArchiveTests(unittest.TestCase):
    def setUp(self):
        self._temp = TemporaryDirectory()
        self._env = patch.dict(
            os.environ,
            {"GLOBALBRAIN_PRICE_ARCHIVE_DB": str(Path(self._temp.name) / "prices.db")},
        )
        self._env.start()

    def tearDown(self):
        self._env.stop()
        self._temp.cleanup()

    def _quote(
        self,
        price,
        pack="1 mg",
        vendor="TargetMol",
        region="美国/全球官网",
        currency="USD",
    ):
        return {
            "product": "抑菌水",
            "region": region,
            "grade": "科研试剂",
            "pack_size": pack,
            "price": price,
            "currency": currency,
            "vendor": vendor,
            "source_url": "https://www.targetmol.com/compound/example",
        }

    def test_pack_mg_parses_units(self):
        self.assertEqual(price_archive.pack_mg("10 mg"), 10.0)
        self.assertEqual(price_archive.pack_mg("1 g"), 1000.0)
        self.assertEqual(price_archive.pack_mg("2 kg"), 2_000_000.0)
        self.assertEqual(price_archive.pack_mg("500 MG"), 500.0)
        self.assertIsNone(price_archive.pack_mg("pack of 5"))
        self.assertIsNone(price_archive.pack_mg(None))

    def test_product_key_is_case_and_space_insensitive(self):
        self.assertEqual(
            price_archive.product_key("  Bacteriostatic  Water "),
            price_archive.product_key("bacteriostatic water"),
        )

    def test_same_day_quotes_are_deduplicated(self):
        quote = self._quote(32.0)
        day = datetime(2026, 12, 7, 9, tzinfo=timezone.utc)

        self.assertEqual(price_archive.record_quotes("抑菌水", [quote], day), 1)
        self.assertEqual(price_archive.record_quotes("抑菌水", [quote], day), 0)

        payload = price_archive.series("抑菌水")
        self.assertEqual(payload["observation_count"], 1)
        self.assertEqual(payload["observation_days"], 1)
        self.assertEqual(payload["latest_quote"]["price"], 32.0)
        self.assertEqual(payload["forecast_status"], "insufficient_history")

    def test_quote_range_normalises_to_per_milligram(self):
        quotes = [
            self._quote(32.0, pack="1 mg"),
            self._quote(48.0, pack="1 g"),
            self._quote(41.0, pack="500 mg"),
            self._quote(99.0, pack="10 mg", region="中国官网", currency="CNY"),
        ]
        spread = price_archive.quote_range(quotes)

        usd = spread["USD"]
        self.assertEqual(usd["quote_count"], 3)
        self.assertAlmostEqual(usd["per_mg_min"], 0.048)
        self.assertAlmostEqual(usd["per_mg_max"], 32.0)
        self.assertIn("1 g: 48.0", usd["pack_prices"])

        cny = spread["CNY"]
        self.assertEqual(cny["quote_count"], 1)
        self.assertAlmostEqual(cny["per_mg_min"], 9.9)

    def test_series_forecasts_once_enough_observation_days_exist(self):
        start = datetime(2026, 10, 1, 8, tzinfo=timezone.utc)
        for offset in range(36):
            price_archive.record_quotes(
                "抑菌水",
                [self._quote(30.0 + offset * 0.2)],
                start + timedelta(days=offset),
            )

        payload = price_archive.series("抑菌水", horizon=3)
        self.assertEqual(payload["forecast_status"], "ok")
        self.assertEqual(payload["observation_days"], 36)
        forecast = payload["forecast"]
        self.assertEqual(forecast["status"], "ok")
        self.assertEqual(forecast["horizon"], 3)
        self.assertGreater(forecast["forecast"]["median"], 0)

    def test_series_reports_required_days_below_threshold(self):
        start = datetime(2026, 10, 1, 8, tzinfo=timezone.utc)
        for offset in range(20):
            price_archive.record_quotes(
                "抑菌水",
                [self._quote(30.0 + offset * 0.2)],
                start + timedelta(days=offset),
            )

        payload = price_archive.series("抑菌水", horizon=3)
        self.assertEqual(payload["forecast_status"], "insufficient_history")
        self.assertEqual(
            payload["required_observation_days"],
            price_archive.MIN_FORECAST_OBSERVATIONS,
        )
        self.assertNotIn("forecast", payload)

    def test_empty_archive_reports_no_history(self):
        payload = price_archive.series("从未查过的产品")
        self.assertEqual(payload["forecast_status"], "no_history")
        self.assertEqual(payload["observation_count"], 0)


if __name__ == "__main__":
    unittest.main()
