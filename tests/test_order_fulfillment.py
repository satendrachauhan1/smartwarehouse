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


class FulfillmentTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.old_db=api.portal_storage.ACCOUNT_DB
        api.portal_storage.ACCOUNT_DB=Path(self.temp.name)/"accounts.sqlite3"
        self.sales=patch("api.app.load_historical_sales",return_value=pd.DataFrame([{"date":"2026-12-08","product_id":"SKU-1","product_name":"Phone Alpha","category":"Phones","store_id":"STORE-1","ending_stock_units":12,"reorder_point_units":2}]))
        self.products=patch("api.app.load_products",return_value=pd.DataFrame([{"product_id":"SKU-1","product_name":"Phone Alpha","category":"Phones"}]))
        self.sales.start();self.products.start()
        self.customer=api.app.test_client();self.admin=api.app.test_client();self.other=api.app.test_client()
        self.customer_id=self.register(self.customer,"fulfillment-customer","fulfillment@example.com")
        self.other_id=self.register(self.other,"fulfillment-other","other@example.com")
        self.admin_token=self.csrf(self.admin)
        with patch.dict(os.environ,{"SMARTWARE_ADMIN_USERNAME":"fulfillment-admin","SMARTWARE_ADMIN_PASSWORD_HASH":generate_password_hash("admin-password-123")}):
            self.admin.post("/login",data={"username":"fulfillment-admin","password":"admin-password-123","csrf_token":self.admin_token})

    def tearDown(self):
        self.sales.stop();self.products.stop();api.portal_storage.ACCOUNT_DB=self.old_db;self.temp.cleanup()

    def csrf(self,client):
        client.get("/login")
        with client.session_transaction() as sess:return sess["csrf_token"]

    def register(self,client,username,email):
        token=self.csrf(client)
        client.post("/register",data={"full_name":username.title(),"username":username,"email":email,"password":"customer-password-123","confirm_password":"customer-password-123","csrf_token":token})
        client.post("/login",data={"username":username,"password":"customer-password-123","csrf_token":self.csrf(client)})
        with client.session_transaction() as sess:return sess["user_id"]

    def payload(self,key="fulfillment-order-0001"):
        return {"product_id":"SKU-1","store_id":"STORE-1","quantity":3,"client_request_id":key,"delivery":{"contact_number":"+1 555 123 4567","house_flat":"42B","street_area":"North Street","city":"Springfield","state":"Illinois","pin_code":"62704","landmark":"Library"}}

    def place(self):
        return self.customer.post("/api/customer/orders",json=self.payload(),headers={"X-CSRF-Token":self.csrf(self.customer),"Idempotency-Key":"fulfillment-order-0001"})

    def test_delivery_details_required_validated_and_saved_as_order_snapshot(self):
        invalid=self.payload();invalid["delivery"]["contact_number"]="bad"
        response=self.customer.post("/api/customer/orders",json=invalid,headers={"X-CSRF-Token":self.csrf(self.customer)})
        self.assertEqual(response.status_code,400)
        order=self.place();self.assertEqual(order.status_code,201)
        oid=order.get_json()["order"]["order_id"]
        detail=self.customer.get(f"/api/customer/orders/{oid}").get_json()
        self.assertEqual(detail["delivery"]["city"],"Springfield")
        self.assertEqual(detail["delivery"]["full_name"],"Fulfillment-Customer")
        self.assertEqual(self.other.get(f"/api/customer/orders/{oid}").status_code,404)

    def test_admin_lifecycle_history_notifications_and_reservation_persistence(self):
        order=self.place().get_json()["order"];oid=order["order_id"]
        for status in ["Processing","Packed","Shipped","Delivered"]:
            response=self.admin.post(f"/api/admin/delivery-orders/{oid}/status",json={"status":status,"note":f"Verified {status.lower()}"},headers={"X-CSRF-Token":self.csrf(self.admin)})
            self.assertEqual(response.status_code,200,response.get_json())
            self.assertEqual(response.get_json()["status"],status)
            listing=self.admin.get("/api/admin/delivery-orders?status="+status).get_json()
            self.assertEqual(listing["total_records"],1)
            detail=self.admin.get(f"/api/admin/delivery-orders/{oid}").get_json()
            self.assertEqual(detail["reservation"]["quantity"],3)
        self.assertEqual(self.admin.post(f"/api/admin/delivery-orders/{oid}/status",json={"status":"Processing"},headers={"X-CSRF-Token":self.csrf(self.admin)}).status_code,409)
        notifications=self.customer.get("/api/customer/notifications").get_json()
        self.assertEqual({n["event_type"] for n in notifications["notifications"]},{"OrderConfirmed","OrderProcessing","OrderPacked","OrderShipped","OrderDelivered"})
        self.assertEqual(self.other.get("/api/customer/notifications").get_json()["total_records"],0)
        row=notifications["notifications"][0]
        self.assertEqual(self.customer.post(f"/api/customer/notifications/{row['id']}/read",json={},headers={"X-CSRF-Token":self.csrf(self.customer)}).status_code,200)
        self.assertEqual(self.customer.post("/api/customer/notifications/read-all",json={},headers={"X-CSRF-Token":self.csrf(self.customer)}).status_code,200)
        self.assertEqual(self.customer.get("/api/customer/notifications").get_json()["unread_count"],0)
        timeline=self.customer.get(f"/api/customer/orders/{oid}").get_json()["timeline"]
        self.assertTrue(all(x["complete"] for x in timeline[1:]))

    def test_transition_validation_cancel_before_shipment_releases_reservation(self):
        oid=self.place().get_json()["order"]["order_id"]
        bad=self.admin.post(f"/api/admin/delivery-orders/{oid}/status",json={"status":"Packed"},headers={"X-CSRF-Token":self.csrf(self.admin)})
        self.assertEqual(bad.status_code,409)
        good=self.admin.post(f"/api/admin/delivery-orders/{oid}/status",json={"status":"Processing"},headers={"X-CSRF-Token":self.csrf(self.admin)})
        self.assertEqual(good.status_code,200)
        cancelled=self.customer.post(f"/api/customer/orders/{oid}/cancel",json={},headers={"X-CSRF-Token":self.csrf(self.customer)})
        self.assertEqual(cancelled.status_code,200)
        stock=api.app.test_client()
        with stock.session_transaction() as sess:
            sess["user_id"]=self.customer_id;sess["role"]="customer";sess["csrf_token"]="token"
        self.assertEqual(self.customer.get("/api/customer/products").get_json()["products"][0]["available_stock"],12)
        self.assertEqual(self.customer.post(f"/api/customer/orders/{oid}/cancel",json={},headers={"X-CSRF-Token":self.csrf(self.customer)}).status_code,409)

    def test_fulfillment_update_rolls_back_when_notification_write_fails(self):
        oid=self.place().get_json()["order"]["order_id"]
        with patch("api.app.portal_storage.create_customer_notification",side_effect=api.sqlite3.IntegrityError("forced notification failure")):
            response=self.admin.post(f"/api/admin/delivery-orders/{oid}/status",json={"status":"Processing","note":"Picked"},headers={"X-CSRF-Token":self.csrf(self.admin)})
        self.assertEqual(response.status_code,500)
        detail=self.customer.get(f"/api/customer/orders/{oid}").get_json()
        self.assertEqual(detail["order"]["status"],"Confirmed")
        self.assertEqual(len(detail["history"]),1)

    def test_customer_cannot_change_address_after_shipment_and_admin_api_requires_admin(self):
        oid=self.place().get_json()["order"]["order_id"]
        for status in ["Processing","Packed","Shipped"]:
            self.assertEqual(self.admin.post(f"/api/admin/delivery-orders/{oid}/status",json={"status":status},headers={"X-CSRF-Token":self.csrf(self.admin)}).status_code,200)
        changed=self.payload()["delivery"]
        self.assertEqual(self.customer.put(f"/api/customer/orders/{oid}/delivery",json=changed,headers={"X-CSRF-Token":self.csrf(self.customer)}).status_code,409)
        self.assertEqual(self.customer.get("/api/admin/delivery-orders").status_code,403)


if __name__ == "__main__":
    unittest.main()
