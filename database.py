import sqlite3
from pathlib import Path
from datetime import datetime, timezone

DB_PATH = Path(__file__).with_name("bot.db")


def connect():
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.execute("PRAGMA journal_mode = WAL")
    return con


def init_db():
    with connect() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            referrer_id INTEGER,
            balance INTEGER NOT NULL DEFAULT 0,
            banned INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS referrals (
            referred_id INTEGER PRIMARY KEY,
            referrer_id INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL,
            confirmed_at TEXT
        );
        CREATE TABLE IF NOT EXISTS configs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            volume INTEGER NOT NULL,
            config_text TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'available',
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS withdrawals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            volume INTEGER NOT NULL,
            cost INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            config_id INTEGER,
            created_at TEXT NOT NULL,
            processed_at TEXT
        );
        CREATE TABLE IF NOT EXISTS transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            amount INTEGER NOT NULL,
            reason TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        """)
        con.commit()


def now():
    return datetime.now(timezone.utc).isoformat()


def add_user(user_id, username, referrer_id=None):
    with connect() as con:
        existing = con.execute("SELECT user_id FROM users WHERE user_id=?", (user_id,)).fetchone()
        if existing:
            con.execute("UPDATE users SET username=? WHERE user_id=?", (username, user_id))
            con.commit()
            return
        con.execute(
            "INSERT INTO users(user_id, username, referrer_id, created_at) VALUES(?,?,?,?)",
            (user_id, username, referrer_id, now())
        )
        if referrer_id:
            ref_exists = con.execute("SELECT user_id FROM users WHERE user_id=?", (referrer_id,)).fetchone()
            if ref_exists:
                con.execute(
                    "INSERT OR IGNORE INTO referrals(referred_id, referrer_id, status, created_at) VALUES(?,?,?,?)",
                    (user_id, referrer_id, "pending", now())
                )
        con.commit()


def confirm_referral(referred_id, reward):
    with connect() as con:
        con.execute("BEGIN IMMEDIATE")
        row = con.execute(
            "SELECT referrer_id, status FROM referrals WHERE referred_id=?",
            (referred_id,)
        ).fetchone()
        if not row or row["status"] != "pending":
            con.commit()
            return None
        referrer_id = row["referrer_id"]
        con.execute("UPDATE referrals SET status='confirmed', confirmed_at=? WHERE referred_id=?",
                    (now(), referred_id))
        con.execute("UPDATE users SET balance=balance+? WHERE user_id=?", (reward, referrer_id))
        con.execute(
            "INSERT INTO transactions(user_id, amount, reason, created_at) VALUES(?,?,?,?)",
            (referrer_id, reward, f"Referral from {referred_id}", now())
        )
        con.commit()
        return referrer_id


def get_balance(user_id):
    with connect() as con:
        row = con.execute("SELECT balance FROM users WHERE user_id=?", (user_id,)).fetchone()
        return int(row["balance"]) if row else 0


def pending_cost(user_id):
    with connect() as con:
        row = con.execute(
            "SELECT COALESCE(SUM(cost),0) AS total FROM withdrawals WHERE user_id=? AND status='pending'",
            (user_id,)
        ).fetchone()
        return int(row["total"])


def referral_count(user_id):
    with connect() as con:
        return con.execute(
            "SELECT COUNT(*) FROM referrals WHERE referrer_id=? AND status='confirmed'",
            (user_id,)
        ).fetchone()[0]


def user_withdrawal_count(user_id):
    with connect() as con:
        return con.execute("SELECT COUNT(*) FROM withdrawals WHERE user_id=?", (user_id,)).fetchone()[0]


def add_config(volume, config_text):
    with connect() as con:
        cur = con.execute(
            "INSERT INTO configs(volume, config_text, status, created_at) VALUES(?,?,?,?)",
            (volume, config_text, "available", now())
        )
        con.commit()
        return cur.lastrowid


def stock_counts():
    with connect() as con:
        rows = con.execute(
            "SELECT volume, COUNT(*) AS count FROM configs WHERE status='available' GROUP BY volume"
        ).fetchall()
        return {int(r["volume"]): int(r["count"]) for r in rows}


def create_withdrawal(user_id, volume, cost):
    with connect() as con:
        con.execute("BEGIN IMMEDIATE")
        user = con.execute("SELECT balance, banned FROM users WHERE user_id=?", (user_id,)).fetchone()
        if not user or user["banned"]:
            con.rollback()
            return ("balance", None)
        reserved = con.execute(
            "SELECT COALESCE(SUM(cost),0) FROM withdrawals WHERE user_id=? AND status='pending'",
            (user_id,)
        ).fetchone()[0]
        if int(user["balance"]) - int(reserved) < cost:
            con.rollback()
            return ("balance", None)
        stock = con.execute(
            "SELECT COUNT(*) FROM configs WHERE volume=? AND status='available'", (volume,)
        ).fetchone()[0]
        if stock < 1:
            con.rollback()
            return ("stock", None)
        cur = con.execute(
            "INSERT INTO withdrawals(user_id, volume, cost, status, created_at) VALUES(?,?,?,?,?)",
            (user_id, volume, cost, "pending", now())
        )
        con.commit()
        return ("ok", cur.lastrowid)


def pending_requests():
    with connect() as con:
        rows = con.execute(
            "SELECT * FROM withdrawals WHERE status='pending' ORDER BY id ASC"
        ).fetchall()
        return [dict(r) for r in rows]


def reject_withdrawal(request_id):
    with connect() as con:
        con.execute("BEGIN IMMEDIATE")
        row = con.execute(
            "SELECT user_id FROM withdrawals WHERE id=? AND status='pending'", (request_id,)
        ).fetchone()
        if not row:
            con.rollback()
            return None
        con.execute(
            "UPDATE withdrawals SET status='rejected', processed_at=? WHERE id=?",
            (now(), request_id)
        )
        con.commit()
        return int(row["user_id"])


def approve_withdrawal(request_id):
    with connect() as con:
        con.execute("BEGIN IMMEDIATE")
        req = con.execute(
            "SELECT * FROM withdrawals WHERE id=? AND status='pending'", (request_id,)
        ).fetchone()
        if not req:
            con.rollback()
            return ("not_pending",)
        user = con.execute("SELECT balance FROM users WHERE user_id=?", (req["user_id"],)).fetchone()
        if not user or int(user["balance"]) < int(req["cost"]):
            con.rollback()
            return ("balance",)
        config = con.execute(
            "SELECT id, config_text FROM configs WHERE volume=? AND status='available' ORDER BY id LIMIT 1",
            (req["volume"],)
        ).fetchone()
        if not config:
            con.rollback()
            return ("no_stock",)
        con.execute("UPDATE users SET balance=balance-? WHERE user_id=?", (req["cost"], req["user_id"]))
        con.execute("UPDATE configs SET status='assigned' WHERE id=?", (config["id"],))
        con.execute(
            "UPDATE withdrawals SET status='approved', config_id=?, processed_at=? WHERE id=?",
            (config["id"], now(), request_id)
        )
        con.execute(
            "INSERT INTO transactions(user_id, amount, reason, created_at) VALUES(?,?,?,?)",
            (req["user_id"], -int(req["cost"]), f"Withdrawal #{request_id}", now())
        )
        con.commit()
        return ("ok", int(req["user_id"]), int(req["volume"]), config["config_text"], int(req["cost"]))


def change_balance(user_id, amount):
    with connect() as con:
        con.execute("BEGIN IMMEDIATE")
        row = con.execute("SELECT balance FROM users WHERE user_id=?", (user_id,)).fetchone()
        if not row:
            con.rollback()
            return False
        if int(row["balance"]) + amount < 0:
            con.rollback()
            return False
        con.execute("UPDATE users SET balance=balance+? WHERE user_id=?", (amount, user_id))
        con.execute(
            "INSERT INTO transactions(user_id, amount, reason, created_at) VALUES(?,?,?,?)",
            (user_id, amount, "Admin adjustment", now())
        )
        con.commit()
        return True


def set_banned(user_id, banned):
    with connect() as con:
        con.execute("UPDATE users SET banned=? WHERE user_id=?", (1 if banned else 0, user_id))
        con.commit()


def is_banned(user_id):
    with connect() as con:
        row = con.execute("SELECT banned FROM users WHERE user_id=?", (user_id,)).fetchone()
        return bool(row["banned"]) if row else False


def admin_stats():
    with connect() as con:
        return {
            "users": con.execute("SELECT COUNT(*) FROM users").fetchone()[0],
            "referrals": con.execute("SELECT COUNT(*) FROM referrals WHERE status='confirmed'").fetchone()[0],
            "requests": con.execute("SELECT COUNT(*) FROM withdrawals").fetchone()[0],
            "pending": con.execute("SELECT COUNT(*) FROM withdrawals WHERE status='pending'").fetchone()[0],
        }


def all_user_ids():
    with connect() as con:
        return [int(r[0]) for r in con.execute("SELECT user_id FROM users").fetchall()]
