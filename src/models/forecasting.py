"""Leakage-safe SKU demand forecasting from historical business-date records."""
import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestRegressor
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score


def prepare_forecast_data(source, frequency="daily"):
    df = source.copy()
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    df["customer_demand_observed"] = pd.to_numeric(df["customer_demand_observed"], errors="coerce")
    df["product_id"] = df["product_id"].astype("string").str.strip()
    df = df.dropna(subset=["date", "customer_demand_observed", "product_id"])
    df = df[(df.customer_demand_observed >= 0) & df.product_id.ne("")].copy()
    if frequency == "weekly":
        df["period"] = df.date.dt.to_period("W-SUN").dt.start_time
    elif frequency == "monthly":
        df["period"] = df.date.dt.to_period("M").dt.start_time
    else:
        frequency = "daily"
        df["period"] = df.date.dt.normalize()
    return df.groupby(["product_id", "period"], as_index=False).customer_demand_observed.sum().rename(columns={"customer_demand_observed":"demand"}).sort_values(["product_id","period"])


def chronological_split(series, minimum=5):
    if len(series) < minimum:
        raise ValueError(f"At least {minimum} periods are required; got {len(series)}.")
    split = max(1, int(len(series) * .8))
    split = min(split, len(series)-1)
    return series.iloc[:split], series.iloc[split:]


def forecast_demand(source, frequency="daily", horizon=14, product_id=None):
    if frequency not in {"daily", "weekly", "monthly"}:
        raise ValueError("frequency must be daily, weekly, or monthly")
    horizon = int(horizon)
    if not 1 <= horizon <= 90:
        raise ValueError("horizon must be between 1 and 90")
    data = prepare_forecast_data(source, frequency)
    if product_id:
        data = data[data.product_id == product_id]
    if data.empty:
        raise ValueError("No valid historical demand data for the selected SKU.")
    outputs, evaluations = [], []
    for sku, group in data.groupby("product_id"):
        group = group.sort_values("period").set_index("period")["demand"]
        try:
            train, test = chronological_split(group)
        except ValueError:
            continue
        # Sequential index only; no calendar/future covariates. Evaluation fits on past rows only.
        # A compact deterministic forest keeps the all-SKU dashboard request
        # responsive while retaining the same chronological evaluation method.
        model = RandomForestRegressor(n_estimators=16, max_depth=5, random_state=42)
        model.fit(np.arange(len(train)).reshape(-1,1), train.values)
        actual_pred = np.maximum(0, model.predict(np.arange(len(train),len(group)).reshape(-1,1)))
        evaluations.extend(zip(test.values, actual_pred))
        # Refit using all available history only after holdout evaluation.
        final_model = RandomForestRegressor(n_estimators=16, max_depth=5, random_state=42)
        final_model.fit(np.arange(len(group)).reshape(-1,1), group.values)
        future_x = np.arange(len(group),len(group)+horizon).reshape(-1,1)
        future_values = np.maximum(0, final_model.predict(future_x))
        offset = {"daily":"D","weekly":"W","monthly":"MS"}[frequency]
        dates = pd.date_range(group.index[-1] + pd.tseries.frequencies.to_offset(offset), periods=horizon, freq=offset)
        for date, value in zip(dates, future_values):
            outputs.append({"product_id":str(sku),"date":date.strftime("%Y-%m-%d"),"predicted_demand":round(float(value),2)})
    if not outputs:
        raise ValueError("Insufficient historical data: each SKU needs at least five periods.")
    y, pred = zip(*evaluations)
    metrics = {"mae":float(mean_absolute_error(y,pred)),"rmse":float(mean_squared_error(y,pred)**.5),"r2":float(r2_score(y,pred)) if len(y)>1 and len(set(y))>1 else None,"evaluation_periods":len(y)}
    return outputs, metrics, data
