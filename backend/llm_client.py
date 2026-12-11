import json
import os
import time
from uuid import uuid4
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from backend.logger import sanitize_log_text, write_log


DEFAULT_BASE_URL = "http://127.0.0.1:11434"
DEFAULT_MODEL = "gemma:2b"
REQUEST_TIMEOUT_SECONDS = float(os.getenv("SERVICEMATE_LLM_TIMEOUT_SECONDS", "60"))
if REQUEST_TIMEOUT_SECONDS <= 0:
    raise ValueError("SERVICEMATE_LLM_TIMEOUT_SECONDS must be greater than zero")


class ModelUnavailableError(RuntimeError):
    """Raised when the configured local model cannot be reached."""


def get_model_name():
    return os.getenv("OLLAMA_MODEL", DEFAULT_MODEL)


def _base_url():
    return os.getenv("OLLAMA_BASE_URL", DEFAULT_BASE_URL).rstrip("/")


def _log_llm_call(
    messages,
    model,
    context,
    started,
    status,
    payload=None,
    content=None,
    error_type=None,
    error_code=None,
):
    prompt_tokens = payload.get("prompt_eval_count") if payload else None
    completion_tokens = payload.get("eval_count") if payload else None
    total_tokens = (
        prompt_tokens + completion_tokens
        if isinstance(prompt_tokens, int)
        and not isinstance(prompt_tokens, bool)
        and isinstance(completion_tokens, int)
        and not isinstance(completion_tokens, bool)
        else None
    )
    message_count = len(messages) if isinstance(messages, list) else 0
    input_characters = sum(
        len(message["content"])
        for message in messages
        if isinstance(message, dict) and isinstance(message.get("content"), str)
    ) if isinstance(messages, list) else 0
    action = None
    if content:
        try:
            action = json.loads(content).get("action")
        except (AttributeError, json.JSONDecodeError):
            pass

    record = {
        **context,
        "eventType": "LLM_CALL",
        "provider": "Ollama",
        "model": model,
        "request": {
            "messageCount": message_count,
            "inputCharacters": input_characters,
            "responseFormat": "json",
            "temperature": 0,
        },
        "usage": {
            "inputTokens": prompt_tokens,
            "outputTokens": completion_tokens,
            "promptTokens": prompt_tokens,
            "completionTokens": completion_tokens,
            "totalTokens": total_tokens,
        },
        "response": {
            "action": action,
            "outputCharacters": len(content) if content else None,
            "modelResponse": (
                sanitize_log_text(content, redact_dates=False)
                if isinstance(content, str)
                else None
            ),
            "modelResponseTruncated": (
                len(content) > 1000 if isinstance(content, str) else False
            ),
        },
        "latencyMs": round((time.perf_counter() - started) * 1000, 3),
        "status": status,
        "attempt": 1,
        "retryCount": 0,
    }
    if error_type:
        record["errorType"] = error_type
    if error_code is not None:
        record["errorCode"] = error_code
    write_log(record)


def generate_json(messages, model=None, log_context=None, num_predict=128):
    """Request a JSON-formatted assistant response from the Ollama chat API."""
    if not isinstance(num_predict, int) or num_predict < 1:
        raise ValueError("num_predict must be a positive integer")
    model = model or get_model_name()
    started = time.perf_counter()
    context = dict(log_context or {})
    context.setdefault("sessionId", "SESSION-UNKNOWN")
    context.setdefault("runId", os.getenv("SERVICEMATE_RUN_ID", context["sessionId"]))
    context.setdefault("caseId", os.getenv("SERVICEMATE_CASE_ID", "unassigned"))
    context.setdefault("inputReference", context["caseId"])
    context.setdefault("variantId", os.getenv("SERVICEMATE_VARIANT_ID", "unassigned"))
    context.setdefault(
        "programVersion",
        os.getenv("SERVICEMATE_PROGRAM_VERSION", "working-tree"),
    )
    context.setdefault(
        "fixtureVersion",
        os.getenv("SERVICEMATE_FIXTURE_VERSION", "unspecified"),
    )
    context.setdefault("traceId", str(uuid4()))
    request_body = json.dumps({
        "model": model,
        "messages": messages,
        "stream": False,
        "keep_alive": "10m",
        "format": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "availability",
                        "reserve",
                        "cancel",
                        "my_reservations",
                        "respond",
                        "memory_read",
                        "memory_save",
                        "memory_forget",
                    ],
                },
                "arguments": {"type": "object"},
                "reply": {"type": "string"},
            },
            "required": ["action", "arguments", "reply"],
            "additionalProperties": False,
        },
        "options": {"temperature": 0, "num_predict": num_predict},
    }).encode("utf-8")
    request = Request(
        f"{_base_url()}/api/chat",
        data=request_body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    try:
        with urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except HTTPError as error:
        detail = error.read(500).decode("utf-8", errors="replace")
        _log_llm_call(
            messages, model, context, started, "FAILED",
            error_type=type(error).__name__, error_code=error.code,
        )
        raise ModelUnavailableError(
            f"Ollama returned HTTP {error.code}: {detail}"
        ) from error
    except (URLError, TimeoutError, OSError) as error:
        _log_llm_call(
            messages, model, context, started, "FAILED",
            error_type=type(error).__name__,
        )
        raise ModelUnavailableError(
            "Cannot reach Ollama. Start Ollama and ensure the configured model is installed."
        ) from error
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        _log_llm_call(
            messages, model, context, started, "FAILED",
            error_type=type(error).__name__,
        )
        raise ModelUnavailableError("Ollama returned an invalid response") from error

    if not isinstance(payload, dict):
        _log_llm_call(
            messages, model, context, started, "FAILED",
            error_type="InvalidResponse",
        )
        raise ModelUnavailableError("Ollama returned an invalid response")
    response_message = payload.get("message")
    if not isinstance(response_message, dict):
        _log_llm_call(
            messages, model, context, started, "FAILED",
            payload=payload, error_type="InvalidResponse",
        )
        raise ModelUnavailableError("Ollama returned an invalid response")
    content = response_message.get("content")
    if not isinstance(content, str) or not content.strip():
        _log_llm_call(
            messages, model, context, started, "FAILED",
            payload=payload, error_type="EmptyResponse",
        )
        raise ModelUnavailableError("Ollama returned an empty assistant response")
    _log_llm_call(
        messages, model, context, started, "SUCCESS",
        payload=payload, content=content,
    )
    return content


def get_model_status():
    model = get_model_name()
    request = Request(f"{_base_url()}/api/tags")
    try:
        with urlopen(request, timeout=2) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (HTTPError, URLError, TimeoutError, OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {
            "available": False,
            "provider": "Ollama",
            "model": model,
            "detail": "Ollama is not reachable.",
        }

    if not isinstance(payload, dict):
        return {
            "available": False,
            "provider": "Ollama",
            "model": model,
            "detail": "Ollama returned an invalid model list.",
        }
    installed_models = {
        entry.get("name")
        for entry in payload.get("models", [])
        if isinstance(entry, dict)
    }
    available = model in installed_models
    return {
        "available": available,
        "provider": "Ollama",
        "model": model,
        "detail": (
            "Model ready."
            if available
            else f"Install the configured model with `ollama pull {model}`."
        ),
    }
