import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from scripts.agent_resource_onboarding import (
    _build_connector_proposals,
    _validate_assessments,
    run_assessment,
)


def assessment(resource_id, decision="candidate", group="example-api"):
    return {
        "resource_id": resource_id,
        "decision": decision,
        "priority": 1,
        "fit_score": 80,
        "adapter_strategy": "rest_api",
        "connector_group": group,
        "connector_name": "Example API MCP",
        "tool_proposals": [{"name": "search_records", "purpose": "Search records"}],
        "evidence_gaps": ["Verify official API documentation"],
        "rationale": "Useful structured data may be available.",
        "confidence": 0.6,
        "agent_decision": decision,
        "quality_gate_adjustments": [],
    }


class AgentResourceOnboardingTests(unittest.TestCase):
    def test_validation_requires_exact_resource_coverage(self):
        with self.assertRaisesRegex(ValueError, "resource IDs mismatch"):
            _validate_assessments([assessment("resource-1")], {"resource-1", "resource-2"})

    def test_candidate_requires_connector_group(self):
        with self.assertRaisesRegex(ValueError, "needs a connector_group"):
            _validate_assessments([assessment("resource-1", group="")], {"resource-1"})

    def test_invalid_candidate_is_explicitly_downgraded(self):
        item = assessment("resource-1")
        item["adapter_strategy"] = "manual_link"
        item["fit_score"] = 0

        validated = _validate_assessments([item], {"resource-1"})

        self.assertEqual(validated[0]["agent_decision"], "candidate")
        self.assertEqual(validated[0]["decision"], "investigate")
        self.assertEqual(len(validated[0]["quality_gate_adjustments"]), 1)

    def test_connector_proposals_group_resources_and_deduplicate_tools(self):
        resources = {
            "resource-1": {"source_url": "https://example.org"},
            "resource-2": {"source_url": "https://example.org/docs"},
        }
        proposals = _build_connector_proposals(
            resources,
            [assessment("resource-1"), assessment("resource-2")],
        )

        self.assertEqual(len(proposals), 1)
        self.assertEqual(proposals[0]["resource_count"], 2)
        self.assertEqual(proposals[0]["resource_ids"], ["resource-1", "resource-2"])
        self.assertEqual(len(proposals[0]["proposed_tools"]), 1)
        self.assertEqual(
            proposals[0]["review_status"],
            "pending_evidence_and_human_approval",
        )


class AgentResourceOnboardingResumeTests(unittest.IsolatedAsyncioTestCase):
    async def test_partial_run_checkpoints_and_resumes_without_repeating_completed_rows(self):
        resources = [{"resource_id": f"resource-{index}"} for index in range(3)]
        output = io.StringIO()

        async def fake_assess(batch, _model, _url):
            return [assessment(row["resource_id"]) for row in batch]

        with tempfile.TemporaryDirectory() as directory:
            checkpoint = Path(directory) / "progress.json"
            with patch(
                "scripts.agent_resource_onboarding.assess_batch",
                new=AsyncMock(side_effect=fake_assess),
            ) as mocked:
                first, complete = await run_assessment(
                    resources,
                    model="test-model",
                    ollama_url="http://localhost:11434",
                    batch_size=1,
                    checkpoint_path=checkpoint,
                    max_batches=1,
                    output=output,
                )
                self.assertFalse(complete)
                self.assertEqual(len(first), 1)
                self.assertTrue(checkpoint.exists())
                self.assertEqual(mocked.await_count, 1)

            with patch(
                "scripts.agent_resource_onboarding.assess_batch",
                new=AsyncMock(side_effect=fake_assess),
            ) as mocked:
                resumed, complete = await run_assessment(
                    resources,
                    model="test-model",
                    ollama_url="http://localhost:11434",
                    batch_size=1,
                    checkpoint_path=checkpoint,
                    output=output,
                )

            self.assertTrue(complete)
            self.assertEqual(len(resumed), 3)
            self.assertEqual(mocked.await_count, 2)
            checkpoint_payload = json.loads(checkpoint.read_text(encoding="utf-8"))
            self.assertEqual(len(checkpoint_payload["assessments"]), 3)
            self.assertIn("[PROGRESS]", output.getvalue())


if __name__ == "__main__":
    unittest.main()
