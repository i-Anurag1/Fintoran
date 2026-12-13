"""Walk-forward cross-validated spending forecasting (Naive, MA, WMA, Holt Exponential Smoothing)."""
from __future__ import annotations

import numpy as np
import pandas as pd

from analytics.financial import _expense_mask, frame


def _series(transactions) -> pd.Series:
    df = frame(transactions)
    if df.empty:
        return pd.Series(dtype=float)
    e = df[_expense_mask(df)].copy()
    if e.empty:
        return pd.Series(dtype=float)
    e["period"] = e.date.dt.to_period("M").astype(str)
    return e.groupby("period").amount.apply(lambda s: float(s.abs().sum())).sort_index()


def _predict_naive(vals: list[float]) -> float:
    return float(vals[-1]) if vals else 0.0


def _predict_ma(vals: list[float], window: int = 3) -> float:
    if not vals:
        return 0.0
    sub = vals[-window:]
    return float(sum(sub) / len(sub))


def _predict_wma(vals: list[float], window: int = 3) -> float:
    if not vals:
        return 0.0
    sub = vals[-window:]
    weights = list(range(1, len(sub) + 1))
    return float(sum(v * w for v, w in zip(sub, weights)) / sum(weights))


def _predict_holt(vals: list[float], alpha: float = 0.45, beta: float = 0.2) -> float:
    """Double exponential smoothing (Holt's linear trend) clipped to non-negative spending."""
    if not vals:
        return 0.0
    if len(vals) == 1:
        return float(vals[0])
    level = float(vals[0])
    trend = float(vals[1] - vals[0])
    for v in vals[1:]:
        prev_level = level
        level = alpha * float(v) + (1.0 - alpha) * (level + trend)
        trend = beta * (level - prev_level) + (1.0 - beta) * trend
    return float(max(0.0, level + trend))


def naive(transactions) -> float:
    return _predict_naive(_series(transactions).tolist())


def moving_average(transactions, window: int = 3) -> float:
    return _predict_ma(_series(transactions).tolist(), window=window)


def weighted_moving_average(transactions, window: int = 3) -> float:
    return _predict_wma(_series(transactions).tolist(), window=window)


def holt_exponential_smoothing(transactions) -> float:
    return _predict_holt(_series(transactions).tolist())


def compare(transactions) -> dict:
    s = _series(transactions)
    vals = [float(x) for x in s.tolist()]
    models = {
        "naive": round(_predict_naive(vals), 2),
        "moving_average": round(_predict_ma(vals), 2),
        "weighted_moving_average": round(_predict_wma(vals), 2),
        "holt_smoothing": round(_predict_holt(vals), 2),
    }

    if len(vals) < 4:
        return {
            "models": models,
            "selected": "moving_average" if len(vals) > 1 else "naive",
            "holdout_evaluated": False,
            "walk_forward_folds": 0,
            "limitation": "At least four monthly observations are needed for walk-forward evaluation.",
        }

    # Walk-forward expanding-window backtest starting after first 3 observations
    predictors = {
        "naive": _predict_naive,
        "moving_average": _predict_ma,
        "weighted_moving_average": _predict_wma,
        "holt_smoothing": _predict_holt,
    }
    abs_errors: dict[str, list[float]] = {k: [] for k in predictors}
    pct_errors: dict[str, list[float]] = {k: [] for k in predictors}

    for split in range(3, len(vals)):
        train = vals[:split]
        actual = vals[split]
        for name, fn in predictors.items():
            pred = fn(train)
            err = abs(pred - actual)
            abs_errors[name].append(err)
            if actual > 0:
                pct_errors[name].append((err / actual) * 100.0)

    mae = {k: round(float(np.mean(v)), 2) for k, v in abs_errors.items()}
    mape = {k: round(float(np.mean(v)), 2) if v else 0.0 for k, v in pct_errors.items()}
    selected = min(mae, key=mae.get)
    best_pred = models[selected]
    std_err = float(np.std(abs_errors[selected], ddof=0)) if abs_errors[selected] else 0.0
    margin = max(mae[selected], 1.28 * std_err)

    return {
        "models": models,
        "selected": selected,
        "selected_forecast": best_pred,
        "interval_low": round(max(0.0, best_pred - margin), 2),
        "interval_high": round(best_pred + margin, 2),
        "holdout_evaluated": True,
        "walk_forward_folds": len(vals) - 3,
        "holdout_actual": vals[-1],
        "holdout_errors": {k: round(v[-1], 2) for k, v in abs_errors.items()},
        "mae": mae,
        "mape": mape,
        "limitation": "Walk-forward empirical error band reflects historical variance, not a statistical guarantee.",
    }
