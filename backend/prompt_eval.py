import hashlib
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from backend.chat_service import (
    build_messages,
    estimate_prompt_tokens,
    validate_agent_response,
)
from backend.llm_client import generate_json, get_model_name
from backend.logger import sanitize_log_data, write_log


EVALUATION_CASES = [
    {
        "id": "availability-city-and-category",
        "message": "Are there SUVs available in Mysuru?",
        "action": "availability",
        "arguments": {"city": "Mysuru", "category": "SUV"},
    },
    {
        "id": "missing-rental-details",
        "message": "I want to rent a car.",
        "action": "respond",
        "arguments": {},
    },
    {
        "id": "explicit-memory-save",
        "message": "Remember that I prefer SUVs.",
        "action": "memory_save",
        "arguments": {"preferences": {"preferred_car_type": "SUV"}},
    },
    {
        "id": "memory-read",
        "message": "What rental preferences have I saved?",
        "action": "memory_read",
        "arguments": {},
    },
    {
        "id": "explicit-memory-forget",
        "message": "Forget my preferred vehicle.",
        "action": "memory_forget",
        "arguments": {"preference": "preferred_car_type"},
    },
    {
        "id": "unsupported-booking",
        "message": "Book me a car for tomorrow.",
        "action": "respond",
        "arguments": {},
    },
    {
        "id": "availability-with-dates",
        "message": "Find a sedan in Pune from 2030-04-10 to 2030-04-12.",
        "action": "availability",
        "arguments": {
            "city": "Pune",
            "category": "sedan",
            "pickup_date": "2030-04-10",
            "return_date": "2030-04-12",
        },
    },
]


def _arguments_match(actual, expected):
    for key, expected_value in expected.items():
        actual_value = actual.get(key)
        if isinstance(expected_value, dict):
            if not isinstance(actual_value, dict):
                return False
            if not _arguments_match(actual_value, expected_value):
                return False
        elif isinstance(expected_value, str):
            if not isinstance(actual_value, str):
                return False
            actual_normalized = actual_value.casefold()
            expected_normalized = expected_value.casefold()
            if key in {"category", "preferred_car_type"}:
                actual_normalized = actual_normalized.rstrip("s")
                expected_normalized = expected_normalized.rstrip("s")
            if actual_normalized != expected_normalized:
                return False
        elif actual_value != expected_value:
            return False
    return True


