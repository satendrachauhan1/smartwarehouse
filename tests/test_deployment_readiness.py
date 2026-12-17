import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from flask import Flask

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from config.config import load_config
from api.app import app
from test_auth_support import login_as_admin


class DeploymentReadinessTests(unittest.TestCase):
    def setUp(self):
        self.client = login_as_admin(app.test_client())

    def test_dashboard_assets_are_served_locally_and_pinned(self):
        response = self.client.get("/static/vendor/chart.umd.min.js")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"4.6.3", response.data[:1000])
        response.close()
        license_response = self.client.get("/static/vendor/chart.LICENSE.md")
        self.assertIn(b"MIT License", license_response.data)
        license_response.close()

    def test_dashboard_uses_local_chart_script_and_shared_initializer(self):
        response = self.client.get("/dashboard")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn("/static/vendor/chart.umd.min.js", html)
        self.assertNotIn("cdn.jsdelivr.net/npm/chart.js", html)
        self.assertIn("function createChart(canvasId, config)", html)
        self.assertIn("No matching data available for this chart.", html)
        self.assertIn("window.Chart.getChart(canvas)", html)

    def test_pages_and_core_routes_are_registered(self):
        for path in ("/", "/admin", "/reports", "/dashboard"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path, follow_redirects=True).status_code, 200)
        rules = {rule.rule for rule in app.url_map.iter_rules()}
        for path in (
            "/api/historical-demand", "/api/forecast", "/api/inventory-recommendations",
            "/api/warehouse-optimization", "/api/order-analytics", "/api/benchmark-history",
            "/api/reports/<report_type>/<file_format>", "/api/notifications",
            "/api/notifications/count", "/api/notifications/read-all",
        ):
            self.assertIn(path, rules)

    def test_source_data_paths_exist(self):
        for relative_path in (
            "data/raw/electronics_store_sales_history_45000.csv",
            "data/raw/electronics_products_master_100.csv",
            "data/raw/electronics_stores_master_5.csv",
            "data/processed/electronics_demand_features.csv",
        ):
            with self.subTest(path=relative_path):
                self.assertTrue((PROJECT_ROOT / relative_path).is_file())

    def test_development_config_and_production_secret_requirement(self):
        dev_app = Flask("smartware_dev_test")
        with patch.dict(os.environ, {"SMARTWARE_ENV": "development"}, clear=False):
            os.environ.pop("SMARTWARE_SECRET_KEY", None)
            load_config(dev_app)
        self.assertTrue(dev_app.config["DEBUG"])
        self.assertFalse(dev_app.config["SESSION_COOKIE_SECURE"])
        self.assertGreaterEqual(len(dev_app.config["SECRET_KEY"]), 32)

        prod_app = Flask("smartware_prod_test")
        with patch.dict(os.environ, {"SMARTWARE_ENV": "production"}, clear=False):
            os.environ.pop("SMARTWARE_SECRET_KEY", None)
            with self.assertRaisesRegex(RuntimeError, "SMARTWARE_SECRET_KEY"):
                load_config(prod_app)

    def test_production_config_sets_secure_cookie_without_debug(self):
        prod_app = Flask("smartware_prod_config_test")
        with patch.dict(os.environ, {"SMARTWARE_ENV": "production", "SMARTWARE_SECRET_KEY": "test-only-secret-value-long-enough-32"}):
            load_config(prod_app)
        self.assertFalse(prod_app.config["DEBUG"])
        self.assertTrue(prod_app.config["SESSION_COOKIE_SECURE"])
        self.assertTrue(prod_app.config["SESSION_COOKIE_HTTPONLY"])
        self.assertEqual(prod_app.config["SESSION_COOKIE_SAMESITE"], "Lax")


if __name__ == "__main__":
    unittest.main()
