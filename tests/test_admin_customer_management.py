import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from werkzeug.security import generate_password_hash

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import api.app as api


class AdminCustomerManagementTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.original_db=api.portal_storage.ACCOUNT_DB
        self.original_testing=api.app.config["TESTING"]
        api.portal_storage.ACCOUNT_DB=Path(self.temp.name)/"accounts.sqlite3"
        api.app.config["TESTING"]=True
        api.portal_storage.initialize_database()
        self.admin=api.app.test_client()
        self.login_admin()
        self.alice=api.portal_storage.create_customer("Alice Smith","alice","alice@example.com","customer-password-123")
        self.bob=api.portal_storage.create_customer("Bob Jones","bob","bob@example.com","customer-password-123")
        self.add_orders(self.alice)
        con=api.portal_storage.connect()
        try:
            con.execute("UPDATE users SET created_at='2026-02-10 12:00:00' WHERE id=?",(self.alice,))
            con.execute("UPDATE users SET created_at='2026-02-11 12:00:00' WHERE id=?",(self.bob,))
        finally:
            con.close()

    def tearDown(self):
        api.app.config["TESTING"]=self.original_testing
        api.portal_storage.ACCOUNT_DB=self.original_db
        self.temp.cleanup()

    def token(self,client):
        client.get("/login")
        with client.session_transaction() as state:
            return state["csrf_token"]

    def login_admin(self):
        password="customer-admin-password"
        username="customer-admin"
        con=api.portal_storage.connect()
        try:
            con.execute(
                "INSERT INTO users(full_name,username,email,password_hash,role,created_at) VALUES(?,?,?,?, 'admin',datetime('now'))",
                ("Customer Admin",username,"customer-admin@example.com",generate_password_hash(password)),
            )
        finally:
            con.close()
        self.admin.get("/login")
        token=self.token(self.admin)
        self.admin.post("/login",data={"username":username,"password":password,"csrf_token":token})

    def add_orders(self,customer_id):
        con=api.portal_storage.connect()
        try:
            for index,status in enumerate(("Pending","Approved","Rejected"),1):
                order_id=f"customer-order-{index}"
                con.execute(
                    "INSERT INTO customer_orders(order_id,customer_id,product_id,product_name,store_id,requested_quantity,order_date,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (order_id,customer_id,f"SKU-{index}",f"Product {index}","STORE-1",index,"2026-02-12",status,"2026-02-12 10:00:00","2026-02-12 11:00:00"),
                )
                con.execute(
                    "INSERT INTO customer_order_events(order_id,from_status,to_status,changed_at,note) VALUES(?,?,?,?,?)",
                    (order_id,None,status,"2026-02-12T10:00:00+00:00",f"Recorded {status}"),
                )
            con.execute(
                "INSERT INTO customer_notifications(customer_id,event_key,event_type,order_id,title,message,created_at) VALUES(?,?,?,?,?,?,?)",
                (customer_id,"test-notification","OrderConfirmed","customer-order-1","Order saved","Recorded notification","2026-02-12T10:00:00+00:00"),
            )
        finally:
            con.close()

    def test_listing_combined_filters_metrics_sorting_and_pagination(self):
        dashboard=self.admin.get("/admin")
        self.assertEqual(dashboard.status_code,200)
        for marker in (b"Customer Management",b'id="customersTotal"',b'id="customerNameFilter"',b'id="customerDetailDialog"'):
            self.assertIn(marker,dashboard.data)
        page=self.admin.get("/api/admin/customers?name=Alice&username=alice&email=alice&start_date=2026-02-10&end_date=2026-02-10&activity=with_orders&sort=username&direction=asc&page=1&per_page=1")
        self.assertEqual(page.status_code,200)
        data=page.get_json()
        self.assertEqual(data["total_records"],1)
        self.assertEqual(data["customers"][0]["id"],self.alice)
        self.assertEqual(data["customers"][0]["order_count"],3)
        self.assertEqual(data["summary"],{"total":2,"active":2,"with_orders":1,"without_orders":1})
        self.assertNotIn("password_hash",data["customers"][0])

        first=self.admin.get("/api/admin/customers?sort=username&direction=asc&page=1&per_page=1").get_json()
        second=self.admin.get("/api/admin/customers?sort=username&direction=asc&page=2&per_page=1").get_json()
        self.assertEqual(first["customers"][0]["username"],"alice")
        self.assertEqual(second["customers"][0]["username"],"bob")
        self.assertEqual((first["total_pages"],second["page"]),(2,2))
        self.assertEqual(self.admin.get("/api/admin/customers?sort=password_hash").status_code,400)
        self.assertEqual(self.admin.get("/api/admin/customers?start_date=2026-02-30").status_code,400)

    def test_details_include_profile_order_counts_events_and_notifications_only(self):
        response=self.admin.get(f"/api/admin/customers/{self.alice}")
        self.assertEqual(response.status_code,200)
        data=response.get_json()
        self.assertEqual(data["customer"]["username"],"alice")
        self.assertEqual(data["order_summary"],{"total":3,"pending":1,"approved":1,"rejected":1,"confirmed":0,"cancelled":0})
        self.assertEqual(len(data["orders"]),3)
        self.assertEqual(data["activity"]["order_events"][0]["to_status"],"Rejected")
        self.assertEqual(data["activity"]["notifications"][0]["title"],"Order saved")
        self.assertNotIn("password_hash",response.get_data(as_text=True))
        self.assertEqual(self.admin.get("/api/admin/customers/999999").status_code,404)

    def test_status_change_requires_admin_csrf_and_revokes_disabled_sessions(self):
        customer=api.app.test_client()
        customer.get("/login")
        token=self.token(customer)
        customer.post("/login",data={"username":"alice","password":"customer-password-123","csrf_token":token})

        no_token=self.admin.post(f"/api/admin/customers/{self.alice}/status",json={"status":"disabled"})
        self.assertEqual(no_token.status_code,400)
        changed=self.admin.post(
            f"/api/admin/customers/{self.alice}/status",
            json={"status":"disabled"},
            headers={"X-CSRF-Token":self.token(self.admin)},
        )
        self.assertEqual(changed.status_code,200)
        self.assertTrue(changed.get_json()["sessions_revoked"])
        self.assertEqual(customer.get("/api/customer/profile").status_code,401)

        fresh=api.app.test_client()
        token=self.token(fresh)
        response=fresh.post("/login",data={"username":"alice","password":"customer-password-123","csrf_token":token})
        self.assertNotIn("/customer",response.location or "")
        with fresh.session_transaction() as state:
            self.assertNotIn("user_id",state)
        self.assertEqual(self.admin.get("/api/admin/customers?status=disabled").get_json()["customers"][0]["id"],self.alice)
        enabled=self.admin.post(
            f"/api/admin/customers/{self.alice}/status",
            json={"status":"active"},
            headers={"X-CSRF-Token":self.token(self.admin)},
        )
        self.assertEqual(enabled.status_code,200)
        self.assertTrue(enabled.get_json()["is_active"])
        self.assertEqual(self.admin.post(f"/api/admin/customers/{self.alice}/status",json={"status":"enabled"},headers={"X-CSRF-Token":self.token(self.admin)}).status_code,400)
        self.assertEqual(self.admin.post(f"/api/admin/customers/1/status",json={"status":"disabled"},headers={"X-CSRF-Token":self.token(self.admin)}).status_code,404)

    def test_admin_access_control_and_customer_data_isolation(self):
        anonymous=api.app.test_client()
        self.assertEqual(anonymous.get("/api/admin/customers").status_code,401)
        self.assertEqual(anonymous.get(f"/api/admin/customers/{self.alice}").status_code,401)
        other=api.app.test_client()
        token=self.token(other)
        other.post("/login",data={"username":"bob","password":"customer-password-123","csrf_token":token})
        self.assertEqual(other.get("/api/admin/customers").status_code,403)
        self.assertEqual(other.get(f"/api/admin/customers/{self.alice}").status_code,403)
        self.assertEqual(other.post(f"/api/admin/customers/{self.alice}/status",json={"status":"disabled"},headers={"X-CSRF-Token":self.token(other)}).status_code,403)


if __name__=="__main__":
    unittest.main()
