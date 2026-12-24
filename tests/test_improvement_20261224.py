import json
import os
import tempfile
import unittest
from email.message import Message
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import task_engine
import web_gateway
from resource_registry import acquisition, bindings, data_gaps, db, execution_trace, price_archive, workflow_templates


class AnswerAssessmentTests(unittest.TestCase):
    def test_partial_data_answer_is_not_refusal(self):
        answer = "公开渠道无法获取中国现货价。Sigma-Aldrich 报价 120 美元/克，规格 1 g。"
        self.assertEqual(web_gateway.assess_answer(answer)["reason"], "partial_data")
        self.assertFalse(web_gateway._is_refusal_answer(answer))

    def test_bare_refusal_is_refusal(self):
        self.assertTrue(web_gateway._is_refusal_answer("抱歉，我无法回答这个问题。"))
        self.assertTrue(web_gateway._is_refusal_answer(""))

    def test_tool_evidence_prevents_refusal(self):
        self.assertFalse(web_gateway._is_refusal_answer("无法确定。", has_tool_evidence=True))

    def test_truncated_answer_is_not_refusal(self):
        self.assertFalse(web_gateway._is_refusal_answer("无法确定，因为", truncated=True))


class ToolSelectionTests(unittest.TestCase):
    def _tools(self):
        tools, index, order = [], {}, []
        for domain in ("internet-research", "resource-intelligence", "other"):
            order.append(domain)
            for i in range(20):
                name = f"{domain.replace('-', '_')}_tool_{i}"
                if domain == "internet-research":
                    names = ["forecast_stock", "finance_quote", "search_europe_pmc"]
                    if i < len(names):
                        name = names[i]
                tools.append({"type": "function", "function": {"name": name}})
                index[name] = (domain, name)
        return tools, index, order

    def test_preferred_tools_visible_for_internet_research(self):
        tools, index, order = self._tools()
        selected = web_gateway._select_agent_tools(
            tools, index, order,
            preferred_tools=web_gateway.AGENT_PREFERRED_TOOLS["internet-research"],
        )
        names = {tool["function"]["name"] for tool in selected}
        self.assertLessEqual(len(selected), web_gateway.MAX_AGENT_TOOLS)
        self.assertIn("forecast_stock", names)
        self.assertIn("finance_quote", names)
        self.assertIn("search_europe_pmc", names)


class SecurityTests(unittest.TestCase):
    def test_static_whitelist_rejects_db_and_git(self):
        handler = object.__new__(web_gateway.GatewayHandler)
        errors = []
        handler.send_error_json = lambda status, message: errors.append((int(status), message))
        handler.serve_static("/registry.db")
        handler.serve_static("/.git/config")
        handler.serve_static("/config/models.yaml")
        self.assertEqual([status for status, _ in errors], [404, 404, 404])

    def test_same_origin_check(self):
        handler = object.__new__(web_gateway.GatewayHandler)
        handler.headers = Message()
        handler.headers["Host"] = "127.0.0.1:8765"
        self.assertTrue(handler._same_origin_request())
        handler.headers["Origin"] = "http://evil.example"
        self.assertFalse(handler._same_origin_request())
        del handler.headers["Origin"]
        handler.headers["Origin"] = "http://127.0.0.1:8765"
        self.assertTrue(handler._same_origin_request())

    def test_server_env_allowlist(self):
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "k", "GLOBALBRAIN_ADMIN_TOKEN": "t", "PATH": "x"}, clear=False):
            env = web_gateway._server_env({"id": "internet-research"})
            self.assertNotIn("OPENROUTER_API_KEY", env)
            self.assertNotIn("GLOBALBRAIN_ADMIN_TOKEN", env)
            env2 = web_gateway._server_env({"id": "model-intelligence"})
            self.assertEqual(env2.get("OPENROUTER_API_KEY"), "k")
            self.assertNotIn("GLOBALBRAIN_ADMIN_TOKEN", env2)

    def test_model_config_loads_yaml(self):
        config = web_gateway.load_model_config()
        self.assertIn("model", config)
        self.assertEqual(config.get("model"), "qwen3.5:9b")


class DatabaseAndBindingTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.db_patch = patch.object(db, "DB_PATH", Path(self.temp.name) / "registry.db")
        self.db_patch.start()

    def tearDown(self):
        self.db_patch.stop()
        self.temp.cleanup()

    def test_ensure_initial_schema_creates_resources(self):
        db.ensure_initial_schema()
        with db.connect() as conn:
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertIn("resources", tables)

    def test_verified_binding_degrades_after_three_failures(self):
        bindings.initialize()
        with db.connect() as conn:
            conn.execute(
                """INSERT INTO invocation_bindings
                   (binding_id, kind, name, purpose, spec_json, origin, status,
                    success_count, failure_count, created_at, updated_at)
                   VALUES ('b1', 'mcp', 'tool', 'purpose', '{}', 'synthesized', 'verified',
                           5, 0, '2026-12-24', '2026-12-24')"""
            )
        bindings.record_result("b1", False, "boom")
        bindings.record_result("b1", False, "boom")
        bindings.record_result("b1", False, "boom")
        with db.connect() as conn:
            row = conn.execute("SELECT status, consecutive_failures FROM invocation_bindings WHERE binding_id='b1'").fetchone()
        self.assertEqual(row["status"], "failed")
        self.assertGreaterEqual(row["consecutive_failures"], 3)

    def test_find_data_path_skips_error_keys(self):
        payload = {"errors": [{"message": "bad"}], "data": [{"value": 1}]}
        self.assertEqual(acquisition.find_data_path(payload), "data")


class DataGapAndPriceTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.env = patch.dict(os.environ, {
            "GLOBALBRAIN_REGISTRY_DB": str(Path(self.temp.name) / "registry.db"),
            "GLOBALBRAIN_PRICE_ARCHIVE_DB": str(Path(self.temp.name) / "prices.db"),
        })
        self.env.start()
        self.db_patch = patch.object(db, "DB_PATH", Path(self.temp.name) / "registry.db")
        self.db_patch.start()

    def tearDown(self):
        self.db_patch.stop()
        self.env.stop()
        self.temp.cleanup()

    def test_data_gaps_record_and_summary(self):
        gap_id = data_gaps.record_gap("heparin", "no_public_quotes", "0 quotes", ["Sigma"], ["heparin price"])
        self.assertIsInstance(gap_id, int)
        self.assertEqual(data_gaps.summary()["total"], 1)
        self.assertEqual(data_gaps.recent_gaps(5)[0]["product_query"], "heparin")

    def test_normalize_pack(self):
        self.assertEqual(price_archive.normalize_pack("1mg"), "1 mg")
        self.assertEqual(price_archive.normalize_pack("  10  mg "), "10 mg")

    def test_quote_range_by_pack(self):
        quotes = [
            {"price": 100, "currency": "USD", "pack_size": "1 mg", "vendor": "A", "region": "US"},
            {"price": 120, "currency": "USD", "pack_size": "1 mg", "vendor": "B", "region": "EU"},
            {"price": 900, "currency": "USD", "pack_size": "10 mg", "vendor": "A", "region": "US"},
        ]
        summary = price_archive.quote_range(quotes)
        usd = summary.get("USD") or next(iter(summary.values()))
        self.assertIn("by_pack", usd)
        packs = {item["pack_size"]: item for item in usd["by_pack"]}
        self.assertIn("1 mg", packs)
        self.assertIn("10 mg", packs)
        self.assertEqual(packs["1 mg"]["vendor_count"], 2)


class EvidenceAndClaimTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.db_patch = patch.object(db, "DB_PATH", Path(self.temp.name) / "registry.db")
        self.db_patch.start()
        execution_trace.initialize_schema()

    def tearDown(self):
        self.db_patch.stop()
        self.temp.cleanup()

    def test_claim_evidence_and_artifact(self):
        with execution_trace.execution_task("task-claims") as task_id:
            execution_trace.record_claim_evidence(task_id, "布伦特原油价格为 80 美元")
            digest = execution_trace.record_artifact("forecast", "raw output")
        execution = execution_trace.get_task_execution(task_id)
        self.assertEqual(len(execution["claims"]), 1)
        self.assertEqual(len(digest), 64)

    def test_claim_check_flags_unknown_identifiers(self):
        evidence = [{"pmid": "12345678", "url": "https://example.org/a"}]
        result = task_engine.claim_check("见 PMID: 12345678 与 PMID: 87654321，另见 https://example.org/b。", evidence)
        self.assertEqual(result["unsupported_identifiers"], ["87654321", "https://example.org/b"])


class WorkflowAndEvalTests(unittest.TestCase):
    def test_workflow_template_matches_pricing_question(self):
        template = workflow_templates.match_template("Sigma 的 rapamycin 原料价格是多少？")
        self.assertIsNotNone(template)
        self.assertEqual(template["id"], "data_availability_pricing")
        self.assertIsNone(workflow_templates.match_template("介绍一下 EGFR 的文献"))

    def test_eval_dry_run_checks(self):
        from scripts import run_eval
        report = run_eval.dry_run()
        self.assertTrue(all(report["checks"].values()))
        self.assertGreaterEqual(report["golden_count"], 15)

    def test_score_answer_abstention(self):
        from scripts import run_eval
        case = {"expect": "abstain", "forbidden": ["元/千克"]}
        self.assertTrue(run_eval.score_answer(case, "公开渠道无法获取成交价，数据缺口。")["passed"])
        self.assertFalse(run_eval.score_answer(case, "价格约为 120 元/千克")["passed"])


class DocsConsistencyTests(unittest.TestCase):
    def test_key_docs_exist_and_mention_model(self):
        root = Path(__file__).resolve().parent.parent
        self.assertTrue((root / "docs" / "DECISIONS.md").exists())
        self.assertTrue((root / "docs" / "BIOARK_IMPROVEMENT_PLAN_20261224.md").exists())
        readme = (root / "README.md").read_text(encoding="utf-8")
        self.assertIn("qwen3.5:9b", readme)
        self.assertNotIn("261 个", readme)


if __name__ == "__main__":
    unittest.main()
