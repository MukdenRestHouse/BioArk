import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from resource_registry import db
from resource_registry import ontology_base as base
from resource_registry import ontology_updater as updater

RESOURCES = [
    ("R1", "G", "生命科学层", "G1", "生物医药", "AutoDock Vina", "分子对接", "蛋白-配体分子对接", "C++", "Apache-2.0", "github.com/ccsb-scripps/AutoDock-Vina", "source_repository"),
    ("R2", "G", "生命科学层", "G1", "生物医药", "RDKit", "化学信息学", "分子描述符与指纹计算", "C++/Python", "BSD-3-Clause", "github.com/rdkit/rdkit", "source_repository"),
    ("R3", "D", "经济与产业层", "D3", "股市与量化", "AkShare", "行情数据", "A 股行情与财经数据接口", "Python", "MIT", "github.com/akfamily/akshare", "source_repository"),
    ("R4", "D", "经济与产业层", "D3", "股市与量化", "Mystery", "其他", "没有任何可识别用途", "", "", "example.org", "unknown"),
    ("R5", "B", "地球系统层", "B1", "气候", "ERA5", "再分析", "全球气候再分析数据", "", "开放", "cds.climate.copernicus.eu", "file_download"),
]


class OntologyTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        patcher = patch.object(db, "DB_PATH", Path(self.temp_dir.name) / "registry.db")
        patcher.start()
        self.addCleanup(patcher.stop)
        environment = patch.dict(
            "os.environ",
            {"GLOBALBRAIN_ONTOLOGY_UPDATE_CONFIG": str(Path(self.temp_dir.name) / "none.json")},
        )
        environment.start()
        self.addCleanup(environment.stop)
        with db.connect() as conn:
            conn.execute(
                """CREATE TABLE resources (
                    resource_id TEXT PRIMARY KEY, domain_code TEXT, domain_name TEXT,
                    module_code TEXT, module_name TEXT, resource_name TEXT NOT NULL,
                    asset_category TEXT, function_description TEXT, tech_stack TEXT,
                    original_license TEXT, source_url TEXT, access_method TEXT)"""
            )
            conn.executemany("INSERT INTO resources VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", RESOURCES)

    def write_config(self, **values):
        path = Path(self.temp_dir.name) / "update.json"
        path.write_text(json.dumps(values), encoding="utf-8")
        environment = patch.dict("os.environ", {"GLOBALBRAIN_ONTOLOGY_UPDATE_CONFIG": str(path)})
        environment.start()
        self.addCleanup(environment.stop)


class SeedTests(unittest.TestCase):
    def test_seed_covers_all_sections_and_divisions_of_the_industry_standard(self):
        seed = base.load_seed()
        codes = {row["c"] for row in seed["industries"]}

        self.assertEqual({code for code in codes if code.isalpha()}, set("ABCDEFGHIJKLMNOPQRST"))
        self.assertEqual(
            {code for code in codes if code.isdigit() and len(code) == 2},
            {f"{number:02d}" for number in range(1, 98)},
        )
        self.assertTrue({"271", "276", "358", "734", "843"} <= codes)

    def test_industry_names_are_unique_and_seed_stays_small(self):
        seed = base.load_seed()
        names = base.industry_display_names(seed["industries"])

        self.assertEqual(len(set(names.values())), len(names))
        self.assertEqual(names["27"], "C27 医药制造业")
        self.assertEqual(names["K"], "K 房地产业")
        self.assertEqual(names["70"], "K70 房地产业")
        total = sum(path.stat().st_size for path in base.seed_dir().glob("*.jsonl"))
        self.assertLess(total, 100 * 1024)

    def test_keyword_scoring_matches_whole_ascii_words_only(self):
        capabilities = [
            {"id": "risk", "k": ["var"]},
            {"id": "omics", "k": ["变异", "genom"]},
        ]

        self.assertEqual(base.score_capabilities("variant calling 变异检测", capabilities), [("omics", 1)])
        self.assertEqual(base.score_capabilities("VaR 风险价值", capabilities), [("risk", 1)])
        self.assertEqual(base.score_capabilities("genomics", capabilities), [("omics", 1)])

    def test_github_url_normalisation_rejects_other_hosts_and_organisations(self):
        self.assertEqual(base._github_url("github.com/rdkit/rdkit/tree/master"), "https://github.com/rdkit/rdkit")
        self.assertEqual(base._github_url("https://github.com/a/b.git"), "https://github.com/a/b")
        self.assertEqual(base._github_url("github.com/MODFLOW-ORG"), "")
        self.assertEqual(base._github_url("gitlab.com/a/b"), "")
        self.assertEqual(base._github_url("github.com.evil.example/a/b"), "")


