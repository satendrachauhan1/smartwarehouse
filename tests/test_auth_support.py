"""Isolated administrator login for the existing authenticated API regression tests."""
import tempfile
from pathlib import Path

from werkzeug.security import generate_password_hash

from api import app as api_module

_test_database = tempfile.TemporaryDirectory(prefix="smartware-auth-tests-")
api_module.portal_storage.ACCOUNT_DB = Path(_test_database.name) / "portal.sqlite3"
TEST_ADMIN = "suite-admin"
TEST_PASSWORD = "suite-only-password"
TEST_PASSWORD_HASH = generate_password_hash(TEST_PASSWORD)


def login_as_admin(client):
    storage = api_module.portal_storage
    storage.initialize_database()
    con = storage.connect()
    try:
        con.execute(
            "INSERT OR IGNORE INTO users(full_name,username,email,password_hash,role,created_at) VALUES(?,?,?,?, 'admin', datetime('now'))",
            ("Suite Administrator", TEST_ADMIN, "suite-admin@test.invalid", TEST_PASSWORD_HASH),
        )
    finally:
        con.close()
    client.get("/login")
    with client.session_transaction() as session:
        token = session["csrf_token"]
    result = client.post("/login", data={"username": TEST_ADMIN, "password": TEST_PASSWORD, "csrf_token": token})
    if result.status_code not in (302, 303):
        raise AssertionError("Unable to authenticate API regression test client")
    return client
