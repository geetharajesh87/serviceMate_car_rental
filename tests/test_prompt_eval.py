import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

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
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.log_path = Path(self.temp_dir.name) / "execution.jsonl"
        self.log_file_patch = patch("backend.logger.LOG_FILE", self.log_path)
        self.log_file_patch.start()
        self.addCleanup(self.log_file_patch.stop)
        self.addCleanup(self.temp_dir.cleanup)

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
        log_records = [
            json.loads(line)
            for line in self.log_path.read_text(encoding="utf-8").splitlines()
        ]
        case_records = [
            record for record in log_records
            if record["eventType"] == "CASE_EVALUATION"
        ]
        self.assertEqual(len(case_records), 2 * report["evaluated_samples"])
        self.assertTrue(all(record["status"] == "PASS" for record in case_records))
        self.assertTrue(all(record["caseId"] for record in case_records))
        self.assertNotIn("Mysuru", self.log_path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
