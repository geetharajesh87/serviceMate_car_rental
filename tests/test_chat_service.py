import json
import unittest
from unittest.mock import patch

from backend.chat_service import _guard_action_intent, process_message


class ChatServiceTests(unittest.TestCase):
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
            "arguments": {"preferences": {"preferred_vehicle": "SUV"}},
            "reply": "",
        })

        result = process_message(
            "Remember that I prefer SUVs.",
            memory=memory,
            model_call=lambda messages, model: model_response,
        )

        self.assertEqual(memory, {"preferred_vehicle": "SUV"})
        self.assertEqual(result["action"], "memory_save")

    def test_guard_downgrades_ungrounded_model_actions(self):
        invented_city = _guard_action_intent({
            "action": "availability",
            "arguments": {"city": "Nowhere"},
            "reply": "",
        }, "Find me an available SUV.")
        implicit_memory = _guard_action_intent({
            "action": "memory_save",
            "arguments": {"preferences": {"preferred_vehicle": "SUV"}},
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
            {"preference": "preferred_vehicle"},
        )


if __name__ == "__main__":
    unittest.main()
