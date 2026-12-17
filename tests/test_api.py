
import unittest
import sys
from pathlib import Path
from unittest.mock import patch

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from api.app import app
from test_auth_support import login_as_admin


class InventoryAPITest(unittest.TestCase):

    def setUp(self):
        self.client = login_as_admin(app.test_client())

    def test_home(self):
        response = self.client.get("/", follow_redirects=True)
        self.assertEqual(response.status_code, 200)

    def test_inventory_summary(self):
        response = self.client.get("/api/summary")
        self.assertEqual(response.status_code, 200)

        data = response.get_json()
        self.assertIn("total_records", data)
        self.assertIn("high_risk", data)

    def test_inventory(self):
        response = self.client.get("/api/inventory")
        self.assertEqual(response.status_code, 200)

        data = response.get_json()
        self.assertIn("total_records", data)
        self.assertIn("records", data)
        self.assertEqual(data["total_records"], len(data["records"]))

    @patch("api.app.load_inventory")
    def test_inventory_filters(self, load_inventory):
        load_inventory.return_value = pd.DataFrame([
            {
                "product_id": "PHONE-001",
                "store_id": "North",
                "inventory_status": "High Risk"
            },
            {
                "product_id": "PHONE-002",
                "store_id": "South",
                "inventory_status": "Healthy"
            },
            {
                "product_id": "LAPTOP-001",
                "store_id": "North",
                "inventory_status": "High Risk"
            }
        ])

        response = self.client.get(
            "/api/inventory?product_id=phone&store_id=north&status=High%20Risk"
        )

        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(data["total_records"], 1)
        self.assertEqual(data["records"][0]["product_id"], "PHONE-001")

    @patch("api.app.load_inventory")
    def test_inventory_date_filters_include_end_date(self, load_inventory):
        load_inventory.return_value = pd.DataFrame([
            {"product_id": "BEFORE", "date": "2026-03-09 23:59:59"},
            {"product_id": "START", "date": "2026-03-10 00:00:00"},
            {"product_id": "END", "date": "2026-03-11 23:59:59"},
            {"product_id": "AFTER", "date": "2026-03-12 00:00:00"}
        ])

        response = self.client.get(
            "/api/inventory?start_date=2026-03-10&end_date=2026-03-11"
        )

        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(data["total_records"], 2)
        self.assertEqual(
            {record["product_id"] for record in data["records"]},
            {"START", "END"}
        )

    @patch("api.app.load_inventory")
    def test_export_filtered_inventory(self, load_inventory):
        load_inventory.return_value = pd.DataFrame([
            {"product_id": "PHONE-001", "store_id": "North"},
            {"product_id": "PHONE-002", "store_id": "South"}
        ])

        response = self.client.get("/api/export?store_id=north")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "text/csv")
        self.assertIn(
            "attachment; filename=smartware_inventory_report.csv",
            response.headers["Content-Disposition"]
        )
        self.assertIn("PHONE-001", response.get_data(as_text=True))
        self.assertNotIn("PHONE-002", response.get_data(as_text=True))

    def test_high_risk(self):
        response = self.client.get("/api/high-risk")
        self.assertEqual(response.status_code, 200)

    @patch("api.app.load_historical_sales")
    def test_historical_aggregation_filtering_and_quality(self, load):
        load.return_value = pd.DataFrame([
            {"date":"2026-01-01", "product_id":"A", "units_sold":2, "customer_demand_observed":3},
            {"date":"2026-01-02", "product_id":"B", "units_sold":1, "customer_demand_observed":4},
            {"date":"2026-01-02", "product_id":"B", "units_sold":1, "customer_demand_observed":4},
            {"date":"bad", "product_id":"C", "units_sold":1, "customer_demand_observed":2},
        ])
        response = self.client.get("/api/historical-demand?start_date=2026-01-02&end_date=2026-01-02")
        self.assertEqual(response.status_code, 200)
        data=response.get_json()
        self.assertEqual(data["aggregations"]["daily"]["values"], [4])
        self.assertEqual(data["quality"]["invalid_records_excluded"], 1)
        self.assertEqual(data["quality"]["duplicate_records_excluded"], 1)
        self.assertEqual(data["products"][0]["product_id"], "B")

    @patch("api.app.load_historical_sales")
    def test_historical_export_and_bad_date(self, load):
        load.return_value = pd.DataFrame([{"date":"2026-01-01", "product_id":"A", "units_sold":2, "customer_demand_observed":3}])
        response=self.client.get("/api/historical-demand/export?start_date=2026-01-01")
        self.assertEqual(response.status_code, 200)
        self.assertIn("customer_demand_observed", response.get_data(as_text=True))
        self.assertEqual(self.client.get("/api/historical-demand?start_date=bad").status_code, 400)


if __name__ == "__main__":
    unittest.main()
