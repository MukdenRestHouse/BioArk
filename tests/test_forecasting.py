import math
import random
import unittest

from resource_registry import forecasting


def random_walk(count, seed=7, drift=0.0, volatility=0.02, start=100.0):
    generator = random.Random(seed)
    values = [start]
    for _ in range(count - 1):
        values.append(values[-1] * math.exp(drift + generator.gauss(0, volatility)))
    return values


class ForecastSeriesTests(unittest.TestCase):
    def test_random_walk_keeps_naive_baseline_and_says_so(self):
        result = forecasting.forecast_series(random_walk(900), 10)

        self.assertEqual(result["status"], "ok")
        self.assertGreaterEqual(result["backtest"]["independent_windows_approx"], 20)
        self.assertEqual(result["selected_model"], "naive")
        self.assertFalse(result["beats_naive"])
        self.assertIn("没有模型稳定跑赢", result["selection_note"])
        self.assertAlmostEqual(result["forecast"]["median"], result["last_value"], places=3)
        self.assertAlmostEqual(result["forecast"]["probability_up_pct"], 50.0, places=1)

    def test_quantiles_are_ordered_and_bracket_the_median(self):
        result = forecasting.forecast_series(random_walk(500, seed=3), 10)

        quantiles = result["forecast"]["quantiles"]
        ordered = [quantiles[key] for key in ("p05", "p10", "p25", "p50", "p75", "p90", "p95")]
        self.assertEqual(ordered, sorted(ordered))
        self.assertLess(ordered[0], result["forecast"]["median"])
        self.assertGreater(ordered[-1], result["forecast"]["median"])
        self.assertEqual(result["forecast"]["interval_80"], [quantiles["p10"], quantiles["p90"]])
        scenarios = {item["scenario"]: item for item in result["forecast"]["scenarios"]}
        self.assertLess(scenarios["悲观"]["change_pct"], scenarios["乐观"]["change_pct"])

    def test_longer_horizon_widens_the_interval(self):
        values = random_walk(700, seed=11)
        short = forecasting.forecast_series(values, 5)["forecast"]["interval_80"]
        long = forecasting.forecast_series(values, 60)["forecast"]["interval_80"]

        self.assertGreater(long[1] / long[0], short[1] / short[0])

    def test_strong_persistent_trend_can_replace_naive(self):
        generator = random.Random(1)
        values = [100.0]
        for _ in range(899):
            values.append(values[-1] * math.exp(0.004 + generator.gauss(0, 0.002)))

        result = forecasting.forecast_series(values, 10)

        self.assertTrue(result["beats_naive"])
        self.assertNotEqual(result["selected_model"], "naive")
        self.assertGreater(result["forecast"]["median"], result["last_value"])
        self.assertGreater(result["forecast"]["probability_up_pct"], 90)

    def test_few_independent_windows_never_replace_naive_or_narrow_the_interval(self):
        generator = random.Random(1)
        values = [100.0]
        for _ in range(599):
            values.append(values[-1] * math.exp(0.004 + generator.gauss(0, 0.002)))

        result = forecasting.forecast_series(values, 60)

        self.assertLess(result["backtest"]["independent_windows_approx"], 20)
        self.assertFalse(result["beats_naive"])
        self.assertEqual(result["selected_model"], "naive")
        self.assertIn("互不重叠的回测窗口只有", result["selection_note"])
        self.assertGreaterEqual(result["backtest"]["interval_calibration_factor"], 1.0)

    def test_every_model_reports_backtest_metrics(self):
        result = forecasting.forecast_series(random_walk(400, seed=5), 20)

        self.assertEqual(
            [row["model"] for row in result["models"]],
            ["naive", "drift", "ar1", "holt_damped", "ma_reversion"],
        )
        for row in result["models"]:
            self.assertGreater(row["backtest_mape_pct"], 0)
            self.assertGreater(row["forecast"], 0)
        self.assertIsNone(result["models"][0]["skill_vs_naive_pct"])
        self.assertGreaterEqual(result["backtest"]["origins"], 8)
        self.assertLessEqual(result["backtest"]["origins"], forecasting.MAX_BACKTEST_ORIGINS)

    def test_short_history_is_reported_not_forecast(self):
        result = forecasting.forecast_series(random_walk(80), 20)

        self.assertEqual(result["status"], "insufficient_history")
        self.assertNotIn("forecast", result)
        self.assertGreater(result["required_observations"], 80)

    def test_horizon_too_long_for_history_is_reported(self):
        result = forecasting.forecast_series(random_walk(200), 120)

        self.assertEqual(result["status"], "insufficient_history")

    def test_small_series_is_supported_with_lower_minimum(self):
        values = [50 + index * 1.5 + (index % 3) for index in range(40)]

        result = forecasting.forecast_series(values, 3, min_history=24, periods_per_year=None)

        self.assertEqual(result["status"], "ok")
        self.assertIn("volatility_pct_per_period", result["stats"])

    def test_dates_are_echoed_and_length_checked(self):
        values = random_walk(300)
        dates = [f"d{index}" for index in range(300)]

        result = forecasting.forecast_series(values, 5, dates=dates)

        self.assertEqual(result["first_date"], "d0")
        self.assertEqual(result["last_date"], "d299")
        with self.assertRaises(ValueError):
            forecasting.forecast_series(values, 5, dates=dates[:-1])

    def test_invalid_inputs_are_rejected(self):
        values = random_walk(300)
        for bad_horizon in (0, -1, 2.5, True):
            with self.assertRaises(ValueError):
                forecasting.forecast_series(values, bad_horizon)
        for bad_value in (0, -3.0, float("nan"), float("inf"), "12", None, True):
            with self.assertRaises(ValueError):
                forecasting.forecast_series([*values, bad_value], 5)
        with self.assertRaises(ValueError):
            forecasting.forecast_series("123456", 5)

    def test_constant_series_does_not_crash(self):
        result = forecasting.forecast_series([10.0] * 300, 10)

        self.assertEqual(result["status"], "ok")
        self.assertAlmostEqual(result["forecast"]["median"], 10.0, places=4)

    def test_describe_series_reports_trend_and_drawdown(self):
        rising = [100 + index for index in range(300)]
        stats = forecasting.describe_series(rising)

        self.assertTrue(stats["trend_state"].startswith("上行"))
        self.assertEqual(stats["max_drawdown_pct"], 0.0)
        self.assertEqual(stats["rsi_14"], 100.0)
        self.assertEqual(stats["pct_below_range_high"], 0.0)

        falling = list(reversed(rising))
        stats = forecasting.describe_series(falling)
        self.assertTrue(stats["trend_state"].startswith("下行"))
        self.assertLess(stats["max_drawdown_pct"], -30)


if __name__ == "__main__":
    unittest.main()
