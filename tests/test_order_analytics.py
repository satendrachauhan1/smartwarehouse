import json, sys, unittest
from pathlib import Path
from unittest.mock import patch
import pandas as pd
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from src.models.order_analytics import analyze_sales_records
from api.app import app
from test_auth_support import login_as_admin

def sample():
    return pd.DataFrame([
        {"date":"2026-01-01","product_id":"A","units_sold":2,"customer_demand_observed":3,"selling_price_inr":10.5},
        {"date":"2026-01-02","product_id":"A","units_sold":3,"customer_demand_observed":4,"selling_price_inr":10.5},
        {"date":"2026-01-08","product_id":"B","units_sold":8,"customer_demand_observed":9,"selling_price_inr":5},
        {"date":"2026-02-01","product_id":"B","units_sold":4,"customer_demand_observed":5,"selling_price_inr":5},
    ])

class OrderAnalyticsTests(unittest.TestCase):
    def test_daily_weekly_monthly_aggregation(self):
        result,_=analyze_sales_records(sample())
        self.assertEqual(len(result["daily"]["labels"]),4)
        self.assertEqual(result["weekly"]["units_sold"],[5,8,4])
        self.assertEqual(result["monthly"]["units_sold"],[13,4])
    def test_product_performance_revenue_and_peak(self):
        result,_=analyze_sales_records(sample())
        self.assertEqual(result["products"][0]["product_id"],"B")
        self.assertEqual(result["products"][0]["units_sold"],12)
        self.assertEqual(result["total_sales_value_inr"],112.5)
        self.assertEqual(result["peak_period"]["date"],"2026-01-08")
    def test_date_and_product_filters(self):
        result,df=analyze_sales_records(sample(),"2026-01-02","2026-01-31","A")
        self.assertEqual(len(df),1);self.assertEqual(result["total_sales_units"],3)
    def test_invalid_and_missing_optional_fields(self):
        source=pd.concat([sample(),pd.DataFrame([{"date":"bad","product_id":"C","units_sold":1,"customer_demand_observed":1},{"date":"2026-02-02","product_id":"D","units_sold":-1,"customer_demand_observed":2}])],ignore_index=True)
        result,_=analyze_sales_records(source.drop(columns="selling_price_inr"))
        self.assertEqual(result["quality"]["invalid_dates_excluded"],1)
        self.assertFalse(result["revenue_available"]);self.assertFalse(result["order_count_available"]);self.assertFalse(result["status_available"])
    def test_missing_required_fields_and_invalid_filters(self):
        with self.assertRaises(ValueError):analyze_sales_records(pd.DataFrame({"date":[]}))
        with self.assertRaises(ValueError):analyze_sales_records(sample(),"bad")
    def test_invalid_optional_price_reported_not_as_revenue(self):
        source=sample();source.loc[0,"selling_price_inr"]=-3
        result,_=analyze_sales_records(source)
        self.assertEqual(result["quality"]["invalid_optional_prices"],1)
        self.assertEqual(result["total_sales_value_inr"],91.5)

class OrderAnalyticsApiTests(unittest.TestCase):
    def setUp(self):self.client=login_as_admin(app.test_client())
    @patch("api.app.load_historical_sales",return_value=sample())
    def test_api_filters_and_strict_json(self,_sales):
        response=self.client.get("/api/order-analytics?product_id=A&start_date=2026-01-01&end_date=2026-01-31")
        self.assertEqual(response.status_code,200)
        payload=json.loads(response.get_data(as_text=True),parse_constant=lambda v:(_ for _ in ()).throw(ValueError(v)))
        self.assertEqual(payload["sales_record_count"],2);self.assertIsInstance(payload["total_sales_value_inr"],(int,float))
    @patch("api.app.load_historical_sales",return_value=sample())
    def test_csv_export(self,_sales):
        response=self.client.get("/api/order-analytics/export?product_id=B")
        self.assertEqual(response.status_code,200);self.assertEqual(response.mimetype,"text/csv")
        self.assertIn("product_id",response.get_data(as_text=True));self.assertIn("B",response.get_data(as_text=True));self.assertNotIn(",A,",response.get_data(as_text=True))

if __name__=="__main__":unittest.main()

