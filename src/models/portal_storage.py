"""Persistent identity and customer order storage for the SmartWare portal."""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

from werkzeug.security import check_password_hash, generate_password_hash

PROJECT_ROOT = Path(__file__).resolve().parents[2]
ACCOUNT_DB = Path(os.environ.get("SMARTWARE_ACCOUNT_DB", PROJECT_ROOT / "instance" / "smartware_accounts_orders.sqlite3"))


def connect(db_path: Path | str | None = None) -> sqlite3.Connection:
    path = Path(db_path) if db_path is not None else ACCOUNT_DB
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=15, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.execute("PRAGMA busy_timeout = 15000")
    return con


def _migrate_order_status_schema(con: sqlite3.Connection) -> None:
    """Extend legacy order/event CHECK constraints without dropping historical rows."""
    order_row = con.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='customer_orders'").fetchone()
    order_columns = {row["name"] for row in con.execute("PRAGMA table_info(customer_orders)")}
    if order_row and ("Delivered" not in (order_row["sql"] or "") or "client_request_id" not in order_columns):
        con.execute("PRAGMA foreign_keys=OFF")
        con.execute("BEGIN IMMEDIATE")
        try:
            request_expr = "client_request_id" if "client_request_id" in order_columns else "NULL"
            con.execute("""CREATE TABLE customer_orders_new (
                order_id TEXT PRIMARY KEY,
                customer_id INTEGER NOT NULL REFERENCES users(id),
                product_id TEXT NOT NULL,
                product_name TEXT NOT NULL,
                store_id TEXT NOT NULL,
                requested_quantity INTEGER NOT NULL CHECK(requested_quantity > 0),
                order_date TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('Pending','Approved','Rejected','Cancelled','Confirmed','Processing','Packed','Shipped','Delivered')),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                client_request_id TEXT,
                UNIQUE(customer_id,client_request_id)
            )""")
            con.execute(f"INSERT INTO customer_orders_new(order_id,customer_id,product_id,product_name,store_id,requested_quantity,order_date,status,created_at,updated_at,client_request_id) SELECT order_id,customer_id,product_id,product_name,store_id,requested_quantity,order_date,status,created_at,updated_at,{request_expr} FROM customer_orders")
            con.execute("DROP TABLE customer_orders")
            con.execute("ALTER TABLE customer_orders_new RENAME TO customer_orders")
            con.execute("CREATE INDEX IF NOT EXISTS idx_customer_orders_customer ON customer_orders(customer_id,order_date DESC)")
            con.execute("CREATE INDEX IF NOT EXISTS idx_customer_orders_stock ON customer_orders(product_id,store_id,status)")
            con.commit()
        except Exception:
            con.rollback()
            raise
        finally:
            con.execute("PRAGMA foreign_keys=ON")

    event_row = con.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='customer_order_events'").fetchone()
    event_columns = {row["name"] for row in con.execute("PRAGMA table_info(customer_order_events)")}
    if event_row and ("Delivered" not in (event_row["sql"] or "") or "available_stock_at_confirmation" not in event_columns):
        confirmation_expr = "available_stock_at_confirmation" if "available_stock_at_confirmation" in event_columns else "NULL"
        actor_role_expr = "actor_role" if "actor_role" in event_columns else "NULL"
        actor_name_expr = "actor_name" if "actor_name" in event_columns else "NULL"
        con.execute("PRAGMA foreign_keys=OFF")
        con.execute("BEGIN IMMEDIATE")
        try:
            con.execute("""CREATE TABLE customer_order_events_new (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_id TEXT NOT NULL REFERENCES customer_orders(order_id) ON DELETE CASCADE,
                from_status TEXT,
                to_status TEXT NOT NULL CHECK(to_status IN ('Pending','Approved','Rejected','Cancelled','Confirmed','Processing','Packed','Shipped','Delivered')),
                changed_at TEXT NOT NULL,
                actor_user_id INTEGER REFERENCES users(id),
                available_stock_at_review INTEGER CHECK(available_stock_at_review IS NULL OR available_stock_at_review >= 0),
                note TEXT,
                available_stock_at_confirmation INTEGER CHECK(available_stock_at_confirmation IS NULL OR available_stock_at_confirmation >= 0),
                actor_role TEXT,
                actor_name TEXT
            )""")
            con.execute(
                "INSERT INTO customer_order_events_new(event_id,order_id,from_status,to_status,changed_at,actor_user_id,available_stock_at_review,note,available_stock_at_confirmation,actor_role,actor_name) "
                f"SELECT event_id,order_id,from_status,to_status,changed_at,actor_user_id,available_stock_at_review,note,{confirmation_expr},{actor_role_expr},{actor_name_expr} FROM customer_order_events"
            )
            con.execute("DROP TABLE customer_order_events")
            con.execute("ALTER TABLE customer_order_events_new RENAME TO customer_order_events")
            con.execute("CREATE INDEX IF NOT EXISTS idx_order_events_order ON customer_order_events(order_id,event_id)")
            con.commit()
        except Exception:
            con.rollback()
            raise
        finally:
            con.execute("PRAGMA foreign_keys=ON")


