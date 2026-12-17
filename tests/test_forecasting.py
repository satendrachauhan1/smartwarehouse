import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.models.forecasting import prepare_forecast_data, chronological_split, forecast_demand
from api.app import app
from test_auth_support import login_as_admin


def demand_frame(periods=12):
    dates = pd.date_range("2025-01-01", periods=periods, freq="D")
    return pd.DataFrame([
        {"date": date, "product_id": sku, "customer_demand_observed": float(i + (0 if sku == "A" else 10)), "units_sold": i}
        for sku in ("A", "B") for i, date in enumerate(dates)
    ])


class ForecastModelTests(unittest.TestCase):
    def test_preparation_coerces_drops_invalid_and_aggregates(self):
        df = demand_frame(2)
        df = pd.concat([df, df.iloc[[0]], pd.DataFrame([{"date":"bad", "product_id":"", "customer_demand_observed":-1}])], ignore_index=True)
        prepared = prepare_forecast_data(df)
        self.assertEqual(len(prepared), 4)
        self.assertEqual(prepared.iloc[0].demand, 0)

    def test_split_is_chronological_and_excludes_test_from_train(self):
        series = pd.Series(range(10), index=pd.date_range("2025-01-01", periods=10))
        train, test = chronological_split(series)
        self.assertEqual(len(train), 8)
        self.assertLess(train.index.max(), test.index.min())
        self.assertEqual(test.iloc[0], 8)

    def test_daily_forecast_sku_selection_and_metrics(self):
        predictions, metrics, _ = forecast_demand(demand_frame(), "daily", 2, "A")
        self.assertEqual(len(predictions), 2)
        self.assertEqual({row["product_id"] for row in predictions}, {"A"})
        self.assertGreaterEqual(metrics["mae"], 0)
        self.assertGreaterEqual(metrics["rmse"], 0)
        self.assertEqual(metrics["evaluation_periods"], 3)

    def test_weekly_and_monthly_forecasts(self):
        source = demand_frame(400)
        weekly, _, _ = forecast_demand(source, "weekly", 2, "A")
        monthly, _, _ = forecast_demand(source, "monthly", 2, "A")
        self.assertEqual(len(weekly), 2)
        self.assertEqual(len(monthly), 2)

    def test_insufficient_sku_history_raises(self):
        with self.assertRaisesRegex(ValueError, "Insufficient historical data"):
            forecast_demand(demand_frame(4), "daily", 1)

    def test_metrics_and_conditional_r2_constant_holdout(self):
        # Flat demand makes every holdout target constant and R² undefined.
        source = demand_frame(8)
        source["customer_demand_observed"] = 5
        _, metrics, _ = forecast_demand(source[source.product_id == "A"], "daily", 1)
        self.assertEqual(metrics["mae"], 0)
        self.assertEqual(metrics["rmse"], 0)
        self.assertIsNone(metrics["r2"])


class ForecastApiTests(unittest.TestCase):
    def setUp(self):
        self.client = login_as_admin(app.test_client())

    @patch("api.app.load_inventory", return_value=None)
    @patch("api.app.load_historical_sales", return_value=demand_frame())
    def test_forecast_api_parameters_and_response(self, _sales, _inventory):
        response = self.client.get("/api/forecast?frequency=daily&horizon=2&product_id=A")
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(data["frequency"], "daily")
        self.assertEqual(data["horizon"], 2)
        self.assertTrue(all(x["product_id"] == "A" for x in data["predictions"]))

    @patch("api.app.load_inventory", return_value=None)
    @patch("api.app.load_historical_sales", return_value=demand_frame(56))
    def test_forecast_csv_export(self, _sales, _inventory):
        response = self.client.get("/api/forecast/export?frequency=weekly&horizon=1")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "text/csv")
        self.assertIn("predicted_demand", response.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()



