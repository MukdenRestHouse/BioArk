import asyncio
import io
import json
import os
import sys
import tempfile
import time
import unittest
from collections import deque
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import web_gateway
from resource_registry import open_resource_ontology

_ENGINE_ENV = patch.dict("os.environ", {"GLOBALBRAIN_TASK_ENGINE": "0"})


_TRACE_TEMP_DIR = None
_TRACE_DB_PATCH = None


def setUpModule():
    global _TRACE_TEMP_DIR, _TRACE_DB_PATCH
    _TRACE_TEMP_DIR = tempfile.TemporaryDirectory()
    _TRACE_DB_PATCH = patch.object(
        web_gateway.execution_trace,
        "DB_PATH",
        Path(_TRACE_TEMP_DIR.name) / "execution.db",
    )
    _TRACE_DB_PATCH.start()
    # This module covers the master-agent path. The generic tool-planning loop
    # that runs before it has its own tests in test_task_engine.py.
    _ENGINE_ENV.start()


def tearDownModule():
    _ENGINE_ENV.stop()
    _TRACE_DB_PATCH.stop()
    _TRACE_TEMP_DIR.cleanup()


class GatewayTelemetryTests(unittest.TestCase):
    def test_health_endpoint_reports_api_version(self):
        handler = object.__new__(web_gateway.GatewayHandler)
        handler.path = "/api/health"
        handler.send_json = Mock()

        web_gateway.GatewayHandler.do_GET(handler)

        status, payload = handler.send_json.call_args.args
        self.assertEqual(status, web_gateway.HTTPStatus.OK)
        self.assertEqual(payload["api_version"], web_gateway.GATEWAY_API_VERSION)
        self.assertEqual(payload["status"], "ready")

    def test_execution_detail_route_returns_task_record(self):
        handler = object.__new__(web_gateway.GatewayHandler)
        handler.path = "/api/tasks/task-123/execution"
        handler.send_json = Mock()
        handler.send_error_json = Mock()
        expected = {"task": {"task_id": "task-123"}, "events": [], "counts": {}}
        with patch.object(
            web_gateway.execution_trace, "get_task_execution", return_value=expected
        ):
            web_gateway.GatewayHandler.do_GET(handler)

        status, payload = handler.send_json.call_args.args
        self.assertEqual(status, web_gateway.HTTPStatus.OK)
        self.assertEqual(payload["task"]["task_id"], "task-123")

    def test_internet_research_prompt_uses_defaults_for_unspecified_quote_details(self):
        instruction = web_gateway.SPECIALIST_AGENTS["internet-research"]["instruction"]
        self.assertIn("地区、等级或单位时不要先追问", instruction)
        self.assertIn("只有连具体产品名称都没有时，才询问产品名", instruction)


class GatewayRuntimeEnvironmentTests(unittest.TestCase):
    """The gateway must run under an interpreter that can import the MCP client.

    A gateway started with a system/conda Python that lacks ``mcp`` disables
    every tool call, which previously surfaced as invented "dependencies not
    installed" refusals instead of a startup error.
    """

    def test_health_payload_reports_python_runtime(self):
        payload = web_gateway.health_payload()
        self.assertEqual(payload["api_version"], web_gateway.GATEWAY_API_VERSION)
        self.assertEqual(payload["python_executable"], sys.executable)
        self.assertIsInstance(payload["python_has_mcp"], bool)
        self.assertIn("venv_python", payload)
        self.assertIn("uses_project_venv", payload)

    def test_expand_prefers_project_venv_python(self):
        server_python = r"C:\proj\.venv\Scripts\python.exe"
        with patch.object(web_gateway, "_server_python", return_value=server_python):
            expanded = web_gateway._expand(
                "{python} -m mcp_servers.registry_server --root {project_root}"
            )
        self.assertEqual(
            expanded,
            f"{server_python} -m mcp_servers.registry_server --root {web_gateway.PROJECT_ROOT}",
        )

    def test_missing_mcp_error_names_running_interpreter(self):
        server = {
            "id": "internet-research",
            "name": "互联网研究 MCP",
            "command": "python",
            "args": [],
            "cwd": ".",
        }
        with patch.dict(sys.modules, {"mcp": None}):
            with self.assertRaises(RuntimeError) as context:
                asyncio.run(web_gateway.mcp_list_tools(server))
        message = str(context.exception)
        self.assertIn(sys.executable, message)
        self.assertIn("start_dashboard.bat", message)

    def test_relaunch_uses_project_venv_when_mcp_is_missing(self):
        fake_venv = r"C:\fake\.venv\Scripts\python.exe"
        clean_env = {
            key: value
            for key, value in os.environ.items()
            if key != "GLOBALBRAIN_VENV_REEXEC"
        }
        with (
            patch.object(web_gateway, "_mcp_available", return_value=False),
            patch.object(web_gateway, "_venv_python", return_value=fake_venv),
            patch.object(web_gateway.os, "execve") as execve,
            patch.dict(os.environ, clean_env, clear=True),
        ):
            web_gateway._relaunch_with_project_venv()

        execve.assert_called_once()
        args, _kwargs = execve.call_args
        self.assertEqual(args[0], fake_venv)
        self.assertEqual(args[1][:4], [fake_venv, "-u", "-m", "web_gateway"])
        self.assertEqual(args[2]["GLOBALBRAIN_VENV_REEXEC"], "1")

    def test_relaunch_is_skipped_when_mcp_is_available(self):
        with (
            patch.object(web_gateway, "_mcp_available", return_value=True),
            patch.object(web_gateway.os, "execve") as execve,
        ):
            web_gateway._relaunch_with_project_venv()
        execve.assert_not_called()

    def test_relaunch_does_not_loop_after_marker_is_set(self):
        fake_venv = r"C:\fake\.venv\Scripts\python.exe"
        with (
            patch.object(web_gateway, "_mcp_available", return_value=False),
            patch.object(web_gateway, "_venv_python", return_value=fake_venv),
            patch.object(web_gateway.os, "execve") as execve,
            patch.dict(os.environ, {"GLOBALBRAIN_VENV_REEXEC": "1"}),
        ):
            web_gateway._relaunch_with_project_venv()
        execve.assert_not_called()


class AnswerEvidenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_chat_result_includes_actual_sources_and_basis(self):
        async def answer_with_source(*args, **kwargs):
            event_id = web_gateway.execution_trace.start_tool_event(
                {"id": "research-mcp", "name": "Research MCP"},
                "search_literature",
                {},
            )
            web_gateway.execution_trace.finish_tool_event(
                event_id,
                result={
                    "isError": False,
                    "content": [{
                        "type": "text",
                        "value": "Evidence: https://pubmed.ncbi.nlm.nih.gov/12345",
                    }],
                },
            )
            return {"answer": "结论", "tool_calls": [{"tool": "search_literature", "success": True}]}

        with patch.object(
            web_gateway, "_agent_orchestrated_chat_impl", side_effect=answer_with_source
        ):
            result = await web_gateway.agent_orchestrated_chat(
                [{"role": "user", "content": "查一下研究"}]
            )

        self.assertEqual(result["evidence_basis"], "tool_sources")
        self.assertEqual(result["sources"][0]["source_tool"], "search_literature")
        self.assertEqual(
            result["sources"][0]["source_url"],
            "https://pubmed.ncbi.nlm.nih.gov/12345",
        )

    async def test_chat_result_marks_direct_answer_as_unverified_model_knowledge(self):
        with patch.object(
            web_gateway,
            "_agent_orchestrated_chat_impl",
            AsyncMock(return_value={"answer": "背景知识", "tool_calls": []}),
        ):
            result = await web_gateway.agent_orchestrated_chat(
                [{"role": "user", "content": "解释一个概念"}]
            )

        self.assertEqual(result["evidence_basis"], "model_knowledge")
        self.assertEqual(result["sources"], [])

    def test_tool_ontology_route_exposes_paginated_resource_inventory(self):
        handler = object.__new__(web_gateway.GatewayHandler)
        handler.path = (
            "/api/tool-ontology?q=protein&domain=Life+Science"
            "&status=candidate_unverified&limit=10&offset=20"
        )
        handler.send_json = Mock()
        handler.send_error_json = Mock()
        expected = {"resources": [], "count": 0, "total_count": 0}
        with patch(
            "resource_registry.open_resource_ontology.search_ontology",
            return_value=expected,
        ) as search:
            web_gateway.GatewayHandler.do_GET(handler)

        search.assert_called_once_with(
            keyword="protein",
            limit=10,
            offset=20,
            entity_types=tuple(sorted(open_resource_ontology.RESOURCE_ENTRY_TYPES)),
            domain="Life Science",
            validation_status="candidate_unverified",
            sync_catalog=False,
        )
        status, payload = handler.send_json.call_args.args
        self.assertEqual(status, web_gateway.HTTPStatus.OK)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["total_count"], 0)

    def test_admin_execution_events_requires_configured_bearer_token(self):
        handler = object.__new__(web_gateway.GatewayHandler)
        handler.path = "/api/admin/execution-events"
        handler.headers = Message()
        handler.send_json = Mock()
        handler.send_error_json = Mock()
        with patch.dict(os.environ, {"GLOBALBRAIN_ADMIN_TOKEN": "expected-token"}):
            web_gateway.GatewayHandler.do_GET(handler)

        handler.send_error_json.assert_called_once_with(
            web_gateway.HTTPStatus.FORBIDDEN, "管理员身份验证失败。"
        )

    def test_admin_execution_events_returns_records_for_valid_token(self):
        handler = object.__new__(web_gateway.GatewayHandler)
        handler.path = "/api/admin/execution-events?task_id=task-123"
        handler.headers = Message()
        handler.headers["Authorization"] = "Bearer expected-token"
        handler.send_json = Mock()
        handler.send_error_json = Mock()
        records = [{"task_id": "task-123", "tool_name": "search"}]
        with (
            patch.dict(os.environ, {"GLOBALBRAIN_ADMIN_TOKEN": "expected-token"}),
            patch.object(
                web_gateway.execution_trace,
                "get_admin_execution_events",
                return_value=records,
            ) as get_events,
        ):
            web_gateway.GatewayHandler.do_GET(handler)

        get_events.assert_called_once_with("task-123", 500)
        status, payload = handler.send_json.call_args.args
        self.assertEqual(status, web_gateway.HTTPStatus.OK)
        self.assertEqual(payload["events"], records)

    def test_agent_catalog_includes_internet_and_active_learned_agents(self):
        handler = object.__new__(web_gateway.GatewayHandler)
        handler.path = "/api/agents"
        handler.send_json = Mock()
        active = [
            {
                "agent_id": "learned-abc123",
                "name": "学习到的 Agent",
                "description": "可复用的检索流程",
            }
        ]
        with (
            patch.object(web_gateway, "load_servers", return_value={}),
            patch("resource_registry.lifecycle.active_reusable_agents", return_value=active),
        ):
            web_gateway.GatewayHandler.do_GET(handler)

        payload = handler.send_json.call_args.args[1]
        agent_ids = {agent["id"] for agent in payload["agents"]}
        self.assertIn("internet-research", agent_ids)
        self.assertIn("learned-abc123", agent_ids)

    def test_chat_progress_records_latest_stage_for_request(self):
        request_id = "unit-test-progress"
        with web_gateway.CHAT_PROGRESS_LOCK:
            original = web_gateway.CHAT_PROGRESS.get(request_id)
        try:
            web_gateway._set_chat_progress(request_id, "正在调用 MCP 工具", "资源目录 / search")
            with web_gateway.CHAT_PROGRESS_LOCK:
                progress = dict(web_gateway.CHAT_PROGRESS[request_id])

            self.assertEqual(progress["stage"], "正在调用 MCP 工具")
            self.assertEqual(progress["detail"], "资源目录 / search")

            web_gateway._set_chat_progress(request_id, "回答完成", "已返回")
            with web_gateway.CHAT_PROGRESS_LOCK:
                self.assertEqual(web_gateway.CHAT_PROGRESS[request_id]["stage"], "回答完成")
        finally:
            with web_gateway.CHAT_PROGRESS_LOCK:
                if original is None:
                    web_gateway.CHAT_PROGRESS.pop(request_id, None)
                else:
                    web_gateway.CHAT_PROGRESS[request_id] = original

    def test_resource_domains_match_registry_counts(self):
        payload = web_gateway.resource_domains_payload()

        self.assertGreater(payload["domain_count"], 0)
        self.assertEqual(payload["domain_count"], len(payload["domains"]))
        self.assertTrue(
            all(
                {"id", "name", "resource_count", "connector_statuses"} <= domain.keys()
                for domain in payload["domains"]
            )
        )
        self.assertEqual(
            payload["total_resources"],
            sum(domain["resource_count"] for domain in payload["domains"]),
        )
        for domain in payload["domains"]:
            self.assertEqual(
                domain["resource_count"],
                sum(domain["connector_statuses"].values()),
            )
        self.assertEqual(len(payload["capability_domains"]), 8)
        self.assertEqual(
            payload["total_resources"],
            sum(domain["mapped_resource_count"] for domain in payload["capability_domains"]),
        )

    def test_resource_agent_overview_endpoint(self):
        handler = object.__new__(web_gateway.GatewayHandler)
        handler.path = "/api/resource-agents"
        handler.send_json = Mock()
        handler.send_error_json = Mock()
        expected = {"agents": [{"id": "resource_intelligence"}]}

        with patch("resource_registry.lifecycle.lifecycle_overview", return_value=expected):
            web_gateway.GatewayHandler.do_GET(handler)

        status, payload = handler.send_json.call_args.args
        self.assertEqual(status, web_gateway.HTTPStatus.OK)
        self.assertEqual(payload["agents"], expected["agents"])
        handler.send_error_json.assert_not_called()

    def test_resource_agent_discovery_route(self):
        body = json.dumps({"resource_name": "Example", "source_url": "https://example.org"}).encode()
        handler = object.__new__(web_gateway.GatewayHandler)
        handler.path = "/api/resource-agents/discover"
        handler.headers = Message()
        handler.headers["Content-Length"] = str(len(body))
        handler.rfile = io.BytesIO(body)
        handler.send_json = Mock()
        handler.send_error_json = Mock()
        result = {"candidate_id": "candidate-id", "status": "discovered"}

        with patch("resource_registry.lifecycle.create_candidate", return_value=result) as create:
            web_gateway.GatewayHandler.do_POST(handler)

        create.assert_called_once_with(json.loads(body))
        status, payload = handler.send_json.call_args.args
        self.assertEqual(status, web_gateway.HTTPStatus.OK)
        self.assertEqual(payload["candidate_id"], "candidate-id")
        handler.send_error_json.assert_not_called()

    def test_reusable_agent_approval_route(self):
        body = json.dumps(
            {"agent_id": "learned-abc123", "review_note": "Reviewed tool scope"}
        ).encode()
        handler = object.__new__(web_gateway.GatewayHandler)
        handler.path = "/api/resource-agents/agents/approve"
        handler.headers = Message()
        handler.headers["Content-Length"] = str(len(body))
        handler.rfile = io.BytesIO(body)
        handler.send_json = Mock()
        handler.send_error_json = Mock()
        result = {"agent_id": "learned-abc123", "status": "active"}

        with patch(
            "resource_registry.lifecycle.approve_reusable_agent", return_value=result
        ) as approve:
            web_gateway.GatewayHandler.do_POST(handler)

        approve.assert_called_once_with("learned-abc123", "Reviewed tool scope")
        status, payload = handler.send_json.call_args.args
        self.assertEqual(status, web_gateway.HTTPStatus.OK)
        self.assertEqual(payload["status"], "active")
        handler.send_error_json.assert_not_called()

    def test_telemetry_counts_manual_and_qwen_tool_calls(self):
        original_events = list(web_gateway.TELEMETRY_EVENTS)
        with web_gateway.TELEMETRY_LOCK:
            web_gateway.TELEMETRY_EVENTS.clear()
        try:
            servers = {
                "example-domain": {
                    "id": "example-domain",
                    "name": "示例领域",
                    "enabled": True,
                }
            }
            with patch.object(web_gateway, "load_servers", return_value=servers):
                web_gateway._set_server_status("example-domain", "available", tool_count=2)
                web_gateway._record_tool_event(
                    "example-domain", "lookup", "manual", True, time.monotonic()
                )
                web_gateway._record_tool_event(
                    "example-domain", "search", "qwen", False, time.monotonic(), "failed"
                )
                payload = web_gateway.telemetry_payload()

            self.assertEqual(payload["total_calls"], 2)
            self.assertEqual(payload["successful_calls"], 1)
            self.assertEqual(payload["failed_calls"], 1)
            self.assertEqual(payload["probed_servers"], 1)
            self.assertEqual(payload["events"][0]["source"], "qwen")
        finally:
            with web_gateway.TELEMETRY_LOCK:
                web_gateway.TELEMETRY_EVENTS = deque(original_events, maxlen=500)


