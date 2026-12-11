from collections import deque
from datetime import date
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.database import get_connection
from backend.logger import (
    _configured_backend_failure_script,
    read_recent_logs,
    reset_tool_circuit_breakers,
)
from backend.reservation import create_reservation, load_cars


class ReservationFailureInjectionTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        temp_path = Path(self.temp_dir.name)
        self.database_path_patch = patch(
            "backend.database._database_path",
            return_value=temp_path / "memory.db",
        )
        self.database_path_patch.start()
        self.log_path_patch = patch(
            "backend.logger.LOG_FILE",
            temp_path / "execution.jsonl",
        )
        self.log_path_patch.start()
        self.failure_rate_patch = patch(
            "backend.logger.BACKEND_FAILURE_RATE",
            0.0,
        )
        self.failure_rate_patch.start()
        reset_tool_circuit_breakers()
        self.addCleanup(self.temp_dir.cleanup)
        self.addCleanup(self.log_path_patch.stop)
        self.addCleanup(self.database_path_patch.stop)
        self.addCleanup(self.failure_rate_patch.stop)
        self.addCleanup(reset_tool_circuit_breakers)

    def test_scripted_pre_call_and_post_commit_failures_are_reproducible(self):
        car = load_cars()[0]
        script = deque(["before_tool", "after_reservation_commit"])

        with patch("backend.logger._BACKEND_FAILURE_SCRIPT", script), patch(
            "backend.logger.time.sleep"
        ):
            result = create_reservation(
                "customer-test",
                car["id"],
                "2030-06-20",
                "2030-06-21",
                today=date(2030, 6, 1),
                _session_id="reservation-failure-script",
            )

        self.assertEqual(result["status"], "CONFIRMED")
        self.assertTrue(result["duplicate"])
        self.assertEqual(list(script), [])
        with get_connection() as connection:
            count = connection.execute(
                "SELECT COUNT(*) FROM reservations"
            ).fetchone()[0]
        self.assertEqual(count, 1)

        attempts = [
            record
            for record in read_recent_logs(limit=20)
            if record.get("eventType") == "TOOL_CALL"
            and record.get("toolName") == "createReservation"
        ]
        self.assertEqual(
            [record["status"] for record in attempts],
            ["FAILED", "FAILED", "SUCCESS"],
        )
        self.assertEqual([record["attempt"] for record in attempts], [1, 2, 3])
        self.assertEqual(
            [record.get("errorType") for record in attempts[:2]],
            ["SimulatedBackendFailure", "SimulatedBackendFailure"],
        )

    def test_failure_script_loads_ordered_stages_from_environment(self):
        with patch.dict(
            os.environ,
            {
                "SERVICEMATE_BACKEND_FAILURE_SCRIPT":
                    " before_tool, after_reservation_commit "
            },
        ):
            script = _configured_backend_failure_script()

        self.assertEqual(
            list(script),
            ["before_tool", "after_reservation_commit"],
        )


if __name__ == "__main__":
    unittest.main()
