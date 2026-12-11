import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

from backend.database import (
    DEFAULT_DATABASE_PATH,
    _database_path,
    get_connection,
    initialize_database,
)
from backend.logger import log_event


PROJECT_ROOT = Path(__file__).resolve().parent.parent
LEGACY_DATABASE_PATHS = (
    PROJECT_ROOT / "data" / "servicemate.sqlite3",
    PROJECT_ROOT / "data" / "servicemate.db",
)
MEMORY_FIELDS = (
    "preferred_car_type",
    "preferred_pickup_location",
    "preferred_rental_duration",
    "preferred_brand",
    "last_booking_date",
)
PREFERENCE_FIELDS = MEMORY_FIELDS[:-1]
FIELD_ALIASES = {
    "preferred_vehicle": "preferred_car_type",
    "preferred_location": "preferred_pickup_location",
}
MEMORY_COLUMNS = (*MEMORY_FIELDS, "created_at", "updated_at")


def _utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _validated_field(field: str) -> str:
    if not isinstance(field, str):
        raise ValueError("Memory field must be a string")
    normalized = FIELD_ALIASES.get(field, field)
    if normalized not in MEMORY_FIELDS:
        raise ValueError(f"Unsupported customer-memory field: {field}")
    return normalized


def _migrate_legacy_memory() -> None:
    if _database_path() != DEFAULT_DATABASE_PATH:
        return
    with get_connection() as target:
        target.execute(
            """
            CREATE TABLE IF NOT EXISTS memory_migrations (
                migration_name TEXT PRIMARY KEY,
                completed_at TEXT NOT NULL
            )
            """
        )
        migrated = target.execute(
            "SELECT 1 FROM memory_migrations WHERE migration_name = ?",
            ("legacy_customer_memory_v1",),
        ).fetchone()
        if migrated:
            return

        for legacy_path in LEGACY_DATABASE_PATHS:
            if not legacy_path.is_file() or legacy_path == DEFAULT_DATABASE_PATH:
                continue
            source = None
            try:
                source = sqlite3.connect(
                    f"file:{legacy_path.as_posix()}?mode=ro",
                    uri=True,
                )
                table = source.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table' "
                    "AND name = 'customer_memory'"
                ).fetchone()
                if not table:
                    continue
                columns = {
                    row[1]
                    for row in source.execute(
                        "PRAGMA table_info(customer_memory)"
                    ).fetchall()
                }
                if {"preference_key", "preference_value"} <= columns:
                    rows = source.execute(
                        """
                        SELECT customer_id, preference_key, preference_value, updated_at
                        FROM customer_memory
                        """
                    ).fetchall()
                    for customer_id, old_field, value, updated_at in rows:
                        field = FIELD_ALIASES.get(old_field)
                        if field and value:
                            _migrate_field(
                                target, customer_id, field, value, updated_at
                            )
                elif {"preferred_vehicle", "preferred_location"} <= columns:
                    fields = {
                        "preferred_vehicle": "preferred_car_type",
                        "preferred_location": "preferred_pickup_location",
                    }
                    for old_field, field in fields.items():
                        if old_field not in columns:
                            continue
                        rows = source.execute(
                            f"SELECT customer_id, {old_field}, updated_at "
                            "FROM customer_memory"
                        ).fetchall()
                        for customer_id, value, updated_at in rows:
                            if value:
                                _migrate_field(
                                    target, customer_id, field, value, updated_at
                                )
            finally:
                if source is not None:
                    source.close()

        target.execute(
            "INSERT OR IGNORE INTO memory_migrations (migration_name, completed_at) "
            "VALUES (?, ?)",
            ("legacy_customer_memory_v1", _utc_timestamp()),
        )


def _migrate_field(connection, customer_id, field, value, updated_at) -> None:
    if not customer_id or not isinstance(value, str) or not value.strip():
        return
    timestamp = updated_at or _utc_timestamp()
    connection.execute(
        """
        INSERT INTO CustomerMemory (customer_id, created_at, updated_at)
        VALUES (?, ?, ?)
        ON CONFLICT(customer_id) DO NOTHING
        """,
        (customer_id, timestamp, timestamp),
    )
    connection.execute(
        f"""
        UPDATE CustomerMemory SET {field} = ?, updated_at = ?
        WHERE customer_id = ? AND {field} IS NULL
        """,
        (value.strip(), timestamp, customer_id),
    )


def initialize_memory_database() -> None:
    initialize_database()
    _migrate_legacy_memory()


