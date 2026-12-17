import os
import re
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd
from werkzeug.security import check_password_hash, generate_password_hash

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import api.app as api


def source_sales(stock=10):
    return pd.DataFrame([
        {"date":"2026-12-08","product_id":"SKU-1","product_name":"Phone Alpha","category":"Phones","brand":"Brand X","store_id":"STORE-1","ending_stock_units":2,"reorder_point_units":4},
        {"date":"2026-12-09","product_id":"SKU-1","product_name":"Phone Alpha","category":"Phones","brand":"Brand X","store_id":"STORE-1","ending_stock_units":stock,"reorder_point_units":4},
        {"date":"2026-12-09","product_id":"SKU-1","product_name":"Phone Alpha","category":"Phones","brand":"Brand X","store_id":"STORE-2","ending_stock_units":3,"reorder_point_units":4},
        {"date":"2026-12-09","product_id":"SKU-2","product_name":"Tablet Beta","category":"Tablets","brand":"Brand Y","store_id":"STORE-1","ending_stock_units":0,"reorder_point_units":5},
    ])


class CustomerPortalTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.original_db=api.portal_storage.ACCOUNT_DB
        api.portal_storage.ACCOUNT_DB=Path(self.temp.name)/"accounts.sqlite3"
        self.client=api.app.test_client()
        self.order_seq=0
        self.sales=patch("api.app.load_historical_sales",return_value=source_sales())
        self.products=patch("api.app.load_products",return_value=pd.DataFrame([
            {"product_id":"SKU-1","product_name":"Phone Alpha","category":"Phones","brand":"Brand X"},
            {"product_id":"SKU-2","product_name":"Tablet Beta","category":"Tablets","brand":"Brand Y"},
        ]))
        self.sales.start();self.products.start()

    def tearDown(self):
        self.sales.stop();self.products.stop();api.portal_storage.ACCOUNT_DB=self.original_db;self.temp.cleanup()

    def token(self,client=None):
        client=client or self.client
        client.get("/login")
        with client.session_transaction() as sess:return sess["csrf_token"]

    def register(self,username="customer-one",email="one@example.com",**extra):
        payload={"full_name":"Customer One","username":username,"email":email,"password":"secure-password-123","confirm_password":"secure-password-123","csrf_token":self.token(),**extra}
        return self.client.post("/register",data=payload)

    def login_customer(self,client=None,username="customer-one"):
        client=client or self.client
        token=self.token(client)
        return client.post("/login",data={"username":username,"password":"secure-password-123","csrf_token":token})

    def create_customer(self,client=None,username="customer-one",email="one@example.com"):
        client=client or self.client
        token=self.token(client)
        return client.post("/register",data={"full_name":"Customer One","username":username,"email":email,"password":"secure-password-123","confirm_password":"secure-password-123","csrf_token":token})

    def login_admin(self,client=None):
        client=client or self.client
        hash_value=generate_password_hash("administrator-password")
        with patch.dict(os.environ,{"SMARTWARE_ADMIN_USERNAME":"warehouse-admin","SMARTWARE_ADMIN_PASSWORD_HASH":hash_value}):
            token=self.token(client)
            return client.post("/login",data={"username":"warehouse-admin","password":"administrator-password","csrf_token":token})

    def test_customer_registration_hashes_password_and_assigns_customer_role(self):
        response=self.register()
        self.assertEqual(response.status_code,200)
        self.assertIn(b"Go to Sign In",response.data)
        user=api.portal_storage.find_user_by_username("customer-one")
        self.assertEqual(user["role"],"customer")
        self.assertNotEqual(user["password_hash"],"secure-password-123")
        self.assertTrue(check_password_hash(user["password_hash"],"secure-password-123"))

    def test_duplicate_username_and_email_are_rejected(self):
        self.register()
        duplicate_name=self.register(username="CUSTOMER-ONE",email="other@example.com")
        duplicate_email=self.register(username="customer-two",email="ONE@example.com")
        self.assertIn(b"already registered",duplicate_name.data)
        self.assertIn(b"already registered",duplicate_email.data)

    def test_registration_validates_required_confirmation_and_ignores_role_input(self):
        missing=self.client.post("/register",data={"csrf_token":self.token()})
        mismatch=self.register(confirm_password="different-password")
        forced_admin=self.register(role="admin")
        self.assertEqual(missing.status_code,200)
        self.assertIn(b"Enter your full name",missing.data)
        self.assertIn(b"confirmation does not match",mismatch.data)
        self.assertEqual(api.portal_storage.find_user_by_username("customer-one")["role"],"customer")
        self.assertEqual(forced_admin.status_code,200)

    def test_valid_invalid_login_regenerates_csrf_and_sets_expiring_session(self):
        self.register()
        old_token=self.token()
        response=self.login_customer()
        self.assertEqual(response.status_code,302)
        self.assertIn("/customer",response.location)
        with self.client.session_transaction() as sess:
            self.assertEqual(sess["role"],"customer")
            self.assertTrue(sess.permanent)
            self.assertNotEqual(sess["csrf_token"],old_token)
        invalid=self.client.post("/login",data={"username":"customer-one","password":"wrong-password","csrf_token":self.token()})
        self.assertIn(b"Invalid username or password",invalid.data)

    def test_environment_admin_hash_seeds_admin_without_registration_route(self):
        response=self.login_admin()
        self.assertEqual(response.status_code,302)
        self.assertIn("/admin",response.location)
        with self.client.session_transaction() as sess:self.assertEqual(sess["role"],"admin")
        self.assertEqual(self.client.get("/admin/register").status_code,404)

    def test_role_guards_protect_dashboards_and_apis_and_login_redirects(self):
        anonymous=api.app.test_client()
        self.assertEqual(anonymous.get("/customer").status_code,302)
        self.assertEqual(anonymous.get("/admin").status_code,302)
        self.assertEqual(anonymous.get("/dashboard").status_code,302)
        self.assertEqual(anonymous.get("/api/customer/orders").status_code,401)
        self.assertEqual(anonymous.get("/api/summary").status_code,401)
        self.register();self.login_customer()
        self.assertEqual(self.client.get("/customer").status_code,200)
        self.assertEqual(self.client.get("/admin").status_code,403)
        self.assertEqual(self.client.get("/api/admin/orders").status_code,403)

    def test_catalogue_uses_latest_recorded_stock_and_filters(self):
        self.register();self.login_customer()
        response=self.client.get("/api/customer/products?q=phone&category=Phones&store_id=STORE-1")
        self.assertEqual(response.status_code,200)
        data=response.get_json()
        self.assertEqual(data["total_records"],1)
        row=data["products"][0]
        self.assertEqual(row["available_stock"],10)
        self.assertEqual(row["stock_as_of"],"2026-12-09")
        self.assertIn("latest historical business date",data["stock_basis"])

    def submit_order(self,client=None,quantity=4,sku="SKU-1",store="STORE-1"):
        client=client or self.client
        token=self.token(client)
        self.order_seq+=1
        request_key=f"portal-test-order-{self.order_seq:04d}"
        return client.post("/api/customer/orders",json={"product_id":sku,"store_id":store,"quantity":quantity,"client_request_id":request_key,"delivery":{"contact_number":"+91 9876543210","house_flat":"10 Main Road","street_area":"Central","city":"Test City","state":"Test State","pin_code":"560001"}},headers={"X-CSRF-Token":token,"Idempotency-Key":request_key})

    def set_legacy_pending(self,order_id):
        con=api.portal_storage.connect()
        try:
            con.execute("UPDATE customer_orders SET status='Pending' WHERE order_id=?",(order_id,))
            con.execute("UPDATE customer_order_events SET from_status=NULL,to_status='Pending',note='Legacy pending order fixture' WHERE order_id=?",(order_id,))
        finally:con.close()

    def test_order_creation_reserves_stock_and_persists(self):
        self.register();self.login_customer()
        created=self.submit_order(quantity=6)
        self.assertEqual(created.status_code,201)
        order=created.get_json()["order"]
        self.assertEqual(order["status"],"Confirmed")
        self.assertEqual(order["product_name"],"Phone Alpha")
        self.assertIn("confirmed",created.get_json()["message"])
        self.assertEqual(self.submit_order(quantity=5).status_code,409)
        con=api.portal_storage.connect()
        try:
            row=con.execute("SELECT requested_quantity,status FROM customer_orders WHERE order_id=?",(order["order_id"],)).fetchone()
        finally:
            con.close()
        self.assertEqual(tuple(row),(6,"Confirmed"))
        catalogue=self.client.get("/api/customer/products?product_id=SKU-1&store_id=STORE-1").get_json()["products"][0]
        self.assertEqual(catalogue["available_stock"],4)

    def test_order_rejects_invalid_quantity_and_unavailable_product(self):
        self.register();self.login_customer()
        self.assertEqual(self.submit_order(quantity=0).status_code,400)
        self.assertEqual(self.submit_order(quantity=1,sku="MISSING").status_code,404)
        self.assertEqual(self.submit_order(quantity=4,sku="SKU-2").status_code,409)

    def test_order_ownership_cancellation_and_status_filter(self):
        self.register();self.login_customer()
        first=self.submit_order(quantity=2).get_json()["order"]["order_id"]
        other=self.client
        self.create_customer(other,username="customer-two",email="two@example.com")
        self.login_customer(other,username="customer-two")
        self.assertEqual(other.get(f"/api/customer/orders/{first}").status_code,404)
        self.assertEqual(other.post(f"/api/customer/orders/{first}/cancel",headers={"X-CSRF-Token":self.token(other)}).status_code,404)
        # Return to the first account in a fresh client to cancel its pending request.
        owner=api.app.test_client();self.login_customer(owner)
        cancelled=owner.post(f"/api/customer/orders/{first}/cancel",headers={"X-CSRF-Token":self.token(owner)})
        self.assertEqual(cancelled.status_code,200)
        self.assertEqual(owner.get("/api/customer/orders?status=Cancelled").get_json()["total_records"],1)

    def test_admin_approval_rejection_and_customer_admin_separation(self):
        self.register();self.login_customer()
        order_id=self.submit_order(quantity=4).get_json()["order"]["order_id"]
        self.set_legacy_pending(order_id)
        admin=api.app.test_client();self.login_admin(admin)
        self.assertEqual(admin.get("/customer").status_code,403)
        self.assertEqual(admin.get("/api/admin/orders").get_json()["total_records"],1)
        result=admin.post(f"/api/admin/orders/{order_id}/status",json={"status":"Approved"},headers={"X-CSRF-Token":self.token(admin)})
        self.assertEqual(result.status_code,200)
        self.assertFalse(result.get_json()["inventory_updated"])
        owner=api.app.test_client();self.login_customer(owner)
        self.assertEqual(owner.get(f"/api/customer/orders/{order_id}").get_json()["order"]["status"],"Approved")
        self.assertEqual(owner.post(f"/api/customer/orders/{order_id}/cancel",headers={"X-CSRF-Token":self.token(owner)}).status_code,409)
        rejected_id=self.submit_order(quantity=2).get_json()["order"]["order_id"]
        self.set_legacy_pending(rejected_id)
        rejected=admin.post(f"/api/admin/orders/{rejected_id}/status",json={"status":"Rejected"},headers={"X-CSRF-Token":self.token(admin)})
        self.assertEqual(rejected.status_code,200)
        self.assertEqual(rejected.get_json()["status"],"Rejected")

    def test_approval_rechecks_recorded_stock(self):
        self.register();self.login_customer()
        order_id=self.submit_order(quantity=8).get_json()["order"]["order_id"]
        self.set_legacy_pending(order_id)
        admin=api.app.test_client();self.login_admin(admin)
        with patch("api.app.load_historical_sales",return_value=source_sales(stock=3)):
            response=admin.post(f"/api/admin/orders/{order_id}/status",json={"status":"Approved"},headers={"X-CSRF-Token":self.token(admin)})
        self.assertEqual(response.status_code,409)
        self.assertEqual(self.client.get("/api/customer/orders").get_json()["orders"][0]["status"],"Pending")

    def test_csrf_required_for_registration_orders_review_and_logout(self):
        no_token=api.app.test_client().post("/register",data={"full_name":"X"})
        self.assertEqual(no_token.status_code,400)
        self.register();self.login_customer()
        self.assertEqual(self.client.post("/api/customer/orders",json={"product_id":"SKU-1","store_id":"STORE-1","quantity":1}).status_code,400)
        self.assertEqual(self.client.post("/logout").status_code,400)
        response=self.client.post("/logout",headers={"X-CSRF-Token":self.token()})
        self.assertEqual(response.status_code,302)
        self.assertEqual(self.client.get("/customer").status_code,302)


if __name__ == "__main__":
    unittest.main()