class WorldBankIndicatorDashboardTests(unittest.IsolatedAsyncioTestCase):
    def test_dashboard_indicators_are_whitelisted(self):
        expected = {
            "IT.NET.USER.ZS",
            "GB.XPD.RSDV.GD.ZS",
            "EN.ATM.PM25.MC.M3",
            "EN.GHG.CO2.PC.CE.AR5",
            "EG.FEC.RNEW.ZS",
            "EG.USE.PCAP.KG.OE",
            "NY.GDP.PCAP.CD",
            "NV.IND.MANF.ZS",
            "TX.VAL.TECH.MF.ZS",
            "TG.VAL.TOTL.GD.ZS",
            "SP.POP.SCIE.RD.P6",
            "SH.XPD.CHEX.PC.CD",
            "SH.XPD.CHEX.GD.ZS",
            "SH.XPD.OOPC.CH.ZS",
            "SP.DYN.LE00.IN",
            "SH.MED.PHYS.ZS",
            "SH.MED.BEDS.ZS",
            "SH.IMM.IDPT",
        }

        self.assertEqual(set(web_gateway.WORLD_BANK_INDICATORS), expected)

    def test_world_bank_indicator_route_and_legacy_route_are_supported(self):
        payload = {"indicator": "NY.GDP.PCAP.CD", "records": []}
        for path in (
            "/api/world-bank-indicator?indicator=NY.GDP.PCAP.CD",
            "/api/health-indicator?indicator=SP.DYN.LE00.IN",
        ):
            handler = object.__new__(web_gateway.GatewayHandler)
            handler.path = path
            handler.send_json = Mock()
            handler.send_error_json = Mock()
            with (
                patch.object(
                    web_gateway,
                    "world_bank_indicator_payload",
                    new=AsyncMock(return_value=payload),
                ),
                patch.object(web_gateway, "_set_server_status"),
                patch.object(web_gateway, "_record_tool_event"),
            ):
                web_gateway.GatewayHandler.do_GET(handler)

            status, response = handler.send_json.call_args.args
            self.assertEqual(status, web_gateway.HTTPStatus.OK)
            self.assertTrue(response["ok"])
            self.assertEqual(response["indicator"], payload["indicator"])
            handler.send_error_json.assert_not_called()

    async def test_world_bank_indicator_uses_mcp_and_keeps_latest_country_observation(self):
        source_result = {
            "isError": False,
            "content": [
                {
                    "type": "json",
                    "value": {
                        "results": [
                            {
                                "country": "Exampleland",
                                "countryiso3code": "EXA",
                                "date": "2021",
                                "value": 10.0,
                            },
                            {
                                "country": "Exampleland",
                                "countryiso3code": "EXA",
                                "date": "2023",
                                "value": 12.5,
                            },
                            {
                                "country": "Exampleland",
                                "countryiso3code": "EXA",
                                "date": "2024",
                                "value": None,
                            },
                            {
                                "country": "Invalid region",
                                "countryiso3code": "!",
                                "date": "2024",
                                "value": 20,
                            },
                        ],
                        "provenance": {
                            "source_url": "https://api.worldbank.org/v2/example",
                            "retrieved_at": "2026-11-23T00:00:00+00:00",
                        },
                    },
                }
            ],
        }
        server = {"id": "public-environmental-health", "enabled": True}
        with (
            patch.object(web_gateway, "load_servers", return_value={"public-environmental-health": server}),
            patch.object(web_gateway, "mcp_call_tool", new=AsyncMock(return_value=source_result)) as call,
        ):
            payload = await web_gateway.world_bank_indicator_payload("SP.DYN.LE00.IN")

        call.assert_awaited_once_with(
            server,
            "get_world_bank_indicator",
            {
                "country": "all",
                "indicator": "SP.DYN.LE00.IN",
                "date_range": f"{time.gmtime().tm_year - 6}:{time.gmtime().tm_year}",
            },
        )
        self.assertEqual(payload["record_count"], 1)
        self.assertEqual(payload["records"][0]["year"], "2023")
        self.assertEqual(payload["records"][0]["value"], 12.5)
        self.assertEqual(payload["source_url"], "https://api.worldbank.org/v2/example")

    async def test_world_bank_indicator_rejects_unapproved_indicator_before_mcp_call(self):
        with patch.object(web_gateway, "mcp_call_tool", new=AsyncMock()) as call:
            with self.assertRaisesRegex(ValueError, "Unsupported World Bank indicator"):
                await web_gateway.world_bank_indicator_payload("http://attacker.invalid")
        call.assert_not_awaited()

    async def test_world_bank_indicator_surfaces_mcp_tool_error(self):
        server = {"id": "public-environmental-health", "enabled": True}
        with (
            patch.object(web_gateway, "load_servers", return_value={"public-environmental-health": server}),
            patch.object(
                web_gateway,
                "mcp_call_tool",
                new=AsyncMock(return_value={"isError": True, "content": [{"type": "text", "value": "offline"}]}),
            ),
        ):
            with self.assertRaisesRegex(RuntimeError, "MCP returned an error"):
                await web_gateway.world_bank_indicator_payload("SP.DYN.LE00.IN")


