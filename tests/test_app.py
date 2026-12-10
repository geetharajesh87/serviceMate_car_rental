import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from backend.app import ApplicationHandler, DATA_DIR
from backend.chat_service import AgentOutputError, validate_agent_response


class DataTests(unittest.TestCase):
    def test_cars_data_file_exists(self):
        self.assertTrue((DATA_DIR / "cars.json").is_file())

    def test_car_catalog_has_valid_fields_and_unique_ids(self):
        with (DATA_DIR / "cars.json").open(encoding="utf-8") as file:
            cars = json.load(file)

        self.assertIsInstance(cars, list)
        self.assertGreater(len(cars), 0)
        ids = []
        for car in cars:
            with self.subTest(car=car):
                self.assertIsInstance(car["id"], int)
                self.assertIsInstance(car["name"], str)
                self.assertTrue(car["name"].strip())
                self.assertIsInstance(car["category"], str)
                self.assertTrue(car["category"].strip())
                self.assertIsInstance(car["available"], bool)
                ids.append(car["id"])
        self.assertEqual(len(ids), len(set(ids)))


class ApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), ApplicationHandler)
        cls.server_thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.server_thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.server_thread.join()

    def get_json(self, path):
        with urlopen(self.base_url + path, timeout=5) as response:
            body = response.read()
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers.get_content_type(), "application/json")
            self.assertEqual(int(response.headers["Content-Length"]), len(body))
            return json.loads(body)

    def test_status_endpoint(self):
        self.assertEqual(
            self.get_json("/api/status"),
            {"status": "ok", "service": "serviceMate"},
        )

    def test_status_endpoint_ignores_query_string(self):
        self.assertEqual(self.get_json("/api/status?check=1")["status"], "ok")

    def test_cars_endpoint_returns_catalog(self):
        with (DATA_DIR / "cars.json").open(encoding="utf-8") as file:
            expected = json.load(file)
        self.assertEqual(self.get_json("/api/cars"), expected)

    def test_cars_endpoint_supports_empty_catalog(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "cars.json").write_text("[]", encoding="utf-8")
            with patch("backend.app.DATA_DIR", Path(directory)):
                self.assertEqual(self.get_json("/api/cars?category=suv"), [])

    def test_cars_endpoint_preserves_unicode_and_unavailable_cars(self):
        cars = [{"id": 9, "name": "Caf\u00e9 Car", "category": "sedan", "available": False}]
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "cars.json").write_text(
                json.dumps(cars, ensure_ascii=False), encoding="utf-8"
            )
            with patch("backend.app.DATA_DIR", Path(directory)):
                self.assertEqual(self.get_json("/api/cars"), cars)

    def test_unknown_route_returns_404(self):
        with self.assertRaises(HTTPError) as error:
            urlopen(self.base_url + "/api/unknown", timeout=5)
        self.assertEqual(error.exception.code, 404)

    def test_post_is_not_supported(self):
        request = Request(self.base_url + "/api/cars", data=b"{}", method="POST")
        with self.assertRaises(HTTPError) as error:
            urlopen(request, timeout=5)
        self.assertEqual(error.exception.code, 501)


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