def _store_memory(
    customer_id: str,
    field: str,
    value: str,
    event_type: str,
    session_id: Optional[str] = None,
) -> Dict[str, Optional[str]]:
    if not isinstance(customer_id, str) or not customer_id.strip():
        raise ValueError("customer_id is required")
    field = _validated_field(field)
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Memory value must be a non-empty string")
    value = value.strip()
    if len(value) > 120:
        raise ValueError("Memory value must be at most 120 characters")

    initialize_memory_database()
    timestamp = _utc_timestamp()
    with get_connection() as connection:
        connection.execute(
            """
            INSERT INTO CustomerMemory (customer_id, created_at, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(customer_id) DO NOTHING
            """,
            (customer_id, timestamp, timestamp),
        )
        connection.execute(
            f"""
            UPDATE CustomerMemory SET {field} = ?, updated_at = ?
            WHERE customer_id = ?
            """,
            (value, timestamp, customer_id),
        )
        connection.execute(
            """
            INSERT INTO memory_updates (customer_id, field, value, event_type, updated_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (customer_id, field, value, event_type, timestamp),
        )
    log_event(
        event_type,
        session_id=session_id,
        customer_id=customer_id,
        payload={"field": field},
    )
    return retrieve_memory(customer_id, log_access=False)


def save_memory(
    customer_id: str,
    field: str,
    value: str,
    session_id: Optional[str] = None,
) -> Dict[str, Optional[str]]:
    initialize_memory_database()
    normalized_field = _validated_field(field)
    current = _retrieve_memory(customer_id)
    event_type = (
        "MEMORY_UPDATED"
        if current.get(normalized_field)
        else "MEMORY_SAVED"
    )
    return _store_memory(
        customer_id,
        normalized_field,
        value,
        event_type,
        session_id=session_id,
    )


def retrieve_memory(
    customer_id: str,
    session_id: Optional[str] = None,
    log_access: bool = True,
) -> Dict[str, Optional[str]]:
    memory = _retrieve_memory(customer_id)
    if log_access:
        log_event(
            "MEMORY_RETRIEVED",
            session_id=session_id,
            customer_id=customer_id,
            payload={
                "fields": [
                    field for field in MEMORY_FIELDS if memory.get(field)
                ],
            },
        )
    return memory


def update_memory(
    customer_id: str,
    field: str,
    value: str,
    session_id: Optional[str] = None,
) -> Dict[str, Optional[str]]:
    return _store_memory(
        customer_id,
        field,
        value,
        "MEMORY_UPDATED",
        session_id=session_id,
    )


def forget_memory(
    customer_id: str,
    session_id: Optional[str] = None,
) -> Dict[str, str]:
    if not isinstance(customer_id, str) or not customer_id.strip():
        raise ValueError("customer_id is required")
    initialize_memory_database()
    with get_connection() as connection:
        existing = connection.execute(
            "SELECT customer_id FROM CustomerMemory WHERE customer_id = ?",
            (customer_id,),
        ).fetchone()
        connection.execute(
            "DELETE FROM CustomerMemory WHERE customer_id = ?", (customer_id,)
        )
        connection.execute(
            "DELETE FROM memory_updates WHERE customer_id = ?", (customer_id,)
        )
    log_event(
        "MEMORY_FORGOTTEN",
        session_id=session_id,
        customer_id=customer_id,
        payload={"recordsRemoved": 1 if existing else 0},
    )
    return {"forgotten": "all"}


def _retrieve_memory(customer_id: str) -> Dict[str, Optional[str]]:
    if not isinstance(customer_id, str) or not customer_id.strip():
        raise ValueError("customer_id is required")
    initialize_memory_database()
    with get_connection() as connection:
        row = connection.execute(
            f"SELECT {', '.join(MEMORY_COLUMNS)} FROM CustomerMemory "
            "WHERE customer_id = ?",
            (customer_id,),
        ).fetchone()
    if row is None:
        return {field: None for field in MEMORY_COLUMNS}
    return {field: row[field] for field in MEMORY_COLUMNS}


def read_customer_memory(customer_id: str) -> Dict[str, str]:
    memory = _retrieve_memory(customer_id)
    return {
        field: memory[field]
        for field in PREFERENCE_FIELDS
        if memory.get(field)
    }


def save_customer_memory(
    customer_id: str,
    preferences: Dict[str, str],
    session_id: Optional[str] = None,
) -> Dict[str, str]:
    if not isinstance(preferences, dict):
        raise ValueError("preferences must be a mapping")
    unknown_fields = set(preferences) - set(PREFERENCE_FIELDS) - set(FIELD_ALIASES)
    if unknown_fields:
        raise ValueError(
            "Unsupported customer-memory fields: "
            + ", ".join(sorted(str(field) for field in unknown_fields))
        )
    current = read_customer_memory(customer_id)
    for field, value in preferences.items():
        normalized_field = _validated_field(field)
        if (
            value is not None
            and str(value).strip()
            and current.get(normalized_field) != str(value).strip()
        ):
            save_memory(
                customer_id,
                normalized_field,
                str(value),
                session_id=session_id,
            )
    return read_customer_memory(customer_id)


def forget_customer_memory(
    customer_id: str,
    preference_key: Optional[str] = None,
    session_id: Optional[str] = None,
) -> Dict[str, str]:
    if preference_key is None:
        return forget_memory(customer_id, session_id=session_id)
    if not isinstance(customer_id, str) or not customer_id.strip():
        raise ValueError("customer_id is required")
    field = _validated_field(preference_key)
    initialize_memory_database()
    timestamp = _utc_timestamp()
    with get_connection() as connection:
        connection.execute(
            f"UPDATE CustomerMemory SET {field} = NULL, updated_at = ? "
            "WHERE customer_id = ?",
            (timestamp, customer_id),
        )
        connection.execute(
            "DELETE FROM memory_updates WHERE customer_id = ? AND field = ?",
            (customer_id, field),
        )
    log_event(
        "MEMORY_FORGOTTEN",
        session_id=session_id,
        customer_id=customer_id,
        payload={"field": field},
    )
    return {"forgotten": field}


def recent_memory_updates(
    customer_id: str,
    limit: int = 5,
) -> List[Dict[str, str]]:
    if not isinstance(customer_id, str) or not customer_id.strip():
        raise ValueError("customer_id is required")
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError("limit must be a positive integer")
    initialize_memory_database()
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT field, value, updated_at
            FROM memory_updates
            WHERE customer_id = ?
            ORDER BY updated_at DESC, update_id DESC
            LIMIT ?
            """,
            (customer_id, limit),
        ).fetchall()
    return [dict(row) for row in rows]


def memory_record_count(customer_id: str) -> int:
    memory = _retrieve_memory(customer_id)
    return sum(bool(memory.get(field)) for field in MEMORY_FIELDS)
