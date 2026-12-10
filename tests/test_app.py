import json
import unittest

from backend.chat_service import AgentOutputError, validate_agent_response
from backend.app import DATA_DIR


class DataTests(unittest.TestCase):
    def test_cars_data_file_exists(self):
        self.assertTrue((DATA_DIR / "cars.json").is_file())


class AgentOutputValidationTests(unittest.TestCase):
    def test_accepts_valid_availability_request(self):
        result = validate_agent_response(json.dumps({
            "action": "availability",
            "arguments": {
                "city": "Mysuru",
                "category": "SUV",
                "pickup_date": "2030-04-10",
                "return_date": "2030-04-12",
            },
            "reply": "",
        }))

        self.assertEqual(result["action"], "availability")

    def test_normalizes_model_vehicle_category_alias(self):
        result = validate_agent_response(json.dumps({
            "action": "availability",
            "arguments": {
                "city": "Mysuru",
                "vehicle_category": "SUVs",
            },
            "reply": "",
        }))

        self.assertEqual(result["arguments"]["category"], "suv")
        self.assertNotIn("vehicle_category", result["arguments"])

    def test_rejects_partial_or_reversed_dates(self):
        for arguments in (
            {"city": "Mysuru", "pickup_date": "2030-04-10"},
            {
                "city": "Mysuru",
                "pickup_date": "2030-04-12",
                "return_date": "2030-04-10",
            },
        ):
            with self.subTest(arguments=arguments):
                with self.assertRaises(AgentOutputError):
                    validate_agent_response(json.dumps({
                        "action": "availability",
                        "arguments": arguments,
                        "reply": "",
                    }))

    def test_rejects_unsupported_actions_and_extra_fields(self):
        for result in (
            {"action": "booking", "arguments": {}, "reply": ""},
            {
                "action": "respond",
                "arguments": {},
                "reply": "Hello",
                "debug": "unexpected",
            },
        ):
            with self.subTest(result=result):
                with self.assertRaises(AgentOutputError):
                    validate_agent_response(json.dumps(result))


if __name__ == "__main__":
    unittest.main()
