import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from resource_registry import db, model_intelligence as registry
from mcp_servers import model_intelligence_server as models


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self.payload = payload
        self.status_code = status_code
        self.content = json.dumps(payload).encode("utf-8")

    def raise_for_status(self):
        if self.status_code >= 400:
            import httpx

            request = httpx.Request("POST", models.OPENROUTER_CHAT_API)
            response = httpx.Response(self.status_code, request=request)
            raise httpx.HTTPStatusError("status", request=request, response=response)

    def json(self):
        return self.payload


class FakeClient:
    post_response = None
    requests = []

    def __init__(self, **kwargs):
        self.options = kwargs

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    async def post(self, url, json=None):
        self.requests.append((url, json, self.options))
        return self.post_response


class ModelIntelligenceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_patch = patch.object(db, "DB_PATH", Path(self.temp_dir.name) / "models.db")
        self.db_patch.start()
        registry.initialize()

    def tearDown(self):
        self.db_patch.stop()
        self.temp_dir.cleanup()

    def test_registration_keeps_models_unverified_and_detailed_metadata(self):
        result = registry.register_model_candidate(
            {
                "model_id": "org/specialist-7b",
                "official_name": "Specialist 7B",
                "provider": "Hugging Face",
                "source_url": "https://huggingface.co/org/specialist-7b",
                "catalog_source": "huggingface",
                "model_type": "unclassified_candidate",
                "pricing_status": "unknown",
                "service_status": "unknown",
                "metadata": {
                    "supported_tasks": ["protein classification"],
                    "license": "unknown",
                    "context_length": 8192,
                    "benchmarks": [{"name": "BioBench", "score": "unknown"}],
                    "verification_evidence": [
                        {
                            "source_url": "https://huggingface.co/org/specialist-7b",
                            "claim": "Model card inspected",
                            "method": "official_model_card",
                            "result": "passed",
                        }
                    ],
                },
            }
        )
        self.assertEqual(result["verification_status"], "candidate_unverified")
        record = registry.search_model_registry("protein")["models"][0]
        self.assertEqual(record["model_id"], "org/specialist-7b")
        self.assertEqual(record["metadata"]["context_length"], 8192)
        self.assertEqual(record["metadata"]["license"], "unknown")
        self.assertEqual(record["metadata"]["benchmarks"][0]["score"], "unknown")

    def test_candidate_cannot_claim_successful_hosted_call(self):
        with self.assertRaisesRegex(ValueError, "only be recorded after"):
            registry.register_model_candidate(
                {
                    "model_id": "org/model",
                    "official_name": "Model",
                    "source_url": "https://huggingface.co/org/model",
                    "verification_status": "hosted_api_verified",
                }
            )

    async def test_hosted_call_requires_api_key_and_records_only_failure_metadata(self):
        with (
            patch.dict("os.environ", {}, clear=True),
            patch.object(models, "_get_json", new=AsyncMock()) as fetch,
        ):
            with self.assertRaisesRegex(RuntimeError, "configure OPENROUTER_API_KEY"):
                await models.invoke_free_hosted_model(
                    "provider/model:free", "Summarize public facts", "public"
                )
        fetch.assert_not_awaited()
        with db.connect() as conn:
            row = conn.execute(
                "SELECT outcome_code, succeeded FROM model_invocation_log"
            ).fetchone()
        self.assertEqual(row["outcome_code"], "api_key_missing")
        self.assertEqual(row["succeeded"], 0)

    async def test_hosted_call_rechecks_zero_price_and_rejects_sensitive_input(self):
        with (
            patch.dict("os.environ", {"OPENROUTER_API_KEY": "test-key"}),
            patch.object(models, "_get_json", new=AsyncMock(return_value={"data": []})) as fetch,
            patch.object(models.httpx, "AsyncClient", FakeClient),
        ):
            with self.assertRaisesRegex(ValueError, "both prompt and completion"):
                await models.invoke_free_hosted_model(
                    "provider/model:free", "Summarize public facts", "public"
                )
            with self.assertRaisesRegex(ValueError, "Only public or anonymized"):
                await models.invoke_free_hosted_model(
                    "provider/model:free", "patient record", "sensitive"
                )
            with self.assertRaisesRegex(ValueError, "credential or private-key"):
                await models.invoke_free_hosted_model(
                    "provider/model:free", "api_key=abc123secret", "public"
                )
        self.assertEqual(fetch.await_count, 1)
        self.assertEqual(FakeClient.requests, [])

    async def test_successful_free_hosted_call_is_recorded_as_verified(self):
        model = {
            "id": "provider/model:free",
            "name": "Provider Model Free",
            "context_length": 32768,
            "architecture": {
                "modality": "text->text",
                "input_modalities": ["text"],
                "output_modalities": ["text"],
            },
            "pricing": {"prompt": "0", "completion": "0"},
            "supported_parameters": ["temperature"],
        }
        FakeClient.requests = []
        FakeClient.post_response = FakeResponse(
            {"choices": [{"message": {"content": "Verified answer."}}]}
        )
        with (
            patch.dict("os.environ", {"OPENROUTER_API_KEY": "test-key"}),
            patch.object(models, "_get_json", new=AsyncMock(return_value={"data": [model]})),
            patch.object(models.httpx, "AsyncClient", FakeClient),
        ):
            result = json.loads(
                await models.invoke_free_hosted_model(
                    "provider/model:free", "Summarize public facts", "public"
                )
            )
        self.assertEqual(result["answer"], "Verified answer.")
        self.assertEqual(FakeClient.requests[0][0], models.OPENROUTER_CHAT_API)
        self.assertEqual(
            FakeClient.requests[0][2]["headers"]["Authorization"],
            "Bearer test-key",
        )
        record = registry.search_model_registry("Provider Model Free")["models"][0]
        self.assertEqual(record["verification_status"], "hosted_api_verified")
        self.assertEqual(record["service_status"], "available")
        with db.connect() as conn:
            row = conn.execute(
                "SELECT succeeded, outcome_code FROM model_invocation_log"
            ).fetchone()
        self.assertEqual((row["succeeded"], row["outcome_code"]), (1, "success"))

    async def test_huggingface_search_can_target_official_publishers(self):
        with patch.object(
            models,
            "_get_json",
            new=AsyncMock(
                return_value=[
                    {
                        "id": "meta-llama/Example",
                        "pipeline_tag": "text-generation",
                        "cardData": {},
                        "tags": ["transformers"],
                    }
                ]
            ),
        ) as fetch:
            result = json.loads(
                await models.search_model_catalogs(
                    "language model", "huggingface", "Meta AI", 5
                )
            )
        self.assertEqual(fetch.await_args.args[0], models.HUGGINGFACE_MODELS_API)
        self.assertEqual(fetch.await_args.args[1]["author"], "meta-llama")
        self.assertEqual(result["results"][0]["provider"], "meta-llama")
        self.assertEqual(result["results"][0]["verification_status"], "candidate_unverified")

    async def test_github_model_search_uses_quality_signals_and_returns_repository_metadata(self):
        repository = {
            "full_name": "example/protein-model",
            "html_url": "https://github.com/example/protein-model",
            "description": "Protein model",
            "stargazers_count": 250,
            "topics": ["protein", "biology"],
            "archived": False,
            "fork": False,
            "language": "Python",
            "open_issues_count": 3,
            "pushed_at": "2026-11-15T12:00:00Z",
            "license": {"spdx_id": "MIT"},
        }
        with patch.dict("os.environ", {"GITHUB_TOKEN": "test-github-token"}):
            with patch.object(
                models,
                "_get_json",
                new=AsyncMock(return_value={"items": [repository]}),
            ) as fetch:
                result = json.loads(
                    await models.search_model_catalogs("protein model", "github", limit=3)
                )

        params = fetch.await_args.args[1]
        self.assertEqual(params["per_page"], 10)
        self.assertNotIn("sort", params)
        self.assertIn("stars:>50", params["q"])
        self.assertIn("archived:false", params["q"])
        self.assertRegex(params["q"], r"pushed:>\d{4}-\d{2}-\d{2}")
        self.assertEqual(fetch.await_args.kwargs["headers"]["Authorization"], "Bearer test-github-token")
        candidate = result["results"][0]
        self.assertEqual(candidate["stars"], 250)
        self.assertEqual(candidate["topics"], ["protein", "biology"])
        self.assertFalse(candidate["archived"])
        self.assertEqual(candidate["license"], "MIT")


if __name__ == "__main__":
    unittest.main()
