import sys
import tempfile
import unittest
import os
from pathlib import Path
from unittest.mock import patch

from werkzeug.security import check_password_hash, generate_password_hash

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import api.app as api


class CustomerProfileTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.original_db = api.portal_storage.ACCOUNT_DB
        api.portal_storage.ACCOUNT_DB = Path(self.temp.name) / "accounts.sqlite3"
        self.client = api.app.test_client()
        self.other = api.app.test_client()
        self.register(self.client, "profile-one", "one@example.com", "Profile One")
        self.login(self.client, "profile-one")
        self.register(self.other, "profile-two", "two@example.com", "Profile Two")
        self.login(self.other, "profile-two")

    def tearDown(self):
        api.portal_storage.ACCOUNT_DB = self.original_db
        self.temp.cleanup()

    def csrf(self, client):
        client.get("/login")
        with client.session_transaction() as session:
            return session["csrf_token"]

    def register(self, client, username, email, name):
        return client.post("/register", data={
            "full_name": name, "username": username, "email": email,
            "password": "original-password-123", "confirm_password": "original-password-123",
            "csrf_token": self.csrf(client),
        })

    def login(self, client, username, password="original-password-123"):
        return client.post("/login", data={"username": username, "password": password, "csrf_token": self.csrf(client)})

    def update_profile(self, client, **payload):
        return client.put("/api/customer/profile", json=payload, headers={"X-CSRF-Token": self.csrf(client)})

    def change_password(self, client, **payload):
        return client.post("/api/customer/profile/password", json=payload, headers={"X-CSRF-Token": self.csrf(client)})

    def test_profile_page_and_api_show_authenticated_customer_fields(self):
        page = self.client.get("/customer/profile")
        self.assertEqual(page.status_code, 200)
        for value in (b"Profile One", b"profile-one", b"one@example.com", b"Customer", b"Registered", b"Change Password"):
            self.assertIn(value, page.data)
        profile = self.client.get("/api/customer/profile").get_json()["profile"]
        self.assertEqual(profile["role"], "customer")
        self.assertTrue(profile["created_at"])
        self.assertNotIn("password_hash", profile)

    def test_profile_edit_validates_and_ignores_username_or_role_assignment(self):
        response = self.update_profile(self.client, full_name="Updated Name", email="UPDATED@example.com", username="profile-two", role="admin", user_id=2)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["profile"]["email"], "updated@example.com")
        profile = self.client.get("/api/customer/profile").get_json()["profile"]
        self.assertEqual((profile["full_name"], profile["username"], profile["role"]), ("Updated Name", "profile-one", "customer"))
        other_profile = self.other.get("/api/customer/profile").get_json()["profile"]
        self.assertEqual((other_profile["full_name"], other_profile["email"]), ("Profile Two", "two@example.com"))
        self.assertEqual(self.update_profile(self.client, full_name="", email="bad").status_code, 400)
        self.assertEqual(self.update_profile(self.client, full_name="X" * 121, email="valid@example.com").status_code, 400)

    def test_duplicate_email_is_rejected_without_changing_owner(self):
        response = self.update_profile(self.client, full_name="Profile One", email="TWO@example.com")
        self.assertEqual(response.status_code, 409)
        profile = self.client.get("/api/customer/profile").get_json()["profile"]
        self.assertEqual(profile["email"], "one@example.com")

    def test_password_change_verifies_current_password_hashes_new_and_invalidates_sessions(self):
        second_session = api.app.test_client()
        self.login(second_session, "profile-one")
        wrong = self.change_password(self.client, current_password="wrong-current", new_password="updated-password-123", confirm_password="updated-password-123")
        self.assertEqual(wrong.status_code, 400)
        mismatch = self.change_password(self.client, current_password="original-password-123", new_password="updated-password-123", confirm_password="different-password-123")
        self.assertEqual(mismatch.status_code, 400)
        short = self.change_password(self.client, current_password="original-password-123", new_password="short", confirm_password="short")
        self.assertEqual(short.status_code, 400)
        changed = self.change_password(self.client, current_password="original-password-123", new_password="updated-password-123", confirm_password="updated-password-123")
        self.assertEqual(changed.status_code, 200)
        user = api.portal_storage.find_user_by_username("profile-one")
        self.assertNotEqual(user["password_hash"], "updated-password-123")
        self.assertTrue(check_password_hash(user["password_hash"], "updated-password-123"))
        self.assertEqual(self.client.get("/customer").status_code, 302)
        self.assertEqual(second_session.get("/customer").status_code, 302)
        self.assertIn(b"Invalid username or password", self.login(self.client, "profile-one", "original-password-123").data)
        successful = self.login(self.client, "profile-one", "updated-password-123")
        self.assertEqual(successful.status_code, 302)
        self.assertEqual(self.client.get("/customer/profile").status_code, 200)

    def test_profile_access_requires_customer_auth_and_csrf(self):
        anonymous = api.app.test_client()
        self.assertEqual(anonymous.get("/customer/profile").status_code, 302)
        self.assertEqual(anonymous.get("/api/customer/profile").status_code, 401)
        no_csrf = self.client.put("/api/customer/profile", json={"full_name": "Changed", "email": "changed@example.com"})
        self.assertEqual(no_csrf.status_code, 400)
        self.assertEqual(self.client.post("/api/customer/profile/password", json={"current_password": "x"}).status_code, 400)

    def test_admin_role_cannot_access_customer_profile(self):
        admin = api.app.test_client()
        with patch.dict(os.environ, {
            "SMARTWARE_ADMIN_USERNAME": "profile-admin",
            "SMARTWARE_ADMIN_PASSWORD_HASH": generate_password_hash("profile-admin-password"),
        }):
            admin.post("/login", data={"username": "profile-admin", "password": "profile-admin-password", "csrf_token": self.csrf(admin)})
        self.assertEqual(admin.get("/customer/profile").status_code, 403)
        self.assertEqual(admin.get("/api/customer/profile").status_code, 403)


if __name__ == "__main__":
    unittest.main()
