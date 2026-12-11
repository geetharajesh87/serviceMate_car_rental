import json
import tempfile
import unittest
from pathlib import Path
from uuid import UUID
from urllib.error import URLError
from unittest.mock import patch

from backend.chat_service import process_message
from backend.logger import (
    ToolUnavailableError,
    average_response_time,
    booking_count,
    cancellation_count,
    logged_tool,
    log_event,
    memory_usage_count,
    reset_tool_circuit_breakers,
    read_all_logs,
    read_recent_logs,
    retry_count,
    sanitize_log_text,
    total_llm_calls,
    total_tool_calls,
    tool_failure_rate,
    tool_success_rate,
    write_case_evaluation,
    write_log,
)
from backend.llm_client import (
    REQUEST_TIMEOUT_SECONDS,
    ModelUnavailableError,
    generate_json,
)


class StructuredLoggingTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.log_path = Path(self.temp_dir.name) / "execution.jsonl"
        self.log_file_patch = patch("backend.logger.LOG_FILE", self.log_path)
        self.log_file_patch.start()
        self.failure_rate_patch = patch("backend.logger.BACKEND_FAILURE_RATE", 0.0)
        self.failure_rate_patch.start()
        reset_tool_circuit_breakers()
        self.addCleanup(self.log_file_patch.stop)
        self.addCleanup(self.failure_rate_patch.stop)
        self.addCleanup(reset_tool_circuit_breakers)
        self.addCleanup(self.temp_dir.cleanup)

    def test_llm_call_logs_sanitized_model_response_without_raw_prompt(self):
        payload = {
            "message": {
                "content": (
                    '{"action":"respond","arguments":{},'
                    '"reply":"Use 2030-06-20. Email demo@example.com; '
                    'phone 415-555-2671."}'
                ),
            },
            "prompt_eval_count": 48,
            "eval_count": 9,
        }

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self):
                return json.dumps(payload).encode("utf-8")

        with patch(
            "backend.llm_client.urlopen",
            return_value=FakeResponse(),
        ) as ollama_request:
            result = generate_json(
                [{"role": "user", "content": "My private message"}],
                model="test-model",
                log_context={
                    "sessionId": "session-1",
                    "runId": "run-1",
                    "caseId": "case-1",
                    "traceId": "trace-1",
                    "promptVersion": "v2",
                    "estimatedPromptTokens": 72,
                    "historyMessagesIncluded": 3,
                    "historyMessagesDropped": 2,
                },
            )

        self.assertEqual(result, payload["message"]["content"])
        request = ollama_request.call_args.args[0]
        request_body = json.loads(request.data)
        self.assertEqual(ollama_request.call_args.kwargs["timeout"], REQUEST_TIMEOUT_SECONDS)
        self.assertEqual(request_body["keep_alive"], "10m")
        self.assertEqual(request_body["options"]["num_predict"], 128)
        record = read_recent_logs()[0]
        self.assertEqual(record["eventType"], "LLM_CALL")
        self.assertEqual(record["status"], "SUCCESS")
        self.assertEqual(record["model"], "test-model")
        self.assertEqual(record["usage"]["inputTokens"], 48)
        self.assertEqual(record["usage"]["outputTokens"], 9)
        self.assertEqual(record["usage"]["totalTokens"], 57)
        self.assertEqual(record["traceId"], "trace-1")
        self.assertEqual(record["estimatedPromptTokens"], 72)
        self.assertEqual(record["historyMessagesIncluded"], 3)
        self.assertEqual(record["historyMessagesDropped"], 2)
        self.assertEqual(record["response"]["action"], "respond")
        self.assertEqual(
            record["response"]["modelResponse"],
            '{"action":"respond","arguments":{},"reply":"Use 2030-06-20. '
            'Email [REDACTED]; phone [REDACTED]."}',
        )
        self.assertFalse(record["response"]["modelResponseTruncated"])
        self.assertEqual(record["event_type"], "LLM_CALL")
        self.assertIsInstance(record["payload"], dict)
        self.assertNotEqual(record["customer_id"], "customer-1")
        log_text = self.log_path.read_text(encoding="utf-8")
        self.assertNotIn("My private message", log_text)
        self.assertIn("2030-06-20", log_text)
        self.assertNotIn("demo@example.com", log_text)
        self.assertNotIn("415-555-2671", log_text)

    def test_log_readers_skip_malformed_entries_and_keep_valid_records(self):
        self.log_path.write_text(
            '{"eventType":"before"}\nnot-json\n{"eventType":"after"}\n',
            encoding="utf-8",
        )

        with self.assertLogs(level="WARNING") as captured:
            recent = read_recent_logs(limit=1)
            all_records = read_all_logs()

        self.assertEqual(recent, [{"eventType": "after"}])
        self.assertEqual(
            all_records,
            [{"eventType": "before"}, {"eventType": "after"}],
        )
        self.assertIn("at lines 2", "\n".join(captured.output))

    def test_llm_call_accepts_a_larger_limit_for_response_corrections(self):
        payload = {
            "message": {
                "content": '{"action":"respond","arguments":{},"reply":"Done"}',
            },
        }

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self):
                return json.dumps(payload).encode("utf-8")

        with patch(
            "backend.llm_client.urlopen",
            return_value=FakeResponse(),
        ) as ollama_request:
            generate_json(
                [{"role": "user", "content": "Correct the previous JSON"}],
                model="test-model",
                num_predict=256,
            )

        request_body = json.loads(ollama_request.call_args.args[0].data)
        self.assertEqual(request_body["options"]["num_predict"], 256)

    def test_failed_llm_call_is_logged_without_leaking_prompt(self):
        with patch("backend.llm_client.urlopen", side_effect=URLError("offline")):
            with self.assertRaises(ModelUnavailableError):
                generate_json(
                    [{"role": "user", "content": "Private pickup details"}],
                    model="test-model",
                    log_context={"traceId": "trace-failure"},
                )

        record = read_recent_logs()[0]
        self.assertEqual(record["eventType"], "LLM_CALL")
        self.assertEqual(record["status"], "FAILED")
        self.assertEqual(record["errorType"], "URLError")
        self.assertNotIn("Private pickup details", self.log_path.read_text(encoding="utf-8"))

    def test_tool_call_logs_redacted_inputs_and_correlation_fields(self):
        @logged_tool("checkAvailability")
        def check_availability(customer_id, location, category):
            return {"availableCars": 2, "cars": [{"id": 1}]}

        check_availability(
            "private-customer-id",
            "private-pickup-city",
            "suv",
            _session_id="session-2",
            _customer_id="private-customer-id",
            _run_id="run-2",
            _case_id="case-2",
            _trace_id="trace-2",
            _prompt_version="v2",
        )

        record = read_recent_logs()[0]
        self.assertEqual(record["eventType"], "TOOL_CALL")
        self.assertEqual(record["status"], "SUCCESS")
        self.assertEqual(record["traceId"], "trace-2")
        self.assertEqual(record["caseId"], "case-2")
        self.assertEqual(record["input"]["customer_id"], "[REDACTED]")
        self.assertEqual(record["input"]["location"], "[REDACTED]")
        self.assertEqual(record["input"]["category"], "suv")
        self.assertEqual(record["result"]["availableCars"], 2)
        self.assertEqual(record["result"]["carSummaries"], [{"id": 1}])
        log_text = self.log_path.read_text(encoding="utf-8")
        self.assertNotIn("private-customer-id", log_text)
        self.assertNotIn("private-pickup-city", log_text)

    def test_case_evaluation_records_status_and_sanitized_evidence(self):
        state_reference = sanitize_log_text(
            "Memory key is preferred_pickup_location for private-pickup-city",
            sensitive_values=["private-pickup-city"],
        )
        write_case_evaluation({
            "caseOutcome": "PASS",
            "runId": "run-3",
            "caseId": "case-3",
            "variantId": "V01",
            "traceId": "trace-3",
            "stateAssertionRef": state_reference,
        })

        record = read_recent_logs()[0]
        self.assertEqual(record["eventType"], "CASE_EVALUATION")
        self.assertEqual(record["status"], "PASS")
        self.assertEqual(
            record["stateAssertionRef"],
            "Memory key is preferred_pickup_location for [REDACTED]",
        )
        with self.assertRaises(ValueError):
            write_case_evaluation({
                "caseOutcome": "UNASSESSED",
                "runId": "run-3",
                "caseId": "case-3",
                "variantId": "V01",
                "traceId": "trace-3",
                "stateAssertionRef": "evidence-3",
            })

    def test_log_event_uses_the_assignment_envelope_and_pseudonymizes_customer(
        self,
    ):
        log_event(
            "USER_MESSAGE",
            session_id="session-envelope",
            customer_id="private-customer-id",
            payload={"messageCharacters": 24},
        )

        record = read_recent_logs()[0]
        self.assertEqual(record["event_type"], "USER_MESSAGE")
        self.assertTrue(record["timestamp"].endswith("Z"))
        UUID(record["run_id"])
        UUID(record["session_id"])
        self.assertIsInstance(record["customer_id"], str)
        self.assertNotEqual(record["customer_id"], "private-customer-id")
        self.assertIsInstance(record["payload"], dict)
        self.assertNotIn(
            "private-customer-id",
            self.log_path.read_text(encoding="utf-8"),
        )

    def test_chat_tool_event_links_to_case_run_and_trace(self):
        response = json.dumps({
            "action": "availability",
            "arguments": {"city": "Mysuru", "category": "SUV"},
            "reply": "",
        })
        result = process_message(
            "Are SUVs available in Mysuru?",
            memory={},
            session_id="session-4",
            customer_id="private-customer-id",
            run_id="run-4",
            case_id="case-4",
            variant_id="V01",
            program_version="commit-abc",
            model_call=lambda messages, model: response,
        )

        records = read_recent_logs(limit=20)
        tool_record = next(
            record for record in records
            if record["eventType"] == "TOOL_CALL"
        )
        self.assertEqual(result["action"], "availability")
        self.assertEqual(tool_record["runId"], "run-4")
        self.assertEqual(tool_record["caseId"], "case-4")
        self.assertEqual(tool_record["variantId"], "V01")
        self.assertEqual(tool_record["programVersion"], "commit-abc")
        self.assertEqual(tool_record["traceId"], result["trace_id"])
        self.assertEqual(tool_record["input"]["location"], "[REDACTED]")
        user_record = next(
            record
            for record in records
            if record["eventType"] == "USER_MESSAGE"
        )
        self.assertEqual(
            user_record["payload"]["userRequest"],
            "Are SUVs available in Mysuru?",
        )

    def test_tool_retries_three_times_then_opens_the_circuit(self):
        @logged_tool("unreliableTool")
        def unreliable_tool():
            self.fail("Injected failures must happen before the tool executes")

        with patch("backend.logger.BACKEND_FAILURE_RATE", 1.0), \
                patch("backend.logger.time.sleep") as sleep:
            with self.assertRaises(ToolUnavailableError):
                unreliable_tool(
                    _session_id="session-retry",
                    _customer_id="private-customer-id",
                )

        records = read_recent_logs(limit=20)
        attempts = [
            record for record in records
            if record["eventType"] == "TOOL_CALL"
        ]
        self.assertEqual(len(attempts), 3)
        self.assertEqual([record["status"] for record in attempts], ["FAILED"] * 3)
        self.assertEqual(retry_count(records), 2)
        self.assertEqual(sleep.call_count, 2)
        self.assertEqual(
            sum(record["event_type"] == "CIRCUIT_BREAKER_OPEN" for record in records),
            1,
        )
        self.assertEqual(
            sum(
                record["event_type"] == "CUSTOMER_NOTIFIED_OF_FAILURE"
                for record in records
            ),
            1,
        )

        with self.assertRaises(ToolUnavailableError):
            unreliable_tool(_session_id="session-retry")
        self.assertEqual(total_tool_calls(read_recent_logs(limit=20)), 3)

    def test_retry_success_and_analytics_use_the_jsonl_records(self):
        @logged_tool("flakyTool")
        def flaky_tool():
            return {"ok": True}

        with patch("backend.logger.BACKEND_FAILURE_RATE", 0.2), \
                patch(
                    "backend.logger.random.random",
                    side_effect=[0.1, 0.9],
                ), \
                patch("backend.logger.time.sleep"):
            self.assertEqual(flaky_tool(_session_id="session-metrics"), {"ok": True})

        write_log({
            "eventType": "LLM_CALL",
            "sessionId": "session-metrics",
            "latencyMs": 100,
            "usage": {"promptTokens": 20, "completionTokens": 5, "totalTokens": 25},
        })
        log_event("MEMORY_SAVED", "session-metrics", "customer-metrics", {"field": "preferred_car_type"})
        log_event("BOOKING_SUCCESS", "session-metrics", "customer-metrics", {})
        log_event("BOOKING_CANCELLED", "session-metrics", "customer-metrics", {})
        events = read_recent_logs(limit=20)

        self.assertEqual(total_llm_calls(events), 1)
        self.assertEqual(total_tool_calls(events), 2)
        self.assertEqual(tool_success_rate(events), 0.5)
        self.assertEqual(tool_failure_rate(events), 0.5)
        self.assertAlmostEqual(average_response_time(events), 100 / 3, delta=1)
        self.assertEqual(memory_usage_count(events), 1)
        self.assertEqual(retry_count(events), 1)
        self.assertEqual(booking_count(events), 1)
        self.assertEqual(cancellation_count(events), 1)


if __name__ == "__main__":
    unittest.main()
