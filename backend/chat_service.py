import hashlib
import json
import os
import re
from datetime import date
from pathlib import Path
from uuid import uuid4

from backend import nlu
from backend.llm_client import (
    generate_json,
    get_model_name,
)
from backend.logger import (
    ToolUnavailableError,
    log_event,
    logged_tool,
    sanitize_log_text,
    write_log,
)
from backend.reservation import (
    BusinessRuleError,
    cancel_reservation,
    check_car_availability as reservation_availability,
    create_reservation,
    list_reservations,
)
from backend.prompts import (
    FEW_SHOT_MESSAGES,
    PROMPT_VERSIONS,
)


ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
ACTION_TOOL_NAMES = {
    "availability": "checkCarAvailability",
    "reserve": "createReservation",
    "cancel": "cancelReservation",
    "my_reservations": "listReservations",
    "memory_read": "readCustomerMemory",
    "memory_save": "saveCustomerMemory",
    "memory_forget": "forgetCustomerMemory",
}


SUPPORTED_ACTIONS = {
    "respond",
    "availability",
    "reserve",
    "cancel",
    "my_reservations",
    "memory_read",
    "memory_save",
    "memory_forget",
}
PREFERENCE_KEYS = {
    "preferred_car_type",
    "preferred_pickup_location",
    "preferred_rental_duration",
    "preferred_brand",
}
PREFERENCE_LABELS = {
    "preferred_car_type": "preferred vehicle type",
    "preferred_pickup_location": "preferred pickup location",
    "preferred_rental_duration": "preferred rental duration",
    "preferred_brand": "preferred brand",
}
MAX_MESSAGE_LENGTH = 2000
MAX_HISTORY_MESSAGES = 8
PROMPT_TOKEN_BUDGET = 2600
TOKEN_ESTIMATE_BYTES_PER_TOKEN = 3
PROMPT_MESSAGE_OVERHEAD_TOKENS = 8
PROMPT_TEMPLATE_OVERHEAD_TOKENS = 16
ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def load_cars():
    with (DATA_DIR / "cars.json").open("r", encoding="utf-8") as file:
        return json.load(file)


def get_fixture_version():
    configured_version = os.getenv("SERVICEMATE_FIXTURE_VERSION")
    if configured_version:
        return configured_version
    data = (DATA_DIR / "cars.json").read_bytes()
    return hashlib.sha256(data).hexdigest()[:12]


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


@logged_tool("readCustomerMemory")
def read_memory_tool(memory):
    return dict(memory)


def log_agent_event(stage, log_context, **details):
    write_log({
        **log_context,
        "eventType": "AGENT_LIFECYCLE",
        "stage": stage,
        **details,
    })


class AgentOutputError(ValueError):
    """Raised when a model response does not satisfy the agent contract."""


def estimate_prompt_tokens(messages):
    """Conservatively estimate prompt tokens without a local Ollama tokenizer."""
    content_bytes = sum(
        len(item["content"].encode("utf-8"))
        for item in messages
        if isinstance(item, dict) and isinstance(item.get("content"), str)
    )
    message_count = sum(isinstance(item, dict) for item in messages)
    return (
        (content_bytes + TOKEN_ESTIMATE_BYTES_PER_TOKEN - 1)
        // TOKEN_ESTIMATE_BYTES_PER_TOKEN
        + message_count * PROMPT_MESSAGE_OVERHEAD_TOKENS
        + PROMPT_TEMPLATE_OVERHEAD_TOKENS
    )


def _normalized_history(history):
    normalized = []
    for item in history or []:
        if (
            isinstance(item, dict)
            and item.get("role") in {"user", "assistant"}
            and isinstance(item.get("content"), str)
        ):
            content = item["content"].strip()
            if content:
                normalized.append({
                    "role": item["role"],
                    "content": content[:MAX_MESSAGE_LENGTH],
                })
    return normalized


