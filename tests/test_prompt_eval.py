import json
import unittest

from backend.prompt_eval import EVALUATION_CASES, run_prompt_comparison


def expected_response(message):
    case = next(
        case for case in EVALUATION_CASES
        if f"Customer request: {case['message']}" in message
    )
    return json.dumps({
        "action": case["action"],
        "arguments": case["arguments"],
        "reply": "What details do you need?" if case["action"] == "respond" else "",
    })


class PromptEvaluationTests(unittest.TestCase):
    def test_comparison_scores_both_versions_on_same_fixed_cases(self):
        report = run_prompt_comparison(
            model_call=lambda messages, model: expected_response(messages[-1]["content"]),
            model="test-model",
        )

        self.assertEqual(report["dataset_size"], len(EVALUATION_CASES))
        self.assertEqual(report["evaluated_samples"], 3 * len(EVALUATION_CASES))
        self.assertEqual(
            report["results"]["v1"]["cases"], report["evaluated_samples"]
        )
        self.assertEqual(
            report["results"]["v2"]["cases"], report["evaluated_samples"]
        )
        self.assertEqual(report["results"]["v1"]["action_accuracy"], 1.0)
        self.assertEqual(report["results"]["v2"]["argument_match_rate"], 1.0)


if __name__ == "__main__":
    unittest.main()
