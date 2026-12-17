import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from werkzeug.security import generate_password_hash

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import api.app as api


class PublicHomepageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.original_db = api.portal_storage.ACCOUNT_DB
        api.portal_storage.ACCOUNT_DB = Path(self.temp.name) / "accounts.sqlite3"
        self.client = api.app.test_client()

    def tearDown(self):
        api.portal_storage.ACCOUNT_DB = self.original_db
        self.temp.cleanup()

    def csrf_token(self):
        self.client.get("/login")
        with self.client.session_transaction() as session:
            return session["csrf_token"]

    def register_customer(self):
        return self.client.post("/register", data={
            "full_name": "Homepage Customer",
            "username": "homepage-customer",
            "email": "homepage@example.com",
            "password": "safe-customer-password",
            "confirm_password": "safe-customer-password",
            "csrf_token": self.csrf_token(),
        })

    def test_anonymous_homepage_and_public_navigation(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        for expected in (
            b"Predictive Demand Intelligence", b'href="/"', b'href="#about"',
            b'href="#contact"', b'id="about"', b'id="contact"',
            b'href="/register"', b'href="/login"', b"Get Started", b"Sign In",
            b"AI-powered demand forecasting", b"Customer order management",
            b"smartware-admin@example.com", b"not a live warehouse feed",
        ):
            with self.subTest(content=expected):
                self.assertIn(expected, response.data)

    def test_customer_registration_login_and_homepage_dashboard_navigation(self):
        registration = self.register_customer()
        self.assertEqual(registration.status_code, 200)
        self.assertIn(b"Go to Sign In", registration.data)
        login = self.client.post("/login", data={
            "username": "homepage-customer",
            "password": "safe-customer-password",
            "csrf_token": self.csrf_token(),
        })
        self.assertEqual(login.status_code, 302)
        self.assertTrue(login.location.endswith("/customer"))
        root = self.client.get("/", follow_redirects=False)
        self.assertEqual(root.status_code, 302)
        self.assertTrue(root.location.endswith("/customer"))
        self.assertEqual(self.client.get("/customer").status_code, 200)
        self.assertEqual(self.client.get("/register").status_code, 200)
        self.assertEqual(self.client.get("/login").status_code, 200)

    def test_admin_homepage_redirect_preserves_admin_dashboard(self):
        password_hash = generate_password_hash("safe-admin-password")
        with patch.dict(os.environ, {
            "SMARTWARE_ADMIN_USERNAME": "homepage-admin",
            "SMARTWARE_ADMIN_PASSWORD_HASH": password_hash,
        }):
            response = self.client.post("/login", data={
                "username": "homepage-admin",
                "password": "safe-admin-password",
                "csrf_token": self.csrf_token(),
            })
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.location.endswith("/admin"))
        root = self.client.get("/", follow_redirects=False)
        self.assertEqual(root.status_code, 302)
        self.assertTrue(root.location.endswith("/dashboard"))
        self.assertEqual(self.client.get("/admin").status_code, 200)
        self.assertEqual(self.client.get("/dashboard").status_code, 200)


if __name__ == "__main__":
    unittest.main()
