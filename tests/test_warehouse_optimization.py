import sys, unittest
from pathlib import Path
from unittest.mock import patch
import pandas as pd
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from src.models.warehouse_optimization import analyze_warehouse
from api.app import app
from test_auth_support import login_as_admin

class WarehouseRulesTests(unittest.TestCase):
    def setUp(self):
        self.sales=pd.DataFrame([
            {"date":f"2026-01-{day:02d}","product_id":sku,"customer_demand_observed":qty}
            for day in range(1,9) for sku,qty in (("FAST",10),("SLOW",1))
        ])
    def test_storage_guidance_uses_fast_and_slow_observed_demand(self):
        result=analyze_warehouse(self.sales,None)
        by_sku={x["product_id"]:x for x in result["products"]}
        self.assertEqual(by_sku["FAST"]["velocity_class"],"Fast-moving")
        self.assertEqual(by_sku["SLOW"]["velocity_class"],"Slow-moving")
        self.assertFalse(result["data_availability"]["storage_locations"])
    def test_route_capacity_and_congestion_unavailable_without_layout_data(self):
        result=analyze_warehouse(self.sales,None)
        self.assertFalse(result["route"]["available"])
        self.assertIsNone(result["route"]["existing_distance"])
        self.assertFalse(result["capacity"]["available"])
        self.assertFalse(result["congestion"]["available"])
    def test_missing_locations_never_invent_placement_or_distance(self):
        result=analyze_warehouse(self.sales,pd.DataFrame([{"product_id":"FAST","stock_available_at_start":5}]))
        fast=next(x for x in result["products"] if x["product_id"]=="FAST")
        self.assertIsNone(result["route"]["proposed_distance"])
        self.assertIn("exact storage location unavailable",fast["placement_basis"])
    def test_invalid_capacity_fields_are_not_used(self):
        inventory=pd.DataFrame([{"product_id":"FAST","capacity":-2,"location":"A"}])
        result=analyze_warehouse(self.sales,inventory)
        self.assertFalse(result["data_availability"]["capacity"])

class WarehouseApiTests(unittest.TestCase):
    def setUp(self): self.client=login_as_admin(app.test_client())
    @patch("api.app.load_inventory",return_value=None)
    @patch("api.app.load_historical_sales",return_value=pd.DataFrame([{"date":f"2026-01-{d:02d}","product_id":"SKU-A","units_sold":1,"customer_demand_observed":d} for d in range(1,9)]))
    def test_api_filters_and_export(self,_sales,_inventory):
        response=self.client.get("/api/warehouse-optimization?product_id=SKU-A&start_date=2026-01-01&end_date=2026-01-08")
        self.assertEqual(response.status_code,200)
        self.assertEqual(len(response.get_json()["products"]),1)
        export=self.client.get("/api/warehouse-optimization/export?product_id=SKU-A")
        self.assertEqual(export.status_code,200)
        self.assertIn("velocity_class",export.get_data(as_text=True))

if __name__=="__main__": unittest.main()
