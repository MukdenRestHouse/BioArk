"""Dependency-free time-series forecasting with rolling-origin backtests.

The gateway's virtual environment deliberately has no numpy/pandas, so every
routine here uses only the standard library. The module never fetches data and
never talks to a model: it turns an observed positive series into

* point forecasts from several small, transparent models,
* a rolling-origin backtest that compares each model with the naive
  (random-walk) baseline at the requested horizon,
* a volatility-based interval that is calibrated against the backtest, and
* descriptive statistics of the recent series.

The naive baseline is the default answer. A model replaces it only when the
backtest shows a real improvement, and the output always says which happened.
"""

from __future__ import annotations

import math
from statistics import NormalDist, fmean
from typing import Any, Callable, Sequence

EWMA_LAMBDA = 0.94
MAX_BACKTEST_ORIGINS = 250
MIN_SKILL_TO_REPLACE_NAIVE = 0.05
MIN_INDEPENDENT_WINDOWS = 20
MIN_CALIBRATION_SCORES = 20
QUANTILE_LEVELS = (0.05, 0.10, 0.25, 0.50, 0.75, 0.90, 0.95)
MODEL_LABELS = {
    "naive": "随机游走基准（维持现值）",
    "drift": "历史漂移（近一段平均涨跌速度外推）",
    "ar1": "AR(1) 收益率自回归",
    "holt_damped": "Holt 阻尼趋势",
    "ma_reversion": "向 60 期均线回归",
}
_NORMAL = NormalDist()


def _naive(history: Sequence[float], horizon: int) -> float:
    return history[-1]


def _drift(history: Sequence[float], horizon: int) -> float:
    window = min(250, len(history) - 1)
    if window < 1:
        return history[-1]
    slope = (history[-1] - history[-1 - window]) / window
    return history[-1] + horizon * slope


def _ar1(history: Sequence[float], horizon: int) -> float:
    window = min(250, len(history) - 1)
    if window < 10:
        return history[-1]
    tail = history[-window - 1 :]
    returns = [tail[i + 1] - tail[i] for i in range(window)]
    mean = fmean(returns)
    centered = [value - mean for value in returns]
    variance = sum(value * value for value in centered[:-1])
    if variance <= 0:
        return history[-1] + horizon * mean
    phi = sum(centered[i + 1] * centered[i] for i in range(window - 1)) / variance
    phi = max(-0.9, min(0.9, phi))
    if abs(phi) < 1e-12:
        carry = 0.0
    else:
        carry = centered[-1] * phi * (1 - phi**horizon) / (1 - phi)
    return history[-1] + horizon * mean + carry


def _holt_damped(history: Sequence[float], horizon: int) -> float:
    tail = history[-min(250, len(history)) :]
    if len(tail) < 3:
        return history[-1]
    alpha, beta, phi = 0.2, 0.05, 0.95
    level = tail[0]
    trend = tail[1] - tail[0]
    for value in tail[1:]:
        previous_level = level
        level = alpha * value + (1 - alpha) * (previous_level + phi * trend)
        trend = beta * (level - previous_level) + (1 - beta) * phi * trend
    return level + trend * phi * (1 - phi**horizon) / (1 - phi)


def _ma_reversion(history: Sequence[float], horizon: int) -> float:
    window = min(60, len(history))
    average = fmean(history[-window:])
    return history[-1] + (average - history[-1]) * (1 - 0.5 ** (horizon / 60))


MODELS: dict[str, Callable[[Sequence[float], int], float]] = {
    "naive": _naive,
    "drift": _drift,
    "ar1": _ar1,
    "holt_damped": _holt_damped,
    "ma_reversion": _ma_reversion,
}


def _ewma_volatility(log_values: Sequence[float]) -> list[float]:
    """Per-step EWMA volatility aligned with ``log_values`` (index 0 is seeded)."""
    returns = [log_values[i + 1] - log_values[i] for i in range(len(log_values) - 1)]
    seed_window = returns[: min(20, len(returns))]
    variance = fmean(value * value for value in seed_window) if seed_window else 0.0
    series = [math.sqrt(variance)]
    for value in returns:
        variance = EWMA_LAMBDA * variance + (1 - EWMA_LAMBDA) * value * value
        series.append(math.sqrt(variance))
    return series


