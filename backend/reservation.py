"""Car inventory and reservation tools backed by SQLite.

Every tool is wrapped by ``logged_tool`` (logging, retry, circuit breaker).
Tools that change data are idempotent and verify record ownership.
"""
import hashlib
import json
from datetime import date, datetime, timezone
from pathlib import Path

from backend.database import get_connection
from backend.logger import inject_backend_failure, logged_tool

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
MAX_RENTAL_DAYS = 30


class BusinessRuleError(ValueError):
    """A request was refused by a business rule (not a transient failure)."""


def load_cars():
    with (DATA_DIR / "cars.json").open("r", encoding="utf-8") as file:
        base_cars = json.load(file)
    cities = ("Bengaluru", "Hyderabad", "Mysuru", "Mumbai")
    cars = []
    for city_index, city in enumerate(cities):
        for car in base_cars:
            normalized = dict(car)
            normalized["id"] = city_index * 100 + car["id"]
            normalized["city"] = city
            normalized["transmission"] = "automatic"
            normalized["daily_rate"] = 2200 if normalized.get("category") == "suv" else 1800
            cars.append(normalized)
    return cars


def get_fixture_version():
    return hashlib.sha256((DATA_DIR / "cars.json").read_bytes()).hexdigest()[:12]


def supported_cities():
    return sorted({car["city"] for car in load_cars()})


def initialize_reservations():
    with get_connection() as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS reservations (
                reservation_id TEXT PRIMARY KEY,
                customer_id TEXT NOT NULL,
                car_id INTEGER NOT NULL,
                city TEXT NOT NULL,
                from_date TEXT NOT NULL,
                to_date TEXT NOT NULL,
                total_price INTEGER NOT NULL,
                status TEXT NOT NULL,
                idempotency_key TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL,
                cancelled_at TEXT
            )
            """
        )


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_dates(from_date, to_date, today=None):
    today = today or date.today()
    try:
        start, end = date.fromisoformat(from_date), date.fromisoformat(to_date)
    except (TypeError, ValueError) as error:
        raise BusinessRuleError("Dates must use YYYY-MM-DD format.") from error
    if start < today:
        raise BusinessRuleError("The pickup date cannot be in the past.")
    if end <= start:
        raise BusinessRuleError("The return date must be after the pickup date.")
    if (end - start).days > MAX_RENTAL_DAYS:
        raise BusinessRuleError(f"Rentals are limited to {MAX_RENTAL_DAYS} days.")
    return start, end


def _booked_car_ids(connection, from_date, to_date):
    rows = connection.execute(
        "SELECT car_id FROM reservations WHERE status = 'CONFIRMED' "
        "AND from_date < ? AND to_date > ?",
        (to_date, from_date),
    ).fetchall()
    return {row["car_id"] for row in rows}


@logged_tool("checkCarAvailability")
def check_car_availability(
    location, fromDate, toDate, category=None, transmission=None, today=None
):
    initialize_reservations()
    cities = {city.casefold(): city for city in supported_cities()}
    city = cities.get(str(location).casefold())
    if not city:
        raise BusinessRuleError(
            f"We don't operate in {location}. Available cities: {', '.join(supported_cities())}."
        )
    parse_dates(fromDate, toDate, today)
    with get_connection() as connection:
        booked = _booked_car_ids(connection, fromDate, toDate)
    cars = [
        car for car in load_cars()
        if car["city"] == city and car["available"] and car["id"] not in booked
        and (not category or car["category"] == category)
        and (not transmission or car["transmission"] == transmission)
    ]
    return {"availableCars": len(cars), "cars": sorted(cars, key=lambda c: c["daily_rate"])}


@logged_tool("createReservation")
def create_reservation(customer_id, car_id, fromDate, toDate, today=None):
    initialize_reservations()
    car = next((c for c in load_cars() if c["id"] == car_id), None)
    if car is None:
        raise BusinessRuleError("That car does not exist.")
    start, end = parse_dates(fromDate, toDate, today)
    key = hashlib.sha256(f"{customer_id}|{car_id}|{fromDate}|{toDate}".encode()).hexdigest()[:24]
    with get_connection() as connection:
        existing = connection.execute(
            "SELECT * FROM reservations WHERE idempotency_key = ?", (key,)
        ).fetchone()
        if existing and existing["status"] == "CONFIRMED":
            return {
                "reservationId": existing["reservation_id"], "status": "CONFIRMED",
                "duplicate": True, "totalPrice": existing["total_price"],
            }
        if car_id in _booked_car_ids(connection, fromDate, toDate):
            raise BusinessRuleError("That car was just booked for those dates.")
        total = car["daily_rate"] * (end - start).days
        if existing:  # same booking re-made after a cancellation: reuse the row
            reservation_id = existing["reservation_id"]
            connection.execute(
                "UPDATE reservations SET status='CONFIRMED', cancelled_at=NULL, "
                "total_price=? WHERE reservation_id=?",
                (total, reservation_id),
            )
        else:
            count = connection.execute("SELECT COUNT(*) FROM reservations").fetchone()[0]
            reservation_id = f"RES-{1001 + count}"
            connection.execute(
                "INSERT INTO reservations VALUES (?,?,?,?,?,?,?,?,?,?,NULL)",
                (reservation_id, customer_id, car_id, car["city"], fromDate, toDate,
                 total, "CONFIRMED", key, _now()),
            )
    inject_backend_failure("after_reservation_commit")
    return {"reservationId": reservation_id, "status": "CONFIRMED", "totalPrice": total}


def _owned_reservation(connection, customer_id, reservation_id):
    row = connection.execute(
        "SELECT * FROM reservations WHERE reservation_id = ?", (reservation_id,)
    ).fetchone()
    # Same message for "missing" and "someone else's" so ownership is not leaked.
    if row is None or row["customer_id"] != customer_id:
        raise BusinessRuleError("I couldn't find that reservation on your account.")
    return row


@logged_tool("getReservation")
def get_reservation(customer_id, reservation_id):
    initialize_reservations()
    with get_connection() as connection:
        row = _owned_reservation(connection, customer_id, reservation_id)
    return {
        "reservationId": row["reservation_id"], "status": row["status"],
        "carId": row["car_id"], "fromDate": row["from_date"], "toDate": row["to_date"],
        "totalPrice": row["total_price"],
    }


@logged_tool("cancelReservation")
def cancel_reservation(customer_id, reservation_id):
    initialize_reservations()
    with get_connection() as connection:
        row = _owned_reservation(connection, customer_id, reservation_id)
        if row["status"] == "CANCELLED":
            return {"reservationId": reservation_id, "status": "CANCELLED", "duplicate": True}
        if date.fromisoformat(row["from_date"]) < date.today():
            raise BusinessRuleError("Reservations that have already started cannot be cancelled.")
        connection.execute(
            "UPDATE reservations SET status='CANCELLED', cancelled_at=? WHERE reservation_id=?",
            (_now(), reservation_id),
        )
    return {"reservationId": reservation_id, "status": "CANCELLED"}


@logged_tool("listReservations")
def list_reservations(customer_id):
    initialize_reservations()
    with get_connection() as connection:
        rows = connection.execute(
            "SELECT * FROM reservations WHERE customer_id = ? ORDER BY created_at",
            (customer_id,),
        ).fetchall()
    return {
        "reservations": [
            {"reservationId": r["reservation_id"], "status": r["status"], "city": r["city"],
             "fromDate": r["from_date"], "toDate": r["to_date"], "totalPrice": r["total_price"]}
            for r in rows
        ]
    }