def _build_messages(message, history=None, prompt_version="v2", memory=None):
    if prompt_version not in PROMPT_VERSIONS:
        raise ValueError(f"Unknown prompt version: {prompt_version}")

    messages = [{"role": "system", "content": PROMPT_VERSIONS[prompt_version]}]
    extracted_dates = nlu.extract_entities(message)
    date_facts = {
        key: extracted_dates[key]
        for key in ("pickup_date", "return_date")
        if key in extracted_dates
    }
    if prompt_version == "v1":
        messages.extend(FEW_SHOT_MESSAGES)
    normalized_history = _normalized_history(history)
    selected_history = normalized_history[-MAX_HISTORY_MESSAGES:]

    context_lines = []
    if memory:
        context_lines.append(
            f"Saved rental preferences: {json.dumps(memory, ensure_ascii=True)}"
        )
    if date_facts:
        context_lines.append(
            "Customer-stated dates in canonical form: "
            f"{json.dumps(date_facts, ensure_ascii=True)}"
        )
    user_content = "\n".join(context_lines + [f"Customer request: {message}"])
    current_message = {
        "role": "user",
        "content": user_content,
    }

    def assemble(selected):
        return messages + selected + [current_message]

    selected_messages = assemble(selected_history)
    while (
        estimate_prompt_tokens(selected_messages) > PROMPT_TOKEN_BUDGET
        and selected_history
    ):
        if (
            len(selected_history) > 1
            and selected_history[0]["role"] == "user"
            and selected_history[1]["role"] == "assistant"
        ):
            del selected_history[:2]
        else:
            selected_history.pop(0)
        selected_messages = assemble(selected_history)

    estimated_tokens = estimate_prompt_tokens(selected_messages)
    if estimated_tokens > PROMPT_TOKEN_BUDGET:
        raise AgentOutputError(
            "The required prompt context exceeds the configured budget. "
            "Please shorten the request."
        )

    return selected_messages, {
        "estimatedPromptTokens": estimated_tokens,
        "historyMessagesIncluded": len(selected_history),
        "historyMessagesDropped": len(normalized_history) - len(selected_history),
    }


def build_messages(message, history=None, prompt_version="v2", memory=None):
    return _build_messages(message, history, prompt_version, memory)[0]


def _normalize_vehicle_category(category):
    normalized = category.strip().casefold()
    return {
        "suvs": "suv",
        "sedans": "sedan",
        "hatchbacks": "hatchback",
    }.get(normalized, normalized)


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
    if action == "availability":
        for alias, canonical in (
            ("vehicle_category", "category"),
            ("start_date", "pickup_date"),
            ("end_date", "return_date"),
        ):
            if alias in arguments and canonical not in arguments:
                arguments[canonical] = arguments.pop(alias)
    if action in {"availability", "reserve"} and isinstance(arguments.get("category"), str):
        category = arguments["category"].strip().casefold()
        category_aliases = {
            "suvs": "suv",
            "sedans": "sedan",
            "hatchbacks": "hatchback",
        }
        arguments["category"] = category_aliases.get(category, category)
    if action in {"availability", "reserve"} and isinstance(
        arguments.get("transmission"), str
    ):
        arguments["transmission"] = arguments["transmission"].strip().casefold()
    if action == "respond":
        arguments.clear()
        if not result["reply"].strip() or re.search(
            r"(?:\.{3,}|…)", result["reply"]
        ):
            raise AgentOutputError(
                "Respond action requires a complete reply without ellipses"
            )
    elif action == "availability":
        allowed = {"city", "category", "pickup_date", "return_date"}
        if set(arguments) - allowed:
            raise AgentOutputError("Availability arguments contain unsupported fields")
        city = arguments.get("city")
        if not isinstance(city, str) or not city.strip() or len(city) > 80:
            arguments.pop("city", None)
        else:
            arguments["city"] = city.strip()
        for key in ("category", "pickup_date", "return_date"):
            value = arguments.get(key)
            if key in arguments and (
                not isinstance(value, str) or not value.strip() or len(value) > 80
            ):
                arguments.pop(key)
        if arguments.get("category", "").casefold() not in {
            "suv", "suvs", "sedan", "sedans", "hatchback", "hatchbacks",
        }:
            arguments.pop("category", None)
        for key in ("pickup_date", "return_date"):
            if key in arguments and not ISO_DATE.fullmatch(arguments[key]):
                arguments.pop(key)
        pickup_date = arguments.get("pickup_date")
        return_date = arguments.get("return_date")
        if pickup_date and return_date:
            try:
                pickup = date.fromisoformat(pickup_date)
                returning = date.fromisoformat(return_date)
            except ValueError:
                arguments.pop("pickup_date", None)
                arguments.pop("return_date", None)
            else:
                if returning < pickup:
                    arguments.pop("pickup_date", None)
                    arguments.pop("return_date", None)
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
    elif action in {"reserve", "cancel", "my_reservations"}:
        if action == "my_reservations":
            if arguments:
                raise AgentOutputError("My reservations does not accept arguments")
        elif action == "cancel":
            if set(arguments) - {"reservation_id"}:
                raise AgentOutputError("Cancel arguments contain unsupported fields")
            reservation_id = arguments.get("reservation_id")
            if reservation_id is not None and not nlu.RESERVATION_ID.fullmatch(str(reservation_id)):
                raise AgentOutputError("Reservation ID must look like RES-1001")
        else:
            allowed = {"city", "category", "transmission", "pickup_date", "return_date", "duration_days"}
            if set(arguments) - allowed:
                raise AgentOutputError("Reservation arguments contain unsupported fields")
            for key in ("city", "pickup_date", "return_date"):
                if key in arguments and arguments[key] in ("", None):
                    arguments.pop(key)
                elif key in arguments and (
                    not isinstance(arguments[key], str) or not arguments[key].strip()
                ):
                    raise AgentOutputError(f"{key} must be a non-empty string")
            for key in ("pickup_date", "return_date"):
                if key in arguments and not ISO_DATE.fullmatch(arguments[key]):
                    raise AgentOutputError("Reservation dates must use YYYY-MM-DD format")
            if "pickup_date" in arguments and "return_date" in arguments:
                try:
                    pickup = date.fromisoformat(arguments["pickup_date"])
                    returning = date.fromisoformat(arguments["return_date"])
                except ValueError as error:
                    raise AgentOutputError("Reservation dates must be valid calendar dates") from error
                if returning <= pickup:
                    raise AgentOutputError("Return date must be after pickup date")
            if "category" in arguments and (
                not isinstance(arguments["category"], str)
                or arguments["category"] not in {"suv", "sedan", "hatchback"}
            ):
                arguments.pop("category")
            if "transmission" in arguments and arguments["transmission"] not in {"automatic", "manual"}:
                raise AgentOutputError("Reservation transmission is unsupported")

    result["reply"] = result["reply"].strip()
    return result