def _quantile(sorted_values: Sequence[float], level: float) -> float:
    if not sorted_values:
        raise ValueError("quantile requires at least one value")
    position = level * (len(sorted_values) - 1)
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return sorted_values[lower]
    weight = position - lower
    return sorted_values[lower] * (1 - weight) + sorted_values[upper] * weight


def _round(value: float | None, digits: int = 4) -> float | None:
    if value is None or not math.isfinite(value):
        return None
    return round(value, digits)


def _pct(value: float | None, digits: int = 2) -> float | None:
    return _round(None if value is None else value * 100, digits)


def _rsi(values: Sequence[float], period: int = 14) -> float | None:
    if len(values) <= period:
        return None
    changes = [values[i + 1] - values[i] for i in range(len(values) - 1)]
    gain = fmean(max(change, 0.0) for change in changes[:period])
    loss = fmean(max(-change, 0.0) for change in changes[:period])
    for change in changes[period:]:
        gain = (gain * (period - 1) + max(change, 0.0)) / period
        loss = (loss * (period - 1) + max(-change, 0.0)) / period
    if loss == 0:
        return 100.0
    return 100 - 100 / (1 + gain / loss)


def describe_series(
    values: Sequence[float], periods_per_year: int | None = 252
) -> dict[str, Any]:
    """Descriptive statistics of the most recent part of a positive series."""
    last = values[-1]
    stats: dict[str, Any] = {}
    changes = {}
    for span in (5, 20, 60, 120, 250):
        if len(values) > span:
            changes[str(span)] = _pct(last / values[-1 - span] - 1)
    stats["change_pct_by_periods"] = changes
    averages = {}
    for span in (20, 60, 120, 250):
        if len(values) >= span:
            averages[str(span)] = _round(fmean(values[-span:]))
    stats["moving_averages"] = averages
    log_values = [math.log(value) for value in values]
    returns = [log_values[i + 1] - log_values[i] for i in range(len(log_values) - 1)]
    scale = math.sqrt(periods_per_year) if periods_per_year else 1.0
    volatility = {}
    for span in (20, 60):
        if len(returns) >= span:
            window = returns[-span:]
            mean = fmean(window)
            volatility[str(span)] = _pct(
                math.sqrt(sum((value - mean) ** 2 for value in window) / (span - 1)) * scale
            )
    stats["volatility_pct" + ("_annualized" if periods_per_year else "_per_period")] = volatility
    stats["rsi_14"] = _round(_rsi(values), 1)
    window = values[-min(250, len(values)) :]
    high, low = max(window), min(window)
    stats["range_window_periods"] = len(window)
    stats["range_high"] = _round(high)
    stats["range_low"] = _round(low)
    stats["pct_below_range_high"] = _pct(last / high - 1)
    stats["pct_above_range_low"] = _pct(last / low - 1)
    peak = window[0]
    drawdown = 0.0
    for value in window:
        peak = max(peak, value)
        drawdown = min(drawdown, value / peak - 1)
    stats["max_drawdown_pct"] = _pct(drawdown)
    ma20 = fmean(values[-20:]) if len(values) >= 20 else None
    ma60 = fmean(values[-60:]) if len(values) >= 60 else None
    if ma20 is None or ma60 is None:
        stats["trend_state"] = "数据不足"
    elif last > ma20 > ma60:
        stats["trend_state"] = "上行（现值 > 20 期均线 > 60 期均线）"
    elif last < ma20 < ma60:
        stats["trend_state"] = "下行（现值 < 20 期均线 < 60 期均线）"
    else:
        stats["trend_state"] = "震荡（现值与均线排列无一致方向）"
    return stats


