from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .auth import hash_password


ROOT_DIR = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT_DIR / "data"
DB_PATH = Path(os.getenv("DATABASE_PATH", DATA_DIR / "app.db"))
VALID_MODELS = {"pattern1", "pattern2", "pattern3", "pattern4"}
VALID_AUTOSCALER_MODES = {"ai", "ca"}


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
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS scale_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                source TEXT NOT NULL,
                mode TEXT NOT NULL,
                direction TEXT NOT NULL,
                target TEXT,
                success INTEGER NOT NULL,
                reason TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS alert_rules (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                condition TEXT NOT NULL,
                threshold REAL,
                custom_query TEXT,
                duration_minutes INTEGER NOT NULL,
                cooldown_minutes INTEGER NOT NULL,
                recipient_email TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1,
                firing_since TEXT,
                last_fired_at TEXT,
                last_status TEXT NOT NULL DEFAULT 'inactive',
                last_message TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        ensure_column(connection, "alert_rules", "custom_query", "TEXT")
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS alert_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                rule_id INTEGER,
                rule_name TEXT NOT NULL,
                condition TEXT NOT NULL,
                status TEXT NOT NULL,
                value REAL,
                threshold REAL,
                recipient_email TEXT NOT NULL,
                message TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(rule_id) REFERENCES alert_rules(id) ON DELETE SET NULL
            )
            """
        )
        seed_active_model(connection)
        seed_autoscaler_mode(connection)
        seed_admin(connection)


def ensure_column(connection: sqlite3.Connection, table: str, column: str, definition: str) -> None:
    columns = {
        row["name"]
        for row in connection.execute(f"PRAGMA table_info({table})").fetchall()
    }
    if column not in columns:
        connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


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


def seed_autoscaler_mode(connection: sqlite3.Connection) -> None:
    configured = os.getenv("AUTOSCALER_MODE", "ai")
    mode = configured if configured in VALID_AUTOSCALER_MODES else "ai"
    connection.execute(
        """
        INSERT OR IGNORE INTO app_settings (key, value)
        VALUES ('autoscaler_mode', ?)
        """,
        (mode,),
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


def get_autoscaler_mode() -> str:
    configured = get_setting("autoscaler_mode", os.getenv("AUTOSCALER_MODE", "ai"))
    return configured if configured in VALID_AUTOSCALER_MODES else "ai"


def set_autoscaler_mode(mode: str) -> None:
    if mode not in VALID_AUTOSCALER_MODES:
        raise ValueError(f"Invalid autoscaler mode: {mode}")
    set_setting("autoscaler_mode", mode)


def record_scale_event(
    *,
    source: str,
    mode: str,
    direction: str,
    target: str | None,
    success: bool,
    reason: str,
    timestamp: str | None = None,
) -> None:
    event_timestamp = timestamp or datetime.now(timezone.utc).isoformat()
    with get_connection() as connection:
        connection.execute(
            """
            INSERT INTO scale_events (timestamp, source, mode, direction, target, success, reason)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event_timestamp,
                source,
                mode,
                direction,
                target,
                1 if success else 0,
                reason,
            ),
        )


def list_scale_events(limit: int = 50) -> list[dict[str, Any]]:
    safe_limit = max(1, min(limit, 200))
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT id, timestamp, source, mode, direction, target, success, reason
            FROM scale_events
            ORDER BY datetime(timestamp) DESC, id DESC
            LIMIT ?
            """,
            (safe_limit,),
        ).fetchall()
    return [
        {
            "id": row["id"],
            "timestamp": row["timestamp"],
            "source": row["source"],
            "mode": row["mode"],
            "direction": row["direction"],
            "target": row["target"],
            "success": bool(row["success"]),
            "reason": row["reason"],
        }
        for row in rows
    ]


def create_alert_rule(
    *,
    name: str,
    condition: str,
    threshold: float | None,
    custom_query: str | None,
    duration_minutes: int,
    cooldown_minutes: int,
    recipient_email: str,
    enabled: bool,
) -> dict[str, Any]:
    with get_connection() as connection:
        cursor = connection.execute(
            """
            INSERT INTO alert_rules (
                name, condition, threshold, custom_query, duration_minutes, cooldown_minutes,
                recipient_email, enabled
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                name,
                condition,
                threshold,
                custom_query,
                duration_minutes,
                cooldown_minutes,
                recipient_email,
                1 if enabled else 0,
            ),
        )
        rule_id = cursor.lastrowid
    return get_alert_rule(rule_id)


