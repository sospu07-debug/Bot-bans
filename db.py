import libsql_client
import time

TURSO_URL = "https://bot-yh12.aws-eu-west-1.turso.io"
TURSO_TOKEN = "eyJhbGciOiJFZERTQSIsInR5cCI6IkpXVCJ9.eyJhIjoicnciLCJpYXQiOjE3OTIwNDU5MjQsImlkIjoiMDFhMGRhMDItODgwMS03YzEyLTk5MDctOWU3NjUyNzU1ZTJiIiwia2lkIjoiVlBQNnp6OUpNWF93enYwZVJiYTliWkZOcnhfMGw0WlJpTFhBSVJEWHNwQSIsInJpZCI6ImViYzJmNWJkLTA0ZTUtNDQ2Mi05M2QwLTJiNDM2Zjc5OTliYyJ9.HqqLiA0YsPrIF9ETqWfbo3l_Vlp7uhsbw_sAEuvhlv6wUuBCaDa0Emn4JxdFWWRwTzRvEapO8tAWHUidtpQ3Cg"

def get_client():
    return libsql_client.create_client_sync(url=TURSO_URL, auth_token=TURSO_TOKEN)


# ============================================================
# تهيئة الجداول
# ============================================================

def init_db():
    client = get_client()

    client.execute('''
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            balance REAL DEFAULT 0
        )
    ''')

    client.execute('''
        CREATE TABLE IF NOT EXISTS used_orders (
            order_id TEXT PRIMARY KEY,
            user_id INTEGER,
            amount REAL,
            used_at INTEGER
        )
    ''')

    client.execute('''
        CREATE TABLE IF NOT EXISTS pending_payments (
            user_id INTEGER PRIMARY KEY,
            expected_amount REAL,
            created_at INTEGER
        )
    ''')

    client.execute('''
        CREATE TABLE IF NOT EXISTS insta_accounts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT,
            description TEXT,
            deliver_message TEXT,
            price REAL
        )
    ''')

    # ============ NEW: SERVICES TABLES ============

    client.execute('''
        CREATE TABLE IF NOT EXISTS services (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            platform TEXT NOT NULL,
            link_method TEXT NOT NULL,
            email TEXT NOT NULL,
            app_password TEXT NOT NULL,
            imap_server TEXT NOT NULL,
            price REAL NOT NULL,
            details TEXT,
            created_at INTEGER NOT NULL,
            active INTEGER DEFAULT 1
        )
    ''')

    client.execute('''
        CREATE TABLE IF NOT EXISTS service_orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            service_id INTEGER NOT NULL,
            status TEXT DEFAULT 'waiting',
            code TEXT,
            started_at INTEGER NOT NULL,
            deadline INTEGER NOT NULL,
            delivered_at INTEGER,
            wait_msg_id INTEGER,
            wait_chat_id INTEGER
        )
    ''')

    client.execute('''
        CREATE TABLE IF NOT EXISTS service_last_uid (
            service_id INTEGER PRIMARY KEY,
            last_uid TEXT
        )
    ''')

    client.close()


# ============================================================
# المستخدمون
# ============================================================

def get_balance(user_id):
    client = get_client()
    result = client.execute("SELECT balance FROM users WHERE user_id = ?", [user_id])
    client.close()
    if result.rows:
        return result.rows[0][0]
    return 0.0


def add_balance(user_id, amount):
    client = get_client()
    client.execute('''
        INSERT INTO users (user_id, balance) VALUES (?, ?)
        ON CONFLICT(user_id) DO UPDATE SET balance = balance + ?
    ''', [user_id, amount, amount])
    client.close()


def deduct_balance(user_id, amount):
    client = get_client()
    client.execute(
        "UPDATE users SET balance = balance - ? WHERE user_id = ?",
        [amount, user_id]
    )
    client.close()


# ============================================================
# الأوردرات المستخدمة
# ============================================================

def is_order_used(order_id):
    client = get_client()
    result = client.execute("SELECT order_id FROM used_orders WHERE order_id = ?", [order_id])
    client.close()
    return len(result.rows) > 0


def save_order(order_id, user_id, amount):
    client = get_client()
    try:
        client.execute('''
            INSERT INTO used_orders (order_id, user_id, amount, used_at)
            VALUES (?, ?, ?, ?)
        ''', [order_id, user_id, amount, int(time.time() * 1000)])
    except Exception:
        pass
    client.close()


# ============================================================
# الدفعات المعلقة
# ============================================================

def set_pending(user_id, amount):
    client = get_client()
    now = int(time.time() * 1000)
    client.execute('''
        INSERT INTO pending_payments (user_id, expected_amount, created_at)
        VALUES (?, ?, ?)
        ON CONFLICT(user_id) DO UPDATE SET expected_amount = ?, created_at = ?
    ''', [user_id, amount, now, amount, now])
    client.close()


def get_pending(user_id):
    client = get_client()
    result = client.execute("SELECT expected_amount FROM pending_payments WHERE user_id = ?", [user_id])
    client.close()
    if result.rows:
        return result.rows[0][0]
    return None


def clear_pending(user_id):
    client = get_client()
    client.execute("DELETE FROM pending_payments WHERE user_id = ?", [user_id])
    client.close()


