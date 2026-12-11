import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATABASE_PATH = PROJECT_ROOT / "data" / "memory.db"


def _database_path():
    return Path(
        os.getenv(
            "SERVICEMATE_MEMORY_DATABASE_PATH",
            os.getenv("SERVICEMATE_DATABASE_PATH", str(DEFAULT_DATABASE_PATH)),
        )
    )


@contextmanager
def get_connection():
    path = _database_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=5)
    connection.row_factory = sqlite3.Row
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def initialize_database():
    with get_connection() as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS CustomerMemory (
                customer_id TEXT PRIMARY KEY,
                preferred_car_type TEXT,
                preferred_pickup_location TEXT,
                preferred_rental_duration TEXT,
                preferred_brand TEXT,
                last_booking_date TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS memory_updates (
                update_id INTEGER PRIMARY KEY AUTOINCREMENT,
                customer_id TEXT NOT NULL,
                field TEXT NOT NULL,
                value TEXT NOT NULL,
                event_type TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS memory_updates_customer_time
            ON memory_updates (customer_id, updated_at DESC, update_id DESC)
            """
        )