def update_alert_rule(rule_id: int, **updates: Any) -> dict[str, Any] | None:
    if not updates:
        return get_alert_rule(rule_id)
    allowed = {
        "name",
        "condition",
        "threshold",
        "custom_query",
        "duration_minutes",
        "cooldown_minutes",
        "recipient_email",
        "enabled",
        "firing_since",
        "last_fired_at",
        "last_status",
        "last_message",
    }
    assignments = []
    values: list[Any] = []
    for key, value in updates.items():
        if key not in allowed:
            continue
        assignments.append(f"{key} = ?")
        if key == "enabled" and isinstance(value, bool):
            values.append(1 if value else 0)
        else:
            values.append(value)
    if not assignments:
        return get_alert_rule(rule_id)
    assignments.append("updated_at = CURRENT_TIMESTAMP")
    values.append(rule_id)
    with get_connection() as connection:
        connection.execute(
            f"UPDATE alert_rules SET {', '.join(assignments)} WHERE id = ?",
            values,
        )
    return get_alert_rule(rule_id)


def delete_alert_rule(rule_id: int) -> bool:
    with get_connection() as connection:
        cursor = connection.execute("DELETE FROM alert_rules WHERE id = ?", (rule_id,))
    return cursor.rowcount > 0


def get_alert_rule(rule_id: int) -> dict[str, Any] | None:
    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT id, name, condition, threshold, duration_minutes, cooldown_minutes,
                custom_query, recipient_email, enabled, firing_since, last_fired_at, last_status,
                last_message, created_at, updated_at
            FROM alert_rules
            WHERE id = ?
            """,
            (rule_id,),
        ).fetchone()
    return serialize_alert_rule(row) if row else None


def list_alert_rules() -> list[dict[str, Any]]:
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT id, name, condition, threshold, duration_minutes, cooldown_minutes,
                custom_query, recipient_email, enabled, firing_since, last_fired_at, last_status,
                last_message, created_at, updated_at
            FROM alert_rules
            ORDER BY id DESC
            """
        ).fetchall()
    return [serialize_alert_rule(row) for row in rows]


def record_alert_event(
    *,
    rule_id: int | None,
    rule_name: str,
    condition: str,
    status: str,
    value: float | None,
    threshold: float | None,
    recipient_email: str,
    message: str,
) -> dict[str, Any]:
    with get_connection() as connection:
        cursor = connection.execute(
            """
            INSERT INTO alert_events (
                rule_id, rule_name, condition, status, value, threshold,
                recipient_email, message
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                rule_id,
                rule_name,
                condition,
                status,
                value,
                threshold,
                recipient_email,
                message,
            ),
        )
        event_id = cursor.lastrowid
    return get_alert_event(event_id)


def get_alert_event(event_id: int) -> dict[str, Any]:
    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT id, rule_id, rule_name, condition, status, value, threshold,
                recipient_email, message, created_at
            FROM alert_events
            WHERE id = ?
            """,
            (event_id,),
        ).fetchone()
    return serialize_alert_event(row)


def list_alert_events(limit: int = 100) -> list[dict[str, Any]]:
    safe_limit = max(1, min(limit, 300))
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT id, rule_id, rule_name, condition, status, value, threshold,
                recipient_email, message, created_at
            FROM alert_events
            ORDER BY datetime(created_at) DESC, id DESC
            LIMIT ?
            """,
            (safe_limit,),
        ).fetchall()
    return [serialize_alert_event(row) for row in rows]


def serialize_alert_rule(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "condition": row["condition"],
        "threshold": row["threshold"],
        "custom_query": row["custom_query"],
        "duration_minutes": row["duration_minutes"],
        "cooldown_minutes": row["cooldown_minutes"],
        "recipient_email": row["recipient_email"],
        "enabled": bool(row["enabled"]),
        "firing_since": row["firing_since"],
        "last_fired_at": row["last_fired_at"],
        "last_status": row["last_status"],
        "last_message": row["last_message"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def serialize_alert_event(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "rule_id": row["rule_id"],
        "rule_name": row["rule_name"],
        "condition": row["condition"],
        "status": row["status"],
        "value": row["value"],
        "threshold": row["threshold"],
        "recipient_email": row["recipient_email"],
        "message": row["message"],
        "created_at": row["created_at"],
    }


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
