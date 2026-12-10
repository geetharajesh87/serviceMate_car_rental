from datetime import datetime, timezone

from backend.database import get_connection, initialize_database


PREFERENCE_KEYS = {
    "preferred_vehicle",
    "preferred_location",
    "preferred_time",
}


def read_customer_memory(customer_id):
    if not customer_id:
        raise ValueError("customer_id is required")
    initialize_database()
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT preference_key, preference_value
            FROM customer_memory
            WHERE customer_id = ?
            """,
            (customer_id,),
        ).fetchall()
    return {row["preference_key"]: row["preference_value"] for row in rows}


def save_customer_memory(customer_id, memory):
    if not customer_id:
        raise ValueError("customer_id is required")
    if not isinstance(memory, dict) or set(memory) - PREFERENCE_KEYS:
        raise ValueError("memory contains unsupported preferences")
    initialize_database()
    updated_at = datetime.now(timezone.utc).isoformat()
    with get_connection() as connection:
        connection.execute(
            "DELETE FROM customer_memory WHERE customer_id = ?",
            (customer_id,),
        )
        connection.executemany(
            """
            INSERT INTO customer_memory (
                customer_id, preference_key, preference_value, updated_at
            ) VALUES (?, ?, ?, ?)
            """,
            [
                (customer_id, key, value.strip(), updated_at)
                for key, value in memory.items()
                if isinstance(value, str) and value.strip()
            ],
        )
    return read_customer_memory(customer_id)


def forget_customer_memory(customer_id, preference_key=None):
    if not customer_id:
        raise ValueError("customer_id is required")
    if preference_key is not None and preference_key not in PREFERENCE_KEYS:
        raise ValueError(f"Unsupported preference key: {preference_key}")
    initialize_database()
    with get_connection() as connection:
        if preference_key is None:
            connection.execute(
                "DELETE FROM customer_memory WHERE customer_id = ?",
                (customer_id,),
            )
            return {"forgotten": "all"}
        connection.execute(
            "DELETE FROM customer_memory WHERE customer_id = ? AND preference_key = ?",
            (customer_id, preference_key),
        )
    return {"forgotten": preference_key}
