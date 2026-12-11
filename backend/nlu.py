"""Deterministic intent and entity extraction.

It serves three purposes: (1) a fully offline "understand" step when Ollama is
not available, (2) the recovery path when the model output fails validation,
and (3) a grounding check for entities returned by the model.
"""
import re
from datetime import date, timedelta

CITY_ALIASES = {
    "hyderabad": "Hyderabad",
    "bengaluru": "Bengaluru",
    "bangalore": "Bengaluru",
    "bengalore": "Bengaluru",
    "mysuru": "Mysuru",
    "mysore": "Mysuru",
    "mumbai": "Mumbai",
    "bombay": "Mumbai",
}
BRANDS = ("maruti", "hyundai", "toyota", "honda", "tata", "mahindra", "kia")
CATEGORY_WORDS = {
    "suv": "suv", "suvs": "suv",
    "sedan": "sedan", "sedans": "sedan",
    "hatchback": "hatchback", "hatchbacks": "hatchback",
}
GREETINGS = {
    "hi", "hello", "hey", "hiya", "good morning", "good afternoon",
    "good evening", "hi servicemate", "hello servicemate",
}
ISO_DATE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
DURATION = re.compile(r"\b(?:for\s+)?(\d{1,2})\s*(?:days?|nights?)\b", re.I)
RESERVATION_ID = re.compile(r"\bRES-\d{3,}\b", re.I)


def is_greeting(message):
    return re.sub(r"[!.,?]+$", "", message.casefold().strip()) in GREETINGS


def find_city(text):
    lowered = text.casefold()
    for alias, city in CITY_ALIASES.items():
        if re.search(rf"\b{alias}\b", lowered):
            return city
    match = re.search(r"\b(?:in|at|from|near)\s+([A-Z][a-z]{2,})\b", text)
    return match.group(1) if match else None


def extract_entities(message, today=None):
    """Return the booking-relevant entities that are literally in the message."""
    today = today or date.today()
    text = message.strip()
    lowered = text.casefold()
    entities = {}

    city = find_city(text)
    if city:
        entities["city"] = city
    for word, category in CATEGORY_WORDS.items():
        if re.search(rf"\b{word}\b", lowered):
            entities["category"] = category
            break
    if re.search(r"\bautomatic\b|\bauto\b", lowered):
        entities["transmission"] = "automatic"
    elif re.search(r"\bmanual\b", lowered):
        entities["transmission"] = "manual"

    iso_dates = ISO_DATE.findall(text)
    if iso_dates:
        entities["pickup_date"] = iso_dates[0]
        if len(iso_dates) > 1:
            entities["return_date"] = iso_dates[1]
    elif "day after tomorrow" in lowered:
        entities["pickup_date"] = (today + timedelta(days=2)).isoformat()
    elif "tomorrow" in lowered:
        entities["pickup_date"] = (today + timedelta(days=1)).isoformat()
    elif re.search(r"\btoday\b", lowered):
        entities["pickup_date"] = today.isoformat()

    duration = DURATION.search(text)
    if duration:
        entities["duration_days"] = int(duration.group(1))
    elif re.search(r"\b(?:a|one|1)\s+week\b", lowered):
        entities["duration_days"] = 7

    if entities.get("pickup_date") and not entities.get("return_date"):
        days = entities.get("duration_days")
        try:
            if days:
                entities["return_date"] = (
                    date.fromisoformat(entities["pickup_date"]) + timedelta(days=days)
                ).isoformat()
        except ValueError:
            pass

    reservation = RESERVATION_ID.search(text)
    if reservation:
        entities["reservation_id"] = reservation.group(0).upper()
    return entities


def extract_preferences(message):
    """Return durable preferences explicitly stated by the customer."""
    lowered = message.casefold()
    preferences = {}
    for word, category in CATEGORY_WORDS.items():
        if re.search(rf"\b{word}\b", lowered):
            preferences["preferred_car_type"] = category.upper() if category == "suv" else category
            break
    for brand in BRANDS:
        if re.search(rf"\b{brand}\b", lowered):
            preferences["preferred_brand"] = brand.capitalize()
            break
    city = find_city(message)
    if city and re.search(r"\b(?:pick\s?up|pickup|usually|always|prefer)\b", lowered):
        preferences["preferred_pickup_location"] = city
    duration = DURATION.search(message)
    if duration and re.search(r"\b(?:usually|typically|always)\b", lowered):
        preferences["preferred_rental_duration"] = f"{duration.group(1)} days"
    return preferences


def classify_intent(message):
    lowered = message.casefold()
    if is_greeting(message):
        return "greeting"
    if re.search(r"\b(?:forget|delete|remove|erase)\b", lowered):
        return "memory_forget"
    if re.search(
        r"\bwhat\b.*\b(?:remember|know|saved|stored)\b|\b(?:saved|stored)\s+preferences?\b"
        r"|\bmy\s+preferences?\b",
        lowered,
    ):
        return "memory_read"
    if re.search(r"\bcancel\b", lowered):
        return "cancel"
    if re.search(r"\b(?:my|past|previous)\s+(?:reservations?|bookings?|rentals?)\b", lowered):
        return "my_reservations"
    if re.search(r"\b(?:remember|save|store)\b|\b(?:usually|typically|always)\b", lowered):
        return "memory_save"
    if re.search(r"\b(?:available|availability|any\s+(?:cars?|suvs?|sedans?)|show\s+cars?)\b", lowered):
        return "availability"
    if re.search(r"\b(?:book|reserve|rent|hire|need\s+a\s+car|want\s+a\s+car)\b", lowered):
        return "reserve"
    if re.search(r"\b(?:car|cars|suv|sedan|hatchback|vehicle)\b", lowered):
        return "availability"
    return "out_of_scope"


OUT_OF_SCOPE_REPLY = (
    "Sorry, I can only help with car rentals: checking availability, booking or "
    "cancelling a reservation, and remembering your rental preferences."
)


def rule_based_intent(message, today=None):
    """Return the same JSON contract the LLM is asked to produce."""
    intent = classify_intent(message)
    entities = extract_entities(message, today)
    if intent == "greeting":
        return {
            "action": "respond",
            "arguments": {},
            "reply": "Hi! I'm ServiceMate. I can check cars, book or cancel a reservation, "
                     "and remember your preferences. What would you like to do?",
        }
    if intent == "out_of_scope":
        return {"action": "respond", "arguments": {}, "reply": OUT_OF_SCOPE_REPLY}
    if intent == "memory_save":
        return {"action": "memory_save", "arguments": {"preferences": extract_preferences(message)}, "reply": ""}
    if intent == "memory_forget":
        return {"action": "memory_forget", "arguments": {}, "reply": ""}
    if intent in {"memory_read", "my_reservations"}:
        return {"action": intent, "arguments": {}, "reply": ""}
    return {"action": intent, "arguments": entities, "reply": ""}