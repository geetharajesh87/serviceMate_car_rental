
import json

from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from backend.logger import logged_tool


ROOT_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = ROOT_DIR / "static"
DATA_DIR = ROOT_DIR / "data"


def load_cars():
    """Load car information from JSON."""

    cars_file = DATA_DIR / "cars.json"

    with cars_file.open("r", encoding="utf-8") as file:
        return json.load(file)


@logged_tool("listCars")
def list_cars():
    """Tool to retrieve all cars."""

    return load_cars()


@logged_tool("checkCarAvailability")
def check_car_availability(location, fromDate, toDate):
    """Tool to check available cars."""

    if not location or not fromDate or not toDate:
        raise ValueError(
            "Location, fromDate and toDate are required"
        )

    if toDate < fromDate:
        raise ValueError("Return date cannot be before pickup date")

    cars = load_cars()

    available_cars = [
        car for car in cars
        if car.get("available") is True
    ]

    return {
        "availableCars": len(available_cars),
        "cars": available_cars
    }


class ApplicationHandler(SimpleHTTPRequestHandler):

    def __init__(self, *args, **kwargs):
        super().__init__(
            *args,
            directory=str(STATIC_DIR),
            **kwargs
        )

    def do_GET(self):

        path = urlparse(self.path).path

        if path == "/api/status":
            self._send_json({
                "status": "ok",
                "service": "serviceMate"
            })
            return

        if path == "/api/cars":

            session_id = self.headers.get(
                "X-Session-ID", "SESSION-UNKNOWN"
            )
            customer_id = self.headers.get(
                "X-Customer-ID", "CUSTOMER-UNKNOWN"
            )

            cars = list_cars(
                _session_id=session_id,
                _customer_id=customer_id
            )

            self._send_json(cars)
            return

        super().do_GET()

    def do_POST(self):

        path = urlparse(self.path).path

        if path == "/api/availability":

            try:
                content_length = int(
                    self.headers.get("Content-Length", 0)
                )

                if content_length <= 0 or content_length > 10000:
                    self._send_json({
                        "error": "Invalid request body"
                    }, status=400)
                    return

                body = self.rfile.read(content_length)
                data = json.loads(body.decode("utf-8"))

                session_id = self.headers.get(
                    "X-Session-ID", "SESSION-UNKNOWN"
                )

                customer_id = self.headers.get(
                    "X-Customer-ID", "CUSTOMER-UNKNOWN"
                )

                result = check_car_availability(
                    location=data.get("location"),
                    fromDate=data.get("fromDate"),
                    toDate=data.get("toDate"),
                    _session_id=session_id,
                    _customer_id=customer_id
                )

                self._send_json(result)

            except (ValueError, json.JSONDecodeError) as error:
                self._send_json({
                    "error": str(error)
                }, status=400)

            except Exception:
                self._send_json({
                    "error": "Internal server error"
                }, status=500)

            return

        self._send_json({
            "error": "Endpoint not found"
        }, status=404)

    def _send_json(self, payload, status=200):

        body = json.dumps(payload).encode("utf-8")

        self.send_response(status)

        self.send_header(
            "Content-Type",
            "application/json"
        )

        self.send_header(
            "Content-Length",
            str(len(body))
        )

        self.end_headers()
        self.wfile.write(body)


def run(host="127.0.0.1", port=8000):

    server = ThreadingHTTPServer(
        (host, port),
        ApplicationHandler
    )

    print(f"ServiceMate running at http://{host}:{port}")

    try:
        server.serve_forever()

    except KeyboardInterrupt:
        print("\nServer stopped.")

    finally:
        server.server_close()


if __name__ == "__main__":
    run()
