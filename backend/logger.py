import atexit
import hashlib
import inspect
import json
import logging
import os
import random
import re
import threading
import time
from collections import deque
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5


PROJECT_ROOT = Path(__file__).resolve().parent.parent
LOG_FILE = Path(
    os.getenv("SERVICEMATE_LOG_PATH", str(PROJECT_ROOT / "logs" / "execution.jsonl"))
)
RUN_ID = str(uuid4())
_CUSTOMER_ID_SALT = os.getenv("SERVICEMATE_LOG_ID_SALT", RUN_ID)
_MAX_TOOL_ATTEMPTS = 3
_CIRCUIT_BREAKER_THRESHOLD = 3
_RETRY_BASE_DELAY_SECONDS = 0.05
try:
    BACKEND_FAILURE_RATE = float(os.getenv("SERVICEMATE_BACKEND_FAILURE_RATE", "0"))
except ValueError as error:
    raise ValueError("SERVICEMATE_BACKEND_FAILURE_RATE must be between 0 and 1") from error
if not 0 <= BACKEND_FAILURE_RATE <= 1:
    raise ValueError("SERVICEMATE_BACKEND_FAILURE_RATE must be between 0 and 1")
_VALID_BACKEND_FAILURE_STAGES = {
    "before_tool",
    "after_reservation_commit",
}


def _configured_backend_failure_script():
    stages = deque(
        stage.strip()
        for stage in os.getenv("SERVICEMATE_BACKEND_FAILURE_SCRIPT", "").split(",")
        if stage.strip()
    )
    invalid_stages = set(stages) - _VALID_BACKEND_FAILURE_STAGES
    if invalid_stages:
        choices = ", ".join(sorted(_VALID_BACKEND_FAILURE_STAGES))
        invalid = ", ".join(sorted(invalid_stages))
        raise ValueError(
            f"Unsupported backend failure stage(s): {invalid}. Choose from: {choices}."
        )
    return stages


_BACKEND_FAILURE_SCRIPT_LOCK = threading.Lock()
_BACKEND_FAILURE_SCRIPT = _configured_backend_failure_script()

SENSITIVE_FIELDS = {
    "customer_id",
    "customerid",
    "location",
    "city",
    "fromdate",
    "todate",
    "pickup_date",
    "return_date",
    "preferences",
    "memory",
    "preferred_car_type",
    "preferred_pickup_location",
    "preferred_rental_duration",
    "preferred_brand",
    "last_booking_date",
    "preferred_vehicle",
    "preferred_location",
    "preferred_time",
    "message",
    "prompt",
    "content",
    "car_id",
    "reservation_id",
}
EMAIL_PATTERN = re.compile(r"\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b")
PHONE_PATTERN = re.compile(r"(?<!\w)(?:\+?\d[\d\s().-]{7,}\d)(?!\w)")
DATE_PATTERN = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_TOOL_FAILURES: Dict[str, int] = {}
_OPEN_CIRCUITS = set()
_TOOL_STATE_LOCK = threading.Lock()
_LOG_FILE_LOCK = threading.Lock()
_APPLICATION_LIFECYCLE_REGISTERED = False


class ToolUnavailableError(RuntimeError):
    """Raised when a tool exhausts its retries or its circuit is open."""


class SimulatedBackendFailure(RuntimeError):
    """A deliberately injected transient tool failure for assignment testing."""


def inject_backend_failure(stage: str) -> None:
    if stage not in _VALID_BACKEND_FAILURE_STAGES:
        raise ValueError(f"Unsupported backend failure stage: {stage}")

    with _BACKEND_FAILURE_SCRIPT_LOCK:
        scripted_failure = (
            bool(_BACKEND_FAILURE_SCRIPT)
            and _BACKEND_FAILURE_SCRIPT[0] == stage
        )
        if scripted_failure:
            _BACKEND_FAILURE_SCRIPT.popleft()

    if scripted_failure:
        raise SimulatedBackendFailure(
            f"scripted transient backend failure at {stage}"
        )
    if stage == "before_tool" and random.random() < BACKEND_FAILURE_RATE:
        raise SimulatedBackendFailure("simulated transient backend failure")


def _utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace(
        "+00:00", "Z"
    )


def _canonical_uuid(value: Optional[str]) -> str:
    if value:
        try:
            return str(UUID(str(value)))
        except (ValueError, TypeError, AttributeError):
            return str(uuid5(NAMESPACE_URL, str(value)))
    return str(uuid4())