def _route_action(result, memory, session_id, customer_id, log_context):
    action = result["action"]
    arguments = result["arguments"]
    tool_context = {
        "_session_id": session_id,
        "_customer_id": customer_id,
        "_trace_id": log_context["traceId"],
        "_run_id": log_context["runId"],
        "_case_id": log_context["caseId"],
        "_prompt_version": log_context["promptVersion"],
        "_variant_id": log_context["variantId"],
        "_program_version": log_context["programVersion"],
        "_fixture_version": log_context["fixtureVersion"],
    }
    if action == "respond":
        return result["reply"], None

    if action == "availability":
        tool_result = check_car_availability(
            location=arguments["city"],
            fromDate=arguments.get("pickup_date"),
            toDate=arguments.get("return_date"),
            category=arguments.get("category"),
            **tool_context,
        )
        count = tool_result["availableCars"]
        category = arguments.get("category")
        kind = ""
        if category:
            kind = f" {'SUV' if category == 'suv' else category}"
        car_word = "car" if count == 1 else "cars"
        reply = (
            f"I found {count}{kind} {car_word} available in {arguments['city']}."
        )
    elif action == "memory_read":
        saved = read_memory_tool(memory, **tool_context)
        log_event(
            "MEMORY_RETRIEVED",
            session_id=session_id,
            customer_id=customer_id,
            payload={"fields": sorted(key for key, value in saved.items() if value)},
        )
        tool_result = saved
        saved = {
            key: value for key, value in saved.items()
            if key in PREFERENCE_KEYS and value
        }
        reply = (
            "Your saved preferences are " + ", ".join(
                f"{PREFERENCE_LABELS[key]}: {value}"
                for key, value in saved.items()
            ) + "."
            if saved
            else "You don't have any saved rental preferences yet."
        )
    elif action == "my_reservations":
        tool_result = list_reservations(
            customer_id,
            **tool_context,
        )
        reservations = tool_result["reservations"]
        if not reservations:
            reply = "You don't have any reservations yet."
        else:
            lines = [
                f"{row['reservationId']} — {row['city']} — {row['fromDate']} to {row['toDate']} — {row['status']}"
                for row in reservations
            ]
            reply = "Here are your reservations:\n" + "\n".join(lines)
    elif action == "cancel":
        reservation_id = arguments.get("reservation_id")
        if not reservation_id:
            return "Please share the reservation ID (for example, RES-1001).", None
        try:
            tool_result = cancel_reservation(
                customer_id,
                reservation_id,
                **tool_context,
            )
        except BusinessRuleError as error:
            return str(error), {"status": "FAILED", "reservationId": reservation_id}
        reply = f"Reservation {reservation_id} was cancelled."
    elif action == "reserve":
        city = arguments.get("city")
        pickup = arguments.get("pickup_date")
        returning = arguments.get("return_date")
        if not all((city, pickup, returning)):
            return (
                "I need the pickup city, pickup date, and return date to make a reservation.",
                None,
            )
        available = reservation_availability(
            city,
            pickup,
            returning,
            category=arguments.get("category"),
            transmission=arguments.get("transmission"),
            today=date.today(),
            **tool_context,
        )
        cars = available["cars"]
        if not cars:
            return (
                f"No cars are available in {city} from {pickup} to {returning}. "
                "Try different dates or a nearby available city.",
                available,
            )
        car = cars[0]
        tool_result = create_reservation(
            customer_id,
            car["id"],
            pickup,
            returning,
            today=date.today(),
            **tool_context,
        )
        reply = (
            f"Reservation confirmed: {tool_result['reservationId']}. "
            f"{car['name']} at {car['daily_rate']} per day, "
            f"for {pickup} to {returning}. Total: {tool_result['totalPrice']}."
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


def _request_model_response(
    messages,
    model_call,
    model,
    log_context=None,
    allow_repair=False,
):
    def request(prompt, correction=False):
        if model_call is generate_json:
            if correction:
                return model_call(
                    prompt,
                    model=model,
                    log_context=log_context,
                    num_predict=256,
                )
            return model_call(prompt, model=model, log_context=log_context)
        return model_call(prompt, model=model)

    raw_output = request(messages)
    try:
        return raw_output, validate_agent_response(raw_output), False
    except AgentOutputError as first_error:
        if not allow_repair:
            raise
        first_error_message = str(first_error)

    repair_messages = [
        *messages,
        {
            "role": "assistant",
            "content": str(raw_output)[:2000],
        },
        {
            "role": "user",
            "content": (
                "The previous JSON response was invalid: "
                f"{first_error_message}. Correct it and return only the required JSON. "
                "If action is respond, arguments must be {} and reply must be "
                "a complete useful sentence, never empty or an ellipsis. "
                "If details are missing, ask for them. Do not claim an action "
                "was completed unless a tool result confirms it."
            ),
        },
    ]
    repaired_output = request(repair_messages, correction=True)
    try:
        return repaired_output, validate_agent_response(repaired_output), True
    except AgentOutputError as repair_error:
        raise AgentOutputError(
            "Model response remained invalid after one correction attempt: "
            f"{repair_error}"
        ) from repair_error


def _generate_tool_reply(
    message,
    action,
    tool_result,
    model_call,
    model,
    log_context,
):
    messages = [
        {
            "role": "system",
            "content": (
                "You are ServiceMate, a friendly car-rental service agent. "
                "Write a polished, warm reply in 2 or 3 short, complete sentences "
                "using only the supplied context. For availability, summarize the "
                "number and relevant vehicle types, mention any limitation in the "
                "result, and end with one useful next question. For clarification, "
                "acknowledge the request, preserve known details, and ask only for "
                "the missing information; offer rental duration as an alternative "
                "when dates are needed. Do not output fragments, labels, or ellipses. "
                "Never claim success unless the result confirms it. Return only a "
                "JSON object with action='respond', arguments={}, and your reply."
            ),
        },
        {
            "role": "user",
            "content": json.dumps(
                {
                    "customer_message": message,
                    "completed_action": action,
                    "tool_result": tool_result,
                },
                ensure_ascii=True,
            ),
        },
    ]
    _, response, repaired = _request_model_response(
        messages,
        model_call,
        model,
        log_context=log_context,
        allow_repair=model_call is generate_json,
    )
    if repaired:
        log_agent_event(
            "tool_reply_repaired",
            log_context,
            action=action,
        )
    if response["action"] != "respond" or response["arguments"]:
        raise AgentOutputError("Tool response generation must return a respond action")
    return response["reply"]


def _confirmed_saved_pickup_city(message, history, memory):
    if not isinstance(memory, dict):
        return None
    city = memory.get("preferred_pickup_location")
    if not isinstance(city, str) or not city.strip():
        return None

    confirmation_prompt_index = None
    for index, item in enumerate(history or []):
        if not isinstance(item, dict) or item.get("role") != "assistant":
            continue
        content = item.get("content")
        if (
            isinstance(content, str)
            and city.casefold() in content.casefold()
            and "?" in content
            and re.search(r"\buse\b", content, re.IGNORECASE)
        ):
            confirmation_prompt_index = index

    if confirmation_prompt_index is None:
        return None

    for item in (history or [])[confirmation_prompt_index + 1:]:
        if isinstance(item, dict) and item.get("role") == "user":
            content = item.get("content")
            return city if isinstance(content, str) and _is_affirmative_confirmation(content) else None
    return city if _is_affirmative_confirmation(message) else None


def _guard_action_intent(result, message, history=None, memory=None):
    """Prevent ungrounded tool and preference actions from executing."""
    action = result["action"]
    text = message.casefold()
    arguments = result["arguments"]
    stated_preferences = nlu.extract_preferences(message)
    if (
        action != "memory_save"
        and nlu.classify_intent(message) == "memory_save"
        and stated_preferences
    ):
        result = {
            "action": "memory_save",
            "arguments": {"preferences": stated_preferences},
            "reply": "",
        }
        action = result["action"]
        arguments = result["arguments"]
    remembered_city = (
        memory.get("preferred_pickup_location")
        if isinstance(memory, dict)
        else None
    )
    confirmed_saved_city = _confirmed_saved_pickup_city(
        message,
        history,
        memory,
    )

    def ask_for_city():
        return {
            "action": "respond",
            "arguments": {},
            "reply": "Which pickup city should I check?",
        }

    if action == "availability":
        prior_user_messages = [
            item.get("content", "")
            for item in (history or [])
            if (
                isinstance(item, dict)
                and item.get("role") == "user"
                and isinstance(item.get("content"), str)
            )
        ]
        customer_context = " ".join([*prior_user_messages, message])
        stated_entities = nlu.extract_entities(customer_context)
        stated_city = nlu.find_city(customer_context) or confirmed_saved_city
        if not stated_city:
            request_details = []
            category = stated_entities.get("category") or arguments.get("category")
            pickup_date = stated_entities.get("pickup_date")
            if category:
                request_details.append(f"a {category.upper()}")
            if pickup_date:
                request_details.append(f"for {pickup_date}")
            requested_car = " ".join(request_details)
            if isinstance(remembered_city, str) and remembered_city.strip():
                guidance = (
                    f"I have {remembered_city} saved as your preferred pickup city. "
                    "Would you like me to use it?"
                )
            else:
                guidance = (
                    f"I can check {requested_car}. Which pickup city should I use?"
                    if requested_car
                    else ask_for_city()["reply"]
                )
            if pickup_date and not stated_entities.get("return_date"):
                guidance += " What return date or rental duration do you need?"
            return {"action": "respond", "arguments": {}, "reply": guidance}
        arguments["city"] = stated_city
        if stated_entities.get("category"):
            arguments["category"] = stated_entities["category"]
        else:
            arguments.pop("category", None)
        for date_key in ("pickup_date", "return_date"):
            grounded_date = stated_entities.get(date_key)
            if grounded_date:
                arguments[date_key] = grounded_date
            else:
                arguments.pop(date_key, None)
        if bool(arguments.get("pickup_date")) != bool(arguments.get("return_date")):
            missing = "return date or rental duration" if arguments.get("pickup_date") else "pickup date"
            return {
                "action": "respond",
                "arguments": {},
                "reply": f"What {missing} should I use?",
            }
    elif action == "memory_save":
        preferences = arguments["preferences"]
        ungrounded_preference = any(
            (
                nlu.find_city(message) != value
                if field == "preferred_pickup_location"
                else value.casefold() not in text
            )
            for field, value in preferences.items()
        )
        if ungrounded_preference:
            return {
                "action": "respond",
                "arguments": {},
                "reply": "Please tell me the exact preference you want me to save.",
            }
        if _explicitly_refuses_memory_consent(text):
            return {
                "action": "respond",
                "arguments": {},
                "reply": "Understood. I won't save that preference.",
            }
        explicit_consent = _has_explicit_memory_consent(text)
        if not explicit_consent:
            preference_summary = " and ".join(
                f"{PREFERENCE_LABELS[field]} ({value})"
                for field, value in preferences.items()
            )
            return {
                "action": "respond",
                "arguments": {},
                "reply": (
                    f"I can save {preference_summary} for future chats. "
                    "Would you like me to save it?"
                ),
                "pending_memory": dict(preferences),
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
                "preferred_car_type": ("vehicle", "car", "suv", "sedan"),
                "preferred_pickup_location": ("location", "city", "pickup"),
                "preferred_rental_duration": ("duration", "days", "weeks"),
                "preferred_brand": ("brand", "make"),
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
        if not any(term in text for term in ("preference", "saved", "remember")):
            return {
                "action": "respond",
                "arguments": {},
                "reply": "Which saved rental preference would you like to check?",
            }
    elif action == "respond" and nlu.classify_intent(message) == "reserve":
        prior_user_messages = [
            item.get("content", "")
            for item in (history or [])
            if (
                isinstance(item, dict)
                and item.get("role") == "user"
                and isinstance(item.get("content"), str)
            )
        ]
        customer_context = " ".join([*prior_user_messages, message])
        stated_city = nlu.find_city(customer_context) or confirmed_saved_city
        if not stated_city and isinstance(remembered_city, str) and remembered_city.strip():
            guidance = (
                f"I have {remembered_city} saved as your preferred pickup city. "
                "Would you like me to use it?"
            )
            stated_details = nlu.extract_entities(customer_context)
            missing = []
            if not stated_details.get("pickup_date"):
                missing.append("pickup date")
            if not stated_details.get("return_date"):
                missing.append("return date or rental duration")
            if missing:
                guidance += " I also need " + " and ".join(missing) + "."
            return {"action": "respond", "arguments": {}, "reply": guidance}
        if stated_city:
            stated_details = nlu.extract_entities(customer_context)
            missing = []
            if not stated_details.get("pickup_date"):
                missing.append("pickup date")
            if not stated_details.get("return_date"):
                missing.append("return date or rental duration")
            if missing:
                return {
                    "action": "respond",
                    "arguments": {},
                    "reply": (
                        f"I'll use {stated_city}. Please provide "
                        + " and ".join(missing)
                        + "."
                    ),
                }
    elif action == "reserve":
        prior_user_messages = [
            item.get("content", "")
            for item in (history or [])
            if (
                isinstance(item, dict)
                and item.get("role") == "user"
                and isinstance(item.get("content"), str)
            )
        ]
        customer_context = " ".join([*prior_user_messages, message])
        stated_city = nlu.find_city(customer_context) or confirmed_saved_city
        stated_details = nlu.extract_entities(customer_context)
        if stated_city:
            arguments["city"] = stated_city
        else:
            arguments.pop("city", None)
        for key in ("pickup_date", "return_date", "category", "transmission"):
            if key in stated_details:
                arguments[key] = stated_details[key]
            else:
                arguments.pop(key, None)
        missing = []
        if not stated_city:
            missing.append("pickup city")
        if not stated_details.get("pickup_date"):
            missing.append("pickup date")
        if not stated_details.get("return_date"):
            missing.append("return date or rental duration")
        if missing:
            if (
                "pickup city" in missing
                and isinstance(remembered_city, str)
                and remembered_city.strip()
            ):
                remaining = [item for item in missing if item != "pickup city"]
                guidance = (
                    f"I have {remembered_city} saved as your preferred pickup city. "
                    "Would you like me to use it?"
                )
                if remaining:
                    guidance += " I also need " + " and ".join(remaining) + "."
                return {
                    "action": "respond",
                    "arguments": {},
                    "reply": guidance,
                }
            requested_vehicle = stated_details.get("category", "car").upper()
            date_context = (
                f" for {stated_details['pickup_date']}"
                if stated_details.get("pickup_date")
                else ""
            )
            return {
                "action": "respond",
                "arguments": {},
                "reply": (
                    f"To reserve a {requested_vehicle}{date_context}, please provide "
                    + " and ".join(missing)
                    + "."
                ),
            }
    return result


def _has_explicit_memory_consent(text):
    if _explicitly_refuses_memory_consent(text):
        return False
    if re.search(r"\b(?:may|can|should|would)\s+i\s+(?:remember|save|store)\b", text):
        return False
    return bool(re.search(r"\b(?:remember|save|store|keep)\b", text))


def _explicitly_refuses_memory_consent(text):
    return bool(re.search(
        r"\b(?:don't|do not|never|not)\s+(?:remember|save|store)\b",
        text,
    ))


def _is_affirmative_confirmation(message):
    text = message.casefold()
    if _explicitly_refuses_memory_consent(text):
        return False
    return bool(re.match(
        r"^\s*(?:yes|yeah|yep|sure|okay|ok|please do|go ahead)\b",
        message,
        flags=re.IGNORECASE,
    ))


def _is_negative_confirmation(message):
    return bool(re.match(
        r"^\s*(?:no|nope|not now|don't|do not|never mind)\b",
        message,
        flags=re.IGNORECASE,
    ))


def _validate_pending_memory(pending_memory):
    if not isinstance(pending_memory, dict) or not pending_memory:
        raise ValueError("Pending memory must contain a preference mapping")
    if set(pending_memory) - PREFERENCE_KEYS:
        raise ValueError("Pending memory contains unsupported preference fields")
    if any(
        not isinstance(value, str) or not value.strip() or len(value) > 80
        for value in pending_memory.values()
    ):
        raise ValueError("Pending memory values must be non-empty strings")
    return dict(pending_memory)


def process_message(
    message,
    history=None,
    memory=None,
    session_id="SESSION-UNKNOWN",
    customer_id="CUSTOMER-UNKNOWN",
    prompt_version="v2",
    model_call=None,
    run_id=None,
    case_id=None,
    variant_id=None,
    trace_id=None,
    program_version=None,
    pending_memory=None,
):
    if not isinstance(message, str) or not message.strip():
        log_event(
            "USER_MESSAGE",
            session_id=session_id,
            customer_id=customer_id,
            payload={"messageCharacters": 0},
        )
        log_event(
            "TASK_FAILED",
            session_id=session_id,
            customer_id=customer_id,
            payload={"stage": "input_validation", "reason": "empty_message"},
        )
        raise ValueError("Message is required")
    if len(message) > MAX_MESSAGE_LENGTH:
        log_event(
            "USER_MESSAGE",
            session_id=session_id,
            customer_id=customer_id,
            payload={"messageCharacters": len(message)},
        )
        log_event(
            "TASK_FAILED",
            session_id=session_id,
            customer_id=customer_id,
            payload={"stage": "input_validation", "reason": "message_too_long"},
        )
        raise ValueError(f"Message must be at most {MAX_MESSAGE_LENGTH} characters")
    memory = memory if memory is not None else {}
    if pending_memory is not None:
        try:
            pending_memory = _validate_pending_memory(pending_memory)
        except ValueError as error:
            log_event(
                "TASK_FAILED",
                session_id=session_id,
                customer_id=customer_id,
                payload={
                    "stage": "pending_memory_validation",
                    "errorType": type(error).__name__,
                },
            )
            raise
    use_default_model = model_call is None or model_call is generate_json
    model_call = model_call or generate_json
    model = get_model_name()
    run_id = run_id or os.getenv("SERVICEMATE_RUN_ID") or session_id
    case_id = case_id or os.getenv("SERVICEMATE_CASE_ID") or "interactive"
    variant_id = variant_id or os.getenv("SERVICEMATE_VARIANT_ID") or "unassigned"
    program_version = (
        program_version
        or os.getenv("SERVICEMATE_PROGRAM_VERSION")
        or "working-tree"
    )
    fixture_version = get_fixture_version()
    trace_id = trace_id or str(uuid4())
    log_context = {
        "sessionId": session_id,
        "runId": run_id,
        "caseId": case_id,
        "variantId": variant_id,
        "programVersion": program_version,
        "fixtureVersion": fixture_version,
        "inputReference": case_id,
        "model": model,
        "traceId": trace_id,
        "promptVersion": prompt_version,
    }
    log_event(
        "USER_MESSAGE",
        session_id=session_id,
        customer_id=customer_id,
        payload={
            "messageCharacters": len(message.strip()),
            "userRequest": sanitize_log_text(
                message.strip(),
                sensitive_values=(customer_id,),
                redact_dates=False,
            ),
            "userRequestTruncated": len(message.strip()) > 1000,
            "traceId": trace_id,
            "caseId": case_id,
        },
    )
    log_agent_event(
        "request_received",
        log_context,
        messageCharacters=len(message.strip()),
    )

    pending_memory_result = None
    confirmed_pending_memory = False
    response_is_model_generated = False
    if pending_memory and _is_affirmative_confirmation(message):
        parsed = {
            "action": "memory_save",
            "arguments": {"preferences": dict(pending_memory)},
            "reply": "",
        }
        log_event(
            "CONFIRMATION_CONFIRMED",
            session_id=session_id,
            customer_id=customer_id,
            payload={"purpose": "preference_memory", "traceId": trace_id},
        )
        confirmed_pending_memory = True
    elif pending_memory and _is_negative_confirmation(message):
        parsed = {
            "action": "respond",
            "arguments": {},
            "reply": "Okay, I won't save that preference.",
        }
        log_event(
            "CONFIRMATION_DECLINED",
            session_id=session_id,
            customer_id=customer_id,
            payload={"purpose": "preference_memory", "traceId": trace_id},
        )
    else:
        try:
            messages, prompt_metrics = _build_messages(
                message.strip(),
                history,
                prompt_version,
                memory=memory,
            )
        except AgentOutputError as error:
            log_agent_event(
                "prompt_budget_exceeded",
                log_context,
                errorType=type(error).__name__,
            )
            log_event(
                "TASK_FAILED",
                session_id=session_id,
                customer_id=customer_id,
                payload={"stage": "prompt_budget", "errorType": type(error).__name__},
            )
            raise
        log_context.update(prompt_metrics)
        try:
            raw_output, parsed, repaired = _request_model_response(
                messages,
                model_call,
                model,
                log_context=log_context if use_default_model else None,
                allow_repair=use_default_model,
            )
        except AgentOutputError as error:
            write_log({
                **log_context,
                "eventType": "MODEL_OUTPUT_VALIDATION",
                "status": "FAILED",
                "errorType": type(error).__name__,
                "validationReason": str(error)[:200],
            })
            log_agent_event(
                "model_output_rejected",
                log_context,
                errorType=type(error).__name__,
                validationReason=str(error)[:200],
            )
            log_event(
                "TASK_FAILED",
                session_id=session_id,
                customer_id=customer_id,
                payload={
                    "stage": "model_output_validation",
                    "errorType": type(error).__name__,
                    "validationReason": str(error)[:200],
                },
            )
            raise
        except Exception as error:
            log_agent_event(
                "model_call_failed",
                log_context,
                errorType=type(error).__name__,
            )
            log_event(
                "TASK_FAILED",
                session_id=session_id,
                customer_id=customer_id,
                payload={"stage": "model_call", "errorType": type(error).__name__},
            )
            raise
        if repaired:
            log_agent_event(
                "model_output_repaired",
                log_context,
                action=parsed["action"],
            )
        write_log({
            **log_context,
            "eventType": "MODEL_OUTPUT_VALIDATION",
            "status": "SUCCESS",
            "action": parsed["action"],
            "outputCharacters": len(raw_output),
        })
        log_agent_event(
            "model_output_validated",
            log_context,
            action=parsed["action"],
        )
        response_is_model_generated = True

    original_action = parsed["action"]
    original_reply = parsed["reply"]
    original_arguments = dict(parsed["arguments"])
    if not confirmed_pending_memory:
        parsed = _guard_action_intent(parsed, message, history, memory)
    if (
        parsed["action"] != original_action
        or parsed["reply"] != original_reply
        or parsed["arguments"] != original_arguments
    ):
        response_is_model_generated = False
    pending_memory_result = parsed.pop("pending_memory", None)
    if pending_memory_result:
        log_event(
            "CONFIRMATION_REQUESTED",
            session_id=session_id,
            customer_id=customer_id,
            payload={
                "purpose": "preference_memory",
                "fields": sorted(pending_memory_result),
                "traceId": trace_id,
            },
        )
    log_event(
        "INTENT_DETECTED",
        session_id=session_id,
        customer_id=customer_id,
        payload={"action": parsed["action"], "traceId": trace_id},
    )
    if parsed["action"] != "respond":
        log_agent_event(
            "tool_started",
            log_context,
            toolName=ACTION_TOOL_NAMES[parsed["action"]],
        )
    tool_failed = False
    try:
        reply, tool_result = _route_action(
            parsed, memory, session_id, customer_id, log_context
        )
    except ToolUnavailableError:
        tool_failed = True
        reply = "That service is temporarily unavailable. Please try again later."
        tool_result = {"status": "FAILED"}
        log_event(
            "TASK_FAILED",
            session_id=session_id,
            customer_id=customer_id,
            payload={
                "stage": "tool_call",
                "toolName": ACTION_TOOL_NAMES[parsed["action"]],
                "traceId": trace_id,
            },
        )
    except Exception as error:
        if parsed["action"] != "respond":
            log_agent_event(
                "tool_failed",
                log_context,
                toolName=ACTION_TOOL_NAMES[parsed["action"]],
                errorType=type(error).__name__,
            )
        log_event(
            "TASK_FAILED",
            session_id=session_id,
            customer_id=customer_id,
            payload={"stage": "tool_call", "errorType": type(error).__name__},
        )
        raise
    if use_default_model and (
        parsed["action"] != "respond" or not response_is_model_generated
    ):
        reply = _generate_tool_reply(
            message,
            parsed["action"] if parsed["action"] != "respond" else "clarification",
            tool_result if parsed["action"] != "respond" else {"guidance": reply},
            model_call,
            model,
            log_context,
        )
    if parsed["action"] != "respond" and not tool_failed:
        log_agent_event(
            "tool_completed",
            log_context,
            toolName=ACTION_TOOL_NAMES[parsed["action"]],
        )
    requests = (
        [{"action": parsed["action"], "arguments": parsed["arguments"]}]
        if parsed["action"] != "respond"
        else []
    )
    log_agent_event(
        "response_sent",
        log_context,
        action=parsed["action"],
    )
    task_status = "FAILED" if tool_failed else "SUCCESS"
    return {
        "reply": reply,
        "requests": requests,
        "prompt_version": prompt_version,
        "prompt_method": "ollama_json_mode",
        "model": model,
        "recovered": False,
        "action": parsed["action"],
        "tool_result": tool_result,
        "pending_memory": pending_memory_result,
        "status": task_status,
        "session_id": session_id,
        "run_id": run_id,
        "case_id": case_id,
        "variant_id": variant_id,
        "program_version": program_version,
        "fixture_version": fixture_version,
        "trace_id": trace_id,
    }
