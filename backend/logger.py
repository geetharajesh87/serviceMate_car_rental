
import json
import logging
import os
import time

from datetime import datetime, timezone
from functools import wraps
from pathlib import Path
from uuid import uuid4


# Project root directory
PROJECT_ROOT = Path(__file__).resolve().parent.parent

# JSONL log file location
LOG_FILE = Path(
    os.getenv(
        "SERVICEMATE_LOG_PATH",
        str(PROJECT_ROOT / "logs" / "execution.jsonl")
    )
)


def write_log(event):
    """
    Write one structured JSON event into execution.jsonl.
    Each event is stored as a separate JSON line.
    """

    record = {
        "timestamp": datetime.now(timezone.utc).isoformat(
            timespec="milliseconds"
        ).replace("+00:00", "Z"),
        "eventId": str(uuid4()),
        **event
    }

    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)

        with LOG_FILE.open("a", encoding="utf-8") as file:
            file.write(
                json.dumps(
                    record,
                    ensure_ascii=False,
                    default=str
                ) + "\n"
            )

    except OSError:
        # Logging failures should not crash the application.
        logging.exception("Unable to write ServiceMate log")


def summarize_result(result):
    """
    Create a compact summary of tool execution results.
    """

    if isinstance(result, dict):

        if "availableCars" in result:
            return {
                "availableCars": result["availableCars"]
            }

        return {
            "resultType": "object",
            "fieldNames": list(result.keys())
        }

    if isinstance(result, list):
        return {
            "itemCount": len(result)
        }

    return {"value": result}


def logged_tool(tool_name):
    """
    Decorator to log tool calls, inputs, results,
    execution latency and success/failure status.
    """

    def decorator(function):

        @wraps(function)
        def wrapper(*args, **kwargs):

            started = time.perf_counter()

            # Extract internal logging information.
            session_id = kwargs.pop(
                "_session_id", "SESSION-UNKNOWN"
            )

            customer_id = kwargs.pop(
                "_customer_id", "CUSTOMER-UNKNOWN"
            )

            # Capture positional and keyword arguments.
            inputs = {
                "args": list(args),
                "kwargs": dict(kwargs)
            }

            try:

                # Execute the original tool.
                result = function(*args, **kwargs)

                latency = round(
                    (time.perf_counter() - started) * 1000,
                    3
                )

                # Record successful execution.
                write_log({
                    "sessionId": session_id,
                    "customerId": customer_id,
                    "eventType": "TOOL_CALL",
                    "toolName": tool_name,
                    "input": inputs,
                    "result": summarize_result(result),
                    "latencyMs": latency,
                    "status": "SUCCESS"
                })

                return result

            except Exception as error:

                latency = round(
                    (time.perf_counter() - started) * 1000,
                    3
                )

                # Record failed execution.
                write_log({
                    "sessionId": session_id,
                    "customerId": customer_id,
                    "eventType": "TOOL_CALL",
                    "toolName": tool_name,
                    "input": inputs,
                    "result": None,
                    "latencyMs": latency,
                    "status": "FAILED",
                    "error": str(error)[:200]
                })

                # Preserve original application error.
                raise

        return wrapper

    return decorator