def _customer_pseudonym(customer_id: Optional[str]) -> str:
    if not customer_id:
        return "unknown"
    digest = hashlib.sha256(
        f"{_CUSTOMER_ID_SALT}:{customer_id}".encode("utf-8")
    ).hexdigest()
    return f"customer-{digest[:16]}"


def _append_record(
    event_type: str,
    session_id: Optional[str],
    customer_id: Optional[str],
    payload: Dict[str, Any],
    legacy_fields: Optional[Dict[str, Any]] = None,
) -> None:
    timestamp = _utc_timestamp()
    normalized_session = _canonical_uuid(session_id)
    safe_payload = _sanitize_input(payload, "payload")
    record = {
        "timestamp": timestamp,
        "eventId": str(uuid4()),
        "run_id": RUN_ID,
        "session_id": normalized_session,
        "customer_id": _customer_pseudonym(customer_id),
        "event_type": event_type,
        "payload": safe_payload,
    }
    if legacy_fields:
        record.update(_sanitize_input(legacy_fields, "event"))
    record.update({
        "timestamp": timestamp,
        "run_id": RUN_ID,
        "session_id": normalized_session,
        "customer_id": _customer_pseudonym(customer_id),
        "event_type": event_type,
        "eventType": event_type,
        "eventId": record["eventId"],
        "sessionId": str(session_id) if session_id else normalized_session,
        "runId": (
            str(legacy_fields["runId"])
            if legacy_fields and legacy_fields.get("runId")
            else RUN_ID
        ),
        "customerId": _customer_pseudonym(customer_id),
        "payload": safe_payload,
    })
    try:
        serialized = json.dumps(record, ensure_ascii=False, default=str) + "\n"
        with _LOG_FILE_LOCK:
            LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
            with LOG_FILE.open("a", encoding="utf-8") as file:
                file.write(serialized)
    except OSError:
        logging.exception("Unable to write ServiceMate log")


def log_event(
    event_type: str,
    session_id: Optional[str] = None,
    customer_id: Optional[str] = None,
    payload: Optional[Dict[str, Any]] = None,
) -> None:
    if not isinstance(event_type, str) or not event_type.strip():
        raise ValueError("event_type must be a non-empty string")
    if payload is not None and not isinstance(payload, dict):
        raise ValueError("payload must be a mapping")
    _append_record(
        event_type.strip(),
        session_id,
        customer_id,
        payload or {},
        legacy_fields=payload,
    )


def write_log(event: Dict[str, Any]) -> None:
    if not isinstance(event, dict):
        raise ValueError("A log event must be a mapping")
    event_type = event.get("eventType") or event.get("event_type") or "UNKNOWN"
    if not isinstance(event_type, str) or not event_type.strip():
        raise ValueError("eventType must be a non-empty string")
    payload = dict(event)
    session_id = payload.pop("sessionId", None) or payload.pop("session_id", None)
    customer_id = payload.pop("customerId", None) or payload.pop("customer_id", None)
    payload.pop("runId", None)
    payload.pop("run_id", None)
    payload.pop("timestamp", None)
    payload.pop("eventId", None)
    payload.pop("eventType", None)
    payload.pop("event_type", None)
    _append_record(
        event_type,
        session_id,
        customer_id,
        payload,
        legacy_fields=event,
    )


def write_case_evaluation(event: Dict[str, Any]) -> None:
    if not isinstance(event, dict):
        raise ValueError("A case evaluation must be a mapping")
    outcome = event.get("caseOutcome")
    if not isinstance(outcome, str) or outcome not in {"PASS", "FAIL", "BLOCKED"}:
        raise ValueError("Case outcome must be PASS, FAIL, or BLOCKED")
    required_fields = (
        "runId",
        "caseId",
        "variantId",
        "traceId",
        "stateAssertionRef",
    )
    if any(not event.get(field) for field in required_fields):
        raise ValueError("Case evaluation is missing required identifiers or evidence")
    write_log({**event, "eventType": "CASE_EVALUATION", "status": outcome})


def _read_log_records(limit: Optional[int] = None) -> List[Dict[str, Any]]:
    if not LOG_FILE.exists():
        return []

    records = deque(maxlen=limit) if limit is not None else []
    malformed_lines = []
    with LOG_FILE.open("r", encoding="utf-8") as file:
        for line_number, line in enumerate(file, start=1):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                malformed_lines.append(line_number)
                continue
            if not isinstance(record, dict):
                malformed_lines.append(line_number)
                continue
            records.append(record)

    if malformed_lines:
        logging.warning(
            "Skipped malformed structured log entries in %s at lines %s",
            LOG_FILE,
            ", ".join(str(line_number) for line_number in malformed_lines),
        )
    return list(records)