def initialize_database(db_path: Path | str | None = None) -> None:
    con = connect(db_path)
    try:
        con.executescript("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                full_name TEXT NOT NULL,
                username TEXT NOT NULL COLLATE NOCASE UNIQUE,
                email TEXT NOT NULL COLLATE NOCASE UNIQUE,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('admin', 'customer')),
                created_at TEXT NOT NULL,
                is_active INTEGER NOT NULL DEFAULT 1 CHECK(is_active IN (0,1))
            );
            CREATE TABLE IF NOT EXISTS customer_orders (
                order_id TEXT PRIMARY KEY,
                customer_id INTEGER NOT NULL REFERENCES users(id),
                product_id TEXT NOT NULL,
                product_name TEXT NOT NULL,
                store_id TEXT NOT NULL,
                requested_quantity INTEGER NOT NULL CHECK(requested_quantity > 0),
                order_date TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('Pending', 'Approved', 'Rejected', 'Cancelled', 'Confirmed', 'Processing', 'Packed', 'Shipped', 'Delivered')),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                client_request_id TEXT,
                UNIQUE(customer_id,client_request_id)
            );
            CREATE INDEX IF NOT EXISTS idx_customer_orders_customer ON customer_orders(customer_id, order_date DESC);
            CREATE INDEX IF NOT EXISTS idx_customer_orders_stock ON customer_orders(product_id, store_id, status);
            CREATE TABLE IF NOT EXISTS customer_order_events (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_id TEXT NOT NULL REFERENCES customer_orders(order_id) ON DELETE CASCADE,
                from_status TEXT,
                to_status TEXT NOT NULL CHECK(to_status IN ('Pending', 'Approved', 'Rejected', 'Cancelled', 'Confirmed', 'Processing', 'Packed', 'Shipped', 'Delivered')),
                changed_at TEXT NOT NULL,
                actor_user_id INTEGER REFERENCES users(id),
                available_stock_at_review INTEGER CHECK(available_stock_at_review IS NULL OR available_stock_at_review >= 0),
                note TEXT,
                available_stock_at_confirmation INTEGER CHECK(available_stock_at_confirmation IS NULL OR available_stock_at_confirmation >= 0),
                actor_role TEXT,
                actor_name TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_order_events_order ON customer_order_events(order_id, event_id);
            CREATE TABLE IF NOT EXISTS customer_notifications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                customer_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                event_key TEXT NOT NULL,
                event_type TEXT NOT NULL CHECK(event_type IN ('OrderConfirmed','OrderUnavailable','OrderCancelled','OrderProcessing','OrderPacked','OrderShipped','OrderDelivered')),
                order_id TEXT,
                title TEXT NOT NULL,
                message TEXT NOT NULL,
                created_at TEXT NOT NULL,
                is_read INTEGER NOT NULL DEFAULT 0 CHECK(is_read IN (0,1)),
                UNIQUE(customer_id,event_key)
            );
            CREATE INDEX IF NOT EXISTS idx_customer_notifications_owner ON customer_notifications(customer_id,is_read,created_at DESC);
            CREATE TABLE IF NOT EXISTS customer_order_requests (
                customer_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                request_id TEXT NOT NULL,
                product_id TEXT NOT NULL,
                store_id TEXT NOT NULL,
                requested_quantity INTEGER NOT NULL CHECK(requested_quantity > 0),
                outcome TEXT NOT NULL CHECK(outcome IN ('Confirmed','Unavailable')),
                order_id TEXT,
                available_quantity INTEGER,
                stock_as_of TEXT,
                created_at TEXT NOT NULL,
                delivery_fingerprint TEXT,
                PRIMARY KEY(customer_id,request_id)
            );
            CREATE TABLE IF NOT EXISTS customer_order_delivery (
                order_id TEXT PRIMARY KEY REFERENCES customer_orders(order_id) ON DELETE CASCADE,
                full_name TEXT NOT NULL,
                email TEXT NOT NULL,
                contact_number TEXT NOT NULL,
                house_flat TEXT NOT NULL,
                street_area TEXT NOT NULL,
                city TEXT NOT NULL,
                state TEXT NOT NULL,
                pin_code TEXT NOT NULL,
                landmark TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS delivery_agents (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                full_name TEXT NOT NULL,
                username TEXT NOT NULL COLLATE NOCASE UNIQUE,
                email TEXT NOT NULL COLLATE NOCASE UNIQUE,
                password_hash TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'inactive' CHECK(status IN ('active','inactive')),
                session_version INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                approved_at TEXT,
                approved_by INTEGER REFERENCES users(id)
            );
            CREATE TABLE IF NOT EXISTS delivery_assignments (
                assignment_id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_id TEXT NOT NULL REFERENCES customer_orders(order_id),
                agent_id INTEGER NOT NULL REFERENCES delivery_agents(id),
                assigned_at TEXT NOT NULL,
                assigned_by INTEGER NOT NULL REFERENCES users(id),
                status TEXT NOT NULL CHECK(status IN ('Assigned','Accepted','Rejected','In Transit','Completed','Cancelled')),
                updated_at TEXT NOT NULL
            );
            CREATE UNIQUE INDEX IF NOT EXISTS idx_delivery_assignment_one_active
                ON delivery_assignments(order_id)
                WHERE status IN ('Assigned','Accepted','In Transit');
            CREATE INDEX IF NOT EXISTS idx_delivery_assignment_agent
                ON delivery_assignments(agent_id,status,assigned_at DESC);
            CREATE TABLE IF NOT EXISTS delivery_assignment_events (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                assignment_id INTEGER NOT NULL REFERENCES delivery_assignments(assignment_id),
                from_status TEXT,
                to_status TEXT NOT NULL CHECK(to_status IN ('Assigned','Accepted','Rejected','In Transit','Completed','Cancelled')),
                changed_at TEXT NOT NULL,
                actor_role TEXT NOT NULL CHECK(actor_role IN ('admin','customer','delivery_agent','system')),
                actor_id INTEGER,
                note TEXT,
                outcome TEXT,
                outcome_confirmed INTEGER NOT NULL DEFAULT 0 CHECK(outcome_confirmed IN (0,1))
            );
            CREATE INDEX IF NOT EXISTS idx_delivery_assignment_events_history
                ON delivery_assignment_events(assignment_id,event_id);
        """)
        # Older releases stored unapproved accounts as pending. Keep their identity,
        # password, and assignment history, while moving them into the new inactive state.
        con.execute("UPDATE delivery_agents SET status='inactive' WHERE status='pending'")
        _migrate_order_status_schema(con)
        event_columns={row["name"] for row in con.execute("PRAGMA table_info(customer_order_events)")}
        if "actor_role" not in event_columns:con.execute("ALTER TABLE customer_order_events ADD COLUMN actor_role TEXT")
        if "actor_name" not in event_columns:con.execute("ALTER TABLE customer_order_events ADD COLUMN actor_name TEXT")
        request_columns = {row["name"] for row in con.execute("PRAGMA table_info(customer_order_requests)")}
        if "delivery_fingerprint" not in request_columns:
            con.execute("ALTER TABLE customer_order_requests ADD COLUMN delivery_fingerprint TEXT")
        notification_sql = con.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='customer_notifications'").fetchone()["sql"] or ""
        if "OrderDelivered" not in notification_sql:
            con.execute("PRAGMA foreign_keys=OFF")
            con.execute("BEGIN IMMEDIATE")
            try:
                con.execute("""CREATE TABLE customer_notifications_new (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    customer_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    event_key TEXT NOT NULL,
                    event_type TEXT NOT NULL CHECK(event_type IN ('OrderConfirmed','OrderUnavailable','OrderCancelled','OrderProcessing','OrderPacked','OrderShipped','OrderDelivered')),
                    order_id TEXT, title TEXT NOT NULL, message TEXT NOT NULL, created_at TEXT NOT NULL,
                    is_read INTEGER NOT NULL DEFAULT 0 CHECK(is_read IN (0,1)), UNIQUE(customer_id,event_key)
                )""")
                con.execute("INSERT INTO customer_notifications_new SELECT id,customer_id,event_key,event_type,order_id,title,message,created_at,is_read FROM customer_notifications")
                con.execute("DROP TABLE customer_notifications")
                con.execute("ALTER TABLE customer_notifications_new RENAME TO customer_notifications")
                con.execute("CREATE INDEX IF NOT EXISTS idx_customer_notifications_owner ON customer_notifications(customer_id,is_read,created_at DESC)")
                con.commit()
            except Exception:
                con.rollback()
                raise
            finally:
                con.execute("PRAGMA foreign_keys=ON")
        user_columns = {row["name"] for row in con.execute("PRAGMA table_info(users)")}
        if "session_version" not in user_columns:
            con.execute("ALTER TABLE users ADD COLUMN session_version INTEGER NOT NULL DEFAULT 1")
        if "is_active" not in user_columns:
            con.execute("ALTER TABLE users ADD COLUMN is_active INTEGER NOT NULL DEFAULT 1 CHECK(is_active IN (0,1))")
        admin_username = os.environ.get("SMARTWARE_ADMIN_USERNAME", "").strip()
        admin_hash = os.environ.get("SMARTWARE_ADMIN_PASSWORD_HASH", "").strip()
        if admin_username and admin_hash:
            # Never replace a configured administrator password on subsequent starts.
            con.execute(
                "INSERT OR IGNORE INTO users(full_name, username, email, password_hash, role, created_at) VALUES(?,?,?,?,?,datetime('now'))",
                ("SmartWare Administrator", admin_username, f"{admin_username}@admin.invalid", admin_hash, "admin"),
            )
    finally:
        con.close()


def create_customer(full_name: str, username: str, email: str, password: str, db_path=None) -> int:
    initialize_database(db_path)
    con = connect(db_path)
    try:
        cur = con.execute(
            "INSERT INTO users(full_name, username, email, password_hash, role, created_at) VALUES(?,?,?,?, 'customer', datetime('now'))",
            (full_name, username, email, generate_password_hash(password)),
        )
        return int(cur.lastrowid)
    finally:
        con.close()


def find_user_by_username(username: str, db_path=None):
    initialize_database(db_path)
    con = connect(db_path)
    try:
        row = con.execute("SELECT * FROM users WHERE username = ? COLLATE NOCASE", (username,)).fetchone()
        return dict(row) if row else None
    finally:
        con.close()


def authenticate_user(username: str, password: str, db_path=None):
    user = find_user_by_username(username, db_path)
    if user and user.get("is_active", 1) and check_password_hash(user["password_hash"], password):
        return user
    return None


def insert_delivery_agent(con: sqlite3.Connection, full_name: str, username: str, email: str, password: str, now: str) -> int:
    cursor=con.execute(
        "INSERT INTO delivery_agents(full_name,username,email,password_hash,status,created_at,updated_at) "
        "VALUES(?,?,?,?, 'inactive',?,?)",
        (full_name,username,email,generate_password_hash(password),now,now),
    )
    return int(cursor.lastrowid)


def authenticate_delivery_agent(identifier: str, password: str, db_path=None):
    initialize_database(db_path)
    con=connect(db_path)
    try:
        row=con.execute(
            "SELECT id,full_name,username,email,password_hash,status,session_version "
            "FROM delivery_agents WHERE username=? COLLATE NOCASE OR email=? COLLATE NOCASE",
            (identifier,identifier),
        ).fetchone()
        if row is None or row["status"]!="active" or not check_password_hash(row["password_hash"],password):
            return None
        return {key:row[key] for key in ("id","full_name","username","email","session_version")}
    finally:
        con.close()


def get_delivery_agent_session_version(agent_id: int, db_path=None):
    con=connect(db_path)
    try:
        row=con.execute("SELECT session_version FROM delivery_agents WHERE id=?",(agent_id,)).fetchone()
        return int(row["session_version"]) if row else None
    finally:
        con.close()


def get_customer_profile(user_id: int, db_path=None):
    initialize_database(db_path)
    con = connect(db_path)
    try:
        row = con.execute(
            "SELECT id,full_name,username,email,role,created_at FROM users WHERE id=? AND role='customer'",
            (user_id,),
        ).fetchone()
        return dict(row) if row else None
    finally:
        con.close()


def update_customer_profile(user_id: int, full_name: str, email: str, db_path=None) -> None:
    initialize_database(db_path)
    con = connect(db_path)
    try:
        cur = con.execute(
            "UPDATE users SET full_name=?,email=? WHERE id=? AND role='customer'",
            (full_name, email, user_id),
        )
        if cur.rowcount != 1:
            raise LookupError("Customer account not found.")
    finally:
        con.close()


def change_customer_password(user_id: int, current_password: str, new_password: str, db_path=None) -> bool:
    """Verify current credentials, replace the hash and invalidate all sessions atomically."""
    initialize_database(db_path)
    con = connect(db_path)
    try:
        con.execute("BEGIN IMMEDIATE")
        row = con.execute(
            "SELECT password_hash FROM users WHERE id=? AND role='customer'",
            (user_id,),
        ).fetchone()
        if row is None or not check_password_hash(row["password_hash"], current_password):
            con.rollback()
            return False
        con.execute(
            "UPDATE users SET password_hash=?,session_version=session_version+1 WHERE id=? AND role='customer'",
            (generate_password_hash(new_password), user_id),
        )
        con.commit()
        return True
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def get_session_version(user_id: int, db_path=None):
    con = connect(db_path)
    try:
        row = con.execute("SELECT session_version FROM users WHERE id=?", (user_id,)).fetchone()
        return int(row["session_version"]) if row else None
    except sqlite3.OperationalError as error:
        if "no such column: session_version" not in str(error):
            raise
    finally:
        con.close()
    # Migrate databases created before versioned session invalidation was added.
    initialize_database(db_path)
    con = connect(db_path)
    try:
        row = con.execute("SELECT session_version FROM users WHERE id=?", (user_id,)).fetchone()
        return int(row["session_version"]) if row else None
    finally:
        con.close()


def create_order_record(con: sqlite3.Connection, *, order_id: str, customer_id: int,
                        product_id: str, product_name: str, store_id: str,
                        quantity: int, order_date: str, now: str,
                        client_request_id: str) -> None:
    con.execute(
        "INSERT INTO customer_orders(order_id,customer_id,product_id,product_name,store_id,requested_quantity,order_date,status,created_at,updated_at,client_request_id) VALUES(?,?,?,?,?,?,?,'Confirmed',?,?,?)",
        (order_id, customer_id, product_id, product_name, store_id, quantity, order_date, now, now, client_request_id),
    )


def record_order_event(con: sqlite3.Connection, *, order_id: str, from_status: str | None,
                       to_status: str, changed_at: str, actor_user_id: int | None,
                       available_stock_at_review: int | None = None, note: str | None = None,
                       available_stock_at_confirmation: int | None = None,
                       actor_role: str | None = None, actor_name: str | None = None) -> None:
    """Append an immutable status event using the caller's active transaction."""
    con.execute(
        "INSERT INTO customer_order_events(order_id,from_status,to_status,changed_at,actor_user_id,available_stock_at_review,note,available_stock_at_confirmation,actor_role,actor_name) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (order_id, from_status, to_status, changed_at, actor_user_id, available_stock_at_review, note, available_stock_at_confirmation,actor_role,actor_name),
    )


def create_customer_notification(con: sqlite3.Connection, *, customer_id: int, event_key: str,
                                event_type: str, order_id: str | None, title: str,
                                message: str, created_at: str) -> bool:
    cur = con.execute(
        "INSERT OR IGNORE INTO customer_notifications(customer_id,event_key,event_type,order_id,title,message,created_at) VALUES(?,?,?,?,?,?,?)",
        (customer_id,event_key,event_type,order_id,title,message,created_at),
    )
    return cur.rowcount == 1
