import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from resource_registry import db, execution_trace
import web_gateway


class ExecutionTraceTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_patch = patch.object(db, "DB_PATH", Path(self.temp_dir.name) / "registry.db")
        self.db_patch.start()
        execution_trace.initialize_schema()

    def tearDown(self):
        self.db_patch.stop()
        self.temp_dir.cleanup()

    def test_persists_redacted_tool_call_and_real_source_evidence(self):
        with execution_trace.execution_task("task-redaction-test") as task_id:
            event_id = execution_trace.start_tool_event(
                {"id": "research-mcp", "name": "Research MCP"},
                "search_literature",
                {
                    "query": "Private patient name Alice Example",
                    "api_key": "do-not-store-this",
                    "limit": 5,
                },
                "1.2.3",
            )
            execution_trace.finish_tool_event(
                event_id,
                result={
                    "isError": False,
                    "content": [
                        {
                            "type": "json",
                            "value": {
                                "results": [
                                    {
                                        "source_url": (
                                            "https://pubmed.ncbi.nlm.nih.gov/12345"
                                            "?api_key=do-not-store-this"
                                        )
                                    }
                                ]
                            },
                        }
                    ],
                },
                duration_ms=28,
                server_version="2.4.0",
            )

        execution = execution_trace.get_task_execution(task_id, admin=True)
        self.assertEqual(execution["task"]["status"], "completed")
        self.assertEqual(execution["counts"], {"total": 1, "success": 1, "failed": 0})
        event = execution["events"][0]
        self.assertEqual(event["status"], "success")
        self.assertEqual(event["server_version"], "2.4.0")
        self.assertEqual(event["duration_ms"], 28)
        self.assertEqual(len(event["evidence_ids"]), 1)
        serialized_parameters = json.dumps(event["parameters"])
        self.assertNotIn("do-not-store-this", serialized_parameters)
        self.assertNotIn("Alice Example", serialized_parameters)
        self.assertEqual(event["parameters"]["query"]["omitted"], True)

    def test_causal_relationship_requires_task_evidence_and_uses_fixed_rubric(self):
        source_url = "https://pubmed.ncbi.nlm.nih.gov/12345"
        with execution_trace.execution_task("task-causal-test") as task_id:
            event_id = execution_trace.start_tool_event(
                {"id": "research-mcp", "name": "Research MCP"},
                "search_literature",
                {},
            )
            execution_trace.finish_tool_event(
                event_id,
                result={
                    "isError": False,
                    "content": [{"type": "text", "value": f"Source: {source_url}"}],
                },
            )
            with self.assertRaisesRegex(ValueError, "returned by a tool"):
                execution_trace.register_causal_relationships(
                    task_id,
                    [
                        {
                            "cause": "Exposure",
                            "effect": "Outcome",
                            "relation": "may_increase",
                            "mechanism": "A proposed biological pathway",
                            "confounders": ["age"],
                            "evidence": [
                                {
                                    "source_url": "https://invented.example/paper",
                                }
                            ],
                        }
                    ],
                )
            created = execution_trace.register_causal_relationships(
                task_id,
                [
                    {
                        "cause": "Exposure",
                        "effect": "Outcome",
                        "relation": "may_increase",
                        "mechanism": "A proposed biological pathway",
                        "confounders": ["age"],
                        "evidence": [
                            {
                                "source_url": source_url,
                                "study_design": "cohort_study",
                                "evidence_grade": "moderate",
                                "validation": "independently_replicated",
                                "confounder_control": "adequate",
                            }
                        ],
                    }
                ],
            )

        self.assertEqual(created[0]["confidence_level"], "high")
        graph = execution_trace.get_causal_graph(task_id)
        self.assertEqual(len(graph["relationships"]), 1)
        relationship = graph["relationships"][0]
        self.assertEqual(relationship["evidence"][0]["source_url"], source_url)
        self.assertEqual(
            relationship["confidence_basis"]["rubric_version"],
            "bioark-causal-evidence-v1",
        )

    def test_failed_calls_are_recorded_without_raw_secrets(self):
        with execution_trace.execution_task("task-failure-test") as task_id:
            event_id = execution_trace.start_tool_event(
                {"id": "research-mcp", "name": "Research MCP"},
                "search_literature",
                {"password": "top-secret"},
            )
            execution_trace.finish_tool_event(
                event_id,
                result={
                    "isError": True,
                    "content": [
                        {"type": "text", "value": "Failure: https://example.org/error"}
                    ],
                },
                duration_ms=4,
            )

        event = execution_trace.get_task_execution(task_id)["events"][0]
        self.assertEqual(event["status"], "failed")
        self.assertNotIn("top-secret", json.dumps(event))
        self.assertEqual(event["error_summary"], "MCP 服务报告了工具错误。")
        self.assertEqual(event["evidence_ids"], [])

    def test_model_calls_record_prompt_hash_and_token_counts_without_prompt_text(self):
        private_prompt = "Do not persist this private prompt or api_key=not-a-secret"
        with execution_trace.execution_task("task-model-trace") as task_id:
            execution_trace.record_model_call(
                "qwen3.5:9b",
                {"messages": [{"role": "user", "content": private_prompt}], "tools": []},
                duration_ms=42,
                token_usage={"prompt_eval_count": 12, "eval_count": 7},
            )

        execution = execution_trace.get_task_execution(task_id)
        self.assertEqual(execution["counts"], {"total": 1, "success": 1, "failed": 0})
        event = execution["events"][0]
        self.assertEqual(event["event_type"], "model_call")
        self.assertEqual(event["model_id"], "qwen3.5:9b")
        self.assertEqual(event["duration_ms"], 42)
        self.assertEqual(event["parameters"]["prompt_tokens"], 12)
        self.assertEqual(event["parameters"]["completion_tokens"], 7)
        self.assertEqual(len(event["parameters"]["prompt_sha256"]), 64)
        self.assertNotIn(private_prompt, json.dumps(event))
        admin_event = execution_trace.get_admin_execution_events(task_id)[0]
        self.assertEqual(admin_event["server_id"], "ollama-local")
        self.assertNotIn(private_prompt, json.dumps(admin_event))

    def test_gateway_mcp_call_records_server_version_and_hides_internal_metadata(self):
        server = {"id": "test-mcp", "name": "Test MCP", "enabled": True}
        result = {
            "isError": False,
            "content": [{"type": "json", "value": {"results": []}}],
            "_mcp_server_version": "3.1.4",
        }
        with patch.object(web_gateway, "_mcp_call_tool", new=AsyncMock(return_value=result)):
            returned = asyncio.run(
                web_gateway.mcp_call_tool(server, "search_records", {"limit": 1})
            )

        self.assertNotIn("_mcp_server_version", returned)
        event = execution_trace.get_admin_execution_events()[0]
        self.assertEqual(event["server_version"], "3.1.4")
        self.assertEqual(event["server_id"], "test-mcp")
        self.assertEqual(event["status"], "success")

    def test_chat_task_id_is_persisted_and_returned(self):
        async def completed_chat(*_args, **_kwargs):
            return {"answer": "Completed", "tool_calls": [], "agent_runs": []}

        with patch.object(
            web_gateway,
            "_agent_orchestrated_chat_impl",
            new=AsyncMock(side_effect=completed_chat),
        ):
            result = asyncio.run(
                web_gateway.agent_orchestrated_chat(
                    [{"role": "user", "content": "Question"}],
                    progress_id="chat-task-test",
                )
            )

        self.assertEqual(result["task_id"], "chat-task-test")
        execution = execution_trace.get_task_execution(result["task_id"])
        self.assertEqual(execution["task"]["status"], "completed")
        self.assertEqual(execution["events"], [])


if __name__ == "__main__":
    unittest.main()
