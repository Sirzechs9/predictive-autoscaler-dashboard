from __future__ import annotations

import os
import sqlite3
from pathlib import Path

from .auth import hash_password


ROOT_DIR = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT_DIR / "data"
DB_PATH = Path(os.getenv("DATABASE_PATH", DATA_DIR / "app.db"))
VALID_MODELS = {"pattern1", "pattern2", "pattern3", "pattern4"}


def get_connection() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    return connection


def init_db() -> None:
    with get_connection() as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email TEXT UNIQUE NOT NULL,
                name TEXT NOT NULL,
                role TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS app_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        seed_active_model(connection)
        seed_admin(connection)


def seed_active_model(connection: sqlite3.Connection) -> None:
    configured = os.getenv("ACTIVE_MODEL", os.getenv("AUTOSCALER_MODEL", "pattern2"))
    active_model = configured if configured in VALID_MODELS else "pattern2"
    connection.execute(
        """
        INSERT OR IGNORE INTO app_settings (key, value)
        VALUES ('active_model', ?)
        """,
        (active_model,),
    )


def get_setting(key: str, default: str | None = None) -> str | None:
    with get_connection() as connection:
        row = connection.execute(
            "SELECT value FROM app_settings WHERE key = ?",
            (key,),
        ).fetchone()
    return row["value"] if row else default


def set_setting(key: str, value: str) -> None:
    with get_connection() as connection:
        connection.execute(
            """
            INSERT INTO app_settings (key, value, updated_at)
            VALUES (?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                updated_at = CURRENT_TIMESTAMP
            """,
            (key, value),
        )


def get_active_model() -> str:
    configured = get_setting("active_model", os.getenv("ACTIVE_MODEL", "pattern2"))
    return configured if configured in VALID_MODELS else "pattern2"


def set_active_model(model: str) -> None:
    if model not in VALID_MODELS:
        raise ValueError(f"Invalid model: {model}")
    set_setting("active_model", model)


def seed_admin(connection: sqlite3.Connection) -> None:
    admin_email = os.getenv("ADMIN_EMAIL", "admin@example.com")
    admin_password = os.getenv("ADMIN_PASSWORD", "admin12345")
    existing = connection.execute(
        "SELECT id FROM users WHERE email = ?", (admin_email,)
    ).fetchone()
    if existing:
        return

    connection.execute(
        """
        INSERT INTO users (email, name, role, password_hash)
        VALUES (?, ?, ?, ?)
        """,
        (admin_email, "System Admin", "system_admin", hash_password(admin_password)),
    )