# ============================================================
# حسابات إنستا (الأصلية)
# ============================================================

def add_insta_account(name, description, deliver_message, price):
    client = get_client()
    client.execute(
        "INSERT INTO insta_accounts (name, description, deliver_message, price) VALUES (?, ?, ?, ?)",
        [name, description, deliver_message, price]
    )
    client.close()


def get_insta_accounts():
    client = get_client()
    result = client.execute("SELECT id, name, description, price FROM insta_accounts")
    client.close()
    accounts = []
    for row in result.rows:
        accounts.append({
            'id': row[0],
            'name': row[1],
            'description': row[2],
            'price': row[3]
        })
    return accounts


def get_insta_account_by_id(acc_id):
    client = get_client()
    result = client.execute(
        "SELECT id, name, description, deliver_message, price FROM insta_accounts WHERE id = ?",
        [acc_id]
    )
    client.close()
    if result.rows:
        row = result.rows[0]
        return {
            'id': row[0],
            'name': row[1],
            'description': row[2],
            'deliver_message': row[3],
            'price': row[4]
        }
    return None


def delete_insta_account(acc_id):
    client = get_client()
    client.execute("DELETE FROM insta_accounts WHERE id = ?", [acc_id])
    client.close()


# ============================================================
# الخدمات الجديدة (SERVICES)
# ============================================================

def add_service(platform, link_method, email_addr, app_password,
                imap_server, price, details):
    client = get_client()
    try:
        client.execute('''
            INSERT INTO services
            (platform, link_method, email, app_password, imap_server,
             price, details, created_at, active)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)
        ''', [platform, link_method, email_addr, app_password,
              imap_server, price, details, int(time.time())])
    finally:
        client.close()


def list_services(platform=None):
    client = get_client()
    try:
        if platform:
            result = client.execute(
                "SELECT id, platform, price, details FROM services "
                "WHERE platform = ? AND active = 1 ORDER BY id DESC",
                [platform]
            )
        else:
            result = client.execute(
                "SELECT id, platform, price, details FROM services "
                "WHERE active = 1 ORDER BY id DESC"
            )
        rows = []
        for row in result.rows:
            rows.append((row[0], row[1], row[2], row[3]))
        return rows
    finally:
        client.close()


def get_service(sid):
    client = get_client()
    try:
        result = client.execute(
            "SELECT id, platform, price, details, email FROM services "
            "WHERE id = ? AND active = 1",
            [sid]
        )
        if result.rows:
            row = result.rows[0]
            return (row[0], row[1], row[2], row[3], row[4])
        return None
    finally:
        client.close()


def create_service_order(user_id, service_id, deadline,
                         wait_msg_id, wait_chat_id):
    client = get_client()
    try:
        now = int(time.time())
        client.execute('''
            INSERT INTO service_orders
            (user_id, service_id, status, started_at, deadline,
             wait_msg_id, wait_chat_id)
            VALUES (?, ?, 'waiting', ?, ?, ?, ?)
        ''', [user_id, service_id, now, deadline, wait_msg_id, wait_chat_id])
    finally:
        client.close()


def get_waiting_orders():
    client = get_client()
    try:
        result = client.execute('''
            SELECT o.id, o.user_id, o.service_id, o.deadline,
                   o.wait_msg_id, o.wait_chat_id,
                   s.email, s.app_password, s.imap_server,
                   s.platform, s.details
            FROM service_orders o
            JOIN services s ON s.id = o.service_id
            WHERE o.status = 'waiting' AND s.active = 1
        ''')
        rows = []
        for row in result.rows:
            rows.append((
                row[0], row[1], row[2], row[3], row[4], row[5],
                row[6], row[7], row[8], row[9], row[10]
            ))
        return rows
    finally:
        client.close()


def mark_order_delivered(order_id, code):
    client = get_client()
    try:
        client.execute(
            "UPDATE service_orders SET status = 'delivered', code = ?, "
            "delivered_at = ? WHERE id = ?",
            [code, int(time.time()), order_id]
        )
    finally:
        client.close()


def mark_order_expired(order_id):
    client = get_client()
    try:
        client.execute(
            "UPDATE service_orders SET status = 'expired' WHERE id = ?",
            [order_id]
        )
    finally:
        client.close()


def get_last_uid(service_id):
    client = get_client()
    try:
        result = client.execute(
            "SELECT last_uid FROM service_last_uid WHERE service_id = ?",
            [service_id]
        )
        if result.rows:
            return result.rows[0][0]
        return None
    finally:
        client.close()


def set_last_uid(service_id, uid):
    client = get_client()
    try:
        client.execute('''
            INSERT INTO service_last_uid (service_id, last_uid)
            VALUES (?, ?)
            ON CONFLICT(service_id) DO UPDATE SET last_uid = excluded.last_uid
        ''', [service_id, uid])
    finally:
        client.close()


# ============================================================
# مستخدمو البوت (مطلوب للبث الجماعي)
# ============================================================

def registered_users():
    client = get_client()
    try:
        result = client.execute("SELECT user_id FROM users")
        return [row[0] for row in result.rows]
    finally:
        client.close()