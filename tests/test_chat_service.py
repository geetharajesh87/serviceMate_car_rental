import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.chat_service import _guard_action_intent, process_message


class ChatServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.log_file_patch = patch(
            "backend.logger.LOG_FILE",
            Path(self.temp_dir.name) / "execution.jsonl",
        )
        self.log_file_patch.start()
        self.addCleanup(self.log_file_patch.stop)
        self.addCleanup(self.temp_dir.cleanup)

    @patch("backend.chat_service.log_agent_event")
    def test_simple_greeting_responds_without_calling_the_model(self, log_event):
        result = process_message(
            "Hi!",
            memory={},
            model_call=lambda *_args, **_kwargs: self.fail(
                "A greeting should not wait for the local model"
            ),
        )

        self.assertEqual(result["action"], "respond")
        self.assertIn("Hi! I'm ServiceMate.", result["reply"])
        self.assertEqual(result["status"], "SUCCESS")
        self.assertEqual(
            [call.args[0] for call in log_event.call_args_list],
            ["request_received", "greeting_shortcut", "response_sent"],
        )

    @patch("backend.chat_service.log_agent_event")
    @patch(
        "backend.chat_service.check_car_availability",
        return_value={
            "availableCars": 2,
            "cars": [],
            "note": "sample inventory",
        },
    )
    def test_city_answering_a_pickup_question_skips_the_model(
        self, availability_tool, _log_event
    ):
        result = process_message(
            "bengalore",
            history=[{
                "role": "assistant",
                "content": "What pickup city and rental dates would you like?",
            }],
            memory={},
            model_call=lambda *_args, **_kwargs: self.fail(
                "A city follow-up should use the local availability tool"
            ),
        )

        self.assertEqual(result["action"], "availability")
        self.assertIn("2 cars", result["reply"])
        self.assertEqual(availability_tool.call_args.kwargs["location"], "bengalore")

    @patch("backend.chat_service.log_agent_event")
    def test_booking_availability_question_skips_the_model(self, _log_event):
        result = process_message(
            "When will booking open?",
            memory={},
            model_call=lambda *_args, **_kwargs: self.fail(
                "Unsupported booking requests should use the local response"
            ),
        )

        self.assertEqual(result["action"], "respond")
        self.assertIn("Bookings aren't supported", result["reply"])

    @patch("backend.chat_service.log_agent_event")
    @patch(
        "backend.chat_service.check_car_availability",
        return_value={
            "availableCars": 1,
            "cars": [{"id": 2, "category": "suv"}],
            "note": "sample inventory",
        },
    )
    def test_validated_availability_runs_tool_and_records_lifecycle(
        self, availability_tool, log_event
    ):
        model_response = json.dumps({
            "action": "availability",
            "arguments": {"city": "Mysuru", "category": "SUV"},
            "reply": "",
        })

        result = process_message(
            "Are SUVs available in Mysuru?",
            memory={},
            session_id="test-session",
            customer_id="test-customer",
            model_call=lambda messages, model: model_response,
        )

        availability_tool.assert_called_once()
        self.assertIn("_trace_id", availability_tool.call_args.kwargs)
        self.assertEqual(result["action"], "availability")
        self.assertIn("1 SUV car marked available", result["reply"])
        stages = [call.args[0] for call in log_event.call_args_list]
        self.assertEqual(stages[0], "request_received")
        self.assertIn("model_output_validated", stages)
        self.assertIn("tool_started", stages)
        self.assertIn("tool_completed", stages)
        self.assertEqual(stages[-1], "response_sent")

    @patch("backend.chat_service.log_agent_event")
    def test_memory_save_updates_only_explicitly_returned_preferences(self, _log_event):
        memory = {}
        model_response = json.dumps({
            "action": "memory_save",
            "arguments": {"preferences": {"preferred_car_type": "SUV"}},
            "reply": "",
        })

        result = process_message(
            "I usually rent SUVs.",
            memory=memory,
            model_call=lambda messages, model: model_response,
        )

        self.assertEqual(memory, {})
        self.assertEqual(result["action"], "respond")
        self.assertEqual(
            result["pending_memory"],
            {"preferred_car_type": "SUV"},
        )

    def test_guard_downgrades_ungrounded_model_actions(self):
        invented_city = _guard_action_intent({
            "action": "availability",
            "arguments": {"city": "Nowhere"},
            "reply": "",
        }, "Find me an available SUV.")
        implicit_memory = _guard_action_intent({
            "action": "memory_save",
            "arguments": {"preferences": {"preferred_car_type": "SUV"}},
            "reply": "",
        }, "I like SUVs.")

        self.assertEqual(invented_city["action"], "respond")
        self.assertIn("city", invented_city["reply"])
        self.assertEqual(implicit_memory["action"], "respond")

    def test_guard_does_not_clear_all_memory_for_a_specific_forget_request(self):
        guarded = _guard_action_intent({
            "action": "memory_forget",
            "arguments": {},
            "reply": "",
        }, "Forget my preferred vehicle.")

        self.assertEqual(guarded["action"], "memory_forget")
        self.assertEqual(
            guarded["arguments"],
            {"preference": "preferred_car_type"},
        )

    @patch("backend.chat_service.log_agent_event")
    def test_explicit_memory_consent_saves_without_an_extra_confirmation(
        self, _log_event
    ):
        memory = {}
        model_response = json.dumps({
            "action": "memory_save",
            "arguments": {"preferences": {"preferred_car_type": "SUV"}},
            "reply": "",
        })

        result = process_message(
            "I prefer SUVs. Please remember this.",
            memory=memory,
            model_call=lambda messages, model: model_response,
        )

        self.assertEqual(result["action"], "memory_save")
        self.assertIsNone(result["pending_memory"])
        self.assertEqual(memory, {"preferred_car_type": "SUV"})

    @patch("backend.chat_service.log_agent_event")
    def test_positive_answer_confirms_a_pending_preference_save(self, _log_event):
        memory = {}
        result = process_message(
            "Yes, please.",
            memory=memory,
            pending_memory={"preferred_car_type": "SUV"},
            model_call=lambda *_args, **_kwargs: self.fail(
                "A consent answer should not require another model call"
            ),
        )

        self.assertEqual(result["action"], "memory_save")
        self.assertEqual(memory, {"preferred_car_type": "SUV"})
        self.assertIsNone(result["pending_memory"])

    @patch("backend.chat_service.log_agent_event")
    def test_negative_answer_does_not_save_a_pending_preference(self, _log_event):
        memory = {}
        result = process_message(
            "No, thanks.",
            memory=memory,
            pending_memory={"preferred_car_type": "SUV"},
            model_call=lambda *_args, **_kwargs: self.fail(
                "A consent answer should not require another model call"
            ),
        )

        self.assertEqual(result["action"], "respond")
        self.assertEqual(memory, {})
        self.assertIsNone(result["pending_memory"])

    @patch("backend.chat_service.log_agent_event")
    def test_explicit_refusal_overrides_an_initial_yes(self, _log_event):
        memory = {}
        model_response = json.dumps({
            "action": "memory_save",
            "arguments": {"preferences": {"preferred_car_type": "SUV"}},
            "reply": "",
        })

        result = process_message(
            "Yes, don't save the SUV preference.",
            memory=memory,
            pending_memory={"preferred_car_type": "SUV"},
            model_call=lambda *_args, **_kwargs: model_response,
        )

        self.assertEqual(result["action"], "respond")
        self.assertIn("won't save", result["reply"])
        self.assertEqual(memory, {})

    def test_pending_memory_rejects_unsupported_fields(self):
        with self.assertRaisesRegex(ValueError, "unsupported preference fields"):
            process_message(
                "Yes",
                memory={},
                pending_memory={"customer_id": "untrusted"},
                model_call=lambda *_args, **_kwargs: self.fail(
                    "Invalid pending memory should be rejected before model use"
                ),
            )


if __name__ == "__main__":
    unittest.main()
