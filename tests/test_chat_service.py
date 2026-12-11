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
    def test_default_chat_response_comes_from_the_model(self, log_event):
        response = json.dumps({
            "action": "respond",
            "arguments": {},
            "reply": "Hello! I can help you find and book a rental car.",
        })
        result = process_message(
            "Hi!",
            memory={},
            model_call=lambda *_args, **_kwargs: response,
        )

        self.assertEqual(result["action"], "respond")
        self.assertEqual(result["reply"], "Hello! I can help you find and book a rental car.")
        self.assertEqual(result["status"], "SUCCESS")
        self.assertNotIn("greeting_shortcut", [call.args[0] for call in log_event.call_args_list])

    @patch("backend.chat_service.generate_json")
    def test_application_uses_configured_llm_for_default_turns(self, generate):
        generate.return_value = json.dumps({
            "action": "respond",
            "arguments": {},
            "reply": "Welcome! Which city should I search?",
        })

        result = process_message("Hello", memory={})

        generate.assert_called_once()
        self.assertEqual(result["reply"], "Welcome! Which city should I search?")

    @patch("backend.chat_service.generate_json")
    @patch(
        "backend.chat_service.check_car_availability",
        return_value={"availableCars": 2, "cars": [], "note": "fixture"},
    )
    def test_llm_generates_customer_reply_from_tool_result(
        self, availability_tool, generate
    ):
        generate.side_effect = [
            json.dumps({
                "action": "availability",
                "arguments": {"city": "Bengaluru"},
                "reply": "",
            }),
            json.dumps({
                "action": "respond",
                "arguments": {},
                "reply": "I found two cars in Bengaluru. Would you like a sedan or SUV?",
            }),
        ]

        result = process_message("Show cars in Bengaluru", memory={})

        self.assertEqual(generate.call_count, 2)
        availability_tool.assert_called_once()
        self.assertEqual(
            result["reply"],
            "I found two cars in Bengaluru. Would you like a sedan or SUV?",
        )

    @patch("backend.chat_service.generate_json")
    def test_incomplete_booking_asks_for_city_instead_of_failing(self, generate):
        generate.side_effect = [
            json.dumps({
                "action": "reserve",
                "arguments": {"city": "", "pickup_date": "", "return_date": ""},
                "reply": "",
            }),
            json.dumps({
                "action": "respond",
                "arguments": {},
                "reply": "Sure! Which city would you like to pick up the car in?",
            }),
        ]

        result = process_message("I want to book a car", memory={})

        self.assertEqual(result["action"], "respond")
        self.assertEqual(
            result["reply"],
            "Sure! Which city would you like to pick up the car in?",
        )
        self.assertEqual(generate.call_count, 2)

    @patch(
        "backend.chat_service.create_reservation",
        return_value={"reservationId": "RES-1001", "totalPrice": 1800},
    )
    @patch(
        "backend.chat_service.reservation_availability",
        return_value={
            "availableCars": 1,
            "cars": [{"id": 1, "name": "Basic Sedan", "daily_rate": 1800}],
        },
    )
    def test_reservation_normalizes_model_category_before_tool_call(
        self, availability_tool, create_reservation
    ):
        model_response = json.dumps({
            "action": "reserve",
            "arguments": {
                "city": "Bengaluru",
                "category": "Sedan",
                "pickup_date": "2030-06-20",
                "return_date": "2030-06-21",
            },
            "reply": "",
        })

        result = process_message(
            "Book a sedan in Bengaluru from 2030-06-20 to 2030-06-21.",
            memory={},
            model_call=lambda *_args, **_kwargs: model_response,
        )

        self.assertEqual(result["action"], "reserve")
        self.assertIn("Reservation confirmed: RES-1001", result["reply"])
        self.assertEqual(
            availability_tool.call_args.kwargs["category"],
            "sedan",
        )
        create_reservation.assert_called_once()

    def test_city_during_booking_requests_dates_not_availability(self):
        response = json.dumps({
            "action": "respond",
            "arguments": {},
            "reply": "Thanks, I have Bengaluru. What pickup and return dates do you need?",
        })
        result = process_message(
            "bengalore",
            history=[
                {"role": "user", "content": "I want to book a car for rental"},
                {"role": "assistant", "content": "I can help you reserve a car. Please provide the pickup city, pickup date, return date."},
            ],
            memory={},
            model_call=lambda *_args, **_kwargs: response,
        )
        self.assertEqual(result["action"], "respond")
        self.assertIn("Bengaluru", result["reply"])

    @patch("backend.chat_service.log_agent_event")
    @patch(
        "backend.chat_service.check_car_availability",
        return_value={
            "availableCars": 2,
            "cars": [],
            "note": "sample inventory",
        },
    )
    def test_city_answering_a_pickup_question_uses_model_intent(
        self, availability_tool, _log_event
    ):
        result = process_message(
            "bengalore",
            history=[{
                "role": "assistant",
                "content": "What pickup city and rental dates would you like?",
            }],
            memory={},
            model_call=lambda *_args, **_kwargs: json.dumps({
                "action": "availability",
                "arguments": {"city": "Bengaluru"},
                "reply": "",
            }),
        )

        self.assertEqual(result["action"], "availability")
        self.assertIn("2 cars", result["reply"])
        self.assertEqual(availability_tool.call_args.kwargs["location"], "Bengaluru")

    @patch("backend.chat_service.log_agent_event")
    def test_booking_question_uses_model_reply(self, _log_event):
        result = process_message(
            "When will booking open?",
            memory={},
            model_call=lambda *_args, **_kwargs: json.dumps({
                "action": "respond",
                "arguments": {},
                "reply": "ServiceMate handles car rental bookings.",
            }),
        )

        self.assertEqual(result["action"], "respond")
        self.assertIn("car rental", result["reply"].casefold())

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
        self.assertIn("1 SUV car available", result["reply"])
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
