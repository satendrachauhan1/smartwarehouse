import json,sys,unittest
from pathlib import Path
from unittest.mock import patch
import pandas as pd
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from src.models.benchmark_history import benchmark_history,pct_change
from api.app import app
from test_auth_support import login_as_admin

def sales():
    rows=[]
    for date,sku,sold,demand in [("2026-01-01","A",2,3),("2026-01-02","A",4,5),("2026-01-03","B",1,2),("2026-01-04","A",6,7),("2026-01-05","B",3,4),("2026-01-06","A",8,9)]:rows.append({"date":date,"product_id":sku,"units_sold":sold,"customer_demand_observed":demand})
    return pd.DataFrame(rows)

class BenchmarkLogicTests(unittest.TestCase):
    def test_current_previous_daily_weekly_monthly_and_product(self):
        data= sales()
        result=benchmark_history(data,start_date="2026-01-04",end_date="2026-01-06")
        self.assertEqual(result["summary"]["units_sold"]["current"],17)
        self.assertEqual(result["summary"]["units_sold"]["previous"],7)
        self.assertEqual(len(result["comparisons"]["daily"]["current_labels"]),3)
        self.assertEqual(len(result["comparisons"]["weekly"]["current_labels"]),2)
        self.assertEqual(len(result["comparisons"]["monthly"]["current_labels"]),1)
        a=next(x for x in result["products"] if x["product_id"]=="A")
        self.assertEqual(a["current_actual_demand"],16)
        self.assertEqual(a["previous_actual_demand"],8)
    def test_percentage_zero_baseline(self):
        self.assertIsNone(pct_change(5,0));self.assertEqual(pct_change(0,0),0);self.assertIsNone(pct_change(1,None))
    def test_filtering_and_quality_missing_data(self):
        result=benchmark_history(sales(),start_date="2026-01-04",end_date="2026-01-06",product_id="B")
        self.assertEqual([x["product_id"] for x in result["products"]],["B"])
        with self.assertRaises(ValueError):benchmark_history(None)
    def test_accuracy_requires_exact_sku_date_matches(self):
        forecast=pd.DataFrame([{"date":"2026-01-04","product_id":"A","predicted_demand":5},{"date":"2026-01-05","product_id":"B","predicted_demand":2}])
        result=benchmark_history(sales(),forecast,"2026-01-04","2026-01-06")
        self.assertTrue(result["forecast_accuracy_available"])
        self.assertEqual(result["forecast_accuracy"]["matched_records"],2)
        self.assertEqual(result["forecast_accuracy"]["mae"],2)
        result=benchmark_history(sales(),forecast.iloc[:0],"2026-01-04","2026-01-06")
        self.assertFalse(result["forecast_accuracy_available"])
        self.assertIsNone(result["forecast_accuracy"])
        self.assertIsNone(result["forecast_accuracy"] and result["forecast_accuracy"].get("mae"))
        self.assertIn("unavailable",result["forecast_accuracy_message"].lower())

    def test_accuracy_rejects_unmatched_missing_and_invalid_forecasts(self):
        candidates = pd.DataFrame([
            {"date":"2026-01-04","product_id":"OTHER","predicted_demand":1},
            {"date":"2026-01-03","product_id":"A","predicted_demand":1},
            {"date":"2026-01-04","product_id":"A","predicted_demand":None},
            {"date":"2026-01-04","product_id":"A","predicted_demand":"bad"},
        ])
        result=benchmark_history(sales(),candidates,"2026-01-04","2026-01-06")
        self.assertFalse(result["forecast_accuracy_available"])
        self.assertIsNone(result["forecast_accuracy"])

class BenchmarkApiTests(unittest.TestCase):
    def setUp(self):self.client=login_as_admin(app.test_client())
    @patch("api.app.load_inventory",return_value=None)
    @patch("api.app.load_historical_sales",return_value=sales())
    def test_api_response_filters_strict_json(self,_sales,_inventory):
        response=self.client.get("/api/benchmark-history?start_date=2026-01-04&end_date=2026-01-06&product_id=A")
        self.assertEqual(response.status_code,200)
        data=json.loads(response.get_data(as_text=True),parse_constant=lambda x:(_ for _ in ()).throw(ValueError(x)))
        self.assertEqual(len(data["products"]),1);self.assertFalse(data["forecast_accuracy_available"]);self.assertIsNone(data["forecast_accuracy"]);self.assertIsNone(data["recommendation_comparison"])
    @patch("api.app.load_inventory",return_value=None)
    @patch("api.app.load_historical_sales",return_value=sales())
    def test_csv_export(self,_sales,_inventory):
        response=self.client.get("/api/benchmark-history/export?product_id=B")
        self.assertEqual(response.status_code,200);self.assertEqual(response.mimetype,"text/csv")
        self.assertIn("demand_change_percent",response.get_data(as_text=True))

if __name__=="__main__":unittest.main()