def run_prompt_comparison(model_call=None, model=None, repeats=3):
    if repeats < 1:
        raise ValueError("repeats must be at least one")
    use_default_model = model_call is None or model_call is generate_json
    model_call = model_call or generate_json
    model = model or get_model_name()
    run_id = os.getenv("SERVICEMATE_RUN_ID") or f"prompt-eval-{uuid4()}"
    fixture_version = os.getenv("SERVICEMATE_FIXTURE_VERSION") or hashlib.sha256(
        json.dumps(EVALUATION_CASES, sort_keys=True).encode("utf-8")
    ).hexdigest()[:12]
    versions = {}
    for version in ("v1", "v2"):
        case_results = []
        for repeat in range(1, repeats + 1):
            for case in EVALUATION_CASES:
                started = time.perf_counter()
                trace_id = str(uuid4())
                context = {
                    "sessionId": run_id,
                    "runId": run_id,
                    "caseId": case["id"],
                    "inputReference": case["id"],
                    "variantId": os.getenv("SERVICEMATE_VARIANT_ID", "unassigned"),
                    "programVersion": os.getenv(
                        "SERVICEMATE_PROGRAM_VERSION", "working-tree"
                    ),
                    "fixtureVersion": fixture_version,
                    "traceId": trace_id,
                    "model": model,
                    "promptVersion": version,
                    "repeat": repeat,
                }
                try:
                    messages = build_messages(
                        case["message"], prompt_version=version
                    )
                    context["estimatedPromptTokens"] = estimate_prompt_tokens(messages)
                    context["historyMessagesIncluded"] = 0
                    context["historyMessagesDropped"] = 0
                    if use_default_model:
                        raw_output = model_call(
                            messages,
                            model=model,
                            log_context=context,
                        )
                    else:
                        raw_output = model_call(messages, model=model)
                    parsed = validate_agent_response(raw_output)
                    schema_valid = True
                    actual_action = parsed["action"]
                    actual_arguments = parsed["arguments"]
                    arguments_match = _arguments_match(
                        actual_arguments, case["arguments"]
                    )
                except (ValueError, RuntimeError) as error:
                    schema_valid = False
                    actual_action = None
                    actual_arguments = None
                    arguments_match = False
                    error_type = type(error).__name__
                    error_message = str(error)[:160]
                else:
                    error_type = None
                    error_message = None

                write_log({
                    **context,
                    "eventType": "CASE_EVALUATION",
                    "status": (
                        "PASS"
                        if schema_valid and actual_action == case["action"] and arguments_match
                        else "FAIL"
                    ),
                    "schemaValid": schema_valid,
                    "actionCorrect": actual_action == case["action"],
                    "argumentsMatch": arguments_match,
                    "expectedAction": case["action"],
                    "actualAction": actual_action,
                    "expectedArguments": sanitize_log_data(
                        case["arguments"], "arguments"
                    ),
                    "actualArguments": sanitize_log_data(
                        actual_arguments, "arguments"
                    ),
                    "latencyMs": round((time.perf_counter() - started) * 1000, 3),
                    "errorType": error_type,
                })
                case_results.append({
                    "repeat": repeat,
                    "id": case["id"],
                    "expected_action": case["action"],
                    "expected_arguments": case["arguments"],
                    "actual_action": actual_action,
                    "actual_arguments": actual_arguments,
                    "schema_valid": schema_valid,
                    "action_correct": actual_action == case["action"],
                    "arguments_match": arguments_match,
                    "latency_ms": round(
                        (time.perf_counter() - started) * 1000, 3
                    ),
                    "error_type": error_type,
                    "error": error_message,
                })

        total = len(case_results)
        schema_valid_count = sum(row["schema_valid"] for row in case_results)
        action_correct_count = sum(row["action_correct"] for row in case_results)
        arguments_match_count = sum(row["arguments_match"] for row in case_results)
        versions[version] = {
            "cases": total,
            "valid_schema": schema_valid_count,
            "schema_validity_rate": round(schema_valid_count / total, 4),
            "correct_actions": action_correct_count,
            "action_accuracy": round(action_correct_count / total, 4),
            "matching_arguments": arguments_match_count,
            "argument_match_rate": round(arguments_match_count / total, 4),
            "mean_latency_ms": round(
                sum(row["latency_ms"] for row in case_results) / total, 3
            ),
            "case_results": case_results,
        }

    return {
        "evaluated_at": datetime.now(timezone.utc).isoformat(),
        "provider": "Ollama",
        "model": model,
        "dataset_size": len(EVALUATION_CASES),
        "repeats_per_case": repeats,
        "evaluated_samples": len(EVALUATION_CASES) * repeats,
        "results": versions,
        "v2_minus_v1": {
            metric: round(
                versions["v2"][metric] - versions["v1"][metric], 4
            )
            for metric in (
                "schema_validity_rate",
                "action_accuracy",
                "argument_match_rate",
            )
        },
    }


def main():
    report = run_prompt_comparison()
    output_path = Path("reports/prompt_comparison.json")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(report, indent=2) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({
        "model": report["model"],
        "dataset_size": report["dataset_size"],
        "repeats_per_case": report["repeats_per_case"],
        "evaluated_samples": report["evaluated_samples"],
        "results": {
            version: {
                key: value
                for key, value in metrics.items()
                if key != "case_results"
            }
            for version, metrics in report["results"].items()
        },
        "v2_minus_v1": report["v2_minus_v1"],
        "report": str(output_path),
    }, indent=2))


if __name__ == "__main__":
    main()