class OllamaToolCallingTests(unittest.IsolatedAsyncioTestCase):
    async def test_mcp_tool_catalog_is_cached_for_unchanged_server_configuration(self):
        class FakeStdioContext:
            async def __aenter__(self):
                return object(), object()

            async def __aexit__(self, *_args):
                return False

        class FakeSession:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def initialize(self):
                return None

            async def list_tools(self):
                return SimpleNamespace(
                    tools=[
                        SimpleNamespace(
                            name="search_records",
                            description="Search records",
                            inputSchema={"type": "object", "properties": {}},
                        )
                    ]
                )

        server = {
            "id": "mcp-tool-cache-test",
            "command": "python",
            "args": ["-m", "example"],
            "cwd": ".",
        }
        with (
            patch("mcp.ClientSession", return_value=FakeSession()),
            patch("mcp.client.stdio.stdio_client", return_value=FakeStdioContext()) as launch,
        ):
            first = await web_gateway.mcp_list_tools(server)
            second = await web_gateway.mcp_list_tools(server)

        self.assertEqual(first, second)
        launch.assert_called_once()

    async def test_allowed_domains_filter_tool_discovery(self):
        requests = []
        discovered = []

        class FakeResponse:
            is_error = False

            def json(self):
                return {
                    "message": {"role": "assistant", "content": "已完成受限检索。"},
                    "model": "qwen3.5:9b",
                }

        class FakeClient:
            def __init__(self, **_kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def post(self, _url, **kwargs):
                requests.append(kwargs["json"])
                return FakeResponse()

        async def ollama_ready():
            return {
                "available": True,
                "model_available": True,
                "model": "qwen3.5:9b",
                "base_url": "http://127.0.0.1:11434",
            }

        servers = {
            "research-drug-discovery": {
                "id": "research-drug-discovery",
                "name": "科研证据 MCP",
                "enabled": True,
            },
            "internet-research": {
                "id": "internet-research",
                "name": "互联网研究 MCP",
                "enabled": True,
            },
        }

        async def list_tools(server):
            discovered.append(server["id"])
            return [
                {"name": "search_literature", "description": "检索论文", "inputSchema": {"type": "object", "properties": {}}},
                {"name": "search_crossref", "description": "检索文献", "inputSchema": {"type": "object", "properties": {}}},
            ]

        with (
            patch.object(web_gateway, "ollama_status", side_effect=ollama_ready),
            patch.object(web_gateway, "load_servers", return_value=servers),
            patch.object(web_gateway, "mcp_list_tools", side_effect=list_tools),
            patch("httpx.AsyncClient", FakeClient),
        ):
            result = await web_gateway.ollama_chat(
                [{"role": "user", "content": "检索相关论文"}],
                allowed_domains={"research-drug-discovery"},
            )

        self.assertEqual(result["answer"], "已完成受限检索。")
        self.assertEqual(discovered, ["research-drug-discovery"])
        self.assertEqual(
            [tool["function"]["name"] for tool in requests[0]["tools"]],
            [
                "mcp_research_drug_discovery__search_literature",
                "mcp_research_drug_discovery__search_crossref",
            ],
        )

    async def test_specialist_tool_pool_is_capped_at_fifteen(self):
        requests = []

        class FakeResponse:
            is_error = False

            def json(self):
                return {
                    "message": {"role": "assistant", "content": "回答完成。"},
                    "model": "qwen3.5:9b",
                }

        class FakeClient:
            def __init__(self, **_kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def post(self, _url, **kwargs):
                requests.append(kwargs["json"])
                return FakeResponse()

        async def ollama_ready():
            return {
                "available": True,
                "model_available": True,
                "model": "qwen3.5:9b",
                "base_url": "http://127.0.0.1:11434",
            }

        server = {"id": "many-tools", "name": "Many tools", "enabled": True}

        async def list_tools(_server):
            return [
                {
                    "name": f"tool_{index}",
                    "description": "tool",
                    "inputSchema": {"type": "object", "properties": {}},
                }
                for index in range(20)
            ]

        with (
            patch.object(web_gateway, "ollama_status", side_effect=ollama_ready),
            patch.object(web_gateway, "load_servers", return_value={"many-tools": server}),
            patch.object(web_gateway, "mcp_list_tools", side_effect=list_tools),
            patch("httpx.AsyncClient", FakeClient),
        ):
            result = await web_gateway.ollama_chat(
                [{"role": "user", "content": "answer"}],
                agent_id="research-evidence",
                allowed_domains=("many-tools",),
            )

        self.assertEqual(result["answer"], "回答完成。")
        exposed_names = [
            item["function"]["name"] for item in requests[0]["tools"]
        ]
        self.assertEqual(len(exposed_names), web_gateway.MAX_AGENT_TOOLS)
        self.assertIn("mcp_many_tools__tool_0", exposed_names)
        self.assertNotIn("mcp_many_tools__tool_19", exposed_names)

    async def test_discovers_tools_from_every_enabled_server_in_shared_pool(self):
        requests = []

        class FakeResponse:
            is_error = False

            def json(self):
                return {
                    "message": {"role": "assistant", "content": "已检查共享工具池。"},
                    "model": "qwen3.5:9b",
                }

        class FakeClient:
            def __init__(self, **_kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def post(self, _url, **kwargs):
                requests.append(kwargs["json"])
                return FakeResponse()

        async def ollama_ready():
            return {
                "available": True,
                "model_available": True,
                "model": "qwen3.5:9b",
                "base_url": "http://127.0.0.1:11434",
            }

        servers = {
            "common-search": {
                "id": "common-search",
                "name": "通用搜索 MCP",
                "enabled": True,
            },
            "disabled-server": {
                "id": "disabled-server",
                "name": "未启用 MCP",
                "enabled": False,
            },
        }

        async def list_tools(server):
            return [
                {
                    "name": "search_web",
                    "description": "通用搜索",
                    "inputSchema": {"type": "object", "properties": {}},
                }
            ] if server["id"] == "common-search" else []

        with (
            patch.object(web_gateway, "ollama_status", side_effect=ollama_ready),
            patch.object(web_gateway, "load_servers", return_value=servers),
            patch.object(web_gateway, "mcp_list_tools", side_effect=list_tools) as list_mock,
            patch("httpx.AsyncClient", FakeClient),
        ):
            result = await web_gateway.ollama_chat(
                [{"role": "user", "content": "你好"}]
            )

        self.assertEqual(result["answer"], "已检查共享工具池。")
        self.assertEqual(
            [tool["function"]["name"] for tool in requests[0]["tools"]],
            ["mcp_common_search__search_web"],
        )
        self.assertEqual(list_mock.await_count, 1)

    async def test_qwen_answers_without_mcp_when_tools_are_not_needed(self):
        response_payload = {
            "message": {"role": "assistant", "content": "这是一个普通概念问题的直接回答。"},
            "model": "qwen3.5:9b",
        }
        requests = []

        class FakeResponse:
            is_error = False

            def json(self):
                return response_payload

        class FakeClient:
            def __init__(self, **_kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def post(self, _url, **kwargs):
                requests.append(kwargs["json"])
                return FakeResponse()

        async def ollama_ready():
            return {
                "available": True,
                "model_available": True,
                "model": "qwen3.5:9b",
                "base_url": "http://127.0.0.1:11434",
            }

        servers = {
            "biomedical-knowledge": {
                "id": "biomedical-knowledge",
                "name": "生物医学知识 MCP",
                "enabled": True,
            }
        }

        async def list_tools(_server):
            return [
                {
                    "name": "search_domain_resources",
                    "description": "搜索领域资源",
                    "inputSchema": {"type": "object", "properties": {}},
                }
            ]

        with (
            patch.object(web_gateway, "ollama_status", side_effect=ollama_ready),
            patch.object(web_gateway, "load_servers", return_value=servers),
            patch.object(web_gateway, "mcp_list_tools", side_effect=list_tools),
            patch.object(web_gateway, "mcp_call_tool") as call_tool,
            patch("httpx.AsyncClient", FakeClient),
        ):
            result = await web_gateway.ollama_chat(
                [{"role": "user", "content": "解释一下什么是机器学习"}]
            )

        self.assertEqual(result["answer"], response_payload["message"]["content"])
        self.assertEqual(result["tool_calls"], [])
        self.assertEqual(len(requests), 1)
        content = requests[0]["messages"][0]["content"]
        self.assertIn("自身知识足够时直接回答，不调用 MCP", content)
        self.assertIn("用用户当前语言回答", content)
        self.assertIn("检索后只陈述实际返回的内容", content)
        self.assertIn("search_domain_resources 只检索本项目资源目录", content)
        self.assertIn("药物科普保持非个体化", content)
        self.assertIn("不能用于回答疗效、安全性或审批结论", content)
        self.assertIn("tools", requests[0])
        call_tool.assert_not_awaited()

    async def test_qwen_can_answer_when_no_mcp_tools_are_available(self):
        response_payload = {
            "message": {"role": "assistant", "content": "我可以先基于已有知识回答。"},
            "model": "qwen3.5:9b",
        }
        requests = []

        class FakeResponse:
            is_error = False

            def json(self):
                return response_payload

        class FakeClient:
            def __init__(self, **_kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def post(self, _url, **kwargs):
                requests.append(kwargs["json"])
                return FakeResponse()

        async def ollama_ready():
            return {
                "available": True,
                "model_available": True,
                "model": "qwen3.5:9b",
                "base_url": "http://127.0.0.1:11434",
            }

        with (
            patch.object(web_gateway, "ollama_status", side_effect=ollama_ready),
            patch.object(web_gateway, "load_servers", return_value={}) as load_servers,
            patch("httpx.AsyncClient", FakeClient),
        ):
            result = await web_gateway.ollama_chat(
                [{"role": "user", "content": "你好"}],
                enable_tools=False,
            )

        self.assertEqual(result["answer"], response_payload["message"]["content"])
        self.assertEqual(result["tool_calls"], [])
        self.assertEqual(len(requests), 1)
        self.assertNotIn("tools", requests[0])
        load_servers.assert_not_called()

    async def test_qwen_tool_call_is_routed_to_discovered_mcp_tool(self):
        domain_id = "biomedical-knowledge"
        function_name = f"mcp_{domain_id.replace('-', '_')}__search_domain_resources"
        responses = [
            {
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "function": {
                                "name": function_name,
                                "arguments": json.dumps({"keyword": "genomics", "limit": 3}),
                            }
                        }
                    ],
                },
                "model": "qwen3.5:9b",
            },
            {
                "message": {"role": "assistant", "content": "已完成资源检索。"},
                "model": "qwen3.5:9b",
            },
        ]
        tool_args = []

        class FakeResponse:
            is_error = False
            status_code = 200
            text = ""

            def __init__(self, value):
                self.value = value

            def json(self):
                return self.value

        class FakeClient:
            def __init__(self, **_kwargs):
                self.responses = iter(responses)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def get(self, *_args, **_kwargs):
                return FakeResponse({"models": [{"name": "qwen3.5:9b"}]})

            async def post(self, *_args, **_kwargs):
                return FakeResponse(next(self.responses))

        servers = {
            domain_id: {
                "id": domain_id,
                "name": "生物医学知识 MCP",
                "enabled": True,
            }
        }

        async def list_tools(_server):
            return [
                {
                    "name": "search_domain_resources",
                    "description": "搜索领域资源",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"keyword": {"type": "string"}},
                        "required": ["keyword"],
                    },
                }
            ]

        async def call_tool(_server, _name, arguments):
            tool_args.append(arguments)
            return {"isError": False, "content": [{"type": "text", "value": "3 resources"}]}

        with (
            patch.object(web_gateway, "load_servers", return_value=servers),
            patch.object(web_gateway, "mcp_list_tools", side_effect=list_tools),
            patch.object(web_gateway, "mcp_call_tool", side_effect=call_tool),
            patch.object(web_gateway, "_set_chat_progress") as progress_mock,
            patch("httpx.AsyncClient", FakeClient),
        ):
            result = await web_gateway.ollama_chat(
                [{"role": "user", "content": "搜索 genomics 资源"}],
                progress_id="progress-test",
                capture_tool_results=True,
            )

        self.assertEqual(result["answer"], "已完成资源检索。")
        self.assertEqual(tool_args, [{"keyword": "genomics", "limit": 3}])
        self.assertEqual(
            result["tool_calls"],
            [
                {
                    "domain": domain_id,
                    "domain_name": "生物医学知识 MCP",
                    "tool": "search_domain_resources",
                    "success": True,
                    "executed": True,
                }
            ],
        )
        self.assertIn(
            unittest.mock.call("progress-test", "正在调用 MCP 工具", "生物医学知识 MCP / search_domain_resources"),
            progress_mock.call_args_list,
        )
        self.assertIn(
            unittest.mock.call("progress-test", "正在整理 MCP 结果", "Qwen 正在根据问题和已有信息生成回答"),
            progress_mock.call_args_list,
        )
        self.assertEqual(
            result["tool_results"],
            [
                {
                    "domain": domain_id,
                    "tool": "search_domain_resources",
                    "arguments": {"keyword": "genomics", "limit": 3},
                    "success": True,
                    "content": [{"type": "text", "value": "3 resources"}],
                }
            ],
        )

    def test_tool_call_normalizer_accepts_legacy_and_serialized_arguments(self):
        calls = web_gateway._normalize_tool_calls(
            {
                "function_call": {
                    "name": "mcp_example__tool",
                    "arguments": '{"keyword":"genomics"}',
                }
            }
        )
        self.assertEqual(len(calls), 1)
        name, arguments = web_gateway._tool_call_parts(calls[0])
        self.assertEqual(name, "mcp_example__tool")
        self.assertEqual(arguments, {"keyword": "genomics"})

    async def test_qwen_json_text_tool_call_is_dispatched_through_allowlist(self):
        domain_id = "biomedical-knowledge"
        function_name = f"mcp_{domain_id.replace('-', '_')}__search_domain_resources"
        responses = [
            {
                "message": {
                    "role": "assistant",
                    "content": json.dumps(
                        {
                            "name": function_name,
                            "arguments": {"keyword": "genomics", "limit": 1},
                        }
                    ),
                },
                "model": "qwen3.5:9b",
            },
            {
                "message": {"role": "assistant", "content": "找到一项登记资源。"},
                "model": "qwen3.5:9b",
            },
        ]
        requests = []

        class FakeResponse:
            is_error = False

            def __init__(self, value):
                self.value = value

            def json(self):
                return self.value

        class FakeClient:
            def __init__(self, **_kwargs):
                self.responses = iter(responses)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def post(self, _url, **kwargs):
                requests.append(kwargs["json"])
                return FakeResponse(next(self.responses))

        servers = {
            domain_id: {
                "id": domain_id,
                "name": "生物医学知识 MCP",
                "enabled": True,
            }
        }

        async def list_tools(_server):
            return [
                {
                    "name": "search_domain_resources",
                    "description": "搜索领域资源",
                    "inputSchema": {"type": "object", "properties": {}},
                }
            ]

        async def call_tool(_server, _name, _arguments):
            return {"isError": False, "content": [{"type": "text", "value": "resource"}]}

        async def ollama_ready():
            return {
                "available": True,
                "model_available": True,
                "model": "qwen3.5:9b",
                "base_url": "http://127.0.0.1:11434",
            }

        with (
            patch.object(web_gateway, "ollama_status", side_effect=ollama_ready),
            patch.object(web_gateway, "load_servers", return_value=servers),
            patch.object(web_gateway, "mcp_list_tools", side_effect=list_tools),
            patch.object(web_gateway, "mcp_call_tool", side_effect=call_tool) as call_tool_mock,
            patch("httpx.AsyncClient", FakeClient),
        ):
            result = await web_gateway.ollama_chat(
                [{"role": "user", "content": "搜索 genomics 资源"}]
            )

        self.assertEqual(result["answer"], "找到一项登记资源。")
        self.assertEqual(len(requests), 2)
        self.assertEqual(
            requests[1]["messages"][2]["tool_calls"][0]["function"]["name"],
            function_name,
        )
        self.assertEqual(requests[1]["messages"][3]["role"], "tool")
        call_tool_mock.assert_awaited_once()


