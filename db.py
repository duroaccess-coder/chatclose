"""SQLite storage. One file, no server. Fine for dozens of clients; move to Postgres later."""
import os
import json
import sqlite3
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS tenants(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  niche TEXT NOT NULL,
  phone_number_id TEXT UNIQUE,
  wa_token TEXT DEFAULT '',
  owner_phone TEXT DEFAULT '',
  portal_token TEXT UNIQUE,
  settings TEXT DEFAULT '{}',
  active INTEGER DEFAULT 1,
  created REAL
);
CREATE TABLE IF NOT EXISTS items(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id INTEGER NOT NULL,
  name TEXT NOT NULL,
  price INTEGER DEFAULT 0,
  category TEXT DEFAULT '',
  description TEXT DEFAULT '',
  image_url TEXT DEFAULT '',
  in_stock INTEGER DEFAULT 1
);
CREATE TABLE IF NOT EXISTS faqs(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id INTEGER NOT NULL,
  question TEXT NOT NULL,
  answer TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS conversations(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id INTEGER NOT NULL,
  phone TEXT NOT NULL,
  name TEXT DEFAULT '',
  human_until REAL DEFAULT 0,
  last_customer_at REAL DEFAULT 0,
  last_followup_at REAL DEFAULT 0,
  created REAL,
  UNIQUE(tenant_id, phone)
);
CREATE TABLE IF NOT EXISTS messages(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  conv_id INTEGER NOT NULL,
  role TEXT NOT NULL,          -- user | assistant | owner
  content TEXT NOT NULL,
  created REAL
);
CREATE INDEX IF NOT EXISTS idx_msg_conv ON messages(conv_id, id);
CREATE TABLE IF NOT EXISTS processed(wa_id TEXT PRIMARY KEY, created REAL);
CREATE TABLE IF NOT EXISTS leads(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id INTEGER NOT NULL,
  conv_id INTEGER NOT NULL UNIQUE,
  name TEXT DEFAULT '', phone TEXT DEFAULT '',
  interest TEXT DEFAULT '', budget TEXT DEFAULT '', timeline TEXT DEFAULT '',
  score TEXT DEFAULT 'warm', notes TEXT DEFAULT '',
  alerted INTEGER DEFAULT 0,
  created REAL, updated REAL
);
CREATE TABLE IF NOT EXISTS orders(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id INTEGER NOT NULL,
  conv_id INTEGER NOT NULL,
  items_json TEXT, subtotal INTEGER, delivery_fee INTEGER DEFAULT 0,
  total INTEGER, amount_due INTEGER,
  address TEXT DEFAULT '', zone TEXT DEFAULT '', customer_name TEXT DEFAULT '',
  status TEXT DEFAULT 'awaiting_payment',   -- awaiting_payment | paid | confirmed_cod | cancelled
  paystack_ref TEXT, pay_url TEXT DEFAULT '',
  created REAL
);
CREATE TABLE IF NOT EXISTS bookings(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id INTEGER NOT NULL,
  conv_id INTEGER NOT NULL,
  customer_name TEXT DEFAULT '', when_text TEXT, purpose TEXT DEFAULT '',
  created REAL
);
CREATE TABLE IF NOT EXISTS alerts(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id INTEGER NOT NULL,
  conv_id INTEGER,
  kind TEXT, text TEXT, sent_ok INTEGER DEFAULT 0,
  created REAL
);
"""

DEFAULT_SETTINGS = {
    "city": "Lagos",
    "address": "",
    "hours": "",
    "tone": "friendly and professional",
    "greeting": "",
    "payment_info": "",          # bank details if no Paystack
    "paystack_secret": "",       # client's own Paystack secret key (money goes straight to them)
    "orders_enabled": False,
    "bookings_enabled": True,
    "pay_on_delivery": False,
    "deposit_pct": 100,
    "delivery_zones": {},        # {"Lekki Phase 1": 1500}
    "extra_instructions": "",    # client-specific rules added to the AI prompt (admin only)
    "handoff_hours": 4,
    "followup_after_hours": 3,
    "followup_text": "Hi {name}, just checking in. Do you still need help with {interest}? Reply here and we will sort you out.",
    "followup_template": "",     # approved WhatsApp template name for follow-ups after 24h
}


def path():
    return os.environ.get("DB_PATH", "chatclose.db")


def conn():
    c = sqlite3.connect(path(), timeout=30)
    c.row_factory = sqlite3.Row
    try:
        c.execute("PRAGMA journal_mode=WAL")
    except sqlite3.OperationalError:
        pass
    return c

def init():
    c = conn()
    c.executescript(SCHEMA)
    c.commit()
    c.close()


def q(sql, args=(), one=False):
    c = conn()
    try:
        rows = c.execute(sql, args).fetchall()
    finally:
        c.close()
    if one:
        return rows[0] if rows else None
    return rows


def ex(sql, args=()):
    c = conn()
    try:
        cur = c.execute(sql, args)
        c.commit()
        return cur.lastrowid
    finally:
        c.close()


def now():
    return time.time()


def get_tenant(tid):
    return q("SELECT * FROM tenants WHERE id=?", (tid,), one=True)


def settings(tenant):
    s = dict(DEFAULT_SETTINGS)
    try:
        s.update(json.loads(tenant["settings"] or "{}"))
    except Exception:
        pass
    return s


def save_settings(tid, s):
    ex("UPDATE tenants SET settings=? WHERE id=?", (json.dumps(s), tid))
