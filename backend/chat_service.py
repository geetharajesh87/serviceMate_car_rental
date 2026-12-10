import json
import re
from datetime import date
from pathlib import Path

from backend.llm_client import (
    generate_json,
    get_model_name,
)
from backend.logger import logged_tool
from backend.prompts import (
    FEW_SHOT_MESSAGES,
    PROMPT_VERSIONS,
    SYSTEM_PROMPT,
)


ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"


SUPPORTED_ACTIONS = {
    "respond",
    "availability",
    "memory_read",
    "memory_save",
    "memory_forget",
}
PREFERENCE_KEYS = {
    "preferred_vehicle",
    "preferred_location",
    "preferred_time",
}
MAX_MESSAGE_LENGTH = 2000
MAX_HISTORY_MESSAGES = 8
ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def load_cars():
    with (DATA_DIR / "cars.json").open("r", encoding="utf-8") as file:
        return json.load(file)


@logged_tool("listCars")
def list_cars():
    return load_cars()


@logged_tool("checkCarAvailability")
def check_car_availability(location, fromDate=None, toDate=None, category=None):
    if not location:
        raise ValueError("A pickup location is required")
    if bool(fromDate) != bool(toDate):
        raise ValueError("Provide both pickup and return dates, or neither")
    if fromDate and toDate:
        try:
            pickup_date = date.fromisoformat(fromDate)
            return_date = date.fromisoformat(toDate)
        except ValueError as error:
            raise ValueError("Dates must use YYYY-MM-DD format") from error
        if return_date < pickup_date:
            raise ValueError("Return date cannot be before pickup date")

    cars = [car for car in load_cars() if car.get("available") is True]
    if category:
        cars = [
            car for car in cars
            if car.get("category", "").casefold() == category.casefold()
        ]

    return {
        "availableCars": len(cars),
        "cars": cars,
        "note": "Sample inventory; availability is not location- or date-specific.",
    }


class AgentOutputError(ValueError):
    """Raised when a model response does not satisfy the agent contract."""


def build_messages(message, history=None, prompt_version="v2"):
    if prompt_version not in PROMPT_VERSIONS:
        raise ValueError(f"Unknown prompt version: {prompt_version}")

    messages = [{"role": "system", "content": PROMPT_VERSIONS[prompt_version]}]
    if prompt_version == "v1":
        messages.extend(FEW_SHOT_MESSAGES)
    if history:
        for item in history[-MAX_HISTORY_MESSAGES:]:
            if (
                isinstance(item, dict)
                and item.get("role") in {"user", "assistant"}
                and isinstance(item.get("content"), str)
            ):
                content = item["content"].strip()
                if content:
                    messages.append({
                        "role": item["role"],
                        "content": content[:MAX_MESSAGE_LENGTH],
                    })
    messages.append({
        "role": "user",
        "content": (
            "Classify the customer request below. Do not answer it. "
            "Return only the JSON object required by the system instructions.\n"
            f"Customer request: {message}"
        ),
    })
    return messages