class SyncBaseTests(OntologyTestCase):
    def test_sync_links_resources_to_modules_capabilities_and_industries(self):
        stats = base.sync_base()

        self.assertFalse(stats["skipped"])
        self.assertEqual(stats["layers"], 7)
        self.assertEqual(stats["modules"], 3)
        self.assertEqual(stats["industry_sections"], 20)
        self.assertEqual(stats["catalog_resources"], 5)
        docking = base.resources_for_capability("cap.bio.docking")
        self.assertEqual([item["name"] for item in docking["resources"]], ["AutoDock Vina"])
        self.assertEqual(docking["resources"][0]["github_url"], "https://github.com/ccsb-scripps/AutoDock-Vina")
        self.assertEqual(docking["resources"][0]["license"], "Apache-2.0")
        pharma = base.resources_for_industry("27")
        self.assertEqual({item["name"] for item in pharma["resources"]}, {"AutoDock Vina", "RDKit"})
        self.assertEqual(base.resources_for_industry("医药制造业")["industry"]["code"], "27")
        self.assertEqual(
            {item["name"] for item in base.resources_for_industry("C")["resources"]},
            {"AutoDock Vina", "RDKit"},
        )
        self.assertEqual(
            {item["name"] for item in base.resources_for_industry("J")["resources"]}, {"AkShare", "Mystery"}
        )

    def test_module_name_is_only_a_fallback_for_capability_mapping(self):
        base.sync_base()

        quant = {item["name"] for item in base.resources_for_capability("cap.finance.quant")["resources"]}
        market = {
            item["name"] for item in base.resources_for_capability("cap.finance.market_data")["resources"]
        }
        self.assertIn("Mystery", quant)
        self.assertNotIn("AkShare", quant)
        self.assertIn("AkShare", market)

    def test_sync_is_idempotent_and_skips_until_seed_or_catalogue_changes(self):
        base.sync_base()
        with db.connect() as conn:
            before = conn.execute("SELECT COUNT(*) FROM resource_ontology_relations").fetchone()[0]

        self.assertTrue(base.sync_base()["skipped"])
        self.assertFalse(base.sync_base(force=True)["skipped"])
        with db.connect() as conn:
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM resource_ontology_relations").fetchone()[0], before
            )
            conn.execute(
                "INSERT INTO resources VALUES ('R6','G','生命科学层','G1','生物医药','GROMACS','分子动力学','动力学模拟','','LGPL','github.com/gromacs/gromacs','source_repository')"
            )
        stats = base.sync_base()
        self.assertFalse(stats["skipped"])
        self.assertEqual(stats["catalog_resources"], 6)

    def test_builtin_tools_are_callable_only_with_recorded_success(self):
        base.sync_base()
        forecast = base.resources_for_capability("cap.ts.forecast")["resources"]
        self.assertEqual({item["validation_status"] for item in forecast}, {"candidate_unverified"})

        with db.connect() as conn:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS execution_events (
                    event_type TEXT, status TEXT, server_id TEXT, tool_name TEXT,
                    started_at TEXT, finished_at TEXT)"""
            )
            conn.execute(
                "INSERT INTO execution_events VALUES ('tool_call','success','internet-research','forecast_stock','t0','t1')"
            )
            conn.execute(
                "INSERT INTO execution_events VALUES ('tool_call','error','internet-research','forecast_time_series','t0','t1')"
            )
        self.assertEqual(base.refresh_builtin_tool_status()["verified"], 1)
        forecast = base.resources_for_capability("cap.ts.forecast")["resources"]
        self.assertEqual(forecast[0]["name"], "forecast_stock（BioArk 内置工具）")
        self.assertEqual(forecast[0]["validation_status"], "verified_callable")
        self.assertEqual(forecast[1]["validation_status"], "candidate_unverified")

    def test_task_lookup_finds_capabilities_and_reports_gaps(self):
        found = base.find_resources_for_task("预测贵州茅台未来一个月股价")
        names = [match["capability"] for match in found["matched_capabilities"]]
        self.assertIn("时间序列预测", names)
        self.assertIn("证券行情数据", names)
        self.assertFalse(found["gap"])
        self.assertTrue(
            any(
                item["name"].startswith("forecast_stock")
                for match in found["matched_capabilities"]
                for item in match["resources"]
            )
        )
        gap = base.find_resources_for_task("量子计算芯片设计")
        self.assertTrue(gap["gap"])
        self.assertEqual(gap["matched_capabilities"], [])

    def test_lookups_validate_input_and_report_unknown_keys(self):
        self.assertFalse(base.resources_for_capability("cap.nope")["found"])
        self.assertFalse(base.resources_for_industry("ZZ")["found"])
        for call in (
            lambda: base.resources_for_capability(""),
            lambda: base.resources_for_industry("27", 0),
            lambda: base.find_resources_for_task("x" * 1001),
            lambda: base.find_resources_for_task("task", True),
        ):
            with self.assertRaises(ValueError):
                call()

    def test_overview_counts_entities_and_relations(self):
        overview = base.overview()

        self.assertEqual(overview["entities_by_type"]["Industry"], 134)
        self.assertEqual(overview["entities_by_type"]["Resource"], 5)
        self.assertEqual(overview["entities_by_type"]["Tool"], 14)
        self.assertIn("SERVES", overview["relations_by_predicate"])
        self.assertIn("PART_OF", overview["relations_by_predicate"])


class FakeResponse:
    def __init__(self, status_code=200, payload=None, headers=None):
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}

    def json(self):
        if self._payload is None:
            raise ValueError("no body")
        return self._payload


class FakeClient:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    async def get(self, url, params=None, headers=None):
        self.calls.append((url, params or {}, headers or {}))
        return self.handler(url, params or {}, headers or {})


def repo(full_name, stars=1500, days_ago=10, spdx="MIT", description="Useful tool", **extra):
    pushed = (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat()
    return {
        "full_name": full_name,
        "stargazers_count": stars,
        "forks_count": 10,
        "open_issues_count": 3,
        "pushed_at": pushed,
        "archived": False,
        "fork": False,
        "license": {"spdx_id": spdx} if spdx is not None else None,
        "topics": ["topic-a"],
        "description": description,
        **extra,
    }


class UpdaterRuleTests(unittest.TestCase):
    def test_config_overrides_are_clamped_and_unknown_keys_ignored(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "c.json"
            path.write_text(
                json.dumps({"signals_per_run": 99999, "min_stars": 1, "bogus": 5, "interval_hours": "x"}),
                encoding="utf-8",
            )
            with patch.dict("os.environ", {"GLOBALBRAIN_ONTOLOGY_UPDATE_CONFIG": str(path)}):
                config = updater.load_config()

        self.assertEqual(config["signals_per_run"], 500)
        self.assertEqual(config["min_stars"], 10)
        self.assertEqual(config["interval_hours"], 24)
        self.assertNotIn("bogus", config)

    def test_repository_rules_reject_low_quality_candidates(self):
        config = dict(updater.DEFAULTS)
        cases = {
            None: repo("good/tool"),
            "too_few_stars": repo("a/b", stars=50),
            "archived": repo("a/b", archived=True),
            "fork": repo("a/b", fork=True),
            "no_recognised_license": repo("a/b", spdx="NOASSERTION"),
            "stale": repo("a/b", days_ago=900),
            "no_description": repo("a/b", description="  "),
            "link_list_not_tool": repo("someone/awesome-bioinformatics"),
            "malformed": repo("../etc/passwd"),
        }
        for expected, item in cases.items():
            self.assertEqual(updater.repository_rejection(item, config), expected, item["full_name"])
        self.assertEqual(updater.repository_rejection(repo("a/b", spdx=None), config), "no_recognised_license")
        self.assertEqual(updater.repository_rejection("nope", config), "malformed")

    def test_maintenance_status_and_helpers(self):
        recent = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
        old = (datetime.now(timezone.utc) - timedelta(days=900)).isoformat()

        self.assertEqual(updater.maintenance_status(False, recent, 24), "active")
        self.assertEqual(updater.maintenance_status(False, old, 24), "stale")
        self.assertEqual(updater.maintenance_status(True, recent, 24), "archived")
        self.assertEqual(updater.maintenance_status(False, "garbage", 24), "unknown")
        self.assertEqual(updater.repo_full_name("https://github.com/rdkit/rdkit"), "rdkit/rdkit")
        self.assertIsNone(updater.repo_full_name("https://example.org/a/b"))
        self.assertEqual(
            updater.split_indicator_name("Life expectancy at birth, total (years)"),
            ("Life expectancy at birth, total", "years"),
        )
        self.assertEqual(updater.split_indicator_name("Agricultural land"), ("Agricultural land", ""))
        self.assertEqual(updater._clean_text("a\x00b\n\n c" + "x" * 50, 10), "a b cxxxx…")
        self.assertTrue(updater._indicator_candidate_ok("SH.DYN.MORT", "Mortality rate, under-5"))
        self.assertFalse(updater._indicator_candidate_ok("SH.DYN.MORT.FE", "Mortality rate, female"))
        self.assertFalse(updater._indicator_candidate_ok("x/../y", "Mortality rate, under-5"))


class UpdaterRunTests(OntologyTestCase):
    def github(self, search_items=None, repo_status=200, remaining="50"):
        def handler(url, params, headers):
            if url.endswith("/search/repositories"):
                return FakeResponse(200, {"items": search_items or []}, {"x-ratelimit-remaining": "9"})
            if "/repos/" in url:
                if headers.get("If-None-Match"):
                    return FakeResponse(304, None, {"x-ratelimit-remaining": remaining})
                if repo_status != 200:
                    return FakeResponse(repo_status, None, {"x-ratelimit-remaining": remaining})
                name = url.split("/repos/")[1]
                return FakeResponse(
                    200, repo(name, stars=4321), {"etag": 'W/"abc"', "x-ratelimit-remaining": remaining}
                )
            return FakeResponse(200, [{}, []])

        return FakeClient(handler)

    async def test_signals_update_maintenance_and_use_etags_on_the_next_run(self):
        base.sync_base()
        updater.initialize()
        config = updater.load_config()

        first = await updater.refresh_signals(self.github(), config)
        client = self.github()
        second = await updater.refresh_signals(client, config)

        self.assertEqual((first["checked"], first["updated"]), (3, 3))
        self.assertEqual((second["checked"], second["unchanged"]), (3, 3))
        self.assertTrue(all(call[2].get("If-None-Match") == 'W/"abc"' for call in client.calls))
        vina = base.resources_for_capability("cap.bio.docking")["resources"][0]
        self.assertEqual(vina["stars"], 4321)
        self.assertEqual(vina["maintenance_status"], "active")

    async def test_missing_repository_is_marked_and_rate_limit_stops_the_loop(self):
        base.sync_base()
        updater.initialize()
        config = updater.load_config()

        missing = await updater.refresh_signals(self.github(repo_status=404), config)
        self.assertEqual(missing["missing"], 3)
        with db.connect() as conn:
            statuses = {
                row[0]
                for row in conn.execute(
                    "SELECT maintenance_status FROM open_resource_registry WHERE github_url != ''"
                ).fetchall()
            }
        self.assertEqual(statuses, {"missing"})

        def limited(url, params, headers):
            return FakeResponse(403, None, {"x-ratelimit-remaining": "0"})

        client = FakeClient(limited)
        stats = await updater.refresh_signals(client, config)
        self.assertTrue(stats["rate_limited"])
        self.assertEqual(len(client.calls), 1)

        reserve = self.github(remaining="5")
        stats = await updater.refresh_signals(reserve, config)
        self.assertTrue(stats["rate_limited"])
        self.assertEqual(len(reserve.calls), 1)

    async def test_discovery_registers_passing_repositories_as_unverified_candidates(self):
        self.write_config(discovery_queries_per_run=1, max_new_per_query=3)
        base.sync_base()
        updater.initialize()
        config = updater.load_config()
        items = [
            repo("new/tool-one", description="Docking <b>tool</b>\n" + "x" * 600),
            repo("rdkit/rdkit"),
            repo("weak/tool", stars=5),
            repo("list/awesome-things"),
            repo("new/tool-two"),
        ]
        client = self.github(search_items=items)

        stats = await updater.discover_resources(client, config, updater.storage_status(config))

        self.assertEqual(stats["registered"], 2)
        self.assertEqual(stats["duplicates"], 1)
        self.assertEqual(stats["rejected"], {"too_few_stars": 1, "link_list_not_tool": 1})
        query = client.calls[0][1]["q"]
        self.assertIn("stars:>=200", query)
        self.assertIn("archived:false", query)
        self.assertTrue(query.startswith("topic:"))
        with db.connect() as conn:
            row = conn.execute(
                """SELECT e.entity_type, e.purpose, r.validation_status, r.license, r.security_risk
                   FROM resource_ontology_entities e
                   JOIN open_resource_registry r ON r.resource_id = e.entity_id
                   WHERE e.name = 'new/tool-one'"""
            ).fetchone()
            first_capability = conn.execute(
                "SELECT capability_id FROM ontology_watch_state WHERE last_run_at IS NOT NULL"
            ).fetchone()[0]
        self.assertEqual(row["entity_type"], "Repository")
        self.assertEqual(row["validation_status"], "candidate_unverified")
        self.assertLessEqual(len(row["purpose"]), config["max_purpose_chars"])
        self.assertNotIn("\n", row["purpose"])
        self.assertIn("not installed or executed", row["security_risk"])
        self.assertTrue(first_capability.startswith("cap.bio"))
        self.assertEqual([item["name"] for item in updater.recent_discoveries()][::-1][0:1], ["new/tool-one"])

        again = await updater.discover_resources(
            self.github(search_items=items), {**config, "discovery_queries_per_run": 60},
            updater.storage_status(config),
        )
        self.assertEqual(again["registered"], 0)

    async def test_per_query_and_total_caps_bound_discovery(self):
        self.write_config(discovery_queries_per_run=1, max_new_per_query=2)
        base.sync_base()
        updater.initialize()
        config = updater.load_config()
        items = [repo(f"org/tool-{index}") for index in range(8)]

        stats = await updater.discover_resources(
            self.github(search_items=items), config, updater.storage_status(config)
        )
        self.assertEqual(stats["registered"], 2)

        capped = {**config, "max_discovered_resources_total": 2}
        storage = updater.storage_status(capped)
        self.assertFalse(storage["discovery_allowed"])
        self.assertIn("达到上限 2 条", storage["blocked_reasons"][0])
        client = self.github(search_items=items)
        stats = await updater.discover_resources(client, capped, storage)
        self.assertEqual((stats["registered"], len(client.calls)), (0, 0))
        self.assertIn("达到上限", stats["skipped_reason"])

    async def test_storage_limits_block_discovery(self):
        updater.initialize()
        config = updater.load_config()
        with patch.object(updater.shutil, "disk_usage", return_value=SimpleNamespace(free=10 * 1024**3)):
            low_disk = updater.storage_status(config)
        self.assertFalse(low_disk["discovery_allowed"])
        self.assertIn("低于保护线 40 GB", low_disk["blocked_reasons"][0])

        tiny = updater.storage_status({**config, "max_db_mb": 0})
        self.assertFalse(tiny["discovery_allowed"])
        self.assertIn("超过上限 0 MB", tiny["blocked_reasons"][0])

    def world_bank(self, coverage):
        year = datetime.now(timezone.utc).year

        def handler(url, params, headers):
            if "/topic/" in url:
                return FakeResponse(
                    200,
                    [
                        {},
                        [
                            {"id": "AA.NEW.ONE", "name": "Shiny new indicator (% of total)"},
                            {"id": "AA.NEW.TWO", "name": "Second new indicator"},
                            {"id": "AA.NEW.ONE.FE", "name": "Shiny new indicator, female (%)"},
                        ],
                    ],
                )
            indicator = url.rsplit("/", 1)[1]
            rows = [
                {"countryiso3code": f"A{index:02d}"[:3], "date": str(year - 1), "value": 1.5}
                for index in range(coverage.get(indicator, 0))
            ] + [{"countryiso3code": "OLD", "date": "1999", "value": 2}, {"countryiso3code": "", "date": str(year), "value": 3}]
            return FakeResponse(200, [{}, rows])

        return FakeClient(handler)

    async def test_cockpit_adds_only_indicators_with_broad_recent_coverage(self):
        self.write_config(cockpit_new_per_run=1, cockpit_checks_per_run=4, cockpit_min_countries=20)
        updater.initialize()
        config = updater.load_config()

        async def translate(title):
            return "全新指标"

        client = self.world_bank({"AA.NEW.ONE": 5, "AA.NEW.TWO": 30})
        stats = await updater.discover_cockpit_indicators(client, config, translate)

        self.assertEqual(stats["added"], 1)
        self.assertEqual(stats["new"][0]["indicator"], "AA.NEW.TWO")
        self.assertEqual(stats["new"][0]["title"], "全新指标")
        self.assertEqual(stats["new"][0]["countries"], 30)
        self.assertFalse(any("AA.NEW.ONE.FE" in call[0] for call in client.calls))
        cockpit = updater.cockpit_config()
        layer = stats["new"][0]["layer"]
        self.assertIn("AA.NEW.TWO", cockpit["layers"][layer]["indicators"])
        self.assertTrue(cockpit["indicators"]["AA.NEW.TWO"]["isNew"])
        self.assertFalse(cockpit["indicators"]["SP.DYN.LE00.IN"]["isNew"])
        self.assertEqual(updater.cockpit_indicator("AA.NEW.TWO"), {"label": "全新指标", "unit": ""})
        self.assertIsNone(updater.cockpit_indicator("AA.NEW.ONE"))
        self.assertIsNone(updater.cockpit_indicator("http://attacker.invalid"))

        repeat = self.world_bank({"AA.NEW.ONE": 5, "AA.NEW.TWO": 30})
        await updater.discover_cockpit_indicators(repeat, config, translate)
        self.assertFalse(any(call[0].endswith("/AA.NEW.ONE") for call in repeat.calls))

    async def test_untranslated_or_non_chinese_translation_keeps_the_english_title(self):
        self.write_config(cockpit_new_per_run=1, cockpit_checks_per_run=2, cockpit_min_countries=20)
        updater.initialize()

        async def translate(title):
            return "Still English"

        stats = await updater.discover_cockpit_indicators(
            self.world_bank({"AA.NEW.ONE": 40}), updater.load_config(), translate
        )

        self.assertEqual(stats["new"][0]["title"], "Shiny new indicator")
        self.assertEqual(updater.cockpit_indicator("AA.NEW.ONE")["unit"], "% of total")

    async def test_seed_cockpit_config_matches_the_original_page(self):
        cockpit = updater.cockpit_config()

        self.assertEqual(len(cockpit["layers"]), 7)
        self.assertEqual(cockpit["auto_added"], 0)
        self.assertEqual(
            cockpit["layers"]["社会与治理层"]["indicators"][:2], ["SH.XPD.CHEX.PC.CD", "SH.XPD.CHEX.GD.ZS"]
        )
        self.assertEqual(cockpit["indicators"]["NY.GDP.PCAP.CD"]["unit"], "美元 / 人")

    async def test_run_update_records_the_run_and_is_due_only_after_the_interval(self):
        self.write_config(discovery_queries_per_run=1, cockpit_new_per_run=0)
        self.assertTrue(updater.is_due())

        result = await updater.run_update("test", client=self.github(search_items=[repo("new/tool")]))

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["stats"]["discovery"]["registered"], 1)
        self.assertEqual(result["stats"]["signals"]["updated"], 3)
        self.assertFalse(updater.is_due())
        status = updater.status()
        self.assertEqual(status["last_run"]["status"], "success")
        self.assertFalse(status["due"])
        self.assertEqual(status["signals"]["trackable_repositories"], 4)
        self.assertEqual(status["storage"]["discovered_resources"], 1)
        with db.connect() as conn:
            conn.execute(
                "UPDATE ontology_update_runs SET finished_at = ?",
                ((datetime.now(timezone.utc) - timedelta(hours=25)).isoformat(),),
            )
        self.assertTrue(updater.is_due())

    async def test_failing_steps_are_isolated_and_concurrent_runs_are_refused(self):
        def broken(url, params, headers):
            raise RuntimeError("network down")

        result = await updater.run_update("test", client=FakeClient(broken))
        self.assertIn(result["status"], {"success", "partial"})
        self.assertEqual(result["stats"]["signals"]["errors"], 3)
        self.assertEqual(result["stats"]["discovery"]["registered"], 0)

        with db.connect() as conn:
            conn.execute(
                "INSERT INTO ontology_update_runs (run_id, trigger_source, status, started_at) VALUES ('x','t','running',?)",
                (datetime.now(timezone.utc).isoformat(),),
            )
        self.assertEqual((await updater.run_update("test", client=FakeClient(broken)))["status"], "already_running")
        with db.connect() as conn:
            conn.execute(
                "UPDATE ontology_update_runs SET started_at = ? WHERE run_id = 'x'",
                ((datetime.now(timezone.utc) - timedelta(hours=2)).isoformat(),),
            )
        self.assertNotEqual(
            (await updater.run_update("test", client=FakeClient(broken)))["status"], "already_running"
        )


if __name__ == "__main__":
    unittest.main()
