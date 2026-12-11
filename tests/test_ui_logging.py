import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class DashboardLoggingTests(unittest.TestCase):
    def test_recent_logs_display_user_request_and_model_response(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            log_path = Path(temp_dir) / "assignment.jsonl"
            runner = r'''
from unittest.mock import patch

import ui
from backend.logger import write_log
from streamlit.testing.v1 import AppTest

def fake_process_message(**kwargs):
    return {
        "reply": "Cars are available in Mysuru.",
        "requests": [{
            "action": "availability",
            "arguments": {"city": "Mysuru", "category": "SUV"},
        }],
        "prompt_version": "v2",
        "model": "test-model",
        "action": "availability",
        "tool_result": {"availableCars": 2, "cars": []},
        "session_id": kwargs["session_id"],
        "run_id": kwargs["run_id"],
        "case_id": kwargs["case_id"],
        "variant_id": kwargs["variant_id"],
        "program_version": kwargs["program_version"],
        "fixture_version": ui.get_fixture_version(),
        "trace_id": kwargs["trace_id"],
    }

write_log({
    "eventType": "USER_MESSAGE",
    "traceId": "trace-ui-test",
    "userRequest": "Are SUVs available in Mysuru?",
})
write_log({
    "eventType": "LLM_CALL",
    "status": "SUCCESS",
    "traceId": "trace-ui-test",
    "response": {
        "action": "availability",
        "modelResponse": (
            '{"action":"availability","arguments":'
            '{"city":"Mysuru","category":"suv"},"reply":""}'
        ),
    },
})

with patch("ui.process_message", side_effect=fake_process_message):
    app = AppTest.from_file("streamlit_app.py").run()
    panel_text = "\n".join(str(item.value) for item in app.markdown)
    assert "Customer Memory" not in panel_text
    assert "Forget Memory" not in [item.label for item in app.button]
    assert "Tool Activity Log" in panel_text
    assert "System Status" in panel_text
    assert any(item.label == "Recent structured log events" for item in app.expander)
    assert any(item.label == "Assignment analytics" for item in app.expander)
    app.text_input(key="run_id").set_value("smoke-run")
    app.text_input(key="case_id").set_value("smoke-case-01")
    app.text_input(key="variant_id").set_value("V01")
    app.text_input(key="program_version").set_value("smoke-test")
    next(item for item in app.text_input if item.label == "Message").set_value(
        "Are SUVs available in Mysuru?"
    )
    next(item for item in app.button if item.label == "➤").click().run()
    assert not app.exception, [str(item.value) for item in app.exception]

    app.selectbox(key="case_outcome").set_value("PASS")
    app.text_input(key="state_check_reference").set_value(
        "catalogue response verified for Mysuru"
    )
    app.button(key="record_case_result").click().run()
    assert not app.exception, [str(item.value) for item in app.exception]

    app.selectbox(key="structured_log_event_filter").set_value("LLM_CALL")
    app.selectbox(key="structured_log_status_filter").set_value("SUCCESS")
    app.text_input(key="structured_log_search").set_value("mysuru")
    app.run()
    model_frame = app.dataframe[0].value
    assert len(model_frame) == 1
    assert model_frame.iloc[0]["Event"] == "LLM_CALL"
    assert (
        '{"action":"availability","arguments":'
        '{"city":"Mysuru","category":"suv"},"reply":""}'
        == model_frame.iloc[0]["Model response"]
    )

    app.selectbox(key="structured_log_event_filter").set_value("USER_MESSAGE")
    app.selectbox(key="structured_log_status_filter").set_value("All statuses")
    app.run()
    user_frame = app.dataframe[0].value
    assert len(user_frame) == 1
    assert user_frame.iloc[0]["Event"] == "USER_MESSAGE"
    assert user_frame.iloc[0]["User request"] == "Are SUVs available in Mysuru?"
'''
            environment = os.environ.copy()
            environment["SERVICEMATE_LOG_PATH"] = str(log_path)
            environment["SERVICEMATE_MEMORY_DATABASE_PATH"] = str(
                Path(temp_dir) / "memory.db"
            )
            environment["SERVICEMATE_BACKEND_FAILURE_RATE"] = "0"
            result = subprocess.run(
                [sys.executable, "-c", runner],
                capture_output=True,
                text=True,
                env=environment,
                timeout=30,
            )
            self.assertEqual(
                result.returncode,
                0,
                result.stdout + result.stderr,
            )

            records = [
                json.loads(line)
                for line in log_path.read_text(encoding="utf-8").splitlines()
            ]
            turn = next(item for item in records if item["eventType"] == "CASE_TURN")
            evaluation = next(
                item for item in records if item["eventType"] == "CASE_EVALUATION"
            )
            self.assertEqual(turn["traceId"], evaluation["traceId"])
            self.assertEqual(turn["runId"], "smoke-run")
            self.assertEqual(evaluation["runId"], "smoke-run")
            self.assertEqual(turn["caseId"], "smoke-case-01")
            self.assertEqual(evaluation["caseId"], "smoke-case-01")
            self.assertEqual(evaluation["status"], "PASS")
            self.assertIn("Are SUVs available in Mysuru?", log_path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