def validate_agent_response(content):
    try:
        result = json.loads(content)
    except (TypeError, json.JSONDecodeError) as error:
        raise AgentOutputError("Model output must be a JSON object") from error

    if not isinstance(result, dict) or set(result) != {
        "action", "arguments", "reply"
    }:
        raise AgentOutputError("Model output must contain exactly action, arguments, and reply")
    if not isinstance(result["action"], str) or result["action"] not in SUPPORTED_ACTIONS:
        raise AgentOutputError("Model selected an unsupported action")
    if not isinstance(result["arguments"], dict):
        raise AgentOutputError("Action arguments must be a JSON object")
    if not isinstance(result["reply"], str) or len(result["reply"]) > 1000:
        raise AgentOutputError("Reply must be a string of at most 1000 characters")

    action = result["action"]
    arguments = result["arguments"]
    if (
        action == "availability"
        and "vehicle_category" in arguments
        and "category" not in arguments
    ):
        arguments["category"] = arguments.pop("vehicle_category")
    if action == "availability" and isinstance(arguments.get("category"), str):
        category = arguments["category"].strip().casefold()
        if category in {"suv", "suvs"}:
            arguments["category"] = "suv"
        elif category in {"sedan", "sedans"}:
            arguments["category"] = "sedan"
    if action == "respond":
        if arguments or not result["reply"].strip():
            raise AgentOutputError("Respond action requires a reply and no arguments")
    elif action == "availability":
        allowed = {"city", "category", "pickup_date", "return_date"}
        if set(arguments) - allowed:
            raise AgentOutputError("Availability arguments contain unsupported fields")
        city = arguments.get("city")
        if not isinstance(city, str) or not city.strip() or len(city) > 80:
            raise AgentOutputError("Availability requires a valid city")
        for key in ("category", "pickup_date", "return_date"):
            if key in arguments and (
                not isinstance(arguments[key], str) or len(arguments[key]) > 80
            ):
                raise AgentOutputError(f"{key} must be a string")
        pickup_date = arguments.get("pickup_date")
        return_date = arguments.get("return_date")
        if bool(pickup_date) != bool(return_date):
            raise AgentOutputError("Provide both rental dates, or neither")
        if pickup_date and return_date:
            if not ISO_DATE.fullmatch(pickup_date) or not ISO_DATE.fullmatch(return_date):
                raise AgentOutputError("Dates must use YYYY-MM-DD format")
            try:
                pickup = date.fromisoformat(pickup_date)
                returning = date.fromisoformat(return_date)
            except ValueError as error:
                raise AgentOutputError("Dates must be valid calendar dates") from error
            if returning < pickup:
                raise AgentOutputError("Return date cannot be before pickup date")
    elif action == "memory_read":
        if arguments:
            raise AgentOutputError("Memory read does not accept arguments")
    elif action == "memory_save":
        preferences = arguments.get("preferences")
        if set(arguments) != {"preferences"} or not isinstance(preferences, dict):
            raise AgentOutputError("Memory save requires a preferences object")
        if not preferences or set(preferences) - PREFERENCE_KEYS:
            raise AgentOutputError("Memory save contains unsupported preferences")
        if any(
            not isinstance(value, str) or not value.strip() or len(value) > 80
            for value in preferences.values()
        ):
            raise AgentOutputError("Preference values must be non-empty strings")
    elif action == "memory_forget":
        if set(arguments) - {"preference"}:
            raise AgentOutputError("Memory forget contains unsupported arguments")
        preference = arguments.get("preference")
        if preference is not None and (
            not isinstance(preference, str) or preference not in PREFERENCE_KEYS
        ):
            raise AgentOutputError("Memory forget contains an unsupported preference")

    result["reply"] = result["reply"].strip()
    return result


def _route_action(result, memory, session_id, customer_id):
    action = result["action"]
    arguments = result["arguments"]
    if action == "respond":
        return result["reply"], None

    if action == "availability":
        tool_result = check_car_availability(
            location=arguments["city"],
            fromDate=arguments.get("pickup_date"),
            toDate=arguments.get("return_date"),
            category=arguments.get("category"),
            _session_id=session_id,
            _customer_id=customer_id,
        )
        count = tool_result["availableCars"]
        category = arguments.get("category")
        kind = ""
        if category:
            kind = f" {'SUV' if category == 'suv' else category}"
        car_word = "car" if count == 1 else "cars"
        reply = (
            f"The sample catalogue has {count}{kind} {car_word} marked available "
            f"for {arguments['city']}. {tool_result['note']}"
        )
    elif action == "memory_read":
        saved = {
            key: value for key, value in memory.items()
            if key in PREFERENCE_KEYS and value
        }
        tool_result = saved
        reply = (
            "Your saved preferences are " + ", ".join(
                f"{key.replace('_', ' ')}: {value}"
                for key, value in saved.items()
            ) + "."
            if saved
            else "You don't have any saved rental preferences yet."
        )
    elif action == "memory_save":
        preferences = arguments["preferences"]
        memory.update(preferences)
        tool_result = {"saved": sorted(preferences)}
        reply = "I saved that preference."
    else:
        preference = arguments.get("preference")
        if preference:
            memory.pop(preference, None)
            tool_result = {"forgotten": [preference]}
        else:
            memory.clear()
            tool_result = {"forgotten": "all"}
        reply = "I forgot the requested preference."

    return reply, tool_result


