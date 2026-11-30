import unittest
from datetime import datetime, timezone

from scripts.evaluate_resource_callability import build_assessment


class ResourceCallabilityTests(unittest.TestCase):
    def setUp(self):
        self.registry = [
            {
                "resource_id": "GB-TEST",
                "resource_name": "World Bank Open Data",
                "domain_code": "F",
                "domain_name": "社会与治理",
                "module_code": "F1",
                "module_name": "人口统计",
                "source_url": "https://data.worldbank.org",
                "asset_category": "开放数据服务",
                "function_description": "查询人口、经济和发展指标",
                "tech_stack": "REST API",
                "original_license": "CC BY 4.0",
            }
        ]
        self.mappings = [
            {
                "resource_key": "res-test",
                "资源/工具名称": "World Bank Open Data",
                "一级域代码": "F",
                "二级模块代码": "F1",
                "健康业务能力ID": "CAP-08",
                "建议归属MCP Server": "population-health-mcp",
                "建设优先级": "P1",
            }
        ]
        self.classifications = [
            {
                "resource_id": "res-test",
                "resource_name": "World Bank Open Data",
                "domain_code": "F",
                "module_code": "F1",
                "resource_category": "data_service",
                "resource_type": "数据服务",
                "access_method": "web_portal",
                "adapter_type": "web_adapter",
                "auth_type": "待核验",
                "license": "open",
                "classification_confidence": "0.9",
            }
        ]
        self.onboarding = [
            {
                "resource_key": "res-test",
                "建设优先级": "P1",
            }
        ]
        self.url_audits = [
            {
                "resource_id": "GB-TEST",
                "url_status": "reachable",
                "http_status": "200",
                "checked_at": "2026-11-18T00:00:00+00:00",
            }
        ]

    def test_build_assessment_distinguishes_partial_api_from_metadata_search(self):
        rows, summary = build_assessment(
            self.registry,
            self.mappings,
            self.classifications,
            self.onboarding,
            self.url_audits,
            now=datetime(2026, 11, 18, 1, tzinfo=timezone.utc),
        )

        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertTrue(row["registry_metadata_searchable_via_mcp"])
        self.assertTrue(row["underlying_resource_api_connected_via_mcp"])
        self.assertEqual(row["implemented_tool"], "get_world_bank_indicator")
        self.assertEqual(row["mcp_adapter_status"], "partial_live_adapter")
        self.assertEqual(row["asset_category"], "开放数据服务")
        self.assertEqual(row["function_description"], "查询人口、经济和发展指标")
        self.assertEqual(row["tech_stack"], "REST API")
        self.assertEqual(row["original_license"], "CC BY 4.0")
        self.assertFalse(row["url_audit_is_stale"])
        self.assertEqual(summary["model_answer_gain_measured_count"], 0)

    def test_build_assessment_fails_on_missing_row_evidence(self):
        with self.assertRaisesRegex(RuntimeError, "one-to-one"):
            build_assessment(
                self.registry,
                self.mappings,
                self.classifications,
                [],
                self.url_audits,
            )

    def test_registry_only_resource_does_not_claim_underlying_api(self):
        self.registry[0]["resource_name"] = "Example SDK"
        self.mappings[0]["资源/工具名称"] = "Example SDK"
        self.classifications[0]["resource_name"] = "Example SDK"
        self.classifications[0]["adapter_type"] = "repository_adapter"

        rows, _summary = build_assessment(
            self.registry,
            self.mappings,
            self.classifications,
            self.onboarding,
            self.url_audits,
        )

        self.assertTrue(rows[0]["registry_metadata_searchable_via_mcp"])
        self.assertFalse(rows[0]["underlying_resource_api_connected_via_mcp"])
        self.assertEqual(rows[0]["mcp_adapter_status"], "registry_metadata_only")
        self.assertEqual(rows[0]["model_answer_gain_status"], "not_measured")


if __name__ == "__main__":
    unittest.main()
