import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.agent import handle_message
from backend.memory import (
    forget_memory,
    initialize_memory_database,
    memory_record_count,
    recent_memory_updates,
    retrieve_memory,
    save_memory,
    update_memory,
)
from backend.database import get_connection


class CustomerMemoryTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temp_dir.name) / "memory.db"
        self.log_path = Path(self.temp_dir.name) / "execution.jsonl"
        self.environment_patch = patch.dict(os.environ, {
            "SERVICEMATE_MEMORY_DATABASE_PATH": str(self.database_path),
        })
        self.environment_patch.start()
        self.log_path_patch = patch("backend.logger.LOG_FILE", self.log_path)
        self.log_path_patch.start()
        self.failure_rate_patch = patch("backend.logger.BACKEND_FAILURE_RATE", 0.0)
        self.failure_rate_patch.start()
        self.addCleanup(self.failure_rate_patch.stop)
        self.addCleanup(self.log_path_patch.stop)
        self.addCleanup(self.environment_patch.stop)
        self.addCleanup(self.temp_dir.cleanup)
        initialize_memory_database()

    def test_creates_requested_schema_and_persists_memory_updates(self):
        with get_connection() as connection:
            columns = [
                row[1]
                for row in connection.execute(
                    "PRAGMA table_info(CustomerMemory)"
                ).fetchall()
            ]
        self.assertEqual(columns, [
            "customer_id",
            "preferred_car_type",
            "preferred_pickup_location",
            "preferred_rental_duration",
            "preferred_brand",
            "last_booking_date",
            "created_at",
            "updated_at",
        ])

        save_memory("customer-test", "preferred_car_type", "SUV")
        save_memory("customer-test", "preferred_brand", "Toyota")
        update_memory(
            "customer-test",
            "preferred_pickup_location",
            "Melbourne Airport",
        )
        update_memory("customer-test", "last_booking_date", "2026-12-10")
        update_memory("customer-test", "preferred_car_type", "Sedan")
        update_memory("customer-test", "preferred_brand", "Honda")
        update_memory("customer-test", "preferred_rental_duration", "3 Days")

        record = retrieve_memory("customer-test", log_access=False)
        self.assertEqual(record["preferred_car_type"], "Sedan")
        self.assertEqual(record["preferred_brand"], "Honda")
        self.assertEqual(record["preferred_pickup_location"], "Melbourne Airport")
        self.assertEqual(record["last_booking_date"], "2026-12-10")
        self.assertEqual(record["preferred_rental_duration"], "3 Days")
        self.assertEqual(memory_record_count("customer-test"), 5)
        self.assertEqual(
            [item["field"] for item in recent_memory_updates("customer-test")],
            [
                "preferred_rental_duration",
                "preferred_brand",
                "preferred_car_type",
                "last_booking_date",
                "preferred_pickup_location",
            ],
        )

        events = [
            json.loads(line)
            for line in self.log_path.read_text(encoding="utf-8").splitlines()
        ]
        self.assertEqual(
            [event["event_type"] for event in events],
            ["MEMORY_SAVED", "MEMORY_SAVED"] + ["MEMORY_UPDATED"] * 5,
        )
        self.assertNotIn("Melbourne Airport", self.log_path.read_text(encoding="utf-8"))
        self.assertNotIn("Toyota", self.log_path.read_text(encoding="utf-8"))
        self.assertNotIn("3 Days", self.log_path.read_text(encoding="utf-8"))

    def test_forget_removes_customer_record_and_recent_values(self):
        save_memory("customer-test", "preferred_car_type", "SUV")
        save_memory("customer-test", "preferred_brand", "Toyota")

        self.assertEqual(forget_memory("customer-test"), {"forgotten": "all"})

        self.assertEqual(memory_record_count("customer-test"), 0)
        self.assertEqual(recent_memory_updates("customer-test"), [])
        self.assertIsNone(
            retrieve_memory("customer-test", log_access=False)["preferred_car_type"]
        )

    @patch("backend.chat_service.generate_json")
    def test_customer_city_is_recalled_in_a_new_chat_session(self, generate):
        generate.side_effect = [
            json.dumps({
                "action": "my_reservations",
                "arguments": {},
                "reply": "",
            }),
            json.dumps({
                "action": "respond",
                "arguments": {},
                "reply": (
                    "I can save Bengaluru as your preferred pickup city. "
                    "Would you like me to save it?"
                ),
            }),
            json.dumps({
                "action": "respond",
                "arguments": {},
                "reply": (
                    "Thanks, I saved Bengaluru as your preferred pickup city."
                ),
            }),
            json.dumps({
                "action": "respond",
                "arguments": {},
                "reply": (
                    "Welcome back! I have Bengaluru saved as your preferred pickup "
                    "city. Would you like me to use it?"
                ),
            }),
        ]

        consent_prompt = handle_message(
            "My preferred pickup city is Bengaluru.",
            customer_id="C001",
            session_id="first-session",
        )
        self.assertEqual(
            consent_prompt.pending_memory,
            {"preferred_pickup_location": "Bengaluru"},
        )
        handle_message(
            "Yes, save it.",
            customer_id="C001",
            session_id="first-session",
            pending_memory=consent_prompt.pending_memory,
        )
        self.assertEqual(
            retrieve_memory("C001", log_access=False)["preferred_pickup_location"],
            "Bengaluru",
        )

        reopened_chat = handle_message(
            "Hi",
            history=[],
            customer_id="C001",
            session_id="second-session",
        )

        self.assertIn("Bengaluru", reopened_chat.reply)
        first_message = generate.call_args_list[-1].args[0][-1]["content"]
        self.assertIn('"preferred_pickup_location": "Bengaluru"', first_message)


if __name__ == "__main__":
    unittest.main()
