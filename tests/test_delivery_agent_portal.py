import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd
from werkzeug.security import check_password_hash, generate_password_hash

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import api.app as api


class DeliveryAgentPortalTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.old_db=api.portal_storage.ACCOUNT_DB
        self.old_testing=api.app.config["TESTING"]
        api.portal_storage.ACCOUNT_DB=Path(self.temp.name)/"accounts.sqlite3"
        api.app.config["TESTING"]=True
        self.sales=patch("api.app.load_historical_sales",return_value=pd.DataFrame([{
            "date":"2026-12-08","product_id":"SKU-1","product_name":"Phone Alpha","category":"Phones",
            "store_id":"STORE-1","ending_stock_units":50,"reorder_point_units":2,
        }]))
        self.products=patch("api.app.load_products",return_value=pd.DataFrame([{
            "product_id":"SKU-1","product_name":"Phone Alpha","category":"Phones",
        }]))
        self.sales.start();self.products.start()
        self.customer=api.app.test_client()
        self.admin=api.app.test_client()
        self.admin_login()
        self.customer_login()
        self.order_sequence=0

    def tearDown(self):
        self.sales.stop();self.products.stop()
        api.portal_storage.ACCOUNT_DB=self.old_db
        api.app.config["TESTING"]=self.old_testing
        self.temp.cleanup()

    def csrf(self,client):
        client.get("/login")
        with client.session_transaction() as state:
            return state["csrf_token"]

    def admin_login(self):
        with patch.dict(os.environ,{
            "SMARTWARE_ADMIN_USERNAME":"delivery-admin",
            "SMARTWARE_ADMIN_PASSWORD_HASH":generate_password_hash("delivery-admin-password"),
        }):
            token=self.csrf(self.admin)
            return self.admin.post("/login",data={
                "username":"delivery-admin","password":"delivery-admin-password","csrf_token":token,
            })

    def customer_login(self):
        token=self.csrf(self.customer)
        self.customer.post("/register",data={
            "full_name":"Delivery Customer","username":"delivery-customer",
            "email":"delivery-customer@example.com","password":"customer-password-123",
            "confirm_password":"customer-password-123","csrf_token":token,
        })
        return self.customer.post("/login",data={
            "username":"delivery-customer","password":"customer-password-123",
            "csrf_token":self.csrf(self.customer),
        })

    def create_agent(self,username="agent-one",email="agent-one@example.com",activate=True):
        response=self.admin.post("/api/admin/delivery-agents",json={
            "full_name":username.title(),"username":username,"email":email,
            "password":"agent-password-123",
        },headers={"X-CSRF-Token":self.csrf(self.admin)})
        if response.status_code!=201:
            raise AssertionError(response.get_json())
        agent_id=response.get_json()["agent_id"]
        if activate:
            changed=self.admin.post(f"/api/admin/delivery-agents/{agent_id}/status",json={"status":"active"},
                                    headers={"X-CSRF-Token":self.csrf(self.admin)})
            if changed.status_code!=200:
                raise AssertionError(changed.get_json())
        return agent_id

    def agent_login(self,agent,identifier=None):
        client=api.app.test_client()
        response=client.post("/delivery-agent/login",data={
            "identifier":identifier or agent["email"],"password":"agent-password-123",
            "csrf_token":self.csrf(client),
        })
        return client,response

    def create_order(self):
        self.order_sequence+=1
        key=f"delivery-order-{self.order_sequence:04d}"
        response=self.customer.post("/api/customer/orders",json={
            "product_id":"SKU-1","store_id":"STORE-1","quantity":2,"client_request_id":key,
            "delivery":{
                "contact_number":"+1 555 123 4567","house_flat":"42B","street_area":"North Street",
                "city":"Springfield","state":"Illinois","pin_code":"62704","landmark":"Library",
            },
        },headers={"X-CSRF-Token":self.csrf(self.customer),"Idempotency-Key":key})
        self.assertEqual(response.status_code,201,response.get_json())
        return response.get_json()["order"]["order_id"]

    def assign(self,order_id,agent_id):
        return self.admin.post("/api/admin/delivery-assignments",json={
            "order_id":order_id,"agent_id":agent_id,
        },headers={"X-CSRF-Token":self.csrf(self.admin)})

    def test_public_registration_is_not_available_and_admin_creation_starts_inactive(self):
        self.assertEqual(self.admin.get("/admin").status_code,200)
        html=self.admin.get("/admin").get_data(as_text=True)
        self.assertIn("Delivery Agent Accounts",html)
        self.assertIn("Delivery Assignments",html)
        self.assertIn("+ Create Delivery Agent Account",html)
        self.assertIn('<dialog class="agent-modal" id="deliveryAgentModal"',html)
        self.assertIn('id="deliveryAgentCreateForm"',html)
        self.assertNotIn("Create Pending Account",html)
        self.assertNotIn("Pending approval",html)
        self.assertIn("Assigned Orders",html)
        self.assertIn("Completed Orders",html)
        self.assertIn("Are you a Delivery Agent? Login Here",api.app.test_client().get("/").get_data(as_text=True))
        page=self.customer.get("/delivery-agent/login")
        self.assertEqual(page.status_code,200)
        self.assertIn(b"Username or email",page.data)
        self.assertNotIn(b"Forgot password",page.data)
        self.assertNotIn("/delivery-agent/register",{rule.rule for rule in api.app.url_map.iter_rules()})
        self.assertIn(self.customer.get("/delivery-agent/register").status_code,(302,403,404))

        created=self.admin.post("/api/admin/delivery-agents",json={
            "full_name":"Pending Agent","username":"pending-agent",
            "email":"pending-agent@example.com","password":"agent-password-123",
        },headers={"X-CSRF-Token":self.csrf(self.admin)})
        self.assertEqual(created.status_code,201)
        agent_id=created.get_json()["agent_id"]
        con=api.portal_storage.connect()
        try:
            row=con.execute("SELECT password_hash,status FROM delivery_agents WHERE id=?",(agent_id,)).fetchone()
        finally:
            con.close()
        self.assertEqual(row["status"],"inactive")
        self.assertTrue(check_password_hash(row["password_hash"],"agent-password-123"))
        pending_client=api.app.test_client()
        bad_login=pending_client.post("/delivery-agent/login",data={
            "identifier":"pending-agent","password":"agent-password-123","csrf_token":self.csrf(pending_client),
        })
        self.assertEqual(bad_login.status_code,200)
        self.assertIn(b"not active",bad_login.data)
        pending_choice=self.admin.post(f"/api/admin/delivery-agents/{agent_id}/status",json={"status":"pending"},headers={"X-CSRF-Token":self.csrf(self.admin)})
        self.assertEqual(pending_choice.status_code,400)
        activated=self.admin.post(f"/api/admin/delivery-agents/{agent_id}/status",json={"status":"active"},headers={"X-CSRF-Token":self.csrf(self.admin)})
        self.assertEqual(activated.status_code,200)
        active_login,response=self.agent_login({"email":"pending-agent@example.com"})
        self.assertEqual(response.status_code,302)
        self.assertEqual(active_login.get("/api/delivery-agent/assignments").status_code,200)
        self.assertEqual(self.customer.post("/api/admin/delivery-agents",json={},headers={"X-CSRF-Token":self.csrf(self.customer)}).status_code,403)
        self.assertEqual(self.customer.get("/api/admin/delivery-agents").status_code,403)

    def test_login_dashboard_logout_and_role_isolation(self):
        agent_id=self.create_agent()
        con=api.portal_storage.connect()
        try:
            agent=dict(con.execute("SELECT id,full_name,username,email FROM delivery_agents WHERE id=?",(agent_id,)).fetchone())
        finally:
            con.close()
        client,response=self.agent_login(agent)
        self.assertEqual(response.status_code,302)
        self.assertIn("/delivery-agent/dashboard",response.location)
        dashboard=client.get("/delivery-agent/dashboard")
        self.assertEqual(dashboard.status_code,200)
        self.assertIn(b"Delivery Agent Dashboard",dashboard.data)
        self.assertEqual(client.get("/admin").status_code,403)
        self.assertEqual(client.get("/customer").status_code,403)
        self.assertEqual(client.get("/api/admin/delivery-agents").status_code,403)
        self.assertEqual(client.get("/api/customer/orders").status_code,403)
        self.assertEqual(self.customer.get("/api/delivery-agent/assignments").status_code,403)
        self.assertEqual(api.app.test_client().get("/api/delivery-agent/assignments").status_code,401)
        logout=client.post("/delivery-agent/logout",headers={"X-CSRF-Token":self.csrf(client)})
        self.assertEqual(logout.status_code,302)
        with client.session_transaction() as state:
            self.assertNotIn("user_id",state)
        self.assertEqual(client.get("/delivery-agent/dashboard").status_code,302)

    def test_assignment_ownership_status_transitions_outcome_and_history(self):
        agent_id=self.create_agent()
        agent_record={"email":"agent-one@example.com"}
        agent,_=self.agent_login(agent_record)
        other_id=self.create_agent("agent-two","agent-two@example.com")
        other,_=self.agent_login({"email":"agent-two@example.com"})
        order_id=self.create_order()
        for fulfillment_status in ("Processing","Packed","Shipped"):
            update=self.admin.post(f"/api/admin/delivery-orders/{order_id}/status",json={"status":fulfillment_status},headers={"X-CSRF-Token":self.csrf(self.admin)})
            self.assertEqual(update.status_code,200,update.get_json())
        assigned=self.assign(order_id,agent_id)
        self.assertEqual(assigned.status_code,201,assigned.get_json())
        assignment_id=assigned.get_json()["assignment_id"]
        conflict=self.assign(order_id,other_id)
        self.assertEqual(conflict.status_code,409)
        self.assertEqual(other.get("/api/delivery-agent/assignments").get_json()["total_records"],0)
        self.assertEqual(other.post(f"/api/delivery-agent/assignments/{assignment_id}/status",json={"status":"Accepted"},headers={"X-CSRF-Token":self.csrf(other)}).status_code,404)

        listing=agent.get("/api/delivery-agent/assignments").get_json()
        self.assertEqual(listing["total_records"],1)
        task=listing["assignments"][0]
        self.assertEqual(task["contact_number"],"+1 555 123 4567")
        self.assertIn("North Street",task["street_area"])
        self.assertNotIn("email",task)
        self.assertNotIn("password_hash",str(task))

        headers={"X-CSRF-Token":self.csrf(agent)}
        missing_csrf=agent.post(f"/api/delivery-agent/assignments/{assignment_id}/status",json={"status":"Accepted"})
        self.assertEqual(missing_csrf.status_code,400)
        invalid=agent.post(f"/api/delivery-agent/assignments/{assignment_id}/status",json={"status":"In Transit"},headers=headers)
        self.assertEqual(invalid.status_code,409)
        self.assertEqual(agent.post(f"/api/delivery-agent/assignments/{assignment_id}/status",json={"status":"Accepted"},headers=headers).status_code,200)
        self.assertEqual(agent.post(f"/api/delivery-agent/assignments/{assignment_id}/status",json={"status":"In Transit","note":"On the way"},headers=headers).status_code,200)
        missing_confirmation=agent.post(f"/api/delivery-agent/assignments/{assignment_id}/status",json={
            "status":"Completed","outcome":"received_by_customer",
        },headers=headers)
        self.assertEqual(missing_confirmation.status_code,400)
        completed=agent.post(f"/api/delivery-agent/assignments/{assignment_id}/status",json={
            "status":"Completed","outcome":"received_by_customer","outcome_confirmed":True,"note":"Handed to customer",
        },headers=headers)
        self.assertEqual(completed.status_code,200,completed.get_json())
        con=api.portal_storage.connect()
        try:
            order=con.execute("SELECT status FROM customer_orders WHERE order_id=?",(order_id,)).fetchone()
            events=[dict(row) for row in con.execute("SELECT * FROM delivery_assignment_events WHERE assignment_id=? ORDER BY event_id",(assignment_id,))]
        finally:
            con.close()
        self.assertEqual(order["status"],"Delivered")
        self.assertEqual(events[-1]["actor_role"],"delivery_agent")
        self.assertEqual(events[-1]["actor_id"],agent_id)
        self.assertEqual(events[-1]["outcome"],"received_by_customer")
        self.assertTrue(events[-1]["outcome_confirmed"])
        self.assertTrue(events[-1]["changed_at"])
        customer_detail=self.customer.get(f"/api/customer/orders/{order_id}").get_json()
        self.assertEqual(customer_detail["delivery_agent"]["name"],"Agent-One")
        self.assertTrue(any(event["to_status"]=="Delivered" for event in customer_detail["history"]))
        delivered_event=next(event for event in customer_detail["history"] if event["to_status"]=="Delivered")
        self.assertEqual(delivered_event["actor_role"],"delivery_agent")
        self.assertEqual(delivered_event["actor_name"],"Agent-One")
        admin_detail=self.admin.get(f"/api/admin/delivery-orders/{order_id}").get_json()
        self.assertEqual(admin_detail["delivery_agent"]["name"],"Agent-One")
        admin_agents=self.admin.get("/api/admin/delivery-agents").get_json()["agents"]
        self.assertEqual(next(row for row in admin_agents if row["id"]==agent_id)["completed_count"],1)
        admin_history=self.admin.get("/api/admin/delivery-assignments").get_json()["assignments"]
        self.assertEqual(admin_history[0]["history"][-1]["actor_id"],agent_id)

    def test_rejection_reassignment_and_customer_admin_cancellation(self):
        agent_id=self.create_agent()
        second_id=self.create_agent("agent-two","agent-two@example.com")
        agent,_=self.agent_login({"email":"agent-one@example.com"})
        order_id=self.create_order()
        first=self.assign(order_id,agent_id).get_json()["assignment_id"]
        response=agent.post(f"/api/delivery-agent/assignments/{first}/status",json={
            "status":"Rejected","note":"Unable to take this route",
        },headers={"X-CSRF-Token":self.csrf(agent)})
        self.assertEqual(response.status_code,200)
        reassigned=self.assign(order_id,second_id)
        self.assertEqual(reassigned.status_code,201,reassigned.get_json())
        assignment_id=reassigned.get_json()["assignment_id"]
        second_agent,_=self.agent_login({"email":"agent-two@example.com"})
        cancelled=self.customer.post(f"/api/customer/orders/{order_id}/cancel",json={},headers={"X-CSRF-Token":self.csrf(self.customer)})
        self.assertEqual(cancelled.status_code,200)
        cancelled_action=second_agent.post(
            f"/api/delivery-agent/assignments/{assignment_id}/status",json={"status":"Accepted"},
            headers={"X-CSRF-Token":self.csrf(second_agent)},
        )
        self.assertEqual(cancelled_action.status_code,409)
        history=self.admin.get("/api/admin/delivery-assignments").get_json()["assignments"]
        cancelled_assignment=next(row for row in history if row["assignment_id"]==assignment_id)
        self.assertEqual(cancelled_assignment["status"],"Cancelled")
        self.assertEqual(cancelled_assignment["history"][-1]["actor_role"],"customer")
        second_order=self.create_order()
        third_agent=self.create_agent("agent-three","agent-three@example.com")
        admin_cancel_assignment=self.assign(second_order,third_agent).get_json()["assignment_id"]
        self.assertEqual(self.admin.post(f"/api/admin/orders/{second_order}/cancel",json={},headers={"X-CSRF-Token":self.csrf(self.admin)}).status_code,200)
        admin_history=self.admin.get("/api/admin/delivery-assignments").get_json()["assignments"]
        admin_cancelled=next(row for row in admin_history if row["assignment_id"]==admin_cancel_assignment)
        self.assertEqual(admin_cancelled["status"],"Cancelled")
        self.assertEqual(admin_cancelled["history"][-1]["actor_role"],"admin")

    def test_inactive_agent_cannot_login_and_active_assignments_are_released(self):
        agent_id=self.create_agent()
        agent,_=self.agent_login({"email":"agent-one@example.com"})
        order_id=self.create_order()
        assignment_id=self.assign(order_id,agent_id).get_json()["assignment_id"]
        disabled=self.admin.post(f"/api/admin/delivery-agents/{agent_id}/status",json={"status":"inactive"},headers={"X-CSRF-Token":self.csrf(self.admin)})
        self.assertEqual(disabled.status_code,200)
        self.assertTrue(disabled.get_json()["sessions_revoked"])
        self.assertEqual(agent.get("/api/delivery-agent/assignments").status_code,401)
        fresh=api.app.test_client()
        login=fresh.post("/delivery-agent/login",data={"identifier":"agent-one","password":"agent-password-123","csrf_token":self.csrf(fresh)})
        self.assertEqual(login.status_code,200)
        with fresh.session_transaction() as state:
            self.assertNotIn("user_id",state)
        history=self.admin.get("/api/admin/delivery-assignments").get_json()["assignments"]
        released=next(row for row in history if row["assignment_id"]==assignment_id)
        self.assertEqual(released["status"],"Cancelled")
        self.assertEqual(released["history"][-1]["actor_role"],"admin")

    def test_legacy_orders_remain_readable_but_without_address_cannot_be_assigned(self):
        agent_id=self.create_agent()
        con=api.portal_storage.connect()
        try:
            con.execute(
                "INSERT INTO customer_orders(order_id,customer_id,product_id,product_name,store_id,requested_quantity,order_date,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,'Confirmed',?,?)",
                ("legacy-delivery-order",self.customer.get("/api/customer/profile").get_json()["profile"].get("id"),"SKU-1","Phone Alpha","STORE-1",1,"2026-12-10","2026-12-10","2026-12-10"),
            )
        finally:
            con.close()
        self.assertEqual(self.admin.get("/api/admin/delivery-orders/legacy-delivery-order").status_code,200)
        response=self.assign("legacy-delivery-order",agent_id)
        self.assertEqual(response.status_code,409)
        self.assertIn("delivery details",response.get_json()["error"].lower())

    def test_schema_upgrade_preserves_existing_order_actor_attribution(self):
        legacy_path=Path(self.temp.name)/"legacy-agent-audit.sqlite3"
        con=sqlite3.connect(legacy_path)
        con.executescript("""
            CREATE TABLE users(id INTEGER PRIMARY KEY,full_name TEXT NOT NULL,username TEXT NOT NULL UNIQUE,
                email TEXT NOT NULL UNIQUE,password_hash TEXT NOT NULL,role TEXT NOT NULL,created_at TEXT NOT NULL);
            CREATE TABLE customer_orders(order_id TEXT PRIMARY KEY,customer_id INTEGER NOT NULL REFERENCES users(id),
                product_id TEXT NOT NULL,product_name TEXT NOT NULL,store_id TEXT NOT NULL,requested_quantity INTEGER NOT NULL,
                order_date TEXT NOT NULL,status TEXT NOT NULL CHECK(status IN ('Pending','Approved','Rejected','Cancelled')),
                created_at TEXT NOT NULL,updated_at TEXT NOT NULL);
            CREATE TABLE customer_order_events(event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_id TEXT NOT NULL REFERENCES customer_orders(order_id) ON DELETE CASCADE,
                from_status TEXT,to_status TEXT NOT NULL CHECK(to_status IN ('Pending','Approved','Rejected','Cancelled')),
                changed_at TEXT NOT NULL,actor_user_id INTEGER REFERENCES users(id),available_stock_at_review INTEGER,
                note TEXT,actor_role TEXT,actor_name TEXT);
            INSERT INTO users VALUES(1,'Legacy Admin','legacy-admin','legacy-admin@example.com','hash','admin','2024-01-01');
            INSERT INTO customer_orders VALUES('LEGACY-AGENT-1',1,'SKU-1','Phone Alpha','STORE-1',1,'2024-01-01',
                'Pending','2024-01-01','2024-01-01');
            INSERT INTO customer_order_events(order_id,from_status,to_status,changed_at,actor_user_id,note,actor_role,actor_name)
                VALUES('LEGACY-AGENT-1',NULL,'Pending','2024-01-01',1,'Preserve this event','admin','Legacy Admin');
        """)
        con.close()

        api.portal_storage.initialize_database(legacy_path)
        con=api.portal_storage.connect(legacy_path)
        try:
            event=con.execute("SELECT actor_role,actor_name,note FROM customer_order_events WHERE order_id='LEGACY-AGENT-1'").fetchone()
            self.assertEqual(tuple(event),("admin","Legacy Admin","Preserve this event"))
            self.assertEqual(con.execute("SELECT status FROM customer_orders WHERE order_id='LEGACY-AGENT-1'").fetchone()[0],"Pending")
            self.assertEqual(con.execute("PRAGMA foreign_key_check").fetchall(),[])
        finally:
            con.close()

    def test_existing_pending_delivery_agents_are_migrated_to_inactive_without_losing_account_data(self):
        legacy_path=Path(self.temp.name)/"legacy-agent.sqlite3"
        con=sqlite3.connect(legacy_path)
        con.executescript("""
            CREATE TABLE users(id INTEGER PRIMARY KEY AUTOINCREMENT,full_name TEXT NOT NULL,username TEXT NOT NULL COLLATE NOCASE UNIQUE,email TEXT NOT NULL COLLATE NOCASE UNIQUE,password_hash TEXT NOT NULL,role TEXT NOT NULL CHECK(role IN ('admin','customer')),created_at TEXT NOT NULL,is_active INTEGER NOT NULL DEFAULT 1);
            INSERT INTO users(full_name,username,email,password_hash,role,created_at) VALUES('Legacy Admin','legacy-admin','legacy-admin@example.com','hash','admin','2024-01-01');
            CREATE TABLE delivery_agents(id INTEGER PRIMARY KEY AUTOINCREMENT,full_name TEXT NOT NULL,username TEXT NOT NULL COLLATE NOCASE UNIQUE,email TEXT NOT NULL COLLATE NOCASE UNIQUE,password_hash TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','active','inactive')),session_version INTEGER NOT NULL DEFAULT 1,created_at TEXT NOT NULL,updated_at TEXT NOT NULL,approved_at TEXT,approved_by INTEGER REFERENCES users(id));
            INSERT INTO delivery_agents(full_name,username,email,password_hash,status,created_at,updated_at) VALUES('Legacy Agent','legacy-agent','legacy-agent@example.com','keep-this-hash','pending','2024-01-02','2024-01-03');
        """)
        con.close()

        api.portal_storage.initialize_database(legacy_path)
        con=api.portal_storage.connect(legacy_path)
        try:
            row=con.execute("SELECT full_name,username,email,password_hash,status,created_at,updated_at FROM delivery_agents WHERE username='legacy-agent'").fetchone()
            self.assertEqual(tuple(row),("Legacy Agent","legacy-agent","legacy-agent@example.com","keep-this-hash","inactive","2024-01-02","2024-01-03"))
        finally:
            con.close()


if __name__=="__main__":
    unittest.main()