def read_all_logs() -> List[Dict[str, Any]]:
    return _read_log_records()


def read_recent_logs(limit: int = 25) -> List[Dict[str, Any]]:
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError("limit must be a positive integer")
    return _read_log_records(limit)


def sanitize_log_text(
    text: Any,
    sensitive_values: Iterable[Any] = (),
    redact_dates: bool = True,
) -> str:
    sanitized = str(text)
    values = sorted(
        {
            str(value).strip()
            for value in sensitive_values
            if value is not None and len(str(value).strip()) >= 3
        },
        key=len,
        reverse=True,
    )
    for value in values:
        sanitized = re.sub(re.escape(value), "[REDACTED]", sanitized, flags=re.IGNORECASE)

    def redact_phone(match):
        if not redact_dates and DATE_PATTERN.fullmatch(match.group(0)):
            return match.group(0)
        return "[REDACTED]"

    sanitized = EMAIL_PATTERN.sub("[REDACTED]", sanitized)
    sanitized = PHONE_PATTERN.sub(redact_phone, sanitized)
    if redact_dates:
        sanitized = DATE_PATTERN.sub("[REDACTED]", sanitized)
    return sanitized[:1000]


def _sanitize_input(value: Any, field_name: str) -> Any:
    normalized_name = field_name.casefold().replace("-", "_")
    if normalized_name in SENSITIVE_FIELDS:
        return "[REDACTED]"
    if isinstance(value, dict):
        return {
            key: _sanitize_input(item, str(key))
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_sanitize_input(item, field_name) for item in value]
    return value


def sanitize_log_data(value: Any, field_name: str = "") -> Any:
    return _sanitize_input(value, field_name)


def summarize_result(result: Any) -> Dict[str, Any]:
    if isinstance(result, dict):
        if "availableCars" in result:
            cars = result.get("cars", [])
            if not isinstance(cars, list):
                cars = []
            return {
                "availableCars": result["availableCars"],
                "carSummaries": [
                    {
                        key: car[key]
                        for key in ("id", "category")
                        if key in car
                    }
                    for car in cars
                    if isinstance(car, dict)
                ],
                "note": result.get("note"),
            }
        return {"resultType": "object", "fieldNames": list(result.keys())}
    if isinstance(result, list):
        return {"itemCount": len(result)}
    return {"value": result}


def register_application_lifecycle(
    session_id: Optional[str],
    customer_id: Optional[str],
) -> None:
    global _APPLICATION_LIFECYCLE_REGISTERED
    if _APPLICATION_LIFECYCLE_REGISTERED:
        return
    log_event(
        "APPLICATION_START",
        session_id=session_id,
        customer_id=customer_id,
        payload={"runId": RUN_ID},
    )
    atexit.register(
        log_event,
        "APPLICATION_STOP",
        session_id,
        customer_id,
        {"runId": RUN_ID},
    )
    _APPLICATION_LIFECYCLE_REGISTERED = True


def _event_name(event: Dict[str, Any]) -> str:
    return str(event.get("event_type") or event.get("eventType") or "")


def _event_value(event: Dict[str, Any], key: str) -> Any:
    if key in event:
        return event[key]
    payload = event.get("payload")
    return payload.get(key) if isinstance(payload, dict) else None


