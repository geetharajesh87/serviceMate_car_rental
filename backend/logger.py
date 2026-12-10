
import json
import logging
import os
import time

from datetime import datetime, timezone
from functools import wraps
from pathlib import Path
from uuid import uuid4

PROJECT_ROOT = Path(__file__).resolve().parent.parent

LOG_FILE = Path(
    os.getenv(
        "SERVICEMATE_LOG_PATH",
        str(PROJECT_ROOT / "logs" / "execution.jsonl")
    )
)


def write_log(event):
    """Write one structured JSON event to the log file."""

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
                json.dumps(record, ensure_ascii=False) + "\n"
            )

    except OSError:
        logging.exception("Unable to write ServiceMate log")

    

def summarize_result(result):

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
    """Decorator to measure and log tool execution."""

    def decorator(function):

        @wraps(function)
        def wrapper(*args, **kwargs):

            started = time.perf_counter()

            session_id = kwargs.pop("_session_id", "SESSION-UNKNOWN")
            customer_id = kwargs.pop("_customer_id", "CUSTOMER-UNKNOWN")

            # Do not expose internal logging arguments to the tool.
            inputs = dict(kwargs)

            try:
                result = function(*args, **kwargs)

                latency = round(
                    (time.perf_counter() - started) * 1000, 3
                )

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
                    (time.perf_counter() - started) * 1000, 3
                )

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

                raise

        return wrapper

    return decorator
