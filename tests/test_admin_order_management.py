import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd
from werkzeug.security import generate_password_hash

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import api.app as api


class AdminOrderManagementTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.original_db = api.portal_storage.ACCOUNT_DB
        api.portal_storage.ACCOUNT_DB = Path(self.temp.name) / "accounts.sqlite3"
        self.sales = patch("api.app.load_historical_sales", return_value=pd.DataFrame([
            {"date": "2026-12-08", "product_id": "SKU-A", "product_name": "Alpha", "category": "A", "store_id": "STORE-1", "ending_stock_units": 30, "reorder_point_units": 5},
            {"date": "2026-12-08", "product_id": "SKU-B", "product_name": "Beta", "category": "B", "store_id": "STORE-2", "ending_stock_units": 12, "reorder_point_units": 3},
        ]))
        self.products = patch("api.app.load_products", return_value=pd.DataFrame([
            {"product_id": "SKU-A", "product_name": "Alpha", "category": "A"},
            {"product_id": "SKU-B", "product_name": "Beta", "category": "B"},
        ]))
        self.sales.start()
        self.products.start()
        self.customer = api.app.test_client()
        self.admin = api.app.test_client()
        self.register_and_login_customer()
        self.login_admin()

    def tearDown(self):
        self.sales.stop()
        self.products.stop()
        api.portal_storage.ACCOUNT_DB = self.original_db
        self.temp.cleanup()

    def token(self, client):
        client.get("/login")
        with client.session_transaction() as session:
            return session["csrf_token"]

    def register_and_login_customer(self):
        self.customer.post("/register", data={
            "full_name": "Warehouse Customer", "username": "order-customer",
            "email": "order-customer@example.com", "password": "customer-password-123",
            "confirm_password": "customer-password-123", "csrf_token": self.token(self.customer),
        })
        return self.customer.post("/login", data={
            "username": "order-customer", "password": "customer-password-123",
            "csrf_token": self.token(self.customer),
        })

    def login_admin(self):
        with patch.dict(os.environ, {
            "SMARTWARE_ADMIN_USERNAME": "orders-admin",
            "SMARTWARE_ADMIN_PASSWORD_HASH": generate_password_hash("admin-password-123"),
        }):
            return self.admin.post("/login", data={
                "username": "orders-admin", "password": "admin-password-123",
                "csrf_token": self.token(self.admin),
            })

    def create_order(self, sku="SKU-A", store="STORE-1", quantity=2):
        response = self.customer.post("/api/customer/orders", json={
            "product_id": sku, "store_id": store, "quantity": quantity,
            "client_request_id": f"legacy-fixture-{sku}-{quantity}-{store}", "delivery": {"contact_number": "+91 9876543210", "house_flat": "10 Main Road", "street_area": "Central", "city": "Test City", "state": "Test State", "pin_code": "560001"},
        }, headers={"X-CSRF-Token": self.token(self.customer), "Idempotency-Key": f"legacy-fixture-{sku}-{quantity}-{store}"})
        if response.status_code == 201:
            order_id = response.get_json()["order"]["order_id"]
            con = api.portal_storage.connect()
            try:
                con.execute("UPDATE customer_orders SET status='Pending' WHERE order_id=?", (order_id,))
                con.execute("UPDATE customer_order_events SET from_status=NULL,to_status='Pending',note='Legacy order fixture retained for admin review tests' WHERE order_id=?", (order_id,))
            finally:
                con.close()
        return response

    def review(self, order_id, status):
        return self.admin.post(f"/api/admin/orders/{order_id}/status", json={"status": status},
                               headers={"X-CSRF-Token": self.token(self.admin)})

    def test_summary_and_combined_filters_pagination_and_sorting(self):
        admin_page = self.admin.get("/admin")
        self.assertEqual(admin_page.status_code, 200)
        for marker in (b"Customer Order Management", b"id=\"ordersTotal\"", b"id=\"orderQuery\"", b"id=\"orderStartDate\"", b"id=\"orderDetailDialog\"", b"id=\"ordersNext\""):
            self.assertIn(marker, admin_page.data)
        first_order = self.create_order("SKU-A").get_json()["order"]
        second_order = self.create_order("SKU-B", "STORE-2").get_json()["order"]
        first, second = first_order["order_id"], second_order["order_id"]
        date_filter = first_order["order_date"]
        response = self.admin.get(f"/api/admin/orders?q=order-customer&status=Pending&store_id=STORE-1&start_date={date_filter}&end_date={date_filter}&sort=order_id&direction=asc&page=1&per_page=1")
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(data["total_records"], 1)
        self.assertEqual(data["orders"][0]["order_id"], first)
        self.assertEqual((data["page"], data["per_page"], data["total_pages"]), (1, 1, 1))
        summary = data["summary"]
        self.assertEqual(summary, {"total": 2, "pending": 2, "approved": 0, "rejected": 0, "cancelled": 0, "confirmed": 0})
        self.assertNotEqual(first, second)
        page2 = self.admin.get("/api/admin/orders?page=2&per_page=1&sort=order_id&direction=asc").get_json()
        self.assertEqual(len(page2["orders"]), 1)
        self.assertEqual(page2["orders"][0]["order_id"], sorted([first, second])[1])

    def test_order_details_and_immutable_status_audit(self):
        order = self.create_order(quantity=4).get_json()["order"]
        order_id = order["order_id"]
        detail = self.admin.get(f"/api/admin/orders/{order_id}")
        self.assertEqual(detail.status_code, 200)
        payload = detail.get_json()
        self.assertEqual(payload["order"]["username"], "order-customer")
        self.assertEqual(payload["order"]["requested_quantity"], 4)
        self.assertEqual(payload["stock_context"]["available_units"], 30)
        self.assertEqual(payload["history"][0]["to_status"], "Pending")
        self.assertEqual(self.review(order_id, "Approved").status_code, 200)
        final = self.admin.get(f"/api/admin/orders/{order_id}").get_json()
        self.assertEqual(final["order"]["status"], "Approved")
        self.assertEqual([event["to_status"] for event in final["history"]], ["Pending", "Approved"])
        self.assertEqual(final["history"][1]["actor_username"], "orders-admin")
        self.assertEqual(final["history"][1]["available_stock_at_review"], 30)
        self.assertEqual(self.review(order_id, "Rejected").status_code, 409)

    def test_rejection_summary_and_invalid_filter_validation(self):
        order_id = self.create_order().get_json()["order"]["order_id"]
        self.assertEqual(self.review(order_id, "Rejected").status_code, 200)
        summary = self.admin.get("/api/admin/orders/summary").get_json()
        self.assertEqual(summary, {"total": 1, "pending": 0, "approved": 0, "rejected": 1, "cancelled": 0, "confirmed": 0})
        for query in ("?status=NotAStatus", "?sort=secret", "?direction=sideways", "?page=0", "?per_page=101", "?start_date=2026-99-99", "?start_date=2026-12-11&end_date=2026-12-10"):
            with self.subTest(query=query):
                self.assertEqual(self.admin.get("/api/admin/orders" + query).status_code, 400)
        self.assertEqual(self.admin.get("/api/admin/orders/missing-order").status_code, 404)

    def test_unauthorized_access_and_csrf_protection(self):
        anonymous = api.app.test_client()
        self.assertEqual(anonymous.get("/api/admin/orders").status_code, 401)
        self.assertEqual(anonymous.get("/api/admin/orders/unknown").status_code, 401)
        self.assertEqual(self.admin.post("/api/admin/orders/unknown/status", json={"status": "Approved"}).status_code, 400)


if __name__ == "__main__":
    unittest.main()