def forecast_series(
    values: Sequence[float],
    horizon: int,
    *,
    dates: Sequence[str] | None = None,
    min_history: int = 120,
    periods_per_year: int | None = 252,
) -> dict[str, Any]:
    """Forecast ``horizon`` steps ahead and report how well that works in backtest.

    ``values`` must be ordered oldest to newest. Non-positive or non-finite
    observations are rejected because the models work on log values.
    """
    if not isinstance(horizon, int) or isinstance(horizon, bool) or horizon < 1:
        raise ValueError("horizon must be a positive integer")
    if isinstance(values, (str, bytes)) or not isinstance(values, Sequence):
        raise ValueError("values must be a sequence of numbers")
    cleaned: list[float] = []
    for value in values:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("values must contain only numbers")
        number = float(value)
        if not math.isfinite(number) or number <= 0:
            raise ValueError("values must be positive and finite")
        cleaned.append(number)
    if dates is not None and len(dates) != len(cleaned):
        raise ValueError("dates must have the same length as values")

    count = len(cleaned)
    min_train = max(min(60, min_history), min(250, count // 2))
    available_origins = count - horizon - (min_train - 1)
    if count < min_history or available_origins < 8:
        return {
            "status": "insufficient_history",
            "observations": count,
            "horizon": horizon,
            "required_observations": max(min_history, min_train + horizon + 8),
            "message": (
                "历史数据不足以在该预测期限上做滚动回测，未生成预测。"
                "可缩短预测期限或提供更长的历史序列。"
            ),
        }

    log_values = [math.log(value) for value in cleaned]
    volatility = _ewma_volatility(log_values)
    step = max(1, horizon // 4)
    while available_origins / step > MAX_BACKTEST_ORIGINS:
        step += 1
    origins = list(range(min_train - 1, count - horizon, step))

    errors: dict[str, list[float]] = {name: [] for name in MODELS}
    relative_errors: dict[str, list[float]] = {name: [] for name in MODELS}
    direction_hits: dict[str, list[int]] = {name: [] for name in MODELS}
    standardized: dict[str, list[float]] = {name: [] for name in MODELS}
    for origin in origins:
        history = log_values[: origin + 1]
        actual = log_values[origin + horizon]
        scale = volatility[origin] * math.sqrt(horizon)
        for name, model in MODELS.items():
            predicted = model(history, horizon)
            error = actual - predicted
            errors[name].append(error)
            relative_errors[name].append(abs(math.exp(predicted - actual) - 1))
            if scale > 0:
                standardized[name].append(error / scale)
            predicted_move = predicted - history[-1]
            actual_move = actual - history[-1]
            if abs(predicted_move) > 1e-12 and abs(actual_move) > 1e-12:
                direction_hits[name].append(int((predicted_move > 0) == (actual_move > 0)))

    naive_mae = fmean(abs(error) for error in errors["naive"])
    model_rows = []
    skills: dict[str, float] = {}
    for name, model in MODELS.items():
        mae = fmean(abs(error) for error in errors[name])
        skill = 0.0 if name == "naive" or naive_mae <= 0 else 1 - mae / naive_mae
        skills[name] = skill
        point = math.exp(model(log_values, horizon))
        hits = direction_hits[name]
        model_rows.append(
            {
                "model": name,
                "label": MODEL_LABELS[name],
                "forecast": _round(point),
                "change_pct": _pct(point / cleaned[-1] - 1),
                "backtest_mape_pct": _pct(fmean(relative_errors[name])),
                "backtest_direction_hit_pct": _pct(fmean(hits)) if len(hits) >= 5 else None,
                "skill_vs_naive_pct": None if name == "naive" else _pct(skill),
            }
        )

    # Backtest windows overlap, so the number of non-overlapping windows is what
    # limits how much the comparison can be trusted.
    independent_windows = max(1, (origins[-1] - origins[0]) // horizon + 1)
    enough_windows = independent_windows >= MIN_INDEPENDENT_WINDOWS
    best_name = max((name for name in MODELS if name != "naive"), key=lambda name: skills[name])
    beats_naive = skills[best_name] >= MIN_SKILL_TO_REPLACE_NAIVE and enough_windows
    selected = best_name if beats_naive else "naive"
    if beats_naive:
        selection_note = (
            f"回测中 {MODEL_LABELS[best_name]} 的平均绝对误差比随机游走基准低 "
            f"{skills[best_name] * 100:.1f}%（约 {independent_windows} 个互不重叠的窗口），"
            "因此以它作为中枢预测。这一优势来自历史样本，未必在未来持续。"
        )
    elif skills[best_name] >= MIN_SKILL_TO_REPLACE_NAIVE:
        selection_note = (
            f"{MODEL_LABELS[best_name]} 在回测中的误差比随机游走基准低 "
            f"{skills[best_name] * 100:.1f}%，但该期限下互不重叠的回测窗口只有约 "
            f"{independent_windows} 个（少于 {MIN_INDEPENDENT_WINDOWS} 个），不足以确认这不是偶然。"
            "因此中枢预测取现值，不给出方向判断；区间反映的是波动幅度。"
        )
    else:
        selection_note = (
            "回测中没有模型稳定跑赢随机游走基准（最佳模型的误差改善为 "
            f"{skills[best_name] * 100:.1f}%，低于 {MIN_SKILL_TO_REPLACE_NAIVE * 100:.0f}% 的门槛）。"
            "因此中枢预测取现值，不给出方向判断；区间反映的是波动幅度。"
        )

    center = MODELS[selected](log_values, horizon)
    z80 = _NORMAL.inv_cdf(0.90)
    scores = sorted(abs(value) for value in standardized[selected])
    if len(scores) >= MIN_CALIBRATION_SCORES:
        raw_coverage = sum(score <= z80 for score in scores) / len(scores)
        # With few independent windows the interval may be widened but never narrowed.
        floor = 0.8 if enough_windows else 1.0
        calibration = max(floor, min(2.5, _quantile(scores, 0.80) / z80))
    else:
        raw_coverage = None
        calibration = 1.0
    sigma = calibration * volatility[-1] * math.sqrt(horizon)
    if sigma <= 0:
        sigma = 1e-9
    quantiles = {
        f"p{round(level * 100):02d}": _round(math.exp(center + _NORMAL.inv_cdf(level) * sigma))
        for level in QUANTILE_LEVELS
    }
    last = cleaned[-1]
    probability_up = 1 - _NORMAL.cdf((log_values[-1] - center) / sigma)
    scenarios = [
        {
            "scenario": label,
            "quantile": key,
            "value": quantiles[key],
            "change_pct": _pct(quantiles[key] / last - 1),
        }
        for label, key in (("悲观", "p10"), ("基准", "p50"), ("乐观", "p90"))
    ]

    return {
        "status": "ok",
        "horizon": horizon,
        "observations": count,
        "first_date": dates[0] if dates else None,
        "last_date": dates[-1] if dates else None,
        "last_value": _round(last),
        "selected_model": selected,
        "selected_model_label": MODEL_LABELS[selected],
        "beats_naive": beats_naive,
        "selection_note": selection_note,
        "forecast": {
            "median": quantiles["p50"],
            "change_pct": _pct(quantiles["p50"] / last - 1),
            "probability_up_pct": _pct(probability_up, 1),
            "interval_80": [quantiles["p10"], quantiles["p90"]],
            "interval_90": [quantiles["p05"], quantiles["p95"]],
            "quantiles": quantiles,
            "scenarios": scenarios,
        },
        "models": model_rows,
        "backtest": {
            "method": "rolling_origin",
            "origins": len(origins),
            "origin_step": step,
            "independent_windows_approx": independent_windows,
            "interval_80_coverage_before_calibration_pct": _pct(raw_coverage, 1),
            "interval_calibration_factor": _round(calibration, 3),
        },
        "stats": describe_series(cleaned, periods_per_year),
        "method": (
            "对数序列上的五个透明模型（随机游走、漂移、AR(1)、Holt 阻尼趋势、均线回归）"
            "做滚动起点回测；只有显著跑赢随机游走的模型才替换基准。区间由 EWMA 波动率"
            "按期限放大，并用回测中的标准化误差校准到 80% 覆盖。"
        ),
        "limitations": [
            "这是统计情景，不是确定性预测；财报、政策、并购等事件不在模型内。",
            "回测窗口相互重叠，独立样本数远少于窗口数，误差指标偏乐观。",
            "区间假设收益近似对数正态，极端行情下尾部风险会被低估。",
        ],
    }
