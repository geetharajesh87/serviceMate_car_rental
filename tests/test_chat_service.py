import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from backend.chat_service import (
    PROMPT_TOKEN_BUDGET,
    AgentOutputError,
    _guard_action_intent,
    build_messages,
    estimate_prompt_tokens,
    process_message,
)
from backend.logger import read_recent_logs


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

    def test_user_request_is_logged_with_contact_details_redacted(self):
        response = json.dumps({
            "action": "respond",
            "arguments": {},
            "reply": "I can help with that.",
        })
        process_message(
            "Please check 2030-06-20; email demo@example.com; phone 415-555-2671.",
            memory={},
            model_call=lambda *_args, **_kwargs: response,
        )

        message_event = next(
            record
            for record in read_recent_logs()
            if record.get("eventType") == "USER_MESSAGE"
        )
        self.assertEqual(
            message_event["payload"]["userRequest"],
            "Please check 2030-06-20; email [REDACTED]; phone [REDACTED].",
        )
        self.assertFalse(message_event["payload"]["userRequestTruncated"])

    def test_build_messages_omits_empty_context_boilerplate(self):
        messages = build_messages("Hello", memory={})

        self.assertEqual(messages[-1]["content"], "Customer request: Hello")

    @patch("backend.chat_service.generate_json")
    @patch("backend.chat_service.check_car_availability")
    def test_generic_availability_with_date_aliases_asks_for_city(
        self, availability_tool, generate
    ):
        generate.side_effect = [
            json.dumps({
                "action": "availability",
                "arguments": {
                    "city": "Chennai",
                    "start_date": "2023-12-12",
                    "end_date": "2023-12-13",
                },
                "reply": "I found cars for those dates.",
            }),
            json.dumps({
                "action": "respond",
                "arguments": {},
                "reply": "Which pickup city should I check?",
            }),
        ]

        result = process_message("show me your availablity", memory={})

        self.assertEqual(result["action"], "respond")
        self.assertIn("pickup city", result["reply"])
        availability_tool.assert_not_called()
        self.assertEqual(generate.call_count, 2)

    def test_prompt_budget_trims_oldest_history_turns_and_keeps_latest(self):
        history = []
        for index in range(4):
            history.extend([
                {"role": "user", "content": f"old-request-{index} " + "x" * 1900},
                {"role": "assistant", "content": f"old-reply-{index} " + "y" * 1900},
            ])

        messages = build_messages("Find a car", history=history, memory={})

        self.assertLessEqual(estimate_prompt_tokens(messages), PROMPT_TOKEN_BUDGET)
        history_messages = messages[1:-1]
        self.assertEqual(len(history_messages), 2)
        self.assertIn("old-request-3", history_messages[0]["content"])
        self.assertIn("old-reply-3", history_messages[1]["content"])
        self.assertEqual(messages[-1]["content"], "Customer request: Find a car")

    def test_prompt_budget_rejects_oversized_mandatory_context(self):
        with self.assertRaisesRegex(AgentOutputError, "exceeds the configured budget"):
            build_messages("😀" * 2000, memory={})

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
        log_context = generate.call_args.kwargs["log_context"]
        self.assertLessEqual(
            log_context["estimatedPromptTokens"],
            PROMPT_TOKEN_BUDGET,
        )
        self.assertEqual(log_context["historyMessagesIncluded"], 0)

    @patch("backend.chat_service.generate_json")
    def test_fresh_chat_prompt_mentions_saved_pickup_city(self, generate):
        generate.return_value = json.dumps({
            "action": "respond",
            "arguments": {},
            "reply": (
                "Welcome back! I have Bengaluru saved as your preferred pickup "
                "city. Would you like me to use it for this rental?"
            ),
        })

        result = process_message(
            "Hi",
            history=[],
            memory={"preferred_pickup_location": "Bengaluru"},
        )

        prompt_messages = generate.call_args.args[0]
        system_prompt = " ".join(prompt_messages[0]["content"].split())
        self.assertIn("Bengaluru", prompt_messages[-1]["content"])
        self.assertIn("prior conversation history", system_prompt)
        self.assertIn("Do not silently use the city", system_prompt)
        self.assertIn("Would you like me to use it", result["reply"])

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
    @patch(
        "backend.chat_service.check_car_availability",
        return_value={
            "availableCars": 2,
            "cars": [{"category": "sedan"}, {"category": "suv"}],
            "note": "Sample inventory; availability is not location- or date-specific.",
        },
    )
    def test_ellipsis_prefixed_tool_reply_is_corrected(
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
                "reply": "... Available cars in Bengaluru: 2",
            }),
            json.dumps({
                "action": "respond",
                "arguments": {},
                "reply": (
                    "I found two sample cars in Bengaluru: one sedan and one SUV. "
                    "Availability is not specific to your dates or pickup location, "
                    "so what dates should I check?"
                ),
            }),
        ]

        result = process_message("Show cars in Bengaluru", memory={})

        self.assertEqual(generate.call_count, 3)
        availability_tool.assert_called_once()
        self.assertTrue(result["reply"].startswith("I found"))
        self.assertNotIn("...", result["reply"])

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

    @patch("backend.chat_service.generate_json")
    def test_default_model_invalid_empty_reply_is_repaired(self, generate):
        generate.side_effect = [
            json.dumps({
                "action": "respond",
                "arguments": {"category": "suv"},
                "reply": "",
            }),
            json.dumps({
                "action": "respond",
                "arguments": {},
                "reply": "Which city would you like to pick up the SUV in?",
            }),
        ]

        result = process_message("I need an SUV", memory={})

        self.assertEqual(result["action"], "respond")
        self.assertEqual(
            result["reply"],
            "Which city would you like to pick up the SUV in?",
        )
        self.assertEqual(generate.call_count, 2)
        self.assertEqual(generate.call_args_list[1].kwargs["num_predict"], 256)

    @patch("backend.chat_service.generate_json")
    @patch("backend.chat_service.check_car_availability")
    def test_partial_spoken_date_availability_asks_for_missing_details(
        self, availability_tool, generate
    ):
        generate.side_effect = [
            json.dumps({
                "action": "availability",
                "arguments": {
                    "city": "",
                    "category": "SUV",
                    "pickup_date": "2026-12-14",
                    "return_date": 14,
                },
                "reply": "",
            }),
            json.dumps({
                "action": "respond",
                "arguments": {},
                "reply": "Which city should I check, and how long will you need the SUV?",
            }),
        ]

        result = process_message("I need SUV car for 14th of December", memory={})

        availability_tool.assert_not_called()
        self.assertEqual(result["action"], "respond")
        self.assertIn("Which city", result["reply"])
        self.assertEqual(generate.call_count, 2)

    def test_spoken_month_date_is_parsed_as_pickup_date(self):
        from backend.nlu import extract_entities

        self.assertEqual(
            extract_entities(
                "I need SUV car for 14th of December",
                today=date(2026, 12, 11),
            ),
            {"category": "suv", "pickup_date": "2026-12-14"},
        )

    def test_spoken_date_range_without_year_uses_both_dates(self):
        from backend.nlu import extract_entities

        self.assertEqual(
            extract_entities(
                "I want on 14 December to 16th December",
                today=date(2026, 12, 11),
            ),
            {
                "pickup_date": "2026-12-14",
                "return_date": "2026-12-16",
            },
        )

    @patch("backend.chat_service.generate_json")
    @patch(
        "backend.chat_service.reservation_availability",
        return_value={
            "cars": [{"id": "car-1", "name": "SUV", "daily_rate": 1000}],
        },
    )
    @patch(
        "backend.chat_service.create_reservation",
        return_value={"reservationId": "RES-1001", "totalPrice": 3000},
    )
    def test_booking_uses_both_dates_in_a_spoken_date_range(
        self, create_reservation_tool, availability_tool, generate
    ):
        generate.side_effect = [
            json.dumps({
                "action": "reserve",
                "arguments": {"city": "Bengaluru", "category": "suv"},
                "reply": "",
            }),
            json.dumps({
                "action": "respond",
                "arguments": {},
                "reply": "Your SUV booking is confirmed. Is there anything else I can help with?",
            }),
        ]

        result = process_message(
            "I want on 14 December 2026 to 16th December 2026",
            history=[
                {"role": "user", "content": "I want to book an SUV in Bengaluru."},
                {
                    "role": "assistant",
                    "content": "What pickup and return dates should I use?",
                },
            ],
            memory={},
        )

        self.assertEqual(availability_tool.call_args.args[1:3], (
            "2026-12-14",
            "2026-12-16",
        ))
        create_reservation_tool.assert_called_once()
        customer_prompt = generate.call_args_list[0].args[0][-1]["content"]
        self.assertIn('"pickup_date": "2026-12-14"', customer_prompt)
        self.assertIn('"return_date": "2026-12-16"', customer_prompt)
        self.assertIn("booking is confirmed", result["reply"])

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

    def test_preferred_pickup_city_statement_overrides_model_tool_action(self):
        guarded = _guard_action_intent(
            {
                "action": "my_reservations",
                "arguments": {},
                "reply": "",
            },
            "My preferred pickup city is Bangalore.",
        )

        self.assertEqual(guarded["action"], "respond")
        self.assertEqual(
            guarded["pending_memory"],
            {"preferred_pickup_location": "Bengaluru"},
        )
        self.assertIn("Bengaluru", guarded["reply"])
        self.assertIn("save it", guarded["reply"])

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

    def test_booking_with_saved_city_asks_to_use_it_instead_of_reasking_location(self):
        guarded = _guard_action_intent(
            {
                "action": "reserve",
                "arguments": {},
                "reply": "",
            },
            "I want to book a car",
            memory={"preferred_pickup_location": "Bengaluru"},
        )

        self.assertEqual(guarded["action"], "respond")
        self.assertIn("Bengaluru saved", guarded["reply"])
        self.assertIn("Would you like me to use it?", guarded["reply"])
        self.assertNotIn("provide pickup city", guarded["reply"])

    def test_booking_uses_saved_city_after_customer_confirms_it(self):
        guarded = _guard_action_intent(
            {
                "action": "reserve",
                "arguments": {},
                "reply": "",
            },
            "Yes, I want to book a car",
            history=[{
                "role": "assistant",
                "content": (
                    "I have Bengaluru saved as your preferred pickup city. "
                    "Would you like me to use it?"
                ),
            }],
            memory={"preferred_pickup_location": "Bengaluru"},
        )

        self.assertEqual(guarded["action"], "respond")
        self.assertIn("pickup date", guarded["reply"])
        self.assertNotIn("pickup city", guarded["reply"])

    def test_booking_reply_with_saved_city_prompts_for_confirmation(self):
        guarded = _guard_action_intent(
            {
                "action": "respond",
                "arguments": {},
                "reply": "Which pickup city should I use?",
            },
            "I want to book a car",
            memory={"preferred_pickup_location": "Bengaluru"},
        )

        self.assertIn("Bengaluru saved", guarded["reply"])
        self.assertIn("Would you like me to use it?", guarded["reply"])
        self.assertNotIn("Which pickup city should I use?", guarded["reply"])

    def test_booking_reply_after_saved_city_confirmation_requests_dates_only(self):
        guarded = _guard_action_intent(
            {
                "action": "respond",
                "arguments": {},
                "reply": "Which pickup city should I use?",
            },
            "Yes, I want to book a car",
            history=[{
                "role": "assistant",
                "content": (
                    "I have Bengaluru saved as your preferred pickup city. "
                    "Would you like me to use it?"
                ),
            }],
            memory={"preferred_pickup_location": "Bengaluru"},
        )

        self.assertIn("I'll use Bengaluru", guarded["reply"])
        self.assertIn("pickup date", guarded["reply"])
        self.assertNotIn("pickup city", guarded["reply"])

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