class MasterRoutingPromptTests(unittest.TestCase):
    """Lock in the smart-routing policy of the master system prompt."""

    @classmethod
    def setUpClass(cls):
        import ast
        from pathlib import Path

        source = Path(web_gateway.__file__).read_text(encoding="utf-8")
        cls.prompt = None
        for node in ast.walk(ast.parse(source)):
            if (
                isinstance(node, ast.Assign)
                and any(
                    isinstance(target, ast.Name) and target.id == "master_instruction"
                    for target in node.targets
                )
            ):
                cls.prompt = ast.literal_eval(node.value)
                break
        if cls.prompt is None:
            raise AssertionError("master_instruction not found in web_gateway.py")

    def test_direct_answer_is_the_default_rule(self):
        self.assertIn("直接回答优先", self.prompt)
        self.assertIn("默认由你直接回答", self.prompt)
        self.assertIn("委派专业 Agent 只是获取更精确信息的例外手段", self.prompt)
        self.assertIn("不要因为问题恰好落在某个专业领域", self.prompt)

    def test_all_direct_answer_categories_are_listed(self):
        for category in (
            "通用常识、百科知识、概念解释、原理说明",
            "公开的企业信息、行业背景、公司介绍",
            "基于本轮对话上下文的追问",
            "写作、翻译、总结、改写、格式化",
        ):
            with self.subTest(category=category):
                self.assertIn(category, self.prompt)

    def test_forced_delegation_requires_explicit_specialist_need(self):
        self.assertIn("强制委派：仅在实时数据或专项能力确有需要时", self.prompt)
        self.assertIn("必须至少委派一个相关专业 Agent", self.prompt)
        for trigger in ("最新论文", "最新审批", "最新监管状态", "实时数据"):
            with self.subTest(trigger=trigger):
                self.assertIn(trigger, self.prompt)
        self.assertIn("当前模型或现有工具确实缺少完成高难度任务所需能力", self.prompt)
        self.assertIn("除上述情形外一律直接回答", self.prompt)
        self.assertIn("Resource Intelligence Agent", self.prompt)
        self.assertIn("Model Intelligence Agent", self.prompt)
        self.assertIn("工具、API、模型、数据集、Skill、MCP", self.prompt)

    def test_tool_failure_fallback_rule(self):
        self.assertIn("工具失败的降级策略", self.prompt)
        self.assertIn("不应把失败信息原样转给用户", self.prompt)
        self.assertIn("用你自身的知识尽力补充回答", self.prompt)
        self.assertIn("未经实时核验", self.prompt)
        self.assertIn("不得把推断伪装成已检索的证据", self.prompt)

    def test_delegate_tool_description_uses_smart_routing_wording(self):
        import inspect

        source = inspect.getsource(web_gateway._agent_orchestrated_chat_impl)
        self.assertIn("优先由总控直接回答", source)
        self.assertIn("只有确实需要实时数据", source)

    def test_stock_forecast_is_detected_but_unrelated_prediction_is_not(self):
        self.assertTrue(
            web_gateway._is_stock_forecast_request(
                [{"role": "user", "content": "强生公司未来三个月的股价走势如何？"}]
            )
        )
        self.assertTrue(
            web_gateway._is_stock_forecast_request(
                [
                    {"role": "user", "content": "AAPL stock outlook for next quarter"},
                ]
            )
        )
        self.assertFalse(
            web_gateway._is_stock_forecast_request(
                [{"role": "user", "content": "预测这个药物的临床疗效"}]
            )
        )
        self.assertFalse(
            web_gateway._is_stock_forecast_request(
                [{"role": "user", "content": "今天上证指数收在多少点？涨跌幅多少？"}]
            )
        )
        for question in ("帮我估计一下贵州茅台的股价", "腾讯股票明年能到多少", "AAPL 股价会跌吗"):
            self.assertTrue(
                web_gateway._is_stock_forecast_request([{"role": "user", "content": question}]),
                question,
            )
        for question in ("估计这个临床试验的入组人数", "茅台是哪一年上市的股票？"):
            self.assertFalse(
                web_gateway._is_stock_forecast_request([{"role": "user", "content": question}]),
                question,
            )

    def test_stock_forecast_policy_requires_workflow_evidence(self):
        self.assertIn("【个股/指数未来走势】", self.prompt)
        self.assertIn("forecast_stock", self.prompt)
        self.assertIn("不得凭模型知识给出价格、方向、目标价或概率", self.prompt)

    def test_commodity_price_requests_route_to_the_evidence_workflow(self):
        self.assertTrue(
            web_gateway._is_commodity_price_request(
                [{"role": "user", "content": "预测未来三个月的国际铜价"}]
            )
        )
        self.assertTrue(
            web_gateway._is_commodity_price_request(
                [{"role": "user", "content": "How will crude oil prices move next quarter?"}]
            )
        )
        self.assertFalse(
            web_gateway._is_commodity_price_request(
                [{"role": "user", "content": "介绍一下药物临床试验"}]
            )
        )