def _events(events: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    return read_all_logs() if events is None else events


def total_llm_calls(events: Optional[List[Dict[str, Any]]] = None) -> int:
    return sum(_event_name(event) == "LLM_CALL" for event in _events(events))


def total_tool_calls(events: Optional[List[Dict[str, Any]]] = None) -> int:
    return sum(_event_name(event) == "TOOL_CALL" for event in _events(events))


def tool_success_rate(events: Optional[List[Dict[str, Any]]] = None) -> float:
    tool_events = [
        event for event in _events(events)
        if _event_name(event) == "TOOL_CALL"
    ]
    if not tool_events:
        return 0.0
    successes = sum(_event_value(event, "status") == "SUCCESS" for event in tool_events)
    return successes / len(tool_events)


def tool_failure_rate(events: Optional[List[Dict[str, Any]]] = None) -> float:
    tool_events = [
        event for event in _events(events)
        if _event_name(event) == "TOOL_CALL"
    ]
    if not tool_events:
        return 0.0
    failures = sum(_event_value(event, "status") == "FAILED" for event in tool_events)
    return failures / len(tool_events)


def average_response_time(events: Optional[List[Dict[str, Any]]] = None) -> float:
    latencies = [
        float(_event_value(event, "latencyMs"))
        for event in _events(events)
        if _event_name(event) in {"LLM_CALL", "TOOL_CALL"}
        and _event_value(event, "latencyMs") is not None
    ]
    return sum(latencies) / len(latencies) if latencies else 0.0


def memory_usage_count(events: Optional[List[Dict[str, Any]]] = None) -> int:
    memory_events = {
        "MEMORY_SAVED",
        "MEMORY_RETRIEVED",
        "MEMORY_UPDATED",
        "MEMORY_FORGOTTEN",
    }
    return sum(_event_name(event) in memory_events for event in _events(events))


def retry_count(events: Optional[List[Dict[str, Any]]] = None) -> int:
    return sum(_event_name(event) == "TOOL_RETRY" for event in _events(events))


def booking_count(events: Optional[List[Dict[str, Any]]] = None) -> int:
    return sum(_event_name(event) == "BOOKING_SUCCESS" for event in _events(events))


def cancellation_count(events: Optional[List[Dict[str, Any]]] = None) -> int:
    return sum(_event_name(event) == "BOOKING_CANCELLED" for event in _events(events))


def llm_usage_statistics(
    events: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, int]:
    totals = {
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
    }
    for event in _events(events):
        if _event_name(event) != "LLM_CALL":
            continue
        usage = event.get("usage")
        if not isinstance(usage, dict):
            payload = event.get("payload")
            usage = payload.get("usage") if isinstance(payload, dict) else None
        if not isinstance(usage, dict):
            continue
        prompt = usage.get("promptTokens", usage.get("inputTokens"))
        completion = usage.get("completionTokens", usage.get("outputTokens"))
        total = usage.get("totalTokens")
        if isinstance(prompt, int) and not isinstance(prompt, bool):
            totals["prompt_tokens"] += prompt
        if isinstance(completion, int) and not isinstance(completion, bool):
            totals["completion_tokens"] += completion
        if isinstance(total, int) and not isinstance(total, bool):
            totals["total_tokens"] += total
    return totals


def get_dashboard_analytics() -> Dict[str, Any]:
    events = read_all_logs()
    usage = llm_usage_statistics(events)
    return {
        "total_llm_calls": total_llm_calls(events),
        "total_tool_calls": total_tool_calls(events),
        "tool_success_rate": tool_success_rate(events),
        "tool_failure_rate": tool_failure_rate(events),
        "average_response_time_ms": average_response_time(events),
        "memory_usage_count": memory_usage_count(events),
        "retry_count": retry_count(events),
        "booking_count": booking_count(events),
        "cancellation_count": cancellation_count(events),
        **usage,
    }


def reset_tool_circuit_breakers() -> None:
    with _TOOL_STATE_LOCK:
        _TOOL_FAILURES.clear()
        _OPEN_CIRCUITS.clear()


def logged_tool(tool_name: str):
    def decorator(function):
        @wraps(function)
        def wrapper(*args, **kwargs):
            started = time.perf_counter()
            session_id = kwargs.pop("_session_id", "SESSION-UNKNOWN")
            customer_id = kwargs.pop("_customer_id", None)
            trace_id = kwargs.pop("_trace_id", None) or str(uuid4())
            run_label = (
                kwargs.pop("_run_id", None)
                or os.getenv("SERVICEMATE_RUN_ID")
                or session_id
            )
            case_id = (
                kwargs.pop("_case_id", None)
                or os.getenv("SERVICEMATE_CASE_ID")
                or "interactive"
            )
            prompt_version = kwargs.pop("_prompt_version", None)
            variant_id = (
                kwargs.pop("_variant_id", None)
                or os.getenv("SERVICEMATE_VARIANT_ID")
                or "unassigned"
            )
            program_version = (
                kwargs.pop("_program_version", None)
                or os.getenv("SERVICEMATE_PROGRAM_VERSION")
                or "working-tree"
            )
            fixture_version = (
                kwargs.pop("_fixture_version", None)
                or os.getenv("SERVICEMATE_FIXTURE_VERSION")
                or "unspecified"
            )
            arguments = inspect.signature(function).bind_partial(*args, **kwargs).arguments
            inputs = {
                name: _sanitize_input(value, name)
                for name, value in arguments.items()
            }
            event_context = {
                "sessionId": session_id,
                "runId": run_label,
                "caseId": case_id,
                "variantId": variant_id,
                "programVersion": program_version,
                "fixtureVersion": fixture_version,
                "traceId": trace_id,
            }
            if prompt_version:
                event_context["promptVersion"] = prompt_version

            with _TOOL_STATE_LOCK:
                circuit_open = tool_name in _OPEN_CIRCUITS
            if circuit_open:
                log_event(
                    "TOOL_FAILURE",
                    session_id,
                    customer_id,
                    {
                        "toolName": tool_name,
                        "status": "FAILED",
                        "reason": "circuit_breaker_open",
                        "attempt": 0,
                    },
                )
                log_event(
                    "CUSTOMER_NOTIFIED_OF_FAILURE",
                    session_id,
                    customer_id,
                    {"toolName": tool_name, "reason": "circuit_breaker_open"},
                )
                raise ToolUnavailableError(
                    "That service is temporarily unavailable. Please try again later."
                )

            for attempt in range(1, _MAX_TOOL_ATTEMPTS + 1):
                attempt_started = time.perf_counter()
                try:
                    inject_backend_failure("before_tool")
                    result = function(*args, **kwargs)
                except Exception as error:
                    latency_ms = round(
                        (time.perf_counter() - attempt_started) * 1000, 3
                    )
                    if type(error).__name__ == "BusinessRuleError":
                        raise
                    write_log({
                        **event_context,
                        "eventType": "TOOL_CALL",
                        "toolName": tool_name,
                        "input": inputs,
                        "result": None,
                        "latencyMs": latency_ms,
                        "status": "FAILED",
                        "errorType": type(error).__name__,
                        "attempt": attempt,
                        "retryCount": attempt - 1,
                    })
                    log_event(
                        "TOOL_FAILURE",
                        session_id,
                        customer_id,
                        {
                            "toolName": tool_name,
                            "attempt": attempt,
                            "retryCount": attempt - 1,
                            "latencyMs": latency_ms,
                            "errorType": type(error).__name__,
                        },
                    )
                    with _TOOL_STATE_LOCK:
                        _TOOL_FAILURES[tool_name] = _TOOL_FAILURES.get(tool_name, 0) + 1
                        consecutive_failures = _TOOL_FAILURES[tool_name]
                        if consecutive_failures >= _CIRCUIT_BREAKER_THRESHOLD:
                            _OPEN_CIRCUITS.add(tool_name)
                    if consecutive_failures >= _CIRCUIT_BREAKER_THRESHOLD:
                        log_event(
                            "CIRCUIT_BREAKER_OPEN",
                            session_id,
                            customer_id,
                            {
                                "toolName": tool_name,
                                "consecutiveFailures": consecutive_failures,
                            },
                        )
                        log_event(
                            "CUSTOMER_NOTIFIED_OF_FAILURE",
                            session_id,
                            customer_id,
                            {
                                "toolName": tool_name,
                                "reason": "retry_limit_reached",
                            },
                        )
                        raise ToolUnavailableError(
                            "That service is temporarily unavailable. Please try again later."
                        ) from error
                    if attempt < _MAX_TOOL_ATTEMPTS:
                        delay = min(
                            _RETRY_BASE_DELAY_SECONDS * (2 ** (attempt - 1)),
                            0.5,
                        )
                        log_event(
                            "TOOL_RETRY",
                            session_id,
                            customer_id,
                            {
                                "toolName": tool_name,
                                "attempt": attempt + 1,
                                "retryCount": attempt,
                                "delayMs": round(delay * 1000, 3),
                            },
                        )
                        time.sleep(delay)
                        continue
                    log_event(
                        "CUSTOMER_NOTIFIED_OF_FAILURE",
                        session_id,
                        customer_id,
                        {"toolName": tool_name, "reason": "retry_limit_reached"},
                    )
                    raise ToolUnavailableError(
                        "That service is temporarily unavailable. Please try again later."
                    ) from error

                latency_ms = round((time.perf_counter() - attempt_started) * 1000, 3)
                write_log({
                    **event_context,
                    "eventType": "TOOL_CALL",
                    "toolName": tool_name,
                    "input": inputs,
                    "result": summarize_result(result),
                    "latencyMs": latency_ms,
                    "status": "SUCCESS",
                    "attempt": attempt,
                    "retryCount": attempt - 1,
                })
                log_event(
                    "TOOL_SUCCESS",
                    session_id,
                    customer_id,
                    {
                        "toolName": tool_name,
                        "attempt": attempt,
                        "retryCount": attempt - 1,
                        "latencyMs": latency_ms,
                    },
                )
                with _TOOL_STATE_LOCK:
                    _TOOL_FAILURES[tool_name] = 0
                return result

        return wrapper
    return decorator
