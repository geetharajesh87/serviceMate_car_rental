import json
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from backend.chat_service import (
    AgentOutputError,
    DATA_DIR,
    check_car_availability,
    list_cars,
    process_message,
)
from backend.llm_client import ModelUnavailableError, get_model_status


ROOT_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = ROOT_DIR / "static"
CUSTOMER_MEMORY = {}


class ApplicationHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC_DIR), **kwargs)

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/":
            self.path = "/serviceMate.html"
            super().do_GET()
        elif path == "/api/status":
            self._send_json({"status": "ok", "service": "serviceMate"})
        elif path == "/api/health":
            self._send_json(get_model_status())
        elif path == "/api/cars":
            session_id = self.headers.get("X-Session-ID", "SESSION-UNKNOWN")
            customer_id = self.headers.get("X-Customer-ID", "CUSTOMER-UNKNOWN")
            self._send_json(list_cars(
                _session_id=session_id,
                _customer_id=customer_id,
            ))
        else:
            super().do_GET()

    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/api/chat":
            self._handle_chat()
        elif path == "/api/availability":
            self._handle_availability()
        else:
            self._send_json({"error": "Endpoint not found"}, status=404)

    def _handle_chat(self):
        try:
            data = self._read_json()
            message = data.get("message")
            if not isinstance(message, str) or not message.strip():
                raise ValueError("A non-empty message is required")
            history = data.get("history", [])
            if not isinstance(history, list):
                raise ValueError("History must be a list")
        except ValueError as error:
            self._send_json({"error": str(error)}, status=400)
            return

        session_id = self.headers.get("X-Session-ID", "SESSION-UNKNOWN")
        customer_id = self.headers.get("X-Customer-ID", "CUSTOMER-UNKNOWN")
        memory = CUSTOMER_MEMORY.setdefault(customer_id, {})
        try:
            result = process_message(
                message=message,
                history=history,
                memory=memory,
                session_id=session_id,
                customer_id=customer_id,
            )
        except ModelUnavailableError as error:
            self._send_json({"error": str(error)}, status=503)
            return
        except AgentOutputError as error:
            self._send_json({"error": str(error)}, status=502)
            return
        except ValueError as error:
            self._send_json({"error": str(error)}, status=400)
            return

        self._send_json(result)

    def _handle_availability(self):
        try:
            data = self._read_json()
            session_id = self.headers.get("X-Session-ID", "SESSION-UNKNOWN")
            customer_id = self.headers.get("X-Customer-ID", "CUSTOMER-UNKNOWN")
            result = check_car_availability(
                location=data.get("location"),
                fromDate=data.get("fromDate"),
                toDate=data.get("toDate"),
                category=data.get("category"),
                _session_id=session_id,
                _customer_id=customer_id,
            )
        except ValueError as error:
            self._send_json({"error": str(error)}, status=400)
            return
        self._send_json(result)

    def _read_json(self):
        try:
            content_length = int(self.headers.get("Content-Length", 0))
        except ValueError as error:
            raise ValueError("Invalid Content-Length") from error
        if content_length <= 0 or content_length > 10000:
            raise ValueError("Invalid request body")

        try:
            payload = json.loads(self.rfile.read(content_length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ValueError("Request body must be valid JSON") from error
        if not isinstance(payload, dict):
            raise ValueError("Request body must be a JSON object")
        return payload

    def _send_json(self, payload, status=200):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def run(host="127.0.0.1", port=8000):
    server = ThreadingHTTPServer((host, port), ApplicationHandler)
    print(f"ServiceMate running at http://{host}:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nServer stopped.")
    finally:
        server.server_close()


if __name__ == "__main__":
    run()
