import asyncio
import ast
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from resource_registry import db, lifecycle


class ResourceLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.db_path = self.root / "registry.db"
        self.generated = self.root / "generated"
        self.db_patch = patch.object(db, "DB_PATH", self.db_path)
        self.db_patch.start()
        lifecycle.initialize_schema()
        with db.connect() as conn:
            conn.execute(
                """CREATE TABLE resources (
                    resource_id TEXT PRIMARY KEY,
                    resource_name TEXT NOT NULL,
                    source_url TEXT,
                    original_license TEXT
                )"""
            )
            conn.execute(
                "INSERT INTO resources VALUES (?, ?, ?, ?)",
                ("GB-TEST", "Test Source", "https://data.example.org", "CC-BY-4.0"),
            )

    def tearDown(self):
        self.db_patch.stop()
        self.temp_dir.cleanup()

    def create_candidate(self):
        return lifecycle.create_candidate(
            {
                "resource_name": "Example Research API",
                "source_url": "https://example.org",
                "domain_name": "科研证据与药物发现",
                "description": "Open research records",
                "license": "CC-BY-4.0",
                "access_method": "REST API",
            }
        )

    def set_candidate_assessment(self, candidate_id, decision="candidate"):
        assessment = {
            "decision": decision,
            "adapter_strategy": "rest_api",
            "tool_proposals": [{"name": "search_records", "purpose": "Search records"}],
        }
        with db.connect() as conn:
            conn.execute(
                """UPDATE resource_candidates SET status = ?, evaluation_json = ?
                   WHERE candidate_id = ?""",
                (decision, json.dumps(assessment), candidate_id),
            )

    def test_discovery_persists_candidate_and_rejects_nonpublic_urls(self):
        candidate = self.create_candidate()
        overview = lifecycle.lifecycle_overview()
        self.assertEqual(candidate["status"], "discovered")
        self.assertEqual(overview["candidates"][0]["candidate_id"], candidate["candidate_id"])
        self.assertEqual(overview["agents"][0]["id"], "resource_intelligence")
        for unsafe in (
            "http://example.org",
            "https://user:password@example.org",
            "https://127.0.0.1",
            "https://localhost/private",
        ):
            with self.subTest(url=unsafe), self.assertRaises(ValueError):
                lifecycle.create_candidate(
                    {
                        "resource_name": "Unsafe",
                        "source_url": unsafe,
                        "domain_name": "测试",
                    }
                )

    def test_intelligence_evaluation_persists_structured_review(self):
        candidate = self.create_candidate()
        assessment = {
            "resource_id": candidate["candidate_id"],
            "decision": "investigate",
            "adapter_strategy": "unknown",
            "rationale": "Need API evidence.",
        }
        with patch(
            "scripts.agent_resource_onboarding.assess_batch",
            new=AsyncMock(return_value=[assessment]),
        ):
            result = asyncio.run(
                lifecycle.evaluate_candidate(candidate["candidate_id"], "qwen3.5:9b", "http://127.0.0.1:11434")
            )
        self.assertEqual(result["assessment"]["decision"], "investigate")
        with db.connect() as conn:
            row = conn.execute(
                "SELECT status, evaluation_json FROM resource_candidates WHERE candidate_id = ?",
                (candidate["candidate_id"],),
            ).fetchone()
            run = conn.execute(
                "SELECT status FROM resource_agent_runs WHERE action = 'evaluate'"
            ).fetchone()
        self.assertEqual(row["status"], "investigate")
        self.assertEqual(json.loads(row["evaluation_json"])["rationale"], "Need API evidence.")
        self.assertEqual(run["status"], "completed")

    def test_builder_generates_static_checked_scaffold_and_requires_human_review(self):
        candidate = self.create_candidate()
        with self.assertRaisesRegex(ValueError, "recommend candidate"):
            lifecycle.build_connector(
                {
                    "candidate_id": candidate["candidate_id"],
                    "endpoint": "https://api.example.org/search",
                    "tool_name": "search_records",
                    "purpose": "Search records.",
                }
            )

        self.set_candidate_assessment(candidate["candidate_id"])
        with (
            patch.object(lifecycle, "GENERATED_CONNECTORS", self.generated),
            patch.object(lifecycle, "PROJECT_ROOT", self.root),
        ):
            proposal = lifecycle.build_connector(
                {
                    "candidate_id": candidate["candidate_id"],
                    "endpoint": "https://api.example.org/search",
                    "tool_name": "search_records",
                    "purpose": "Search records.",
                }
            )
            server_path = self.root / proposal["server_path"]
            self.assertTrue(server_path.is_file())
            ast.parse(server_path.read_text(encoding="utf-8"))
            self.assertEqual(proposal["status"], "review_required")
            self.assertIn("not executed", proposal["validation"])
            with db.connect() as conn:
                registry_entry = conn.execute(
                    "SELECT status FROM mcp_registry_entries WHERE proposal_id = ?",
                    (proposal["proposal_id"],),
                ).fetchone()
            self.assertEqual(registry_entry["status"], "staged_for_review")

            with self.assertRaisesRegex(ValueError, "review note"):
                lifecycle.approve_connector(proposal["proposal_id"], "")
            approved = lifecycle.approve_connector(
                proposal["proposal_id"], "Reviewed endpoint, license, and generated code."
            )
        self.assertEqual(approved["status"], "approved_for_manual_release")
        self.assertIn("remains disabled", approved["note"])

    def test_builder_rejects_unsafe_endpoint_and_non_rest_strategy(self):
        candidate = self.create_candidate()
        self.set_candidate_assessment(candidate["candidate_id"])
        base = {
            "candidate_id": candidate["candidate_id"],
            "tool_name": "search_records",
            "purpose": "Search records.",
        }
        for changes, expected in (
            ({"endpoint": "https://127.0.0.1/api"}, "Private"),
            ({"endpoint": "http://api.example.org"}, "public HTTPS"),
            ({"endpoint": "https://api.example.org", "strategy": "manual_link"}, "rest_api"),
        ):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, expected):
                lifecycle.build_connector({**base, "endpoint": "https://api.example.org", **changes})

    def test_monitor_only_checks_registered_sources_and_records_runs(self):
        async def fake_check(resource, _semaphore):
            return {
                "resource_id": resource["resource_id"],
                "resource_name": resource["resource_name"],
                "status": "healthy",
                "http_status": 200,
                "response_ms": 12,
                "change_detected": False,
                "detail": "test",
            }

        with patch.object(lifecycle, "_check_source", side_effect=fake_check) as check:
            result = asyncio.run(lifecycle.monitor_resources(1))
        check.assert_awaited_once()
        self.assertEqual(result["checked_count"], 1)
        self.assertEqual(result["healthy_count"], 1)
        self.assertIn("no body fetch", result["scope"])
        with self.assertRaises(ValueError):
            asyncio.run(lifecycle.monitor_resources(26))

    def test_monitor_adds_https_scheme_to_legacy_bare_source_url(self):
        requests = []

        class FakeResponse:
            status_code = 200
            headers = {}

        class FakeClient:
            def __init__(self, **_kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def head(self, url):
                requests.append(url)
                return FakeResponse()

        with (
            patch.object(lifecycle, "_resolve_public_host", return_value=True),
            patch("resource_registry.lifecycle.httpx.AsyncClient", FakeClient),
        ):
            result = asyncio.run(
                lifecycle._check_source(
                    {
                        "resource_id": "GB-TEST",
                        "resource_name": "Test Source",
                        "source_url": "data.example.org",
                    },
                    asyncio.Semaphore(1),
                )
            )

        self.assertEqual(requests, ["https://data.example.org"])
        self.assertEqual(result["status"], "healthy")

    def test_knowledge_graph_ingestion_is_idempotent_and_requires_evidence(self):
        payload = {
            "source_resource_id": "GB-TEST",
            "entities": [
                {"external_id": "disease", "type": "Disease", "name": "Example disease", "evidence": "Registry record 1."},
                {"external_id": "drug", "type": "Drug", "name": "Example drug", "evidence": "Registry record 2."},
            ],
            "relations": [
                {
                    "subject": "drug",
                    "predicate": "investigated_for",
                    "object": "disease",
                    "evidence": "Study record links the drug and disease.",
                }
            ],
            "events": [
                {
                    "type": "clinical_study",
                    "summary": "Example study initiated",
                    "occurred_at": "2025-01-01",
                    "evidence": "Study record states initiation date.",
                }
            ],
        }
        first = lifecycle.ingest_knowledge(payload)
        second = lifecycle.ingest_knowledge(payload)
        self.assertEqual(first["entity_count"], 2)
        self.assertEqual(first["relation_count"], 1)
        self.assertEqual(first["event_count"], 1)
        self.assertEqual(second["relation_count"], 0)
        self.assertEqual(second["event_count"], 0)
        overview = lifecycle.lifecycle_overview()["knowledge_graph"]
        self.assertEqual(overview, {"knowledge_entities": 2, "knowledge_relations": 1, "knowledge_events": 1})
        with db.connect() as conn:
            conn.execute(
                "INSERT INTO resources VALUES (?, ?, ?, ?)",
                ("GB-OTHER", "Another Test Source", "https://other.example.org", "CC0"),
            )
        second_source_payload = json.loads(json.dumps(payload))
        second_source_payload["source_resource_id"] = "GB-OTHER"
        second_source_payload["entities"][0]["evidence"] = "Independent source confirms the disease."
        second_source_payload["relations"][0]["evidence"] = "Independent source confirms this relation."
        second_source_payload["events"][0]["evidence"] = "Independent source confirms the event."
        merged = lifecycle.ingest_knowledge(second_source_payload)
        self.assertEqual(merged["relation_count"], 0)
        self.assertEqual(merged["event_count"], 0)
        with db.connect() as conn:
            for table in ("knowledge_entities", "knowledge_relations", "knowledge_events"):
                record = conn.execute(f"SELECT provenance_json FROM {table} LIMIT 1").fetchone()
                provenance = json.loads(record["provenance_json"])
                self.assertEqual(
                    {item["source_resource_id"] for item in provenance},
                    {"GB-TEST", "GB-OTHER"},
                )
                self.assertTrue(all(item["evidence"] for item in provenance))

        invalid = {
            "source_resource_id": "GB-TEST",
            "entities": [{"type": "Disease", "name": "Unsupported", "properties": {}}],
        }
        with self.assertRaisesRegex(ValueError, "source evidence"):
            lifecycle.ingest_knowledge(invalid)

    def test_reusable_agent_proposal_requires_successful_tools_and_human_approval(self):
        payload = {
            "name": "文献趋势分析 Agent",
            "description": "检索并归纳特定主题的最新文献",
            "instruction": "使用文献检索工具，归纳研究主题、证据和局限。",
            "source_task": "分析某主题的研究进展",
            "evidence_summary": "成功检索到带摘要和 DOI 的相关论文。",
            "tools": ["research-drug-discovery/search_literature"],
        }
        verified = {("research-drug-discovery", "search_literature")}
        with self.assertRaisesRegex(ValueError, "not successfully used"):
            lifecycle.propose_reusable_agent(
                {**payload, "tools": ["internet-research/search_crossref"]},
                verified,
            )

        proposal = lifecycle.propose_reusable_agent(payload, verified)
        self.assertEqual(proposal["status"], "review_required")
        self.assertEqual(lifecycle.active_reusable_agents(), [])
        self.assertEqual(
            lifecycle.lifecycle_overview()["reusable_agents"][0]["agent_id"],
            proposal["agent_id"],
        )
        with self.assertRaisesRegex(ValueError, "human review note"):
            lifecycle.approve_reusable_agent(proposal["agent_id"], "")

        approved = lifecycle.approve_reusable_agent(
            proposal["agent_id"], "核验职责与只读文献工具范围"
        )
        self.assertEqual(approved["status"], "active")
        lifecycle.increment_reusable_agent_usage(proposal["agent_id"])
        active = lifecycle.active_reusable_agents()
        self.assertEqual(active[0]["agent_id"], proposal["agent_id"])
        self.assertEqual(active[0]["usage_count"], 1)
        self.assertEqual(active[0]["tools"], [{"server_id": "research-drug-discovery", "tool_name": "search_literature"}])

    def test_automatic_gap_discovery_creates_reviewable_candidates(self):
        proposed = {
            "resource_name": "Open Health Indicators",
            "source_url": "https://data.example.org",
            "domain_name": "公共卫生",
            "description": "开放指标数据",
            "license": "CC-BY-4.0",
            "access_method": "REST API",
            "rationale": "可补足公共卫生指标缺口",
        }
        with patch(
            "scripts.capability_gap_discovery.discover_candidates",
            new=AsyncMock(return_value=[proposed]),
        ):
            result = asyncio.run(
                lifecycle.discover_from_gap(
                    {"gap_description": "缺少最新卫生指标", "max_candidates": 1},
                    "qwen3.5:9b",
                    "http://127.0.0.1:11434",
                )
            )
        self.assertEqual(result["generated_count"], 1)
        with db.connect() as conn:
            row = conn.execute(
                "SELECT description FROM resource_candidates WHERE candidate_id = ?",
                (result["candidates"][0]["candidate_id"],),
            ).fetchone()
            run = conn.execute(
                "SELECT status FROM resource_agent_runs WHERE action = 'discover_from_gap'"
            ).fetchone()
        self.assertIn("[自动发现依据]", row["description"])
        self.assertEqual(run["status"], "completed")
        self.assertEqual(lifecycle.lifecycle_overview()["candidates"][0]["status"], "discovered")

    def test_auto_approve_env_activates_learned_agent(self):
        payload = {
            "name": "指标检索 Agent",
            "description": "查询公开卫生指标",
            "instruction": "使用已验证的指标工具回答。",
            "source_task": "查询某国卫生支出",
            "evidence_summary": "工具成功返回带来源的指标数据。",
            "tools": ["public-environmental-health/get_world_bank_indicator"],
        }
        verified = {("public-environmental-health", "get_world_bank_indicator")}
        with patch.dict(os.environ, {"GLOBALBRAIN_AUTO_APPROVE_LEARNED_AGENTS": "true"}):
            proposal = lifecycle.propose_reusable_agent(payload, verified)
        self.assertTrue(proposal["auto_approved"])
        self.assertEqual(proposal["status"], "active")
        self.assertEqual(
            lifecycle.active_reusable_agents()[0]["agent_id"], proposal["agent_id"]
        )


if __name__ == "__main__":
    unittest.main()