class BioArkPromptFrameworkTests(unittest.IsolatedAsyncioTestCase):
    """Lock in the shared BioArk foundation injected into every model prompt."""

    def test_foundation_covers_all_six_principle_groups(self):
        from bioark_prompt import (
            BIOARK_ANALYSIS_PRINCIPLES,
            BIOARK_BASE_PRINCIPLES,
            BIOARK_FINANCE_RULES,
            BIOARK_FOUNDATION,
            BIOARK_IDENTITY,
            BIOARK_STYLE,
            BIOARK_TOOL_PRINCIPLES,
        )

        self.assertIn("你是 BioArk", BIOARK_IDENTITY)
        for section in (
            BIOARK_BASE_PRINCIPLES,
            BIOARK_TOOL_PRINCIPLES,
            BIOARK_ANALYSIS_PRINCIPLES,
            BIOARK_FINANCE_RULES,
            BIOARK_STYLE,
        ):
            with self.subTest(section=section[:12]):
                self.assertIn(section, BIOARK_FOUNDATION)

        for phrase in (
            "自身知识能回答就直接回答，不因“可能不是最新”而拒答",
            "未尝试工具前不声称无法获取",
            "临床前与临床证据",
            "研发管线与商业化",
            "必须先运行量化预测工具",
            "不为完整而编造",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, BIOARK_FOUNDATION)

    def test_with_foundation_prepends_before_operational_rules(self):
        from bioark_prompt import with_foundation

        text = with_foundation("【运行】细则内容")
        self.assertTrue(text.startswith("你是 BioArk"))
        self.assertTrue(text.endswith("【运行】细则内容"))
        self.assertIn("【行情与预测】", text)
        self.assertIn("【运行】", text)

    async def test_master_system_prompt_includes_foundation(self):
        requests = []

        class FakeResponse:
            is_error = False

            def json(self):
                return {"message": {"role": "assistant", "content": "直接回答。"}}

        class FakeClient:
            def __init__(self, **_kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def post(self, _url, **kwargs):
                requests.append(kwargs["json"])
                return FakeResponse()

        async def ollama_ready():
            return {
                "available": True,
                "model_available": True,
                "model": "qwen3.5:9b",
                "base_url": "http://127.0.0.1:11434",
            }

        with (
            patch.object(web_gateway, "ollama_status", side_effect=ollama_ready),
            patch("httpx.AsyncClient", FakeClient),
        ):
            result = await web_gateway.agent_orchestrated_chat(
                [{"role": "user", "content": "用一句话解释等比数列"}]
            )

        self.assertEqual(result["answer"], "直接回答。")
        system = requests[0]["messages"][0]["content"]
        self.assertIn("你是 BioArk", system)
        self.assertIn("你是 BioArk 总控 Agent", system)
        self.assertIn("【行情与预测】", system)
        self.assertIn("直接回答优先", system)

    async def test_ollama_chat_system_prompt_includes_foundation(self):
        requests = []

        class FakeResponse:
            is_error = False

            def json(self):
                return {"message": {"role": "assistant", "content": "你好。"}}

        class FakeClient:
            def __init__(self, **_kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def post(self, _url, **kwargs):
                requests.append(kwargs["json"])
                return FakeResponse()

        async def ollama_ready():
            return {
                "available": True,
                "model_available": True,
                "model": "qwen3.5:9b",
                "base_url": "http://127.0.0.1:11434",
            }

        with (
            patch.object(web_gateway, "ollama_status", side_effect=ollama_ready),
            patch("httpx.AsyncClient", FakeClient),
        ):
            await web_gateway.ollama_chat(
                [{"role": "user", "content": "你好"}], enable_tools=False
            )

        system = requests[0]["messages"][0]["content"]
        self.assertIn("你是 BioArk", system)
        self.assertIn("【回答原则】", system)
        self.assertIn("【运行细则】", system)


class OllamaChatOptionsTests(unittest.TestCase):
    """Lock in context/thinking settings that prevent empty answers."""

    def test_default_options_disable_thinking_and_raise_context(self):
        with (
            patch.dict(os.environ, {}, clear=True),
        ):
            options = web_gateway._ollama_chat_options()
        self.assertEqual(options["options"]["num_ctx"], 16384)
        self.assertEqual(options["options"]["num_predict"], 2048)
        self.assertIs(options["think"], False)

    def test_options_are_overridable_and_bounded(self):
        with patch.dict(
            os.environ,
            {"GLOBALBRAIN_OLLAMA_NUM_CTX": "32768", "GLOBALBRAIN_OLLAMA_THINK": "true"},
            clear=True,
        ):
            options = web_gateway._ollama_chat_options()
        self.assertEqual(options["options"]["num_ctx"], 32768)
        self.assertIs(options["think"], True)
        with patch.dict(
            os.environ,
            {"GLOBALBRAIN_OLLAMA_NUM_CTX": "999999"},
            clear=True,
        ):
            self.assertEqual(web_gateway._ollama_chat_options()["options"]["num_ctx"], 131072)
        with patch.dict(
            os.environ,
            {"GLOBALBRAIN_OLLAMA_NUM_CTX": "not-a-number"},
            clear=True,
        ):
            self.assertEqual(web_gateway._ollama_chat_options()["options"]["num_ctx"], 16384)

    def test_chat_payload_includes_options_and_optional_tools(self):
        messages = [{"role": "user", "content": "hi"}]
        with patch.dict(os.environ, {}, clear=True):
            payload = web_gateway._ollama_chat_payload("m", messages)
        self.assertEqual(payload["model"], "m")
        self.assertEqual(payload["messages"], messages)
        self.assertFalse(payload["stream"])
        self.assertEqual(payload["options"], {"num_ctx": 16384, "num_predict": 2048})
        self.assertIs(payload["think"], False)
        self.assertNotIn("tools", payload)
        tools = [{"type": "function", "function": {"name": "t"}}]
        self.assertEqual(web_gateway._ollama_chat_payload("m", messages, tools)["tools"], tools)


class StreamingChatTests(unittest.IsolatedAsyncioTestCase):
    """Lock in incremental delivery: text must reach the browser while generating."""

    class _Response:
        status_code = 200

        def __init__(self, chunks):
            self.chunks = chunks

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def aiter_lines(self):
            for chunk in self.chunks:
                yield json.dumps(chunk, ensure_ascii=False)

        async def aread(self):
            return b""

    class _Client:
        def __init__(self, chunks, **_kwargs):
            self.chunks = chunks
            self.payloads = []

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        def stream(self, _method, _url, json=None, **_kwargs):
            self.payloads.append(json)
            return StreamingChatTests._Response(self.chunks)

        async def post(self, *_args, **_kwargs):
            raise AssertionError("streaming path must not fall back to post")

    async def test_deltas_are_forwarded_after_the_hold_window(self):
        chunks = [
            {"message": {"content": "你"}},
            {"message": {"content": "好"}},
            {"message": {"content": "世界"}},
            {"done": True, "model": "m"},
        ]
        client = self._Client(chunks)
        deltas = []
        content, calls, model, emitted = await web_gateway._stream_chat_completion(
            client, "http://x/api/chat", {"model": "m"}, deltas.append, hold_chars=2
        )
        self.assertEqual(content, "你好世界")
        self.assertEqual(deltas, ["你好", "世界"])
        self.assertEqual(calls, [])
        self.assertEqual(model, "m")
        self.assertTrue(emitted)
        self.assertIs(client.payloads[0]["stream"], True)

    async def test_short_answer_is_held_back_until_the_caller_finishes(self):
        chunks = [{"message": {"content": "好"}}, {"done": True}]
        deltas = []
        content, _calls, _model, emitted = await web_gateway._stream_chat_completion(
            self._Client(chunks), "http://x", {"model": "m"}, deltas.append, hold_chars=12
        )
        self.assertEqual(content, "好")
        self.assertEqual(deltas, [])
        self.assertFalse(emitted)

    async def test_length_truncation_is_recorded_in_stats(self):
        chunks = [
            {"message": {"content": "长回答的开头"}},
            {
                "message": {"content": "戛然而止"},
                "done": True,
                "done_reason": "length",
                "eval_count": 2048,
            },
        ]
        stats = {}
        content, _calls, _model, _emitted = await web_gateway._stream_chat_completion(
            self._Client(chunks), "http://x", {"model": "m"}, [].append, stats=stats
        )
        self.assertEqual(content, "长回答的开头戛然而止")
        self.assertEqual(stats.get("done_reason"), "length")
        self.assertEqual(stats.get("eval_count"), 2048)

    async def test_normal_stop_is_not_flagged_as_truncated(self):
        chunks = [{"message": {"content": "完整回答"}, "done": True, "done_reason": "stop"}]
        stats = {}
        await web_gateway._stream_chat_completion(
            self._Client(chunks), "http://x", {"model": "m"}, [].append, stats=stats
        )
        self.assertEqual(stats.get("done_reason"), "stop")

    async def test_tool_calls_are_collected_without_emitting_text(self):
        chunks = [
            {
                "message": {
                    "content": "",
                    "tool_calls": [{"function": {"name": "f", "arguments": {"a": 1}}}],
                }
            },
            {"done": True},
        ]
        deltas = []
        content, calls, _model, emitted = await web_gateway._stream_chat_completion(
            self._Client(chunks), "http://x", {"model": "m"}, deltas.append
        )
        self.assertEqual(content, "")
        self.assertEqual(len(calls), 1)
        self.assertEqual(deltas, [])
        self.assertFalse(emitted)

    async def test_orchestrated_chat_emits_deltas_and_timing(self):
        chunks = [
            {"message": {"content": "结论：可以直接回答。"}},
            {"done": True, "model": "m"},
        ]
        events = []

        async def ollama_ready():
            return {
                "available": True,
                "model_available": True,
                "model": "qwen3.5:9b",
                "base_url": "http://127.0.0.1:11434",
            }

        with (
            patch.object(web_gateway, "ollama_status", side_effect=ollama_ready),
            patch("httpx.AsyncClient", lambda **_kwargs: StreamingChatTests._Client(chunks)),
        ):
            result = await web_gateway.agent_orchestrated_chat(
                [{"role": "user", "content": "解释一下"}], on_event=events.append
            )

        self.assertEqual(result["answer"], "结论：可以直接回答。")
        self.assertIn("elapsed_ms", result)
        streamed = "".join(event["text"] for event in events if event["type"] == "delta")
        self.assertEqual(streamed, "结论：可以直接回答。")


class RefusalFallbackTests(unittest.TestCase):
    """Lock in deterministic detection of specialist 'cannot provide' answers."""

    def test_bare_refusals_are_detected(self):
        for answer in (
            "无法提供该信息。",
            "抱歉，我无法回答这个问题。",
            "我无法提供实时数据。",
            "I cannot provide that information.",
            "Unable to answer this question.",
            "没有相关信息",
            "",
            "   ",
        ):
            with self.subTest(answer=answer):
                self.assertTrue(web_gateway._is_refusal_answer(answer))

    def test_bounded_answers_are_not_treated_as_refusals(self):
        for answer in (
            "无法核验最新数据，但一般而言该流程包含三步。",
            "我无法提供实时股价，不过根据我的知识，市盈率是常用估值指标。",
            "没有相关的一手证据；通常这类研究采用双盲设计。",
            "找到一项可核验研究。",
        ):
            with self.subTest(answer=answer):
                self.assertFalse(web_gateway._is_refusal_answer(answer))

    def test_master_prompt_mentions_refusal_detection(self):
        from pathlib import Path

        source = Path(web_gateway.__file__).read_text(encoding="utf-8")
        self.assertIn("refusal_detected", source)
        self.assertIn("工具失败的降级策略", source)
        self.assertIn("不应把失败信息原样转给用户", source)


class RefusalFallbackOrchestrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_specialist_refusal_flags_tool_result_and_master_supplements(self):
        requests = []

        class FakeResponse:
            is_error = False

            def __init__(self, payload):
                self.payload = payload

            def json(self):
                return self.payload

        class FakeClient:
            call = 0

            def __init__(self, **_kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def post(self, _url, **kwargs):
                requests.append(kwargs["json"])
                FakeClient.call += 1
                if FakeClient.call == 1:
                    return FakeResponse(
                        {
                            "message": {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [
                                    {
                                        "function": {
                                            "name": "delegate_to_research_evidence",
                                            "arguments": {"task": "查询最新证据"},
                                        }
                                    }
                                ],
                            },
                            "model": "qwen3.5:9b",
                        }
                    )
                if FakeClient.call == 2:
                    return FakeResponse(
                        {
                            "message": {
                                "role": "assistant",
                                "content": "抱歉，我无法提供相关信息。",
                            },
                            "model": "qwen3.5:9b",
                        }
                    )
                return FakeResponse(
                    {
                        "message": {
                            "role": "assistant",
                            "content": "一般而言该领域通常采用随机对照试验设计，未经实时核验。",
                        },
                        "model": "qwen3.5:9b",
                    }
                )

        async def ollama_ready():
            return {
                "available": True,
                "model_available": True,
                "model": "qwen3.5:9b",
                "base_url": "http://127.0.0.1:11434",
            }

        async def run_specialist(messages, **kwargs):
            return {"answer": "无法提供该信息。", "tool_calls": [], "warning": None}

        with (
            patch.object(web_gateway, "ollama_status", side_effect=ollama_ready),
            patch.object(web_gateway, "ollama_chat", side_effect=run_specialist),
            patch("httpx.AsyncClient", FakeClient),
        ):
            result = await web_gateway.agent_orchestrated_chat(
                [{"role": "user", "content": "查询该领域最新证据"}]
            )

        self.assertTrue(result["agent_runs"][0]["refusal_detected"])
        tool_result = next(
            message
            for message in requests[1]["messages"]
            if message.get("role") == "tool"
        )["content"]
        flagged = json.loads(tool_result)
        self.assertTrue(flagged["refusal_detected"])
        self.assertIn("依据你自身的知识", flagged["master_action"])
        self.assertIn("一般而言", result["answer"])
        self.assertIn("未经实时核验", result["warning"])
        self.assertEqual(FakeClient.call, 3)

    async def test_no_fallback_when_master_already_supplements(self):
        requests = []

        class FakeResponse:
            is_error = False

            def __init__(self, payload):
                self.payload = payload

            def json(self):
                return self.payload

        class FakeClient:
            call = 0

            def __init__(self, **_kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def post(self, _url, **kwargs):
                requests.append(kwargs["json"])
                FakeClient.call += 1
                if FakeClient.call == 1:
                    return FakeResponse(
                        {
                            "message": {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [
                                    {
                                        "function": {
                                            "name": "delegate_to_research_evidence",
                                            "arguments": {"task": "查询证据"},
                                        }
                                    }
                                ],
                            },
                            "model": "qwen3.5:9b",
                        }
                    )
                return FakeResponse(
                    {
                        "message": {
                            "role": "assistant",
                            "content": "根据我的知识，通常该流程包含三步，未经实时核验。",
                        },
                        "model": "qwen3.5:9b",
                    }
                )

        async def ollama_ready():
            return {
                "available": True,
                "model_available": True,
                "model": "qwen3.5:9b",
                "base_url": "http://127.0.0.1:11434",
            }

        async def run_specialist(messages, **kwargs):
            return {"answer": "无法提供该信息。", "tool_calls": [], "warning": None}

        with (
            patch.object(web_gateway, "ollama_status", side_effect=ollama_ready),
            patch.object(web_gateway, "ollama_chat", side_effect=run_specialist),
            patch("httpx.AsyncClient", FakeClient),
        ):
            result = await web_gateway.agent_orchestrated_chat(
                [{"role": "user", "content": "查询证据"}]
            )

        self.assertEqual(FakeClient.call, 2)
        self.assertIsNone(result["warning"])
        self.assertIn("根据我的知识", result["answer"])


class AgentOrchestrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_model_intelligence_agent_name_is_recognized(self):
        self.assertEqual(
            web_gateway._explicitly_named_agent("请由 BioArk Model Intelligence Agent 处理困难问题"),
            "model-intelligence",
        )
        self.assertIn("OPENROUTER_API_KEY", web_gateway.SPECIALIST_AGENTS["model-intelligence"]["instruction"])

    async def test_resource_intelligence_agent_is_routed_for_resource_discovery(self):
        requests = []

        class FakeResponse:
            is_error = False

            def json(self):
                return {
                    "message": {
                        "role": "assistant",
                        "content": "已检索并评估公开资源候选。",
                    },
                    "model": "qwen3.5:9b",
                }

        class FakeClient:
            def __init__(self, **_kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def post(self, _url, **kwargs):
                requests.append(kwargs["json"])
                return FakeResponse()

        async def ollama_ready():
            return {
                "available": True,
                "model_available": True,
                "model": "qwen3.5:9b",
                "base_url": "http://127.0.0.1:11434",
            }

        async def run_specialist(_messages, **_kwargs):
            return {"answer": "找到两个待核实候选。", "tool_calls": [], "warning": None}

        with (
            patch.object(web_gateway, "ollama_status", side_effect=ollama_ready),
            patch.object(web_gateway, "ollama_chat", side_effect=run_specialist) as specialist,
            patch("httpx.AsyncClient", FakeClient),
        ):
            result = await web_gateway.agent_orchestrated_chat(
                [
                    {
                        "role": "user",
                        "content": "请由 Resource Intelligence Agent 帮我发现免费 GitHub 资源。",
                    }
                ]
            )

        self.assertEqual(result["agent_runs"][0]["agent_id"], "resource-intelligence")
        self.assertEqual(specialist.await_args.kwargs["agent_id"], "resource-intelligence")
        self.assertIn("七个一级域", specialist.await_args.kwargs["system_instruction_extra"])
        self.assertEqual(len(requests), 1)
    async def test_learned_agent_is_routed_with_only_its_approved_tools(self):
        requests = []
        profile = {
            "agent_id": "learned-abc123",
            "name": "文献趋势分析 Agent",
            "description": "检索并归纳特定主题的最新文献",
            "instruction": "使用文献工具归纳证据。",
            "tools": [
                {"server_id": "research-drug-discovery", "tool_name": "search_literature"}
            ],
        }

        class FakeResponse:
            is_error = False

            def json(self):
                return {"message": {"role": "assistant", "content": "已完成复用 Agent 的任务。"}}

        class FakeClient:
            def __init__(self, **_kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def post(self, _url, **kwargs):
                requests.append(kwargs["json"])
                return FakeResponse()

        async def ollama_ready():
            return {
                "available": True,
                "model_available": True,
                "model": "qwen3.5:9b",
                "base_url": "http://127.0.0.1:11434",
            }

        async def run_specialist(_messages, **kwargs):
            self.assertEqual(kwargs["agent_id"], "learned-abc123")
            self.assertEqual(
                kwargs["allowed_tools"],
                {("research-drug-discovery", "search_literature")},
            )
            return {
                "answer": "已有证据结果",
                "tool_calls": [],
                "warning": None,
            }

        with (
            patch.object(web_gateway, "ollama_status", side_effect=ollama_ready),
            patch.object(web_gateway, "ollama_chat", side_effect=run_specialist) as specialist,
            patch("resource_registry.lifecycle.active_reusable_agents", return_value=[profile]),
            patch("resource_registry.lifecycle.increment_reusable_agent_usage") as increment,
            patch("httpx.AsyncClient", FakeClient),
        ):
            result = await web_gateway.agent_orchestrated_chat(
                [{"role": "user", "content": "请让文献趋势分析 Agent 检索一个主题"}]
            )

        self.assertEqual(result["agent_runs"][0]["agent_id"], "learned-abc123")
        self.assertEqual(specialist.await_count, 1)
        increment.assert_called_once_with("learned-abc123")
        self.assertEqual(len(requests[0]["tools"]), 13)

    async def test_master_can_submit_a_reusable_agent_from_successful_tool_evidence(self):
        requests = []
        profile_payload = {
            "name": "专题文献 Agent",
            "description": "检索并归纳专题文献证据",
            "instruction": "检索论文并总结研究结论与局限。",
            "source_task": "分析某专题的研究进展",
            "evidence_summary": "检索到了带来源标识的论文结果。",
            "tools": ["research-drug-discovery/search_literature"],
        }
        responses = [
            {
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "function": {
                                "name": "delegate_to_research_evidence",
                                "arguments": {"task": "检索某专题的研究证据"},
                            }
                        }
                    ],
                }
            },
            {
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "function": {
                                "name": "propose_reusable_agent",
                                "arguments": profile_payload,
                            }
                        }
                    ],
                }
            },
            {"message": {"role": "assistant", "content": "研究完成，并提交了可复用 Agent 方案。"}},
        ]

        class FakeResponse:
            is_error = False

            def __init__(self, payload):
                self.payload = payload

            def json(self):
                return self.payload

        class FakeClient:
            def __init__(self, **_kwargs):
                self.responses = iter(responses)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def post(self, _url, **kwargs):
                requests.append(kwargs["json"])
                return FakeResponse(next(self.responses))

        async def ollama_ready():
            return {
                "available": True,
                "model_available": True,
                "model": "qwen3.5:9b",
                "base_url": "http://127.0.0.1:11434",
            }

        async def run_specialist(_messages, **_kwargs):
            return {
                "answer": "检索到了支持该结论的论文。",
                "tool_calls": [
                    {
                        "domain": "research-drug-discovery",
                        "tool": "search_literature",
                        "success": True,
                    }
                ],
                "warning": None,
            }

        proposal = {"agent_id": "learned-proposal", "name": profile_payload["name"], "status": "review_required"}
        with (
            patch.object(web_gateway, "ollama_status", side_effect=ollama_ready),
            patch.object(web_gateway, "ollama_chat", side_effect=run_specialist),
            patch("resource_registry.lifecycle.active_reusable_agents", return_value=[]),
            patch(
                "resource_registry.lifecycle.propose_reusable_agent",
                return_value=proposal,
            ) as save_proposal,
            patch("httpx.AsyncClient", FakeClient),
        ):
            result = await web_gateway.agent_orchestrated_chat(
                [{"role": "user", "content": "检索并归纳该专题最新证据"}]
            )

        self.assertEqual(result["learned_agent_proposals"], [proposal])
        self.assertEqual(
            save_proposal.call_args.args[1],
            {("research-drug-discovery", "search_literature")},
        )
        tool_names = [tool["function"]["name"] for tool in requests[0]["tools"]]
        self.assertEqual(len(tool_names), 12)
        self.assertIn("propose_reusable_agent", tool_names)
        self.assertIn("discover_resources_from_gap", tool_names)
        self.assertIn("finance_quote", tool_names)

    async def test_master_can_register_resource_candidate_for_capability_gap(self):
        requests = []
        responses = [
            {
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "function": {
                                "name": "discover_resources_from_gap",
                                "arguments": {
                                    "gap_description": "实时股价行情 API",
                                    "max_candidates": 2,
                                },
                            }
                        }
                    ],
                }
            },
            {"message": {"role": "assistant", "content": "已登记候选资源，等待人工审查。"}},
        ]

        class FakeResponse:
            is_error = False

            def __init__(self, payload):
                self.payload = payload

            def json(self):
                return self.payload

        class FakeClient:
            def __init__(self, **_kwargs):
                self.responses = iter(responses)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def post(self, _url, **kwargs):
                requests.append(kwargs["json"])
                return FakeResponse(next(self.responses))

        async def ollama_ready():
            return {
                "available": True,
                "model_available": True,
                "model": "qwen3.5:9b",
                "base_url": "http://127.0.0.1:11434",
            }

        async def fake_call_tool(server, tool_name, arguments):
            self.assertEqual(server["id"], "resource-expansion-agents")
            self.assertEqual(tool_name, "discover_resources_from_gap")
            self.assertEqual(arguments["gap_description"], "实时股价行情 API")
            self.assertEqual(arguments["max_candidates"], 2)
            return {
                "isError": False,
                "content": [
                    {"type": "json", "value": {"candidates": [{"name": "示例行情 API"}]}}
                ],
            }

        with (
            patch.object(web_gateway, "ollama_status", side_effect=ollama_ready),
            patch.object(web_gateway, "mcp_call_tool", side_effect=fake_call_tool) as call_tool,
            patch("httpx.AsyncClient", FakeClient),
        ):
            result = await web_gateway.agent_orchestrated_chat(
                [{"role": "user", "content": "帮我查某只股票的实时行情；若缺少工具请登记候选"}]
            )

        self.assertEqual(result["answer"], "已登记候选资源，等待人工审查。")
        call_tool.assert_awaited_once()
        tool_messages = [m for m in requests[1]["messages"] if m.get("role") == "tool"]
        self.assertTrue(any("registered" in str(m.get("content")) for m in tool_messages))

    async def test_master_can_query_a_market_quote_without_delegating(self):
        requests = []
        responses = [
            {
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "function": {
                                "name": "finance_quote",
                                "arguments": json.dumps({"symbol": "sh000001"}),
                            }
                        }
                    ],
                }
            },
            {
                "message": {
                    "role": "assistant",
                    "content": "上证指数收于 3476.47 点，跌幅 2.03%。",
                }
            },
        ]

        class FakeResponse:
            is_error = False

            def __init__(self, payload):
                self.payload = payload

            def json(self):
                return self.payload

        class FakeClient:
            def __init__(self, **_kwargs):
                self.responses = iter(responses)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def post(self, _url, **kwargs):
                requests.append(kwargs["json"])
                return FakeResponse(next(self.responses))

        async def ollama_ready():
            return {
                "available": True,
                "model_available": True,
                "model": "qwen3.5:9b",
                "base_url": "http://127.0.0.1:11434",
            }

        async def fake_call_tool(server, tool_name, arguments):
            self.assertEqual(server["id"], "internet-research")
            self.assertEqual(tool_name, "finance_quote")
            self.assertEqual(arguments["symbol"], "sh000001")
            return {
                "isError": False,
                "content": [
                    {
                        "type": "json",
                        "value": {
                            "symbol": "000001",
                            "price": 3476.47,
                            "change_percent": -2.03,
                            "source": "Tencent Finance (public quote endpoint)",
                        },
                    }
                ],
            }

        with (
            patch.object(web_gateway, "ollama_status", side_effect=ollama_ready),
            patch.object(web_gateway, "mcp_call_tool", side_effect=fake_call_tool) as call_tool,
            patch("httpx.AsyncClient", FakeClient),
        ):
            result = await web_gateway.agent_orchestrated_chat(
                [{"role": "user", "content": "今天上证指数收在多少点？涨跌幅多少？"}]
            )

        self.assertEqual(result["answer"], "上证指数收于 3476.47 点，跌幅 2.03%。")
        self.assertEqual(result["agent_runs"], [])
        call_tool.assert_awaited_once()
        tool_messages = [m for m in requests[1]["messages"] if m.get("role") == "tool"]
        self.assertTrue(any("3476.47" in str(m.get("content")) for m in tool_messages))

    async def test_explicit_agent_name_routes_to_the_named_specialist(self):
        requests = []

        class FakeResponse:
            is_error = False

            def json(self):
                return {
                    "message": {
                        "role": "assistant",
                        "content": "已汇总公共卫生 Agent 的检索结果。",
                    },
                    "model": "qwen3.5:9b",
                }

        class FakeClient:
            def __init__(self, **_kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def post(self, _url, **kwargs):
                requests.append(kwargs["json"])
                return FakeResponse()

        async def ollama_ready():
            return {
                "available": True,
                "model_available": True,
                "model": "qwen3.5:9b",
                "base_url": "http://127.0.0.1:11434",
            }

        async def run_specialist(messages, **kwargs):
            return {"answer": "World Bank 返回了人口数据。", "tool_calls": [], "warning": None}

        with (
            patch.object(web_gateway, "ollama_status", side_effect=ollama_ready),
            patch.object(web_gateway, "ollama_chat", side_effect=run_specialist) as specialist,
            patch("httpx.AsyncClient", FakeClient),
        ):
            result = await web_gateway.agent_orchestrated_chat(
                [
                    {
                        "role": "user",
                        "content": "请让公共卫生 Agent 查询 World Bank 人口数据。",
                    }
                ]
            )

        self.assertEqual(result["agent_runs"][0]["agent_id"], "public-health")
        self.assertEqual(specialist.await_args.kwargs["agent_id"], "public-health")
        self.assertEqual(len(requests), 1)

    async def test_master_dispatches_selected_specialist_and_synthesizes(self):
        requests = []
        specialist_results = []
        responses = [
            {
                "message": {
                    "role": "assistant",
                    "content": json.dumps(
                        {
                            "name": "delegate_to_research_evidence",
                            "arguments": {
                                "task": "检索临床证据并列出来源编号"
                            },
                        },
                        ensure_ascii=False,
                    ),
                },
                "model": "qwen3.5:9b",
            },
            {
                "message": {
                    "role": "assistant",
                    "content": "综合科研证据 Agent 的检索结果如下。",
                },
                "model": "qwen3.5:9b",
            },
        ]

        class FakeResponse:
            is_error = False
            status_code = 200
            text = ""

            def __init__(self, value):
                self.value = value

            def json(self):
                return self.value

        class FakeClient:
            def __init__(self, **_kwargs):
                self.responses = iter(responses)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def post(self, _url, **kwargs):
                requests.append(kwargs["json"])
                return FakeResponse(next(self.responses))

        async def ollama_ready():
            return {
                "available": True,
                "model_available": True,
                "model": "qwen3.5:9b",
                "base_url": "http://127.0.0.1:11434",
            }

        async def run_specialist(messages, **kwargs):
            specialist_results.append((messages, kwargs))
            return {
                "answer": "找到一项可核验研究。",
                "tool_calls": [
                    {
                        "domain": "research-drug-discovery",
                        "domain_name": "科研证据与药物发现 MCP",
                        "tool": "search_literature",
                        "success": True,
                        "executed": True,
                        "agent_id": kwargs["agent_id"],
                        "agent_name": "科研与证据 Agent",
                    }
                ],
                "warning": None,
            }

        with (
            patch.object(web_gateway, "ollama_status", side_effect=ollama_ready),
            patch.object(web_gateway, "ollama_chat", side_effect=run_specialist),
            patch("httpx.AsyncClient", FakeClient),
        ):
            result = await web_gateway.agent_orchestrated_chat(
                [{"role": "user", "content": "请检索临床研究证据"}],
                progress_id="agent-progress-test",
            )

        self.assertEqual(result["answer"], "综合科研证据 Agent 的检索结果如下。")
        self.assertEqual(len(result["agent_runs"]), 1)
        self.assertEqual(result["agent_runs"][0]["agent_id"], "research-evidence")
        self.assertEqual(result["agent_runs"][0]["answer"], "找到一项可核验研究。")
        self.assertEqual(result["tool_calls"][0]["agent_id"], "research-evidence")
        self.assertEqual(len(requests[0]["tools"]), 12)
        self.assertIn("不替它们指定工具", requests[0]["messages"][0]["content"])
        self.assertIn("必须至少委派一个相关专业 Agent", requests[0]["messages"][0]["content"])
        self.assertIn("实时行情必须先查工具", requests[0]["messages"][0]["content"])
        self.assertEqual(len(specialist_results), 1)
        self.assertEqual(specialist_results[0][1]["agent_id"], "research-evidence")
        self.assertTrue(specialist_results[0][1]["capture_tool_results"])
        self.assertIn("允许你自行判断是否需要调用允许使用的 MCP 工具", specialist_results[0][1]["system_instruction_extra"])
        specialist_prompt = specialist_results[0][1]["system_instruction_extra"]
        for rule in (
            "工具不可用或失败时",
            "不要只回“无法提供”",
            "用自身知识给出有边界的回答",
            "“无法核验最新数据”不等于“完全不知道”",
            "仍可提供稳定知识",
            "哪些结论来自本轮工具实时核验",
            "哪些来自模型知识",
            "不把模型知识说成已检索证据",
        ):
            with self.subTest(rule=rule):
                self.assertIn(rule, specialist_prompt)
        self.assertEqual(len(requests), 2)

    async def test_master_can_answer_without_dispatching_agents(self):
        class FakeResponse:
            is_error = False

            def json(self):
                return {
                    "message": {"role": "assistant", "content": "你好，我是 Ark。"},
                    "model": "qwen3.5:9b",
                }

        class FakeClient:
            def __init__(self, **_kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def post(self, *_args, **_kwargs):
                return FakeResponse()

        async def ollama_ready():
            return {
                "available": True,
                "model_available": True,
                "model": "qwen3.5:9b",
                "base_url": "http://127.0.0.1:11434",
            }

        with (
            patch.object(web_gateway, "ollama_status", side_effect=ollama_ready),
            patch.object(web_gateway, "ollama_chat") as specialist,
            patch("httpx.AsyncClient", FakeClient),
        ):
            result = await web_gateway.agent_orchestrated_chat(
                [{"role": "user", "content": "你好"}]
            )

        self.assertEqual(result["answer"], "你好，我是 Ark。")
        self.assertEqual(result["agent_runs"], [])
        self.assertEqual(result["tool_calls"], [])
        specialist.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
