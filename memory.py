import os
import sqlite3
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DB_FILE = Path(os.getenv("SERVICEMATE_DB_PATH", str(PROJECT_ROOT / "data" / "servicemate.db")))
PREFERENCE_KEYS = ("preferred_vehicle", "preferred_location", "preferred_time")


def get_connection():
    DB_FILE.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DB_FILE, timeout=10)
    connection.row_factory = sqlite3.Row
    return connection


def initialize_memory_db():
    with get_connection() as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS customer_memory (
                customer_id TEXT PRIMARY KEY,
                preferred_vehicle TEXT,
                preferred_location TEXT,
                preferred_time TEXT,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )


def read_customer_memory(customer_id):
    initialize_memory_db()
    with get_connection() as connection:
        row = connection.execute(
            "SELECT preferred_vehicle, preferred_location, preferred_time "
            "FROM customer_memory WHERE customer_id = ?",
            (customer_id,),
        ).fetchone()

    if row is None:
        return {}
    return {key: row[key] for key in PREFERENCE_KEYS if row[key]}


def save_customer_memory(customer_id, preferences):
    """Save only supplied, non-empty preference fields."""
    clean = {
        key: str(value).strip()
        for key, value in preferences.items()
        if key in PREFERENCE_KEYS and value is not None and str(value).strip()
    }
    if not clean:
        return read_customer_memory(customer_id)

    initialize_memory_db()
    with get_connection() as connection:
        connection.execute(
            "INSERT OR IGNORE INTO customer_memory (customer_id) VALUES (?)",
            (customer_id,),
        )
        assignments = ", ".join(f"{key} = ?" for key in clean)
        values = list(clean.values()) + [customer_id]
        connection.execute(
            f"UPDATE customer_memory SET {assignments}, updated_at = CURRENT_TIMESTAMP "
            "WHERE customer_id = ?",
            values,
        )
    return read_customer_memory(customer_id)


def forget_customer_memory(customer_id, preference_key=None):
    """Delete all saved preferences or clear one supported preference."""
    initialize_memory_db()
    with get_connection() as connection:
        if preference_key is None:
            connection.execute(
                "DELETE FROM customer_memory WHERE customer_id = ?", (customer_id,)
            )
            return {"forgotten": "all"}

        if preference_key not in PREFERENCE_KEYS:
            raise ValueError(f"Unsupported preference key: {preference_key}")

        connection.execute(
            f"UPDATE customer_memory SET {preference_key} = NULL, "
            "updated_at = CURRENT_TIMESTAMP WHERE customer_id = ?",
            (customer_id,),
        )
        connection.execute(
            "DELETE FROM customer_memory WHERE customer_id = ? "
            "AND preferred_vehicle IS NULL AND preferred_location IS NULL "
            "AND preferred_time IS NULL",
            (customer_id,),
        )
    return {"forgotten": preference_key}
