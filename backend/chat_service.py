import hashlib
import json
import os
import re
from datetime import date
from pathlib import Path
from uuid import uuid4

from backend.llm_client import (
    generate_json,
    get_model_name,
)
from backend.logger import (
    ToolUnavailableError,
    log_event,
    logged_tool,
    write_log,
)
from backend.prompts import (
    FEW_SHOT_MESSAGES,
    PROMPT_VERSIONS,
    SYSTEM_PROMPT,
)


ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
ACTION_TOOL_NAMES = {
    "availability": "checkCarAvailability",
    "memory_read": "readCustomerMemory",
    "memory_save": "saveCustomerMemory",
    "memory_forget": "forgetCustomerMemory",
}


SUPPORTED_ACTIONS = {
    "respond",
    "availability",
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
ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
GREETING_MESSAGES = {
    "hi",
    "hello",
    "hey",
    "hiya",
    "hi servicemate",
    "hello servicemate",
    "hey servicemate",
    "good morning",
    "good afternoon",
    "good evening",
}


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
            f"The sample catalogue has {count}{kind} {car_word} marked available "
            f"for {arguments['city']}. {tool_result['note']}"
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
        preferences = arguments["preferences"]
        if any(value.casefold() not in text for value in preferences.values()):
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


def _is_greeting(message):
    normalized = re.sub(r"[!.,?]+$", "", message.casefold().strip())
    return normalized in GREETING_MESSAGES


def _is_pickup_city_reply(message, history):
    last_assistant_message = next(
        (
            item.get("content", "")
            for item in reversed(history or [])
            if isinstance(item, dict)
            and item.get("role") == "assistant"
            and isinstance(item.get("content"), str)
        ),
        "",
    )
    if not re.search(
        r"\b(?:pickup|pick-up)\s+(?:city|location)\b|\bwhich city\b",
        last_assistant_message,
        re.IGNORECASE,
    ):
        return False

    location = message.strip().strip(" \t\r\n.,!?")
    words = location.casefold().split()
    blocked_words = {
        "book", "booking", "reserve", "reservation", "cancel", "cancellation",
        "car", "cars", "suv", "suvs", "sedan", "sedans", "today", "tomorrow",
        "date", "dates", "yes", "no", "please", "thanks",
    }
    return (
        0 < len(location) <= 80
        and 1 <= len(words) <= 5
        and not blocked_words.intersection(words)
        and re.fullmatch(r"[\w][\w .'-]*", location) is not None
    )


def _unsupported_booking_reply(message):
    text = message.casefold()
    if re.search(r"\b(?:remember|save|store|forget|delete|prefer|usually|always)\b", text):
        return None
    if not re.search(
        r"\b(?:book(?:ing)?|reserve|reservation|cancel(?:led|ing|lation)?s?)\b",
        text,
    ):
        return None
    if re.search(
        r"\b(?:check\s+(?:car\s+)?availability|available\s+cars|find\s+"
        r"(?:me\s+)?(?:an?\s+)?(?:available\s+)?cars?)\b",
        text,
    ):
        return None
    if re.search(r"\b(?:cancel|cancellation)\b", text):
        return (
            "Cancellations aren't supported in this demo yet. "
            "I can still check the sample catalogue for available cars."
        )
    return (
        "Bookings aren't supported in this demo yet. "
        "I can check the sample catalogue if you share a pickup city."
    )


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
    elif not pending_memory and _is_greeting(message):
        parsed = {
            "action": "respond",
            "arguments": {},
            "reply": (
                "Hi! I'm ServiceMate. What pickup city and rental dates "
                "would you like me to check?"
            ),
        }
        log_agent_event("greeting_shortcut", log_context)
    elif not pending_memory and _is_pickup_city_reply(message, history):
        parsed = {
            "action": "availability",
            "arguments": {"city": message.strip().strip(" \t\r\n.,!?")},
            "reply": "",
        }
        log_agent_event("pickup_city_shortcut", log_context)
    elif not pending_memory and _unsupported_booking_reply(message):
        parsed = {
            "action": "respond",
            "arguments": {},
            "reply": _unsupported_booking_reply(message),
        }
        log_agent_event("unsupported_booking_shortcut", log_context)
    else:
        messages = build_messages(message.strip(), history, prompt_version)
        try:
            if use_default_model:
                raw_output = model_call(messages, model=model, log_context=log_context)
            else:
                raw_output = model_call(messages, model=model)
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
        try:
            parsed = validate_agent_response(raw_output)
        except AgentOutputError as error:
            write_log({
                **log_context,
                "eventType": "MODEL_OUTPUT_VALIDATION",
                "status": "FAILED",
                "errorType": type(error).__name__,
                "outputCharacters": len(raw_output) if isinstance(raw_output, str) else None,
            })
            log_agent_event(
                "model_output_rejected",
                log_context,
                errorType=type(error).__name__,
            )
            log_event(
                "TASK_FAILED",
                session_id=session_id,
                customer_id=customer_id,
                payload={
                    "stage": "model_output_validation",
                    "errorType": type(error).__name__,
                },
            )
            raise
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

    if not confirmed_pending_memory:
        parsed = _guard_action_intent(parsed, message)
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
    if (
        parsed["action"] == "respond"
        and re.search(r"\b(?:book|booking|reserve|reservation)\b", message, re.I)
        and memory.get("preferred_car_type")
    ):
        vehicle = memory["preferred_car_type"]
        parsed["reply"] = (
            f"I found your preferred vehicle is {vehicle}. "
            "Booking is not supported in this demo yet, but I can check "
            "availability if you'd like."
        )
        log_event(
            "MEMORY_RETRIEVED",
            session_id=session_id,
            customer_id=customer_id,
            payload={"fields": ["preferred_car_type"], "reason": "booking_context"},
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
