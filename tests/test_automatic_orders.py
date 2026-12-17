import os
import sqlite3
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

import pandas as pd
from werkzeug.security import generate_password_hash

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import api.app as api


def stock_data(units=10):
    return pd.DataFrame([{
        "date": "2026-12-08", "product_id": "SKU-1", "product_name": "Phone Alpha",
        "category": "Phones", "brand": "Brand X", "store_id": "STORE-1",
        "ending_stock_units": units, "reorder_point_units": 2,
    }])


class AutomaticOrderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.original_db = api.portal_storage.ACCOUNT_DB
        api.portal_storage.ACCOUNT_DB = Path(self.temp.name) / "accounts.sqlite3"
        self.sales = patch("api.app.load_historical_sales", return_value=stock_data())
        self.products = patch("api.app.load_products", return_value=pd.DataFrame([{
            "product_id": "SKU-1", "product_name": "Phone Alpha", "category": "Phones", "brand": "Brand X",
        }]))
        self.sales.start(); self.products.start()
        self.clients = []
        self.customer = self.new_customer("automatic-one", "automatic-one@example.com")

    def tearDown(self):
        self.sales.stop(); self.products.stop()
        api.portal_storage.ACCOUNT_DB = self.original_db
        self.temp.cleanup()

    def new_client(self):
        client = api.app.test_client()
        self.clients.append(client)
        return client

    def csrf(self, client):
        client.get("/login")
        with client.session_transaction() as session:
            return session["csrf_token"]

    def new_customer(self, username, email):
        client = self.new_client()
        token = self.csrf(client)
        client.post("/register", data={"full_name": username.title(), "username": username, "email": email,
                                       "password": "customer-order-password", "confirm_password": "customer-order-password", "csrf_token": token})
        client.post("/login", data={"username": username, "password": "customer-order-password", "csrf_token": self.csrf(client)})
        return client

    def order(self, client, quantity, key, sku="SKU-1"):
        return client.post("/api/customer/orders", json={"product_id": sku, "store_id": "STORE-1", "quantity": quantity, "client_request_id": key, "delivery": {"contact_number": "+91 9876543210", "house_flat": "10 Main Road", "street_area": "Central", "city": "Test City", "state": "Test State", "pin_code": "560001", "landmark": ""}},
                           headers={"X-CSRF-Token": self.csrf(client), "Idempotency-Key": key})

    def db(self):
        return api.portal_storage.connect()

    def test_automatic_confirmation_reservation_and_idempotent_replay(self):
        first = self.order(self.customer, 6, "request-confirm-0001")
        self.assertEqual(first.status_code, 201)
        payload = first.get_json()
        order_id = payload["order"]["order_id"]
        self.assertEqual(payload["order"]["status"], "Confirmed")
        self.assertIn(order_id, payload["message"])
        self.assertTrue(payload["notification_created"])
        replay = self.order(self.customer, 6, "request-confirm-0001")
        self.assertEqual(replay.status_code, 200)
        self.assertTrue(replay.get_json()["idempotent_replay"])
        self.assertEqual(replay.get_json()["order"]["order_id"], order_id)
        self.assertEqual(self.customer.get("/api/customer/products").get_json()["products"][0]["available_stock"], 4)
        detail = self.customer.get(f"/api/customer/orders/{order_id}").get_json()
        self.assertEqual([x["label"] for x in detail["timeline"]], ["Order Placed", "Order Confirmed", "Order Processing", "Order Packed", "Order Shipped", "Order Delivered"])
        self.assertTrue(detail["timeline"][1]["complete"])
        self.assertTrue(detail["delivery"]["contact_number"])
        notifications = self.customer.get("/api/customer/notifications").get_json()
        self.assertEqual(notifications["total_records"], 1)
        self.assertEqual(notifications["notifications"][0]["event_type"], "OrderConfirmed")
        con = self.db()
        try:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM customer_orders").fetchone()[0], 1)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM customer_order_events WHERE to_status='Confirmed'").fetchone()[0], 1)
        finally:
            con.close()

    def test_insufficient_stock_creates_notification_without_order_and_key_mismatch_rejected(self):
        response = self.order(self.customer, 11, "request-short-0001")
        self.assertEqual(response.status_code, 409)
        data = response.get_json()
        self.assertFalse(data["order_confirmed"])
        self.assertEqual(data["availability"]["available_quantity"], 10)
        repeated = self.order(self.customer, 11, "request-short-0001")
        self.assertEqual(repeated.status_code, 409)
        conflict = self.order(self.customer, 1, "request-short-0001")
        self.assertEqual(conflict.status_code, 409)
        con = self.db()
        try:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM customer_orders").fetchone()[0], 0)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM customer_notifications WHERE event_type='OrderUnavailable'").fetchone()[0], 1)
        finally:
            con.close()
        self.assertEqual(self.customer.get("/api/customer/notifications").get_json()["notifications"][0]["event_type"], "OrderUnavailable")

    def test_confirmed_order_cancellation_releases_reservation_and_notifies_once(self):
        confirmed = self.order(self.customer, 7, "request-cancel-0001").get_json()["order"]
        self.assertEqual(self.order(self.customer, 4, "request-cancel-0002").status_code, 409)
        cancelled = self.customer.post(f"/api/customer/orders/{confirmed['order_id']}/cancel", json={}, headers={"X-CSRF-Token": self.csrf(self.customer)})
        self.assertEqual(cancelled.status_code, 200)
        self.assertIn("reservation has been released", cancelled.get_json()["message"])
        second = self.order(self.customer, 4, "request-cancel-0003")
        self.assertEqual(second.status_code, 201)
        duplicate_cancel = self.customer.post(f"/api/customer/orders/{confirmed['order_id']}/cancel", json={}, headers={"X-CSRF-Token": self.csrf(self.customer)})
        self.assertEqual(duplicate_cancel.status_code, 409)
        replay = self.order(self.customer, 7, "request-cancel-0001")
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(replay.get_json()["order"]["status"], "Cancelled")
        self.assertIn("currently has status Cancelled", replay.get_json()["message"])
        con = self.db()
        try:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM customer_notifications WHERE event_type='OrderCancelled'").fetchone()[0], 1)
            events = [row[0] for row in con.execute("SELECT to_status FROM customer_order_events WHERE order_id=? ORDER BY event_id", (confirmed["order_id"],))]
            self.assertEqual(events, ["Confirmed", "Cancelled"])
        finally:
            con.close()

    def test_customer_order_and_notification_ownership(self):
        order = self.order(self.customer, 2, "request-owner-0001").get_json()["order"]
        other = self.new_customer("automatic-two", "automatic-two@example.com")
        self.assertEqual(other.get(f"/api/customer/orders/{order['order_id']}").status_code, 404)
        cancel = other.post(f"/api/customer/orders/{order['order_id']}/cancel", json={}, headers={"X-CSRF-Token": self.csrf(other)})
        self.assertEqual(cancel.status_code, 404)
        self.assertEqual(other.get("/api/customer/notifications").get_json()["total_records"], 0)
        self.assertEqual(self.customer.get("/api/customer/notifications").get_json()["total_records"], 1)

    def test_admin_monitors_and_can_cancel_confirmed_order(self):
        order = self.order(self.customer, 3, "request-admin-0001").get_json()["order"]
        admin = self.new_client()
        with patch.dict(os.environ, {"SMARTWARE_ADMIN_USERNAME": "order-monitor", "SMARTWARE_ADMIN_PASSWORD_HASH": generate_password_hash("admin-monitor-password")}):
            admin.post("/login", data={"username": "order-monitor", "password": "admin-monitor-password", "csrf_token": self.csrf(admin)})
        listing = admin.get("/api/admin/orders?status=Confirmed").get_json()
        self.assertEqual(listing["total_records"], 1)
        self.assertEqual(listing["orders"][0]["order_id"], order["order_id"])
        legacy_review = admin.post(f"/api/admin/orders/{order['order_id']}/status", json={"status": "Approved"}, headers={"X-CSRF-Token": self.csrf(admin)})
        self.assertEqual(legacy_review.status_code, 409)
        details = admin.get(f"/api/admin/orders/{order['order_id']}").get_json()
        self.assertEqual(details["reservation"]["quantity"], 3)
        self.assertFalse(details["reservation"]["active"] is False)
        cancelled = admin.post(f"/api/admin/orders/{order['order_id']}/cancel", json={}, headers={"X-CSRF-Token": self.csrf(admin)})
        self.assertEqual(cancelled.status_code, 200)
        self.assertEqual(self.customer.get("/api/customer/notifications").get_json()["notifications"][0]["event_type"], "OrderCancelled")

    def test_concurrent_orders_cannot_overreserve_stock(self):
        second = self.new_customer("automatic-race", "automatic-race@example.com")
        barrier = Barrier(2)
        def place(client, key):
            token = self.csrf(client)
            barrier.wait()
            return client.post("/api/customer/orders", json={"product_id": "SKU-1", "store_id": "STORE-1", "quantity": 6, "client_request_id": key, "delivery": {"contact_number": "+91 9876543210", "house_flat": "10 Main Road", "street_area": "Central", "city": "Test City", "state": "Test State", "pin_code": "560001", "landmark": ""}}, headers={"X-CSRF-Token": token, "Idempotency-Key": key})
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(lambda pair: place(*pair), [(self.customer, "request-race-0001"), (second, "request-race-0002")]))
        self.assertEqual(sorted(response.status_code for response in responses), [201, 409])
        con = self.db()
        try:
            active = con.execute("SELECT COALESCE(SUM(requested_quantity),0) FROM customer_orders WHERE status IN ('Pending','Approved','Confirmed')").fetchone()[0]
            self.assertEqual(active, 6)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM customer_orders WHERE status='Confirmed'").fetchone()[0], 1)
        finally:
            con.close()

    def test_transaction_rolls_back_order_when_audit_write_fails(self):
        with patch.object(api.portal_storage, "record_order_event", side_effect=sqlite3.IntegrityError("forced event failure")):
            response = self.order(self.customer, 2, "request-rollback-001")
        self.assertEqual(response.status_code, 500)
        con = self.db()
        try:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM customer_orders").fetchone()[0], 0)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM customer_notifications").fetchone()[0], 0)
        finally:
            con.close()

    def test_legacy_statuses_and_history_survive_database_migration(self):
        legacy_path = Path(self.temp.name) / "legacy.sqlite3"
        con = sqlite3.connect(legacy_path)
        con.executescript("""
            CREATE TABLE users(id INTEGER PRIMARY KEY,full_name TEXT NOT NULL,username TEXT NOT NULL UNIQUE,email TEXT NOT NULL UNIQUE,password_hash TEXT NOT NULL,role TEXT NOT NULL,created_at TEXT NOT NULL);
            CREATE TABLE customer_orders(order_id TEXT PRIMARY KEY,customer_id INTEGER NOT NULL REFERENCES users(id),product_id TEXT NOT NULL,product_name TEXT NOT NULL,store_id TEXT NOT NULL,requested_quantity INTEGER NOT NULL,order_date TEXT NOT NULL,status TEXT NOT NULL CHECK(status IN ('Pending','Approved','Rejected','Cancelled')),created_at TEXT NOT NULL,updated_at TEXT NOT NULL);
            CREATE TABLE customer_order_events(event_id INTEGER PRIMARY KEY AUTOINCREMENT,order_id TEXT NOT NULL REFERENCES customer_orders(order_id) ON DELETE CASCADE,from_status TEXT,to_status TEXT NOT NULL CHECK(to_status IN ('Pending','Approved','Rejected','Cancelled')),changed_at TEXT NOT NULL,actor_user_id INTEGER REFERENCES users(id),available_stock_at_review INTEGER,note TEXT);
            INSERT INTO users VALUES(1,'Legacy User','legacy-user','legacy@example.com','hash','customer','2024-01-01');
            INSERT INTO customer_orders VALUES('LEGACY-1',1,'SKU-1','Phone Alpha','STORE-1',2,'2024-01-01','Pending','2024-01-01T00:00:00+00:00','2024-01-01T00:00:00+00:00');
            INSERT INTO customer_order_events(order_id,from_status,to_status,changed_at,actor_user_id,note) VALUES('LEGACY-1',NULL,'Pending','2024-01-01T00:00:00+00:00',1,'Historical pending state');
        """)
        con.close()
        api.portal_storage.initialize_database(legacy_path)
        con = api.portal_storage.connect(legacy_path)
        try:
            self.assertEqual(con.execute("SELECT status FROM customer_orders WHERE order_id='LEGACY-1'").fetchone()[0], "Pending")
            self.assertEqual(con.execute("SELECT note FROM customer_order_events WHERE order_id='LEGACY-1'").fetchone()[0], "Historical pending state")
            self.assertEqual(con.execute("PRAGMA foreign_key_check").fetchall(), [])
            con.execute("INSERT INTO customer_orders(order_id,customer_id,product_id,product_name,store_id,requested_quantity,order_date,status,created_at,updated_at,client_request_id) VALUES('NEW-1',1,'SKU-1','Phone Alpha','STORE-1',1,'2026-12-10','Confirmed','now','now','migration-confirm-001')")
        finally:
            con.close()


if __name__ == "__main__":
    unittest.main()
