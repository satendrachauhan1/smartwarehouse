"""Leakage-safe comparison of demand forecasting algorithms.

Every model is evaluated against the same chronological holdout for each SKU.
The feature is intentionally separate from the production forecasting pipeline.
"""

import numpy as np
import pandas as pd
from sklearn.ensemble import GradientBoostingRegressor, RandomForestRegressor
from sklearn.linear_model import LinearRegression
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score

from src.models.forecasting import chronological_split, prepare_forecast_data


def compare_forecast_models(source, frequency="daily", product_id=None):
    """Compare supported regressors on historical SKU holdouts.

    The model inputs are a sequential period index, matching the existing
    forecasting pipeline. No future covariates are used. Models are trained
    only on the first 80% of each SKU's periods and evaluated on the remainder.
    """
    if frequency not in {"daily", "weekly", "monthly"}:
        raise ValueError("frequency must be daily, weekly, or monthly")

    data = prepare_forecast_data(source, frequency)
    if product_id:
        data = data[data.product_id == str(product_id)]
    if data.empty:
        raise ValueError("No valid historical demand data for the selected SKU.")

    factories = {
        "Random Forest": lambda: RandomForestRegressor(
            n_estimators=16, max_depth=5, random_state=42, n_jobs=1
        ),
        "Linear Regression": LinearRegression,
        "Gradient Boosting": lambda: GradientBoostingRegressor(
            n_estimators=16, max_depth=2, learning_rate=0.05, random_state=42
        ),
    }
    actual_by_model = {name: [] for name in factories}
    prediction_by_model = {name: [] for name in factories}
    eligible_skus, excluded_skus = [], []

    for sku, group in data.groupby("product_id", sort=True):
        series = group.sort_values("period").set_index("period")["demand"]
        try:
            train, test = chronological_split(series)
        except ValueError:
            excluded_skus.append(str(sku))
            continue
        train_x = np.arange(len(train), dtype=float).reshape(-1, 1)
        test_x = np.arange(len(train), len(series), dtype=float).reshape(-1, 1)
        for name, factory in factories.items():
            model = factory()
            model.fit(train_x, train.to_numpy(dtype=float))
            predictions = np.maximum(0, model.predict(test_x))
            actual_by_model[name].extend(test.to_numpy(dtype=float).tolist())
            prediction_by_model[name].extend(predictions.astype(float).tolist())
        eligible_skus.append(str(sku))

    if not eligible_skus:
        raise ValueError("Insufficient historical data: each SKU needs at least five periods.")

    model_results = []
    for name in factories:
        actual = np.asarray(actual_by_model[name], dtype=float)
        predicted = np.asarray(prediction_by_model[name], dtype=float)
        model_results.append({
            "model": name,
            "mae": float(mean_absolute_error(actual, predicted)),
            "rmse": float(mean_squared_error(actual, predicted) ** 0.5),
            "r2": float(r2_score(actual, predicted)) if len(actual) > 1 and np.unique(actual).size > 1 else None,
            "evaluation_periods": int(len(actual)),
        })

    return {
        "frequency": frequency,
        "selection_metric": "Lowest MAE",
        "evaluation_method": "Per-SKU chronological 80/20 holdout; all algorithms use identical training and test periods.",
        "feature_basis": "Sequential historical period index only; no future information or external features.",
        "eligible_sku_count": len(eligible_skus),
        "eligible_skus": eligible_skus,
        "excluded_insufficient_history_skus": excluded_skus,
        "evaluation_periods": len(actual_by_model["Random Forest"]),
        "models": model_results,
        "recommended_model": min(model_results, key=lambda result: result["mae"])["model"],
    }
