import json
import os
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


DEFAULT_BASE_URL = "http://127.0.0.1:11434"
DEFAULT_MODEL = "gemma:latest"
REQUEST_TIMEOUT_SECONDS = 90


class ModelUnavailableError(RuntimeError):
    """Raised when the configured local model cannot be reached."""


def get_model_name():
    return os.getenv("OLLAMA_MODEL", DEFAULT_MODEL)


def _base_url():
    return os.getenv("OLLAMA_BASE_URL", DEFAULT_BASE_URL).rstrip("/")


def generate_json(messages, model=None):
    """Request a JSON-formatted assistant response from the Ollama chat API."""
    model = model or get_model_name()
    request_body = json.dumps({
        "model": model,
        "messages": messages,
        "stream": False,
        "format": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "availability",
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
        "options": {"temperature": 0},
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
        raise ModelUnavailableError(
            f"Ollama returned HTTP {error.code}: {detail}"
        ) from error
    except (URLError, TimeoutError, OSError) as error:
        raise ModelUnavailableError(
            "Cannot reach Ollama. Start Ollama and ensure the configured model is installed."
        ) from error
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ModelUnavailableError("Ollama returned an invalid response") from error

    if not isinstance(payload, dict):
        raise ModelUnavailableError("Ollama returned an invalid response")
    response_message = payload.get("message")
    if not isinstance(response_message, dict):
        raise ModelUnavailableError("Ollama returned an invalid response")
    content = response_message.get("content")
    if not isinstance(content, str) or not content.strip():
        raise ModelUnavailableError("Ollama returned an empty assistant response")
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
