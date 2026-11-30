import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import benchmark_mcp_answer_gain


class McpAnswerGainTests(unittest.TestCase):
    def test_extracts_returned_source_markers(self):
        examples = {
            "europe-pmc": {"results": [{"pmid": "12345", "doi": "10.1/test"}]},
            "clinicaltrials": {"results": [{"nctId": "NCT01234567"}]},
            "world-bank": {"results": [{"date": "2024", "value": 123.5}]},
        }
        expected = {
            "europe-pmc": ["10.1/test", "12345"],
            "clinicaltrials": ["NCT01234567"],
            "world-bank": ["123.5", "2024"],
        }

        for case_id, value in examples.items():
            with self.subTest(case_id=case_id):
                tool_results = [
                    {
                        "content": [
                            {"type": "json", "value": value},
                        ]
                    }
                ]
                self.assertEqual(
                    benchmark_mcp_answer_gain._evidence_markers(case_id, tool_results),
                    expected[case_id],
                )

    def test_matches_formatted_world_bank_numbers(self):
        self.assertEqual(
            benchmark_mcp_answer_gain._matched_markers(
                "world-bank",
                ["2024", "1408975000"],
                "2024年人口为 1,408,975,000。",
            ),
            ["2024", "1408975000"],
        )

    def test_rejects_error_payload_as_source_data(self):
        self.assertFalse(
            benchmark_mcp_answer_gain._has_source_rows(
                [
                    {
                        "content": [
                            {
                                "type": "json",
                                "value": {
                                    "error": "Unexpected response",
                                    "results": [],
                                },
                            }
                        ]
                    }
                ]
            )
        )

    def test_runs_and_persists_paired_benchmark(self):
        calls = []

        async def fake_chat(messages, **kwargs):
            calls.append(kwargs)
            prompt = messages[0]["content"]
            if not kwargs["enable_tools"]:
                return {"answer": "baseline answer", "model": "qwen-test"}

            if "Europe PMC" in prompt:
                tool = "search_literature"
                marker = "12345"
                source_value = {"results": [{"pmid": marker}]}
            elif "ClinicalTrials.gov" in prompt:
                tool = "search_clinical_trials"
                marker = "NCT01234567"
                source_value = {"results": [{"nctId": marker}]}
            else:
                tool = "get_world_bank_indicator"
                marker = "2024"
                source_value = {"results": [{"date": marker, "value": 1.0}]}

            return {
                "answer": f"Source result {marker}",
                "model": "qwen-test",
                "tool_calls": [
                    {"tool": tool, "success": True, "executed": True}
                ],
                "tool_results": [
                    {"content": [{"type": "json", "value": source_value}]}
                ],
            }

        with tempfile.TemporaryDirectory() as temp_dir:
            output_path = Path(temp_dir) / "benchmark.json"
            with patch.object(benchmark_mcp_answer_gain.web_gateway, "ollama_chat", fake_chat):
                report = asyncio.run(
                    benchmark_mcp_answer_gain.run_benchmark(output_path)
                )

            persisted = json.loads(output_path.read_text(encoding="utf-8"))

        self.assertEqual(report["status"], "completed")
        self.assertEqual(persisted["summary"]["case_count"], 3)
        self.assertEqual(persisted["summary"]["mcp_successful_expected_tool_count"], 3)
        self.assertEqual(
            persisted["summary"]["mcp_answer_contains_returned_marker_count"], 3
        )
        self.assertEqual(len(calls), 6)
        self.assertEqual(calls[0]["allowed_domains"], None)
        self.assertFalse(calls[0]["enable_tools"])
        self.assertTrue(calls[1]["enable_tools"])
        self.assertEqual(calls[1]["allowed_domains"], {"research-drug-discovery"})


if __name__ == "__main__":
    unittest.main()
