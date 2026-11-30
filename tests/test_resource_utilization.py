import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from resource_registry import db, taxonomy
import web_gateway


def _seed_registry(conn):
    """Create a minimal resources table with representative catalogue rows."""
    conn.execute(
        """CREATE TABLE resources (
            resource_id TEXT PRIMARY KEY, domain_code TEXT, domain_name TEXT,
            module_code TEXT, module_name TEXT, resource_name TEXT,
            asset_category TEXT, function_description TEXT, tech_stack TEXT,
            original_license TEXT, source_url TEXT, connector_status TEXT,
            resource_type TEXT, access_method TEXT, auth_type TEXT,
            verification_note TEXT, raw_json TEXT
        )"""
    )
    rows = [
        ("GB-WB", "D", "经济与产业层", "D1", "宏观经济", "World Bank Open Data",
         "发展指标", "全球发展指标", "Python/REST", "开放", "data.worldbank.org", "未评估"),
        ("GB-FAO", "B", "地球系统层", "B1", "农业", "FAOSTAT",
         "农业统计", "全球农业统计", "REST", "CC-BY", "fao.org/faostat", "未评估"),
        ("GB-RDK", "G", "生命科学层", "G1", "化学信息学", "RDKit",
         "分子库", "分子描述符计算", "Python", "BSD-3-Clause", "github.com/rdkit/rdkit", "未评估"),
    ]
    for row in rows:
        conn.execute(
            """INSERT INTO resources
               (resource_id, domain_code, domain_name, module_code, module_name,
                resource_name, asset_category, function_description, tech_stack,
                original_license, source_url, connector_status, verification_note)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '原表导入')""",
            row,
        )


class TaxonomyTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "registry.db"
        self.db_patch = patch.object(db, "DB_PATH", self.db_path)
        self.db_patch.start()
        taxonomy.ensure_schema()
        with db.connect() as conn:
            _seed_registry(conn)

    def tearDown(self):
        self.db_patch.stop()
        self.temp_dir.cleanup()

    def test_classifier_detects_api_library_and_verified_binding(self):
        with db.connect() as conn:
            rows = {r["resource_name"]: dict(r) for r in conn.execute("SELECT * FROM resources")}
        wb = taxonomy.classify_row(rows["World Bank Open Data"])
        fao = taxonomy.classify_row(rows["FAOSTAT"])
        rdkit = taxonomy.classify_row(rows["RDKit"])
        self.assertEqual(wb["integration_grade"], "L3_verified_live")
        self.assertEqual(wb["access_method"], "rest_api")
        self.assertEqual(fao["integration_grade"], "L2_api_endpoint_known")
        self.assertEqual(rdkit["integration_grade"], "L1_installable_library")
        self.assertEqual(rdkit["resource_type"], "library")
        self.assertTrue(wb["grade_evidence"])

    def test_backfill_writes_taxonomy_and_resource_columns(self):
        result = taxonomy.backfill_classification()
        self.assertEqual(result["total"], 3)
        with db.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM resource_taxonomy").fetchone()[0], 3)
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM resources WHERE resource_type IS NOT NULL").fetchone()[0], 3
            )
            grade = conn.execute(
                "SELECT integration_grade FROM resource_taxonomy WHERE resource_id = 'GB-WB'"
            ).fetchone()[0]
        self.assertEqual(grade, "L3_verified_live")

    def test_dry_run_does_not_write(self):
        taxonomy.backfill_classification(dry_run=True)
        with db.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM resource_taxonomy").fetchone()[0], 0)


class RegistryMcpToolTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "registry.db"
        self.db_patch = patch.object(db, "DB_PATH", self.db_path)
        self.db_patch.start()
        taxonomy.ensure_schema()
        with db.connect() as conn:
            _seed_registry(conn)
        taxonomy.backfill_classification()

    def tearDown(self):
        self.db_patch.stop()
        self.temp_dir.cleanup()

    def test_coverage_report_and_taxonomy_filter(self):
        from mcp_servers import registry_server

        report = json.loads(registry_server.resource_coverage_report())
        self.assertEqual(report["catalogue_total"], 3)
        self.assertEqual(report["integration_grades"]["L3_verified_live"], 1)
        filtered = json.loads(registry_server.search_resources_by_taxonomy(
            integration_grade="L2_api_endpoint_known"
        ))
        self.assertEqual(filtered["count"], 1)
        self.assertEqual(filtered["results"][0]["resource_name"], "FAOSTAT")

    def test_callability_reports_binding_and_capability(self):
        from mcp_servers import registry_server

        payload = json.loads(registry_server.resource_callability(resource_id="GB-WB"))
        self.assertTrue(payload["taxonomy"]["integration_grade"] == "L3_verified_live")
        self.assertEqual(payload["verified_tool_binding"]["tool_name"], "get_world_bank_indicator")


class ResourceBridgeTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "registry.db"
        self.db_patch = patch.object(db, "DB_PATH", self.db_path)
        self.db_patch.start()
        taxonomy.ensure_schema()
        with db.connect() as conn:
            _seed_registry(conn)
        taxonomy.backfill_classification()

    def tearDown(self):
        self.db_patch.stop()
        self.temp_dir.cleanup()

    def test_action_plan_distinguishes_ready_and_candidate(self):
        from mcp_servers import resource_bridge_server

        ready = json.loads(resource_bridge_server.resource_action_plan(resource_id="GB-WB"))
        candidate = json.loads(resource_bridge_server.resource_action_plan(resource_id="GB-FAO"))
        self.assertTrue(ready["can_call_now"])
        self.assertEqual(ready["tool_name"], "get_world_bank_indicator")
        self.assertFalse(candidate["can_call_now"])
        self.assertIn("核验", candidate["next_step"])
        self.assertIn("人工审批", candidate["next_step"])

    def test_task_search_ranks_relevant_resource(self):
        from mcp_servers import resource_bridge_server

        payload = json.loads(resource_bridge_server.find_resources_for_task(
            "全球发展指标数据 API", limit=3
        ))
        self.assertGreater(payload["count"], 0)
        self.assertIn("World Bank", payload["results"][0]["resource_name"])

    def test_export_catalog_respects_grade_filter(self):
        from mcp_servers import resource_bridge_server

        payload = json.loads(resource_bridge_server.export_resource_catalog(grade="L3_verified_live"))
        self.assertEqual(payload["count"], 1)
        self.assertEqual(payload["resources"][0]["resource_id"], "GB-WB")


class UtilizationApiTests(unittest.TestCase):
    def test_utilization_endpoint_uses_payload(self):
        handler = object.__new__(web_gateway.GatewayHandler)
        handler.path = "/api/resource-utilization"
        handler.send_json = Mock()
        payload = {"ok": True, "total_resources": 619, "grades": [], "by_domain": [],
                   "capability_mapped_resources": 591, "capability_domains": 12,
                   "planned_mcp_servers_in_workbook": 16, "verified_tool_bindings": []}
        with patch.object(web_gateway, "resource_utilization_payload", return_value=payload):
            web_gateway.GatewayHandler.do_GET(handler)
        status, result = handler.send_json.call_args.args
        self.assertEqual(status, web_gateway.HTTPStatus.OK)
        self.assertEqual(result["total_resources"], 619)

    def test_payload_reports_missing_backfill(self):
        # Direct check with a fresh temp DB without taxonomy tables.
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name) / "empty.db"
        with patch.object(db, "DB_PATH", path):
            with db.connect() as conn:
                conn.execute("CREATE TABLE resources (resource_id TEXT)")
            result = web_gateway.resource_utilization_payload()
        self.assertFalse(result["ok"])
        self.assertIn("taxonomy", result["error"])


if __name__ == "__main__":
    unittest.main()
