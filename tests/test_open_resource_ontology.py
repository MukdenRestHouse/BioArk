import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from resource_registry import db, open_resource_ontology as ontology


class OpenResourceOntologyTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_patch = patch.object(db, "DB_PATH", Path(self.temp_dir.name) / "registry.db")
        self.db_patch.start()
        ontology.initialize()
        with db.connect() as conn:
            conn.execute(
                """CREATE TABLE resources (
                    resource_id TEXT PRIMARY KEY,
                    resource_name TEXT NOT NULL,
                    function_description TEXT,
                    asset_category TEXT,
                    domain_name TEXT
                )"""
            )
            conn.execute(
                "INSERT INTO resources VALUES (?, ?, ?, ?, ?)",
                ("BIO-1", "Existing Tool", "Searches protein records", "API", "生命科学层"),
            )

    def tearDown(self):
        self.db_patch.stop()
        self.temp_dir.cleanup()

    def test_initialize_migrates_existing_registry_provider_column(self):
        with db.connect() as conn:
            conn.execute("DROP TABLE open_resource_registry")
            conn.execute(
                """CREATE TABLE open_resource_registry (
                    resource_id TEXT PRIMARY KEY,
                    official_url TEXT NOT NULL DEFAULT '',
                    validation_status TEXT NOT NULL DEFAULT 'candidate_unverified',
                    updated_at TEXT NOT NULL
                )"""
            )
        ontology.initialize()
        with db.connect() as conn:
            columns = {
                row["name"] for row in conn.execute(
                    "PRAGMA table_info(open_resource_registry)"
                ).fetchall()
            }
        self.assertIn("provider", columns)

    def test_existing_catalog_sync_adds_name_and_purpose_without_claiming_callability(self):
        self.assertEqual(ontology.sync_existing_resource_catalog(), 1)
        result = ontology.search_ontology("protein")
        self.assertEqual(result["count"], 1)
        resource = result["resources"][0]
        self.assertEqual(resource["name"], "Existing Tool")
        self.assertEqual(resource["purpose"], "Searches protein records")
        self.assertEqual(resource["validation_status"], "candidate_unverified")
        self.assertTrue(
            any(
                edge["predicate"] == "BELONGS_TO"
                for edge in result["relationships"]
                if edge["subject_id"] == resource["entity_id"]
            )
        )
        with db.connect() as conn:
            registry = conn.execute(
                "SELECT official_url, validation_status, pricing_model FROM open_resource_registry"
            ).fetchone()
        self.assertEqual(registry["official_url"], "")
        self.assertEqual(registry["validation_status"], "candidate_unverified")
        self.assertEqual(registry["pricing_model"], "unknown")

    def test_existing_catalog_sync_normalizes_unique_urls_and_keeps_shared_urls_unclaimed(self):
        with db.connect() as conn:
            conn.executemany(
                "INSERT INTO resources VALUES (?, ?, ?, ?, ?)",
                [
                    ("BIO-2", "Unique Tool", "Does a unique task", "API", "生命科学层"),
                    ("BIO-3", "Shared Tool A", "First tool", "API", "生命科学层"),
                    ("BIO-4", "Shared Tool B", "Second tool", "API", "社会与治理层"),
                    ("BIO-5", "No Source", "No source URL", "API", "通用技术底座"),
                    ("BIO-6", "Shared Tool A", "Duplicate catalogue row", "API", "社会与治理层"),
                ],
            )
            conn.execute("ALTER TABLE resources ADD COLUMN source_url TEXT")
            conn.execute(
                "UPDATE resources SET source_url = CASE resource_id "
                "WHEN 'BIO-2' THEN 'api.unique.example/v1' "
                "WHEN 'BIO-3' THEN 'shared.example' "
                "WHEN 'BIO-4' THEN 'shared.example' "
                "WHEN 'BIO-6' THEN 'alternate.example' "
                "WHEN 'BIO-5' THEN '—' ELSE '' END"
            )
        self.assertEqual(ontology.sync_existing_resource_catalog(), 6)
        with db.connect() as conn:
            urls = {
                row["name"]: row["official_url"]
                for row in conn.execute(
                    """SELECT e.name, r.official_url FROM open_resource_registry r
                       JOIN resource_ontology_entities e ON e.entity_id = r.resource_id
                       WHERE e.entity_type = 'Resource'"""
                )
            }
            source_rows, source_entities = conn.execute(
                "SELECT COUNT(*), COUNT(DISTINCT entity_id) FROM resource_catalog_sources"
            ).fetchone()
            duplicate_mapping = conn.execute(
                "SELECT source_url FROM resource_catalog_sources WHERE resource_id = 'BIO-6'"
            ).fetchone()["source_url"]
        self.assertEqual(urls["Unique Tool"], "https://api.unique.example/v1")
        self.assertEqual(urls["Shared Tool A"], "")
        self.assertEqual(urls["Shared Tool B"], "")
        self.assertEqual(urls["No Source"], "")
        self.assertEqual((source_rows, source_entities), (6, 5))
        self.assertEqual(duplicate_mapping, "https://alternate.example")
        self.assertEqual(ontology.search_ontology("unique task")["resources"][0]["name"], "Unique Tool")

    def test_ontology_search_uses_fts_and_preserves_substring_fallback(self):
        ontology.register_resource(
            {
                "resource_name": "Proteomics Catalog",
                "purpose": "Searches protein records and sequence annotations.",
                "resource_type": "API",
                "official_url": "https://proteomics.example.org",
            }
        )
        self.assertEqual(ontology.search_ontology("sequence annotations")["count"], 1)
        matches = ontology.search_ontology("tein records")["resources"]
        self.assertIn("Proteomics Catalog", [item["name"] for item in matches])

    def test_search_supports_resource_type_domain_and_offset_without_resync(self):
        ontology.sync_existing_resource_catalog()
        for name, url in (
            ("Alpha Tool", "https://alpha.example.org"),
            ("Beta Tool", "https://beta.example.org"),
        ):
            ontology.register_resource(
                {
                    "resource_name": name,
                    "purpose": "A searchable tool",
                    "resource_type": "API",
                    "domains": ["Test Domain"],
                    "official_url": url,
                }
            )

        first_page = ontology.search_ontology(
            limit=1, entity_types=("Resource", "API"), sync_catalog=False
        )
        second_page = ontology.search_ontology(
            limit=1,
            offset=1,
            entity_types=("Resource", "API"),
            sync_catalog=False,
        )
        domain_results = ontology.search_ontology(
            entity_types=("Resource", "API"),
            domain="Test Domain",
            sync_catalog=False,
        )

        self.assertEqual(first_page["total_count"], 3)
        self.assertEqual(first_page["count"], 1)
        self.assertEqual(second_page["offset"], 1)
        self.assertNotEqual(
            first_page["resources"][0]["entity_id"],
            second_page["resources"][0]["entity_id"],
        )
        self.assertEqual(domain_results["total_count"], 2)
        self.assertIn(
            first_page["resources"][0]["entity_type"],
            {"Resource", "API"},
        )

    def test_registry_keeps_compact_ontology_separate_from_detailed_metadata(self):
        result = ontology.register_resource(
            {
                "resource_name": "Open Protein API",
                "purpose": "Searches and retrieves protein sequence records.",
                "resource_type": "API",
                "official_url": "https://api.example.org",
                "provider": "Open Protein Consortium",
                "api_documentation": "https://api.example.org/docs",
                "domains": ["生命科学层", "科研证据与药物发现"],
                "capabilities": ["protein sequence search"],
                "pricing_model": "unknown",
                "license": "unknown",
                "validation_status": "candidate_unverified",
                "verification_evidence": [
                    {
                        "url": "https://api.example.org/docs",
                        "claim": "Official API documentation reviewed.",
                        "method": "documentation_review",
                        "result": "observed",
                    }
                ],
                "confidence": 0.4,
            }
        )
        search = ontology.search_ontology("Open Protein")
        record = next(item for item in search["resources"] if item["resource_id"] == result["resource_id"])
        self.assertEqual(
            {key for key in ("entity_type", "name", "purpose") if key in record},
            {"entity_type", "name", "purpose"},
        )
        self.assertEqual(record["pricing_model"], "unknown")
        self.assertEqual(record["provider"], "Open Protein Consortium")
        self.assertEqual(set(record["domains"]), {"生命科学层", "科研证据与药物发现"})
        self.assertEqual(result["ontology_fields"], ["name", "purpose", "entity_type"])
        self.assertEqual(
            sum(edge["predicate"] == "BELONGS_TO" for edge in search["relationships"]),
            2,
        )
        self.assertTrue(any(edge["predicate"] == "PROVIDES" for edge in search["relationships"]))
        self.assertTrue(any(edge["predicate"] == "EVALUATED_BY" for edge in search["relationships"]))

    def test_unverified_resource_cannot_be_marked_verified_callable(self):
        payload = {
            "resource_name": "Unverified API",
            "purpose": "Provides an API.",
            "resource_type": "API",
            "official_url": "https://api.example.net",
            "validation_status": "verified_callable",
            "verification_evidence": [
                {
                    "url": "https://api.example.net/docs",
                    "claim": "Documentation describes an API",
                    "method": "documentation_review",
                    "result": "passed",
                }
            ],
        }
        with self.assertRaisesRegex(ValueError, "requires a passed runtime_api_call"):
            ontology.register_resource(payload)

    def test_actual_successful_runtime_evidence_is_required_for_callable_status(self):
        payload = {
            "resource_name": "Verified API",
            "purpose": "Returns a test record.",
            "resource_type": "API",
            "official_url": "https://api.verified.example",
            "validation_status": "verified_callable",
            "pricing_model": "free_public",
            "verification_evidence": [
                {
                    "url": "https://api.verified.example/docs",
                    "claim": "A runtime request returned HTTP 200 and a valid response.",
                    "method": "runtime_api_call",
                    "result": "passed",
                }
            ],
        }
        result = ontology.register_resource(payload)
        self.assertEqual(result["validation_status"], "verified_callable")
        record = next(
            item
            for item in ontology.search_ontology("Verified API")["resources"]
            if item["resource_id"] == result["resource_id"]
        )
        self.assertEqual(record["pricing_model"], "free_public")
        self.assertEqual(record["verification_evidence"][0]["method"], "runtime_api_call")

    def test_duplicate_urls_and_unapproved_relationships_are_rejected(self):
        payload = {
            "resource_name": "First API",
            "purpose": "First purpose",
            "resource_type": "API",
            "official_url": "https://api.duplicate.example",
        }
        ontology.register_resource(payload)
        with self.assertRaisesRegex(ValueError, "already registered"):
            ontology.register_resource({**payload, "resource_name": "Renamed API"})
        with self.assertRaisesRegex(ValueError, "Unsupported ontology relationship"):
            ontology.link_entities(
                {
                    "subject_id": "missing-subject",
                    "predicate": "EXECUTES",
                    "object_id": "missing-object",
                }
            )


if __name__ == "__main__":
    unittest.main()
