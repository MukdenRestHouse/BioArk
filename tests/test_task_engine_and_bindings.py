import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import task_engine
from resource_registry import acquisition
from resource_registry import bindings as B
from resource_registry import db
from resource_registry import ontology_base as base


class TemporaryRegistry(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        patcher = patch.object(db, "DB_PATH", Path(self.temp_dir.name) / "registry.db")
        patcher.start()
        self.addCleanup(patcher.stop)
        B.initialize()
        base.sync_base()


SPEC = {
    "base_url": "https://api.example.org",
    "path": "/v1/items",
    "query_params": {"q": "{query}", "limit": "5"},
    "result_path": "items",
}


class BindingValidationTests(unittest.TestCase):
    def inputs(self, name="query"):
        return [{"name": name, "description": "检索词", "example": "egfr"}]

    def test_valid_spec_is_normalised(self):
        spec = B.normalize_http_spec({**SPEC, "path": "v1/items"}, self.inputs())

        self.assertEqual(spec["path"], "/v1/items")
        self.assertEqual(spec["query_params"], {"q": "{query}", "limit": "5"})

    def test_ssrf_and_template_abuse_are_rejected(self):
        bad = {
            "http base": {**SPEC, "base_url": "http://api.example.org"},
            "ip literal": {**SPEC, "base_url": "https://127.0.0.1"},
            "localhost": {**SPEC, "base_url": "https://localhost"},
            "credentials": {**SPEC, "base_url": "https://user:pw@api.example.org"},
            "port": {**SPEC, "base_url": "https://api.example.org:8443"},
            "query": {**SPEC, "base_url": "https://api.example.org?x=1"},
            "placeholder host": {**SPEC, "base_url": "https://{host}/"},
            "path query": {**SPEC, "path": "/v1/items?q=1"},
            "path traversal": {**SPEC, "path": "/v1/../../etc"},
            "undeclared placeholder": {**SPEC, "query_params": {"q": "{missing}"}},
            "unused input": {**SPEC, "query_params": {"q": "fixed"}},
            "bad result path": {**SPEC, "result_path": "$.items[*]"},
            "bad param name": {**SPEC, "query_params": {"q;drop": "{query}"}},
        }
        for label, spec in bad.items():
            with self.subTest(label), self.assertRaises(ValueError):
                B.normalize_http_spec(spec, self.inputs())

    def test_inputs_are_validated(self):
        with self.assertRaises(ValueError):
            B.normalize_inputs([{"name": "9lives"}])
        with self.assertRaises(ValueError):
            B.normalize_inputs([{"name": "a", "type": "file"}])
        with self.assertRaises(ValueError):
            B.normalize_inputs([{"name": "a"}, {"name": "a"}])
        self.assertEqual(B.normalize_inputs(None if False else []), [])

    def test_arguments_are_coerced_and_checked(self):
        binding = {"inputs": B.normalize_inputs([
            {"name": "query", "description": "", "example": "x"},
            {"name": "n", "type": "integer", "default": 3},
            {"name": "mode", "enum": ["a", "b"], "default": "a"},
            {"name": "series", "type": "number_list", "default": [1, 2]},
        ])}

        values = B.coerce_arguments(binding, {"query": "  egfr ", "n": "5", "series": "1.5, 2,3"})
        self.assertEqual(values, {"query": "egfr", "n": 5, "mode": "a", "series": [1.5, 2.0, 3.0]})
        self.assertEqual(B.coerce_arguments(binding, {"query": "x", "series": [4, 5]})["series"], [4.0, 5.0])
        for arguments in ({}, {"query": ["a"]}, {"query": "x", "n": "abc"}, {"query": "x", "mode": "c"},
                          {"query": "x", "series": "a,b"}, {"query": "y" * 301}):
            with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                B.coerce_arguments(binding, arguments)
        with self.assertRaises(ValueError):
            B.coerce_arguments(binding, "not a dict")

    def test_request_construction_encodes_path_values_only(self):
        spec = B.normalize_http_spec(
            {**SPEC, "path": "/v1/symbol/{symbol}", "query_params": {"q": "{query}", "n": "{n}", "fixed": "1"}},
            B.normalize_inputs([
                {"name": "symbol", "example": "a/b"},
                {"name": "query", "example": "x"},
                {"name": "n", "example": "1", "required": False},
            ]),
        )
        url, params = B.build_request(spec, {"symbol": "a/b", "query": "hé llo"})

        self.assertEqual(url, "https://api.example.org/v1/symbol/a%2Fb")
        self.assertEqual(params, {"q": "hé llo", "fixed": "1"})

    def test_result_path_and_empty_detection(self):
        payload = {"data": {"items": [1, 2]}}

        self.assertEqual(B.extract_result(payload, "data.items"), [1, 2])
        self.assertEqual(B.extract_result(payload, "data.items.0"), 1)
        with self.assertRaisesRegex(ValueError, "segment 'missing'"):
            B.extract_result(payload, "data.missing")
        self.assertTrue(B.is_empty_result([]))
        self.assertTrue(B.is_empty_result({}))
        self.assertFalse(B.is_empty_result([0]))

    def test_compact_keeps_series_and_marks_truncation(self):
        series = [{"year": str(2000 + i), "value": i * 1.234567} for i in range(40)]
        compact = B.compact({"rows": series, "long": "x" * 5000})
        text = json.dumps(compact, ensure_ascii=False)

        self.assertLessEqual(len(text), 3500)
        self.assertIn("共 40 项", text)
        self.assertEqual(B.compact([1, 2, 3]), [1, 2, 3])
        self.assertEqual(len(B.compact(list(range(200)))), 61)


class BindingStoreTests(TemporaryRegistry):
    def test_seed_bindings_are_idempotent_and_cover_capabilities(self):
        first = B.sync_seed_bindings()
        second = B.sync_seed_bindings()

        self.assertEqual(first, second)
        self.assertEqual(first["builtin"], 15)
        self.assertEqual(first["http_seed"], 8)
        summary = B.summary()
        expected = {
            capability
            for row in base.load_seed()["builtin_tools"]
            for capability in row.get("cap", [])
        } | {
            capability
            for row in base._read_jsonl(base.seed_dir() / "http_bindings.jsonl")
            for capability in row.get("cap", [])
        }
        self.assertEqual(summary["capabilities_with_binding"], len(expected))

    def test_bindings_for_capability_orders_verified_first(self):
        ok = B.save_binding(kind="http_get", name="a_api", purpose="p", capabilities=["cap.bio.docking"],
                            spec=SPEC, inputs=[{"name": "query", "example": "x"}], origin="seed")
        other = B.save_binding(kind="http_get", name="b_api", purpose="p", capabilities=["cap.bio.docking"],
                               spec={**SPEC, "path": "/v1/other"}, inputs=[{"name": "query", "example": "x"}],
                               origin="seed")
        B.record_result(other, True)
        B.record_result(ok, False, "boom")

        ordered = [item["name"] for item in B.bindings_for_capability("cap.bio.docking")]
        self.assertEqual(ordered, ["b_api", "a_api"])

    def test_three_failures_disable_a_synthesised_binding(self):
        binding_id = B.save_binding(kind="http_get", name="flaky", purpose="p",
                                    capabilities=["cap.bio.docking"], spec=SPEC,
                                    inputs=[{"name": "query", "example": "x"}], origin="synthesized")
        for _ in range(3):
            B.record_result(binding_id, False, "HTTP 404")

        self.assertEqual(B.get_binding(binding_id)["status"], "failed")
        self.assertNotIn(binding_id, [item["binding_id"] for item in B.bindings_for_capability("cap.bio.docking")])
        B.record_result(binding_id, True)
        self.assertEqual(B.get_binding(binding_id)["status"], "verified")

    def test_unknown_capability_and_kind_are_rejected(self):
        with self.assertRaises(ValueError):
            B.save_binding(kind="http_get", name="x", purpose="p", capabilities=["cap.nope"],
                           spec=SPEC, inputs=[{"name": "query", "example": "x"}], origin="seed")
        with self.assertRaises(ValueError):
            B.save_binding(kind="shell", name="x", purpose="p", capabilities=["cap.bio.docking"],
                           spec=SPEC, inputs=[{"name": "query", "example": "x"}], origin="seed")
        with self.assertRaises(ValueError):
            B.save_binding(kind="http_get", name="x", purpose="p", capabilities=["cap.bio.docking"],
                           spec={"base_url": "http://insecure", "path": "", "query_params": {},
                                 "result_path": ""},
                           inputs=[], origin="seed")

    def test_execute_http_runs_a_declarative_request(self):
        binding = {"spec": B.normalize_http_spec(SPEC, B.normalize_inputs(
            [{"name": "query", "example": "egfr"}])),
            "inputs": B.normalize_inputs([{"name": "query", "example": "egfr"}])}
        requests = []

        class Response:
            status_code = 200
            content = b'{"items": [{"a": 1}]}'
            text = content.decode()
            url = "https://api.example.org/v1/items?q=egfr&limit=5"

            def json(self):
                return json.loads(self.content)

        class Client:
            async def get(self, url, params=None):
                requests.append((url, params))
                return Response()

        with patch.object(B, "_host_is_public", return_value=True):
            outcome = asyncio.run(B.execute_http(binding, {"query": "egfr"}, client=Client()))

        self.assertEqual(requests, [("https://api.example.org/v1/items", {"q": "egfr", "limit": "5"})])
        self.assertEqual(outcome["data"], [{"a": 1}])
        self.assertIn("source_url", outcome)

    def test_execute_http_refuses_private_hosts_and_bad_responses(self):
        binding = {"spec": B.normalize_http_spec(SPEC, B.normalize_inputs(
            [{"name": "query", "example": "egfr"}])),
            "inputs": B.normalize_inputs([{"name": "query", "example": "egfr"}])}

        with patch.object(B, "_host_is_public", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "public address"):
                asyncio.run(B.execute_http(binding, {"query": "x"}, client=object()))

        class ErrorResponse:
            status_code = 500
            text = "boom"
            content = b"boom"

        class Client:
            async def get(self, url, params=None):
                return ErrorResponse()

        with patch.object(B, "_host_is_public", return_value=True):
            with self.assertRaisesRegex(RuntimeError, "HTTP 500"):
                asyncio.run(B.execute_http(binding, {"query": "x"}, client=Client()))


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.catalog = task_engine.capability_catalog()
        self.ids = {row["id"] for row in self.catalog}

    def test_plan_messages_list_every_capability(self):
        system, user = task_engine.plan_messages(["肝素钠最近价格如何"], self.catalog)

        for row in self.catalog[:5]:
            self.assertIn(row["id"], system)
        self.assertIn("用户消息 1：肝素钠最近价格如何", user)
        self.assertIn("direct_answer=true", system)

    def test_clean_plan_accepts_direct_answer_and_drops_bad_steps(self):
        self.assertEqual(
            task_engine.clean_plan(
                {"direct_answer": True, "steps": [{"capability": "cap.bio.entity", "goal": "x"}]},
                self.ids,
            ),
            [],
        )
        plan = task_engine.clean_plan(
            {
                "direct_answer": False,
                "steps": [
                    {"capability": "cap.bio.molecule", "goal": " 取活性化合物 "},
                    {"capability": "cap.invented", "goal": "不存在的能力"},
                    {"capability": "cap.bio.entity", "goal": ""},
                    {"capability": "cap.ts.forecast", "goal": "预测"},
                    {"capability": "cap.bio.omics", "goal": "超过四步上限"},
                ],
            },
            self.ids,
        )
        self.assertEqual(
            plan,
            [
                {"capability": "cap.bio.molecule", "goal": "取活性化合物"},
                {"capability": "cap.ts.forecast", "goal": "预测"},
            ],
        )
        self.assertIsNone(task_engine.clean_plan("not json", self.ids))
        self.assertIsNone(task_engine.clean_plan({"direct_answer": False}, self.ids))

    def test_commodity_price_requests_override_a_direct_answer_or_wrong_plan(self):
        question = ["未来三个月的铜价走势如何？"]

        self.assertTrue(task_engine.is_commodity_price_request(question))
        self.assertEqual(
            task_engine.ensure_commodity_price_step(question, []),
            [{"capability": "cap.finance.commodity", "goal": question[-1]}],
        )
        self.assertEqual(
            task_engine.ensure_commodity_price_step(
                question,
                [
                    {"capability": "cap.ts.forecast", "goal": "再次执行时间序列预测"},
                    {"capability": "cap.ts.backtest", "goal": "再次回测"},
                    {"capability": "cap.bio.entity", "goal": "搜索相关实体"},
                ],
            ),
            [
                {"capability": "cap.finance.commodity", "goal": question[-1]},
                {"capability": "cap.bio.entity", "goal": "搜索相关实体"},
            ],
        )

    def test_stock_forecast_overrides_planner_steps_and_forces_forecast_tool(self):
        question = "预测浙江新合成未来三个月的股价走势"
        steps = task_engine.ensure_stock_forecast_step(
            True,
            [question],
            [
                {"capability": "cap.finance.market_data", "goal": "尝试猜测证券代码"},
                {"capability": "cap.ai.llm_inference", "goal": "搜索公司信息"},
            ],
        )

        self.assertEqual(
            steps,
            [
                {
                    "capability": "cap.finance.market_data",
                    "goal": question,
                    "tool": "forecast_stock",
                }
            ],
        )

    def test_selection_schema_lists_binding_names_and_inputs(self):
        binding = {"name": "uniprot_search", "purpose": "p",
                   "inputs": [{"name": "query", "description": "d", "example": "EGFR", "required": True}]}
        schema = task_engine.selection_schema([binding])

        self.assertEqual(schema["properties"]["tool"]["enum"], ["uniprot_search"])
        self.assertIn("query", schema["properties"]["arguments"]["properties"])

    def test_describe_binding_mentions_required_and_optional_inputs(self):
        binding = B.get_binding  # noqa: F841 - ensure module imported
        text = task_engine.describe_binding(
            {
                "name": "x",
                "purpose": "获取数据",
                "inputs": [
                    {"name": "query", "description": "检索词", "example": "EGFR", "required": True},
                    {"name": "limit", "description": "条数", "default": 5, "required": False,
                     "enum": ["1", "5"]},
                ],
            }
        )
        self.assertIn("x：获取数据", text)
        self.assertIn("参数 query（必填）：检索词［示例 EGFR］", text)
        self.assertIn("默认 5", text)
        self.assertIn("可选值 1/5", text)

    def test_result_failure_recognises_empty_payloads(self):
        self.assertIsNotNone(task_engine.result_failure([]))
        self.assertIsNotNone(task_engine.result_failure({"results": [], "count": 0}))
        self.assertEqual(task_engine.result_failure({"results": [{"a": 1}], "count": 1}), None)
        self.assertEqual(task_engine.result_failure([{"a": 1}]), None)
        self.assertIn(
            "需要发现",
            task_engine.result_failure(
                {"status": "source_gap", "discovery_required": True, "error": "地区报价缺失"}
            ),
        )
        self.assertIsNone(task_engine.result_failure({"status": "needs_clarification"}))
        self.assertIn(
            "上市公司",
            task_engine.result_failure(
                {"status": "company_unresolved", "message": "没有找到与该名称或代码匹配的上市公司"}
            ),
        )

    def test_unsupported_numbers_checks_decimals_and_percentages(self):
        evidence = [{"value": 1469.13, "change": 0.153, "rsi": 58.8}]

        self.assertEqual(task_engine.unsupported_numbers("价格 1469.1，涨 15.3%，RSI 58.8。", evidence), [])
        self.assertEqual(task_engine.unsupported_numbers("目标价 1650.5。", evidence), ["1650.5"])
        self.assertEqual(task_engine.unsupported_numbers("约 2030 年。", evidence), [])

    def test_sources_section_lists_tools_and_urls(self):
        text = task_engine.sources_section([
            {"status": "ok", "tool": "uniprot_search", "source_url": "",
             "data": [{"source_url": "https://rest.uniprot.org/x"}, {"source_url": "https://rest.uniprot.org/x"}]},
            {"status": "failed", "tool": "x"},
        ])
        self.assertIn("uniprot_search：https://rest.uniprot.org/x", text)
        self.assertNotIn("x：", text)


class EngineTests(TemporaryRegistry):
    def setUp(self):
        super().setUp()
        self.requests = []
        B.save_binding(kind="http_get", name="chembl_target_search", purpose="靶点检索",
                       capabilities=["cap.bio.entity"], spec=SPEC,
                       inputs=[{"name": "query", "example": "EGFR"}], origin="seed",
                       status="draft")
        self.binding = B.bindings_for_capability("cap.bio.entity")[0]

    def engine(self, data=None, stream="答案正文。"):
        async def llm_json(system, user, schema, num_predict=400, purpose=""):
            self.requests.append(("json", purpose, system, user, schema))
            if purpose == "select":
                return {"tool": self.binding["name"], "arguments": {"query": "EGFR"}}
            return None

        async def llm_stream(messages, on_delta):
            self.requests.append(("stream", "", "", messages[-1]["content"], messages))
            on_delta(stream)
            return stream

        async def call_http(binding, arguments):
            self.requests.append(("http", binding["name"], "", json.dumps(arguments), None))
            return {"data": data if data is not None else [{"molecule_pref_name": "TAK-020", "standard_value": 5.012e-9}],
                    "source_url": "https://api.example.org/v1/items?q=EGFR"}

        return llm_json, llm_stream, call_http

    def run_task(self, steps, **engine_kwargs):
        emit = []
        llm_json, llm_stream, call_http = self.engine(**engine_kwargs)
        result = asyncio.run(
            task_engine.run_task(
                "EGFR 的高活性化合物有哪些",
                steps,
                llm_json=llm_json,
                llm_stream=llm_stream,
                call_mcp=AsyncMock(),
                call_http=call_http,
                on_delta=emit.append,
                acquire=None,
            )
        )
        return result, emit

    def test_task_runs_steps_and_synthesises_with_sources(self):
        result, emit = self.run_task([{"capability": "cap.bio.entity", "goal": "取活性化合物"}])

        kinds = [item[0] for item in self.requests]
        self.assertEqual(kinds, ["json", "http", "stream"])
        self.assertEqual(result["tool_calls"][0]["tool"], self.binding["name"])
        self.assertTrue(result["tool_calls"][0]["success"])
        self.assertTrue(result["answer"].startswith("答案正文。"))
        self.assertIn("【本次调用的工具与来源】", result["answer"])
        self.assertIsNone(result["warning"])
        self.assertEqual(result["plan"][0]["status"], "ok")
        self.assertEqual(emit, ["答案正文。", result["answer"][len("答案正文。"):]])
        self.assertEqual(B.get_binding(self.binding["binding_id"])["success_count"], 1)

    def test_empty_result_triggers_one_retry_then_reports_failure(self):
        result, _emit = self.run_task(
            [{"capability": "cap.bio.entity", "goal": "取活性化合物"}], data=[]
        )

        select_calls = [item for item in self.requests if item[1] == "select"]
        self.assertEqual(len(select_calls), task_engine.MAX_ATTEMPTS_PER_STEP)
        self.assertIn("上一次调用失败", select_calls[1][3])
        self.assertEqual(result["plan"][0]["status"], "failed")
        self.assertIn("未取得数据", self.requests[-1][3])
        self.assertIn("没有任何步骤取得数据", result["warning"])

    def test_gap_without_bindings_is_reported_not_invented(self):
        result, _emit = self.run_task([{"capability": "cap.trade.flows", "goal": "查肝素出口"}])

        self.assertEqual(result["tool_calls"], [])
        self.assertEqual(result["plan"][0]["status"], "gap")
        self.assertIn("没有可调用的工具", result["plan"][0]["detail"])
        self.assertIn("没有任何步骤取得数据", result["warning"])

    def test_acquisition_is_tried_once_and_gap_result_is_kept(self):
        calls = []

        async def acquire(capability_id, goal, progress=None):
            calls.append(capability_id)
            return {"status": "failed", "detail": "没有找到可尝试的公开接口文档"}

        emit = []
        llm_json, llm_stream, call_http = self.engine()
        result = asyncio.run(
            task_engine.run_task(
                "肝素出口", [{"capability": "cap.trade.flows", "goal": "查出口"}],
                llm_json=llm_json, llm_stream=llm_stream, call_mcp=AsyncMock(),
                on_delta=emit.append, acquire=acquire,
            )
        )

        self.assertEqual(calls, ["cap.trade.flows"])
        self.assertEqual(result["plan"][0]["status"], "gap")
        self.assertEqual(result["plan"][0]["acquisition"]["status"], "failed")

    def test_failed_live_tool_searches_and_executes_newly_verified_binding(self):
        calls = []

        async def llm_json(system, user, schema, num_predict=400, purpose=""):
            if purpose != "select":
                return None
            name = schema["properties"]["tool"]["enum"][0]
            return {"tool": name, "arguments": {"query": "铜价"}}

        async def llm_stream(messages, on_delta):
            on_delta("完成。")
            return "完成。"

        async def call_http(binding, arguments):
            calls.append(binding["name"])
            if binding["name"] == self.binding["name"]:
                return {"data": [], "source_url": ""}
            return {"data": [{"price": 9200, "unit": "USD/ton"}], "source_url": "https://api.example.org"}

        async def acquire(capability_id, goal, progress=None):
            binding_id = B.save_binding(
                kind="http_get",
                name="public_commodity_price",
                purpose="获取公开商品价格",
                capabilities=[capability_id],
                spec=SPEC,
                inputs=[{"name": "query", "example": "copper"}],
                origin="synthesized",
                source_url="https://api.example.org/docs",
                status="verified",
            )
            B.record_result(binding_id, True)
            return {
                "status": "verified",
                "binding_id": binding_id,
                "binding_name": "public_commodity_price",
                "source_url": "https://api.example.org/docs",
            }

        result = asyncio.run(
            task_engine.run_task(
                "查询并预测铜价",
                [{"capability": "cap.bio.entity", "goal": "查询铜价历史"}],
                llm_json=llm_json,
                llm_stream=llm_stream,
                call_mcp=AsyncMock(),
                call_http=call_http,
                on_delta=lambda _text: None,
                acquire=acquire,
            )
        )

        self.assertEqual(calls, [self.binding["name"]] * task_engine.MAX_ATTEMPTS_PER_STEP + [
            "public_commodity_price"
        ])
        self.assertEqual(result["plan"][0]["status"], "ok")
        self.assertEqual(result["plan"][0]["tool"], "public_commodity_price")
        self.assertTrue(result["plan"][0]["acquired"])
        self.assertEqual(result["plan"][0]["acquisition"]["status"], "verified")

    def test_unresolved_stock_stops_without_guessed_tools_or_resource_search(self):
        B.save_binding(
            kind="mcp_tool",
            name="forecast_stock",
            purpose="按公司名称或代码预测股票价格",
            capabilities=["cap.finance.market_data"],
            spec={"server": "internet-research", "tool": "forecast_stock"},
            inputs=[
                {"name": "company_or_symbol", "example": "公司名称"},
                {"name": "horizon_days", "type": "integer", "default": 20},
            ],
            origin="builtin",
        )
        select_count = []
        call_mcp = AsyncMock(
            return_value={
                "status": "company_unresolved",
                "message": "没有找到与该名称或代码匹配的上市公司、指数或 ETF；未生成预测。",
            }
        )
        call_http = AsyncMock()
        acquire = AsyncMock(return_value={"status": "verified"})

        async def llm_json(system, user, schema, num_predict=400, purpose=""):
            select_count.append(purpose)
            return {
                "tool": "forecast_stock",
                "arguments": {"company_or_symbol": "浙江新合成", "horizon_days": 63},
            }

        llm_stream = AsyncMock(return_value="不应调用模型生成失败结论")
        result = asyncio.run(
            task_engine.run_task(
                "预测浙江新合成未来三个月的股价走势",
                [
                    {
                        "capability": "cap.finance.market_data",
                        "goal": "预测浙江新合成未来三个月的股价走势",
                        "tool": "forecast_stock",
                    },
                    {"capability": "cap.ai.llm_inference", "goal": "补充基本面判断"},
                ],
                llm_json=llm_json,
                llm_stream=llm_stream,
                call_mcp=call_mcp,
                call_http=call_http,
                on_delta=lambda _text: None,
                acquire=acquire,
            )
        )

        self.assertEqual(len(result["plan"]), 1)
        self.assertEqual(len(result["tool_calls"]), 1)
        self.assertEqual(result["tool_calls"][0]["tool"], "forecast_stock")
        self.assertFalse(result["tool_calls"][0]["success"])
        self.assertEqual(result["plan"][0]["status"], "failed")
        self.assertIn("请提供股票代码/交易所", result["answer"])
        self.assertIn("不需要原料或商品信息", result["answer"])
        self.assertIn("未生成股价预测", result["warning"])
        call_mcp.assert_awaited_once()
        call_http.assert_not_awaited()
        acquire.assert_not_awaited()
        llm_stream.assert_not_awaited()

    def test_ambiguous_identifiers_from_earlier_steps_are_tried_in_turn(self):
        search = B.save_binding(
            kind="http_get", name="lookup", purpose="按名称查出两个候选 ID",
            capabilities=["cap.bio.entity"], spec=SPEC,
            inputs=[{"name": "query", "example": "EGFR"}], origin="seed",
        )
        by_id = B.save_binding(
            kind="http_get", name="by_id", purpose="按 ID 取记录",
            capabilities=["cap.bio.literature"],
            spec={**SPEC, "path": "/v1/by-id", "query_params": {"id": "{record_id}"}},
            inputs=[{"name": "record_id", "example": "A"}], origin="seed",
        )
        calls = []

        async def llm_json(system, user, schema, num_predict=400, purpose=""):
            if purpose != "select":
                return None
            return (
                {"tool": "lookup", "arguments": {"query": "EGFR"}}
                if "lookup" in schema["properties"]["tool"]["enum"]
                else {"tool": "by_id", "arguments": {"record_id": "A"}}
            )

        async def llm_stream(messages, on_delta):
            return "完成。"

        async def call_http(binding, arguments):
            calls.append((binding["name"], dict(arguments)))
            if binding["name"] == "lookup":
                return {"data": [{"record_id": "A"}, {"record_id": "B"}], "source_url": ""}
            if arguments.get("record_id") == "B":
                return {"data": [{"record_id": "B", "value": 1}], "source_url": ""}
            return {"data": [], "source_url": ""}

        result = asyncio.run(
            task_engine.run_task(
                "取两个候选里能查到数据的那一个",
                [
                    {"capability": "cap.bio.entity", "goal": "查出候选 ID"},
                    {"capability": "cap.bio.literature", "goal": "按 ID 取记录"},
                ],
                llm_json=llm_json,
                llm_stream=llm_stream,
                call_mcp=AsyncMock(),
                on_delta=lambda _text: None,
                call_http=call_http,
            )
        )

        self.assertEqual(result["plan"][1]["status"], "ok")
        self.assertEqual(result["plan"][1]["arguments"], {"record_id": "B"})
        self.assertEqual(
            calls,
            [("lookup", {"query": "EGFR"}), ("by_id", {"record_id": "A"}),
             ("by_id", {"record_id": "B"})],
        )
        self.assertEqual(
            [(call["tool"], call["success"]) for call in result["tool_calls"]],
            [("lookup", True), ("by_id", False), ("by_id", True)],
        )
        self.assertIn("返回结果为空", result["tool_calls"][1]["error"])

    def test_answer_with_invented_number_is_flagged(self):
        result, _emit = self.run_task(
            [{"capability": "cap.bio.entity", "goal": "取活性化合物"}],
            stream="该化合物 IC50 为 7.77 nM。",
        )

        self.assertIn("7.77", result["warning"])
        self.assertIn("找不到", result["warning"])


class AcquisitionTests(TemporaryRegistry):
    ASDOC = (
        "Demo API documentation https://api.example.org/v1/items?q=egfr . "
        "Call https://api.example.org/v1/items with the query parameter q. " * 4
    )

    def spec(self, **overrides):
        return {
            "name": "demo_search",
            "purpose": "演示数据检索",
            "base_url": "https://api.example.org",
            "path": "/v1/items",
            "query_params": {"q": "{query}", "limit": 5},
            "inputs": [{"name": "query", "description": "检索词", "example": "egfr"}],
            "result_path": "items",
            **overrides,
        }

    async def run_acquire(
        self, model_spec=None, doc=None, fetch=None, suggest=None, search_sources=None
    ):
        async def llm_json(system, user, schema, num_predict=400, purpose=""):
            if purpose == "suggest_api":
                return {"apis": suggest or []}
            return model_spec if model_spec is not None else {"apis": []}

        async def fetch_page(url):
            if fetch is not None:
                return fetch(url)
            return doc if doc is not None else self.ASDOC

        return await acquisition.acquire(
            "cap.finance.commodity",
            "生猪价格",
            llm_json=llm_json,
            fetch_page=fetch_page,
            search_sources=search_sources,
        )

    def test_public_search_results_are_tried_before_model_and_catalogue_sources(self):
        searched_queries = []

        async def search_sources(query):
            searched_queries.append(query)
            return {
                "results": [
                    {
                        "resource_name": "Public price API",
                        "official_url": "https://api.example.org/docs",
                    }
                ]
            }

        async def fake_execute(binding, arguments):
            return {"data": {"items": [{"price": 12.3}]}, "source_url": ""}

        with patch.object(B, "execute_http", side_effect=fake_execute):
            result = asyncio.run(
                self.run_acquire(
                    model_spec=self.spec(),
                    search_sources=search_sources,
                )
            )

        self.assertEqual(result["status"], "verified")
        self.assertIn("生猪价格", searched_queries[0])
        self.assertEqual(result["source_url"], "https://api.example.org/docs")

    def test_successful_acquisition_registers_a_verified_binding(self):
        async def fake_execute(binding, arguments):
            if binding["spec"]["result_path"]:
                return {"data": [{"price": 12.3}], "source_url": "https://api.example.org/v1/items"}
            return {"data": {"other": 1, "items": [{"price": 12.3}]}, "source_url": ""}

        with patch.object(B, "execute_http", side_effect=fake_execute):
            result = asyncio.run(self.run_acquire(model_spec=self.spec(), suggest=[
                {"name": "Demo", "doc_url": "https://api.example.org/docs"}
            ]))

        self.assertEqual(result["status"], "verified")
        self.assertEqual(result["binding_name"], "demo_search")
        saved = B.bindings_for_capability("cap.finance.commodity")
        self.assertEqual(saved[0]["name"], "demo_search")
        self.assertEqual(saved[0]["status"], "verified")
        self.assertEqual(saved[0]["origin"], "synthesized")
        self.assertEqual(saved[0]["spec"]["result_path"], "items")

    def test_result_path_is_repaired_when_the_model_guessed_wrong(self):
        async def fake_execute(binding, arguments):
            return {"data": {"data": {"items": [{"price": 1}]}}, "source_url": ""}

        with patch.object(B, "execute_http", side_effect=fake_execute):
            result = asyncio.run(
                self.run_acquire(
                    model_spec=self.spec(),
                    suggest=[{"name": "Demo", "doc_url": "https://api.example.org/docs"}],
                )
            )

        self.assertEqual(result["status"], "verified")
        self.assertEqual(B.get_binding(result["binding_id"])["spec"]["result_path"], "data.items")

    def test_english_input_names_required_and_host_must_appear_in_docs(self):
        with patch.object(B, "execute_http", side_effect=AsyncMock(return_value={"data": [1]})) as execute:
            chinese = self.spec(
            query_params={"q": "{检索词}", "limit": 5},
            inputs=[{"name": "检索词", "description": "", "example": "egfr"}],
        )
            suggest = [{"name": "Demo", "doc_url": "https://api.example.org/docs"}]
            renamed = asyncio.run(self.run_acquire(model_spec=chinese, suggest=suggest))
            self.assertEqual(renamed["status"], "verified")
            saved = B.get_binding(renamed["binding_id"])
            self.assertEqual(saved["inputs"][0]["name"], "arg1")
            self.assertEqual(saved["spec"]["query_params"]["q"], "{arg1}")

            no_example = self.spec(inputs=[{"name": "query", "description": "", "example": ""}])
            self.assertEqual(
                (asyncio.run(self.run_acquire(model_spec=no_example, suggest=suggest)))["status"],
                "failed",
            )

            foreign = self.spec(base_url="https://api.unknown-host.example")
            self.assertEqual(
                (asyncio.run(self.run_acquire(model_spec=foreign, suggest=suggest)))["status"],
                "failed",
            )

            no_data = self.spec()
            execute.side_effect = AsyncMock(return_value={"data": [], "source_url": ""})
            self.assertEqual(
                (asyncio.run(self.run_acquire(model_spec=no_data, suggest=suggest)))["status"],
                "failed",
            )

    def test_failed_sources_are_not_retried_for_a_week(self):
        result = asyncio.run(self.run_acquire(doc="too short"))
        self.assertEqual(result["status"], "failed")
        self.assertIn("可尝试", result["detail"])

        second = asyncio.run(self.run_acquire())
        self.assertEqual(second["status"], "failed")
        self.assertIn("可尝试", second["detail"])

    def test_catalogue_resources_are_tried_before_model_suggestions(self):
        from resource_registry import open_resource_ontology as ontology

        ontology.register_resource(
            {
                "resource_name": "Price API",
                "purpose": "商品价格接口",
                "resource_type": "API",
                "official_url": "https://price.example/api",
                "capabilities": ["大宗商品与原料价格"],
                "access_method": "rest_api",
            }
        )
        order = []

        async def fetch_page(url):
            order.append(url)
            return self.ASDOC

        async def llm_json(system, user, schema, num_predict=400, purpose=""):
            if purpose == "suggest_api":
                return {"apis": [{"name": "Suggested", "doc_url": "https://suggested.example/docs"}]}
            # Fail for the suggested host so the catalogue resource is reached.
            if "suggested.example" in user:
                return None
            host = user.split("文档（")[1].split("）")[0].split("/")[2]
            return {
                "name": "price_search",
                "purpose": "价格数据",
                "base_url": f"https://{host}",
                "path": "/v1/items",
                "query_params": {"q": "{query}"},
                "inputs": [{"name": "query", "description": "", "example": "pork"}],
                "result_path": "",
            }

        async def fetch_page_with_hosts(url):
            order.append(url)
            host = url.split("/")[2]
            return (f"API documentation for {host}. Call https://{host}/v1/items with q. ") * 8

        with patch.object(B, "execute_http", side_effect=AsyncMock(return_value={"data": [1]})):
            result = asyncio.run(
                acquisition.acquire(
                    "cap.finance.commodity",
                    "生猪价格",
                    llm_json=llm_json,
                    fetch_page=fetch_page_with_hosts,
                )
            )

        self.assertEqual(result["status"], "verified")
        self.assertEqual(order[0], "https://suggested.example/docs")
        self.assertIn("https://price.example/api", order)

    def test_spec_validation_helpers(self):
        draft = {**self.spec(), "name": "My API!", "purpose": "x",
                 "inputs": [{"name": "query", "description": "", "example": "a"}]}
        spec, inputs, name, purpose = acquisition.normalize_model_spec(json.dumps(draft))
        self.assertEqual(name, "my_api")
        self.assertEqual(purpose, "x")
        self.assertEqual(len(inputs), 1)
        for bad in (None, {}, {"name": "x"}, [1, 2]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                acquisition.normalize_model_spec(bad)
        self.assertTrue(acquisition.host_allowed(SPEC, "https://docs.example.org/x", "api.example.org"))
        self.assertTrue(acquisition.host_allowed({"base_url": "https://api.other.org"},
                                                 "https://api.other.org/docs", "no mention"))
        self.assertFalse(acquisition.host_allowed(SPEC, "https://docs.other.org/x", "nothing here"))
        self.assertEqual(acquisition.pick_result_path({"items": [1]}, "items"), "items")
        self.assertEqual(acquisition.pick_result_path({"items": [1]}, "wrong"), "items")
        self.assertIsNone(acquisition.pick_result_path({"error": "x"}, ""))
        self.assertEqual(acquisition.pick_result_path([1, 2], ""), "")


if __name__ == "__main__":
    unittest.main()
