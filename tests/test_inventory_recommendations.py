import sys
import unittest
from pathlib import Path
from unittest.mock import patch
import pandas as pd
import json

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from api.app import app
from test_auth_support import login_as_admin
from src.models.inventory_recommendations import recommend_inventory
from test_forecasting import demand_frame


class RecommendationRulesTests(unittest.TestCase):
    def setUp(self):
        self.predictions = [
            {"product_id":"LOW", "predicted_demand":4},
            {"product_id":"LOW", "predicted_demand":6},
            {"product_id":"OVER", "predicted_demand":3},
            {"product_id":"RISK", "predicted_demand":20},
        ]
        self.stock = pd.DataFrame([
            {"product_id":"LOW", "stock_available_at_start":20, "reorder_point_units":10, "supplier_lead_time_days":2},
            {"product_id":"OVER", "stock_available_at_start":50, "reorder_point_units":5},
            {"product_id":"RISK", "stock_available_at_start":2, "reorder_point_units":8},
        ])

    def test_reorder_shortage_overstock_and_priority(self):
        rows={r["product_id"]:r for r in recommend_inventory(self.predictions,self.stock)}
        self.assertEqual(rows["LOW"]["recommended_reorder_quantity"],0)
        self.assertTrue(rows["OVER"]["overstock"])
        self.assertEqual(rows["RISK"]["stockout_risk"],"High")
        self.assertEqual(rows["RISK"]["priority"],"Critical")
        self.assertEqual(rows["LOW"]["safety_stock_recommendation"],10)

    def test_missing_inventory_values_are_unknown(self):
        row=recommend_inventory([{"product_id":"A","predicted_demand":2}],None)[0]
        self.assertIsNone(row["available_stock"])
        self.assertIsNone(row["recommended_reorder_quantity"])
        self.assertEqual(row["stockout_risk"],"Unknown")

    def test_sku_filter(self):
        rows=recommend_inventory(self.predictions,self.stock,"risk")
        self.assertEqual([r["product_id"] for r in rows],["RISK"])


class RecommendationApiTests(unittest.TestCase):
    def setUp(self): self.client=login_as_admin(app.test_client())

    @patch("api.app.load_inventory", return_value=pd.DataFrame([{"product_id":"A","stock_available_at_start":0,"reorder_point_units":4,"supplier_lead_time_days":3}]))
    @patch("api.app.load_historical_sales", return_value=demand_frame())
    def test_api_filter_and_csv_export(self, _sales, _inventory):
        response=self.client.get("/api/inventory-recommendations?product_id=A&horizon=1")
        self.assertEqual(response.status_code,200)
        data=response.get_json()
        # Flask's strict JSON encoder must serialize the complete payload, and
        # numeric values must remain JSON numbers rather than quoted strings.
        parsed=json.loads(response.get_data(as_text=True), parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value)))
        self.assertIsInstance(parsed["recommendations"][0]["forecast_demand"], (int,float))
        self.assertEqual(len(data["recommendations"]),1)
        self.assertEqual(data["recommendations"][0]["product_id"],"A")
        export=self.client.get("/api/inventory-recommendations/export?product_id=A&horizon=1")
        self.assertEqual(export.status_code,200)
        self.assertIn("recommended_reorder_quantity",export.get_data(as_text=True))


if __name__ == "__main__": unittest.main()
