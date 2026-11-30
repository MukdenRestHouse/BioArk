import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from mcp_servers import learned_agents_server as learned
from resource_registry import db, lifecycle


class LearnedAgentsServerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_patch = patch.object(db, "DB_PATH", Path(self.temp_dir.name) / "registry.db")
        self.db_patch.start()
        lifecycle.initialize_schema()

    def tearDown(self):
        self.db_patch.stop()
        self.temp_dir.cleanup()

    def make_active_agent(self):
        payload = {
            "name": "公开指标检索 Agent",
            "description": "检索公开卫生指标",
            "instruction": "只使用已验证工具回答指标问题。",
            "source_task": "查询卫生支出指标",
            "evidence_summary": "工具返回了带来源和时间的数据。",
            "tools": ["public-environmental-health/get_world_bank_indicator"],
        }
        verified = {("public-environmental-health", "get_world_bank_indicator")}
        with patch.dict(os.environ, {"GLOBALBRAIN_AUTO_APPROVE_LEARNED_AGENTS": "true"}):
            return lifecycle.propose_reusable_agent(payload, verified)

    async def test_list_learned_agents_exposes_allowlist(self):
        agent = self.make_active_agent()
        payload = json.loads(learned.list_learned_agents())
        self.assertEqual(payload["count"], 1)
        self.assertEqual(payload["agents"][0]["agent_id"], agent["agent_id"])
        self.assertEqual(
            payload["agents"][0]["tools"],
            [{"server_id": "public-environmental-health", "tool_name": "get_world_bank_indicator"}],
        )

    async def test_invoke_uses_only_approved_tools_and_counts_usage(self):
        agent = self.make_active_agent()
        fake_chat = AsyncMock(return_value={"answer": "指标为 5%", "tool_calls": [{"success": True}]})
        with patch("web_gateway.ollama_chat", new=fake_chat):
            payload = json.loads(
                await learned.invoke_learned_agent(agent["agent_id"], "查询指标")
            )
        self.assertEqual(payload["answer"], "指标为 5%")
        self.assertEqual(
            fake_chat.call_args.kwargs["allowed_tools"],
            {("public-environmental-health", "get_world_bank_indicator")},
        )
        self.assertEqual(lifecycle.active_reusable_agents()[0]["usage_count"], 1)

    async def test_invoke_rejects_unknown_or_pending_agents(self):
        with self.assertRaisesRegex(ValueError, "Unknown or inactive"):
            await learned.invoke_learned_agent("learned-missing", "任务")
        pending = lifecycle.propose_reusable_agent(
            {
                "name": "待审 Agent",
                "description": "尚未批准",
                "instruction": "无",
                "source_task": "无",
                "evidence_summary": "无",
                "tools": ["public-environmental-health/get_world_bank_indicator"],
            },
            {("public-environmental-health", "get_world_bank_indicator")},
        )
        self.assertEqual(pending["status"], "review_required")
        with self.assertRaisesRegex(ValueError, "Unknown or inactive"):
            await learned.invoke_learned_agent(pending["agent_id"], "任务")


if __name__ == "__main__":
    unittest.main()
