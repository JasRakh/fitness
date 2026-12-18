import sqlite3
from pathlib import Path

import bcrypt

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "fitness.db"
SCHEMA_PATH = BASE_DIR / "schema.sql"

MEMBERSHIP_TYPES = [
    ("Разовое", 300, 1, 1),
    ("8 занятий", 1200, 8, 30),
    ("12 занятий", 1700, 12, 30),
    ("Безлимит на месяц", 2500, None, 30),
]


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def hash_password(password):
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def check_password(password, password_hash):
    return bcrypt.checkpw(password.encode(), password_hash.encode())


def init_db():
    conn = get_db()
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    conn.execute(
        "INSERT INTO users (full_name, phone, email, password_hash, role) VALUES (?, ?, ?, ?, 'admin')",
        ("Администратор", "", "admin", hash_password("admin123")),
    )
    conn.executemany(
        "INSERT INTO membership_types (name, price, lessons_count, duration_days) VALUES (?, ?, ?, ?)",
        MEMBERSHIP_TYPES,
    )
    conn.commit()
    conn.close()