def _guard_action_intent(result, message):
    """Prevent ungrounded tool and preference actions from executing."""
    action = result["action"]
    text = message.casefold()
    arguments = result["arguments"]

    def ask_for_city():
        return {
            "action": "respond",
            "arguments": {},
            "reply": "Which pickup city should I check?",
        }

    if action == "availability":
        city = arguments["city"].casefold()
        if city not in text:
            return ask_for_city()
        category = arguments.get("category")
        if category and category.casefold() not in text:
            arguments.pop("category")
        for date_key in ("pickup_date", "return_date"):
            if date_key in arguments and arguments[date_key] not in message:
                arguments.pop("pickup_date", None)
                arguments.pop("return_date", None)
                break
    elif action == "memory_save":
        if not any(term in text for term in ("remember", "save", "store")):
            return {
                "action": "respond",
                "arguments": {},
                "reply": "Would you like me to save a rental preference?",
            }
        preferences = arguments["preferences"]
        if any(value.casefold() not in text for value in preferences.values()):
            return {
                "action": "respond",
                "arguments": {},
                "reply": "Please tell me the exact preference you want me to save.",
            }
    elif action == "memory_forget":
        if not any(term in text for term in ("forget", "delete", "remove")):
            return {
                "action": "respond",
                "arguments": {},
                "reply": "Would you like me to forget a saved preference?",
            }
        if re.search(r"\b(all|everything)\b", text):
            arguments.clear()
        else:
            preference_terms = {
                "preferred_vehicle": ("vehicle", "car", "suv", "sedan"),
                "preferred_location": ("location", "city"),
                "preferred_time": ("time", "pickup time"),
            }
            requested_preferences = [
                key for key, terms in preference_terms.items()
                if any(term in text for term in terms)
            ]
            if len(requested_preferences) != 1:
                return {
                    "action": "respond",
                    "arguments": {},
                    "reply": "Which saved preference should I forget?",
                }
            arguments["preference"] = requested_preferences[0]
    elif action == "memory_read":
        if any(term in text for term in ("remember", "save", "store")):
            return {
                "action": "respond",
                "arguments": {},
                "reply": "Would you like me to save a rental preference?",
            }
        if not any(term in text for term in ("preference", "saved")):
            return {
                "action": "respond",
                "arguments": {},
                "reply": "Which saved rental preference would you like to check?",
            }
    return result


def process_message(
    message,
    history=None,
    memory=None,
    session_id="SESSION-UNKNOWN",
    customer_id="CUSTOMER-UNKNOWN",
    prompt_version="v2",
    model_call=None,
):
    if not isinstance(message, str) or not message.strip():
        raise ValueError("Message is required")
    if len(message) > MAX_MESSAGE_LENGTH:
        raise ValueError(f"Message must be at most {MAX_MESSAGE_LENGTH} characters")
    memory = memory if memory is not None else {}
    model_call = model_call or generate_json
    model = get_model_name()

    messages = build_messages(message.strip(), history, prompt_version)

    raw_output = model_call(messages, model=model)
    parsed = validate_agent_response(raw_output)

    parsed = _guard_action_intent(parsed, message)
    reply, tool_result = _route_action(parsed, memory, session_id, customer_id)
    requests = (
        [{"action": parsed["action"], "arguments": parsed["arguments"]}]
        if parsed["action"] != "respond"
        else []
    )
    return {
        "reply": reply,
        "requests": requests,
        "prompt_version": prompt_version,
        "prompt_method": "ollama_json_mode",
        "model": model,
        "recovered": False,
        "action": parsed["action"],
        "tool_result": tool_result,
    }
