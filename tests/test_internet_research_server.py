import io
import json
import os
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from openpyxl import Workbook

from mcp_servers import internet_research_server as internet

_ARCHIVE_TEMP_DIR = None
_ARCHIVE_ENV = None


def setUpModule():
    global _ARCHIVE_TEMP_DIR, _ARCHIVE_ENV
    _ARCHIVE_TEMP_DIR = tempfile.TemporaryDirectory()
    _ARCHIVE_ENV = patch.dict(
        os.environ,
        {
            "GLOBALBRAIN_PRICE_ARCHIVE_DB": os.path.join(
                _ARCHIVE_TEMP_DIR.name, "price_archive.db"
            )
        },
    )
    _ARCHIVE_ENV.start()


def tearDownModule():
    _ARCHIVE_ENV.stop()
    _ARCHIVE_TEMP_DIR.cleanup()


class FakeResponse:
    def __init__(self, payload, content=b"{}", text=None, headers=None, url=None):
        self.payload = payload
        self.content = content
        self.text = text if text is not None else content.decode("utf-8", "replace")
        self.headers = headers or {}
        if url is not None:
            self.url = url

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class FakeClient:
    response = None
    requests = []

    def __init__(self, **kwargs):
        self.options = kwargs

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def get(self, url, params=None):
        self.requests.append((url, params, self.options))
        return self.response


class RoutingFakeClient:
    """Fake httpx client that returns a per-URL response so multi-source fallback can be tested."""

    routes = []
    requests = []

    def __init__(self, **kwargs):
        self.options = kwargs

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def get(self, url, params=None):
        self.requests.append((url, params, self.options))
        for fragment, outcome in self.routes:
            if fragment in url:
                if isinstance(outcome, Exception):
                    raise outcome
                return outcome
        raise RuntimeError(f"no fake route for {url}")


def _tencent_payload(price="354.07", previous="349.08", change="4.99", percent="1.43"):
    fields = [
        "200", "苹果", "AAPL.OQ", price, previous, "348.06", "41270446",
        "0", "0", "353.84", "80", "0", "0", "0", "0", "0", "0", "0", "0",
        "353.88", "200", "0", "0", "0", "0", "0", "0", "0", "0", "",
        "2026-11-24 16:00:02", change, percent, "354.40", "345.88", "USD",
        "41270446", "14553316550",
    ]
    body = "~".join(fields)
    return 'v_usAAPL="' + body + '";'


def _world_bank_workbook():
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Monthly Prices"
    sheet.append(["World Bank Commodity Price Data (The Pink Sheet)"])
    sheet.append(["monthly prices in nominal US dollars, 1960 to present"])
    sheet.append(["(monthly series are available only in nominal US dollars)"])
    sheet.append(["Updated on December 02, 2026"])
    sheet.append(["Period", "Crude oil, average", "Copper", "Crude oil, Brent"])
    sheet.append(["", "($/bbl)", "($/mt)", "($/bbl)"])
    for index in range(240):
        year = 2000 + index // 12
        month = index % 12 + 1
        sheet.append([f"{year}M{month:02d}", 20 + index * 0.1, 1500 + index * 2, 20 + index * 0.1])
    output = io.BytesIO()
    workbook.save(output)
    workbook.close()
    return output.getvalue()


class InternetResearchServerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        # Keep the on-disk SEC directory cache out of the real project folder.
        cache_dir = tempfile.TemporaryDirectory()
        self.addCleanup(cache_dir.cleanup)
        environment = patch.dict("os.environ", {"GLOBALBRAIN_CACHE_DIR": cache_dir.name})
        environment.start()
        self.addCleanup(environment.stop)
        internet._SEC_TICKER_INDEX = None
        self.addCleanup(setattr, internet, "_SEC_TICKER_INDEX", None)

    async def test_github_resource_search_marks_candidates_unverified_and_unknown_license(self):
        response = {
            "items": [
                {
                    "full_name": "example/open-tool",
                    "description": "A public tool",
                    "html_url": "https://github.com/example/open-tool",
                    "license": None,
                    "pushed_at": "2026-10-01T00:00:00Z",
                    "stargazers_count": 123,
                    "topics": ["bioinformatics"],
                    "archived": False,
                }
            ]
        }
        with patch.object(internet, "_get_json_any", new=AsyncMock(return_value=response)) as request:
            payload = json.loads(
                await internet.search_public_resources("open tool", "github", 4)
            )

        self.assertEqual(payload["result_count"], 1)
        candidate = payload["results"][0]
        self.assertEqual(candidate["resource_name"], "example/open-tool")
        self.assertEqual(candidate["verification_status"], "candidate_unverified")
        self.assertEqual(candidate["license"], "unknown")
        self.assertEqual(candidate["stars"], 123)
        self.assertEqual(candidate["topics"], ["bioinformatics"])
        self.assertFalse(candidate["archived"])
        args, kwargs = request.await_args.args, request.await_args.kwargs
        self.assertEqual(args[0], internet.GITHUB_REPOSITORY_SEARCH_API)
        self.assertEqual(args[1]["per_page"], 10)
        self.assertNotIn("sort", args[1])
        self.assertIn("stars:>50", args[1]["q"])
        self.assertIn("archived:false", args[1]["q"])
        self.assertRegex(args[1]["q"], r"pushed:>\d{4}-\d{2}-\d{2}")
        self.assertEqual(kwargs["headers"]["Accept"], "application/vnd.github+json")

    async def test_github_resource_search_uses_optional_token(self):
        response = {"items": []}
        with patch.dict("os.environ", {"GITHUB_TOKEN": "test-github-token"}):
            with patch.object(
                internet, "_get_json_any", new=AsyncMock(return_value=response)
            ) as request:
                await internet._search_public_resource_source("github", "open tool", 5)
        self.assertEqual(
            request.await_args.kwargs["headers"]["Authorization"],
            "Bearer test-github-token",
        )

    async def test_huggingface_candidates_identify_gated_access_and_license(self):
        response = [
            {
                "id": "org/model",
                "pipeline_tag": "text-classification",
                "cardData": {"license": "apache-2.0"},
                "gated": True,
            }
        ]
        with patch.object(internet, "_get_json_any", new=AsyncMock(return_value=response)):
            payload = json.loads(
                await internet.search_public_resources("model", "huggingface", 2)
            )
        self.assertEqual(payload["results"][0]["license"], "apache-2.0")
        self.assertEqual(payload["results"][0]["authentication"], "registration_or_gated")

    async def test_public_resource_search_rejects_unknown_catalog_without_network(self):
        with patch.object(internet, "_get_json_any", new=AsyncMock()) as request:
            with self.assertRaisesRegex(ValueError, "source must be"):
                await internet.search_public_resources("open tools", "kaggle")
        request.assert_not_awaited()

    async def test_europe_pmc_search_returns_abstract_and_source_link(self):
        FakeClient.requests = []
        FakeClient.response = FakeResponse(
            {
                "resultList": {
                    "result": [
                        {
                            "title": "A study",
                            "abstractText": "Study abstract",
                            "authorString": "A Researcher",
                            "pubYear": "2025",
                            "pmid": "12345",
                        }
                    ]
                }
            }
        )
        with patch.object(internet.httpx, "AsyncClient", FakeClient):
            payload = json.loads(await internet.search_europe_pmc("example disease", 3))

        self.assertEqual(payload["source"], "Europe PMC")
        self.assertEqual(payload["results"][0]["abstract"], "Study abstract")
        self.assertEqual(payload["results"][0]["source_url"], "https://europepmc.org/article/MED/12345")
        self.assertIn("not a systematic review", payload["limitations"])
        url, params, options = FakeClient.requests[0]
        self.assertEqual(url, internet.EUROPE_PMC_API)
        self.assertEqual(params["pageSize"], 3)
        self.assertFalse(options["follow_redirects"])

    async def test_crossref_search_returns_doi_metadata(self):
        FakeClient.requests = []
        FakeClient.response = FakeResponse(
            {
                "message": {
                    "items": [
                        {
                            "title": ["A cross-disciplinary study"],
                            "author": [{"given": "Ada", "family": "Researcher"}],
                            "published-print": {"date-parts": [[2024, 5]]},
                            "DOI": "10.1234/example",
                        }
                    ]
                }
            }
        )
        with patch.object(internet.httpx, "AsyncClient", FakeClient):
            payload = json.loads(await internet.search_crossref("health data", 2))

        self.assertEqual(payload["source"], "Crossref")
        self.assertEqual(payload["results"][0]["authors"], ["Ada Researcher"])
        self.assertEqual(payload["results"][0]["year"], 2024)
        self.assertEqual(payload["results"][0]["source_url"], "https://doi.org/10.1234/example")
        self.assertEqual(FakeClient.requests[0][0], internet.CROSSREF_API)

    async def test_search_rejects_empty_or_unbounded_inputs_before_network(self):
        FakeClient.requests = []
        with patch.object(internet.httpx, "AsyncClient", FakeClient):
            with self.assertRaisesRegex(ValueError, "query must contain"):
                await internet.search_europe_pmc(" ")
            with self.assertRaisesRegex(ValueError, "limit must be"):
                await internet.search_crossref("world", 11)
        self.assertEqual(FakeClient.requests, [])

    async def test_openalex_search_returns_metadata_and_doi(self):
        FakeClient.requests = []
        FakeClient.response = FakeResponse(
            {
                "results": [
                    {
                        "title": "A research work",
                        "publication_year": 2025,
                        "doi": "https://doi.org/10.1234/example",
                        "cited_by_count": 12,
                        "primary_location": {"source": {"display_name": "Journal X"}},
                        "authorships": [{"author": {"display_name": "Ada Researcher"}}],
                    }
                ]
            }
        )
        with patch.object(internet.httpx, "AsyncClient", FakeClient):
            payload = json.loads(await internet.search_openalex("health policy", 2))
        self.assertEqual(payload["source"], "OpenAlex")
        self.assertEqual(payload["results"][0]["doi"], "10.1234/example")
        self.assertEqual(payload["results"][0]["authors"], ["Ada Researcher"])
        self.assertEqual(payload["results"][0]["venue"], "Journal X")
        self.assertEqual(FakeClient.requests[0][0], internet.OPENALEX_API)

    async def test_wikipedia_search_strips_snippet_html(self):
        FakeClient.requests = []
        FakeClient.response = FakeResponse(
            {
                "query": {
                    "search": [
                        {
                            "title": "Public health",
                            "snippet": '<span class="searchmatch">Public health</span> is health.',
                        }
                    ]
                }
            }
        )
        with patch.object(internet.httpx, "AsyncClient", FakeClient):
            payload = json.loads(await internet.search_wikipedia("public health", 1))
        self.assertEqual(payload["results"][0]["snippet"], "Public health is health.")
        self.assertIn("Public_health", payload["results"][0]["source_url"])
        self.assertEqual(FakeClient.requests[0][0], internet.WIKIPEDIA_API)

    async def test_page_reader_rejects_unsafe_urls_before_network(self):
        FakeClient.requests = []
        with patch.object(internet.httpx, "AsyncClient", FakeClient):
            for unsafe in ("http://example.org", "https://127.0.0.1", "https://localhost/x"):
                with self.subTest(unsafe=unsafe), self.assertRaises(ValueError):
                    await internet.read_public_page(unsafe)
        self.assertEqual(FakeClient.requests, [])

    async def test_page_reader_limits_redirects_and_returns_plain_text(self):
        FakeClient.requests = []
        FakeClient.response = FakeResponse(
            None,
            text='<html><head><title>Test Page</title><style>x{}</style></head>'
            '<body><p>Hello <b>world</b>.</p><script>alert(1)</script></body></html>',
            headers={"content-type": "text/html; charset=utf-8"},
        )
        with (
            patch.object(internet.httpx, "AsyncClient", FakeClient),
            patch.object(internet, "_resolves_public_host", return_value=True),
        ):
            payload = json.loads(await internet.read_public_page("https://example.org/page", 500))
        self.assertEqual(payload["title"], "Test Page")
        self.assertEqual(payload["text"], "Hello world .")
        self.assertNotIn("alert", payload["text"])
        self.assertTrue(FakeClient.requests[0][2]["follow_redirects"])
        self.assertEqual(FakeClient.requests[0][2]["max_redirects"], 5)
        self.assertIn("User-Agent", FakeClient.requests[0][2]["headers"])

    async def test_duckduckgo_returns_abstract_and_related_topics(self):
        FakeClient.requests = []
        FakeClient.response = FakeResponse(
            {
                "Heading": "Python",
                "AbstractText": "Python is a programming language.",
                "AbstractSource": "Wikipedia",
                "AbstractURL": "https://en.wikipedia.org/wiki/Python",
                "RelatedTopics": [
                    {"Text": "Python <b>software</b>", "FirstURL": "https://example.org/a"},
                    {"Topics": [{"Text": "Nested topic", "FirstURL": "https://example.org/b"}]},
                ],
            }
        )
        with patch.object(internet.httpx, "AsyncClient", FakeClient):
            payload = json.loads(await internet.search_duckduckgo("python", 3))
        self.assertEqual(payload["source"], "DuckDuckGo Instant Answer API")
        kinds = [item["kind"] for item in payload["results"]]
        self.assertEqual(kinds, ["abstract", "related_topic", "related_topic"])
        self.assertEqual(payload["results"][1]["text"], "Python software")
        self.assertEqual(payload["results"][2]["text"], "Nested topic")
        self.assertIn("not a full web index", payload["limitations"])
        url, params, options = FakeClient.requests[0]
        self.assertEqual(url, internet.DUCKDUCKGO_API)
        self.assertEqual(params["format"], "json")
        self.assertEqual(params["no_html"], 1)
        self.assertFalse(options["follow_redirects"])

    async def test_duckduckgo_empty_abstract_and_input_validation(self):
        FakeClient.requests = []
        FakeClient.response = FakeResponse({"AbstractText": "", "RelatedTopics": []})
        with patch.object(internet.httpx, "AsyncClient", FakeClient):
            payload = json.loads(await internet.search_duckduckgo("obscure topic", 5))
            self.assertEqual(payload["count"], 0)
            with self.assertRaisesRegex(ValueError, "query must contain"):
                await internet.search_duckduckgo(" ")
            with self.assertRaisesRegex(ValueError, "limit must be"):
                await internet.search_duckduckgo("x", 0)
        self.assertEqual(len(FakeClient.requests), 1)

    async def test_finance_quote_prefers_tencent_snapshot(self):
        RoutingFakeClient.requests = []
        RoutingFakeClient.routes = [
            ("qt.gtimg.cn", FakeResponse(None, content=_tencent_payload().encode("gbk"))),
        ]
        with patch.object(internet.httpx, "AsyncClient", RoutingFakeClient):
            payload = json.loads(await internet.finance_quote("aapl"))
        self.assertEqual(payload["symbol"], "AAPL.OQ")
        self.assertEqual(payload["name"], "苹果")
        self.assertEqual(payload["price"], 354.07)
        self.assertEqual(payload["previous_close"], 349.08)
        self.assertEqual(payload["change"], 4.99)
        self.assertEqual(payload["change_percent"], 1.43)
        self.assertEqual(payload["currency"], "USD")
        self.assertEqual(payload["day_high"], 354.40)
        self.assertEqual(payload["day_low"], 345.88)
        self.assertEqual(payload["market_time"], "2026-11-24 16:00:02")
        self.assertIn("Tencent Finance", payload["source"])
        self.assertIn("may be delayed", payload["limitations"])
        self.assertNotIn("failed_sources", payload)
        self.assertEqual(len(RoutingFakeClient.requests), 1)
        self.assertEqual(RoutingFakeClient.requests[0][0], "https://qt.gtimg.cn/q=usAAPL")

    async def test_finance_quote_falls_back_to_yahoo_when_chinese_sources_fail(self):
        RoutingFakeClient.requests = []
        RoutingFakeClient.routes = [
            ("qt.gtimg.cn", RuntimeError("Tencent blocked")),
            ("hq.sinajs.cn", RuntimeError("Sina blocked")),
            (
                "query1.finance.yahoo.com",
                FakeResponse(
                    {
                        "chart": {
                            "result": [
                                {
                                    "meta": {
                                        "symbol": "AAPL",
                                        "shortName": "Apple Inc.",
                                        "fullExchangeName": "NMS",
                                        "currency": "USD",
                                        "regularMarketPrice": 200.0,
                                        "chartPreviousClose": 190.0,
                                        "regularMarketTime": 1730000000,
                                    },
                                    "timestamp": [1730000000, 1730086400],
                                    "indicators": {"quote": [{"close": [190.0, 200.0]}]},
                                }
                            ],
                            "error": None,
                        }
                    }
                ),
            ),
        ]
        with patch.object(internet.httpx, "AsyncClient", RoutingFakeClient):
            payload = json.loads(await internet.finance_quote("AAPL"))
        self.assertEqual(payload["price"], 200.0)
        self.assertEqual(payload["change"], 10.0)
        self.assertEqual(payload["change_percent"], 5.2632)
        self.assertNotIn("recent_closes", payload)
        self.assertEqual(len(payload["failed_sources"]), 2)
        url, params, _ = RoutingFakeClient.requests[-1]
        self.assertEqual(url, f"{internet.YAHOO_FINANCE_CHART_API}/AAPL")
        self.assertEqual(params, {"interval": "1m", "range": "1d"})

    async def test_finance_history_returns_daily_ohlcv_separately(self):
        FakeClient.requests = []
        FakeClient.response = FakeResponse(
            {
                "chart": {
                    "result": [
                        {
                            "meta": {"symbol": "AAPL"},
                            "timestamp": [1730000000, 1730086400],
                            "indicators": {
                                "quote": [
                                    {
                                        "open": [190.0, 195.0],
                                        "high": [192.0, 201.0],
                                        "low": [188.0, 194.0],
                                        "close": [191.0, 200.0],
                                        "volume": [1000, 1200],
                                    }
                                ],
                                "adjclose": [{"adjclose": [190.0, 199.0]}],
                            },
                        }
                    ],
                    "error": None,
                }
            }
        )
        with patch.object(internet.httpx, "AsyncClient", FakeClient):
            payload = json.loads(await internet.finance_history("aapl", "3mo"))

        self.assertEqual(payload["symbol"], "AAPL")
        self.assertEqual(payload["period"], "3mo")
        self.assertEqual(payload["count"], 2)
        self.assertEqual(payload["records"][1]["open"], 195.0)
        self.assertEqual(payload["records"][1]["adjusted_close"], 199.0)
        self.assertEqual(payload["records"][1]["volume"], 1200)
        self.assertEqual(FakeClient.requests[0][1], {"interval": "1d", "range": "3mo"})

    async def test_company_search_and_news_return_source_links(self):
        async def fake_search(_url, params):
            if params["quotesCount"]:
                return {
                    "quotes": [
                        {
                            "symbol": "JNJ",
                            "longname": "Johnson & Johnson",
                            "shortname": "Johnson & Johnson",
                            "exchange": "NYQ",
                            "quoteType": "EQUITY",
                        }
                    ]
                }
            return {
                "news": [
                    {
                        "title": "Company update",
                        "publisher": "Example News",
                        "providerPublishTime": 1730000000,
                        "link": "https://news.example.com/story",
                    },
                    {
                        "title": "Unsafe link",
                        "publisher": "Example News",
                        "link": "javascript:alert(1)",
                    },
                ]
            }

        with patch.object(internet, "_get_json_any", side_effect=fake_search):
            company = json.loads(await internet.search_financial_company("Johnson & Johnson"))
            news = json.loads(await internet.search_company_news("JNJ", 5))

        self.assertEqual(company["companies"][0]["symbol"], "JNJ")
        self.assertEqual(company["companies"][0]["name"], "Johnson & Johnson")
        self.assertEqual(news["count"], 1)
        self.assertEqual(news["articles"][0]["source_url"], "https://news.example.com/story")

    async def test_sec_financials_map_ticker_and_return_reported_facts(self):
        internet._SEC_TICKER_INDEX = None
        facts_url = internet.SEC_COMPANY_FACTS_API.format(cik="0000000320")
        submissions_url = internet.SEC_SUBMISSIONS_API.format(cik="0000000320")
        responses = {
            internet.SEC_COMPANY_TICKERS_API: {
                "0": {"ticker": "AAPL", "cik_str": 320, "title": "Apple Inc."}
            },
            facts_url: {
                "entityName": "Apple Inc.",
                "facts": {
                    "us-gaap": {
                        "Revenues": {
                            "units": {
                                "USD": [
                                    {
                                        "end": "2025-09-27",
                                        "filed": "2025-10-30",
                                        "form": "10-K",
                                        "fp": "FY",
                                        "fy": 2025,
                                        "val": 1000000,
                                        "frame": "CY2025",
                                    }
                                ]
                            }
                        }
                    }
                },
            },
            submissions_url: {
                "filings": {
                    "recent": {
                        "form": ["10-K", "8-K"],
                        "filingDate": ["2025-10-30", "2025-11-02"],
                        "reportDate": ["2025-09-27", "2025-11-02"],
                        "accessionNumber": ["0000320193-25-000001", "0000320193-25-000002"],
                        "primaryDocument": ["aapl-20250927.htm", "aapl-8k.htm"],
                    }
                }
            },
        }

        async def fake_sec_json(url):
            return responses[url]

        with patch.object(internet, "_get_sec_json", side_effect=fake_sec_json):
            payload = json.loads(await internet.get_company_financials("aapl"))

        self.assertEqual(payload["company_name"], "Apple Inc.")
        self.assertEqual(payload["financial_facts"]["revenue"]["observations"][0]["value"], 1000000)
        self.assertEqual(len(payload["recent_filings"]), 1)
        self.assertIn("/Archives/edgar/data/320/000032019325000001/", payload["recent_filings"][0]["source_url"])

    async def test_analyze_stock_runs_required_sources_and_reports_partial_data(self):
        profile = {
            "query": "Johnson & Johnson",
            "source": "Yahoo Finance Search",
            "companies": [{"symbol": "JNJ", "name": "Johnson & Johnson", "short_name": "JNJ"}],
        }
        quote_data = {"symbol": "JNJ", "price": 100, "source": "public quote"}
        history_data = {"symbol": "JNJ", "records": [{"close": 100}], "source": "public history"}
        financial_data = {"symbol": "JNJ", "financial_facts": {}, "sources": []}
        news_data = {"symbol": "JNJ", "articles": [], "source": "public news"}
        with (
            patch.object(internet, "_search_financial_company_data", new=AsyncMock(return_value=profile)),
            patch.object(internet, "_finance_quote_data", new=AsyncMock(return_value=quote_data)) as quote,
            patch.object(internet, "_finance_history_data", new=AsyncMock(side_effect=RuntimeError("history unavailable"))) as history,
            patch.object(internet, "_company_financials_data", new=AsyncMock(return_value=financial_data)) as financials,
            patch.object(internet, "_search_company_news_data", new=AsyncMock(return_value=news_data)) as news,
        ):
            payload = json.loads(await internet.analyze_stock("Johnson & Johnson", "3mo"))

        self.assertEqual(payload["workflow_status"], "partial")
        self.assertEqual(payload["symbol"], "JNJ")
        self.assertEqual(payload["scenario_evidence_status"], "insufficient")
        self.assertEqual(payload["components"]["historical_prices"]["status"], "unavailable")
        self.assertIn("history unavailable", payload["components"]["historical_prices"]["error"])
        quote.assert_awaited_once_with("JNJ")
        history.assert_awaited_once_with("JNJ", "3mo")
        financials.assert_awaited_once_with("JNJ")
        news.assert_awaited_once_with("Johnson & Johnson JNJ", 5)

    async def test_analyze_stock_marks_scenario_evidence_sufficient_only_with_minimum_inputs(self):
        profile = {
            "query": "JNJ",
            "source": "Yahoo Finance Search",
            "companies": [{"symbol": "JNJ", "name": "Johnson & Johnson"}],
        }
        with (
            patch.object(internet, "_search_financial_company_data", new=AsyncMock(return_value=profile)),
            patch.object(internet, "_finance_quote_data", new=AsyncMock(return_value={"price": 100})),
            patch.object(internet, "_finance_history_data", new=AsyncMock(return_value={"count": 20})),
            patch.object(
                internet,
                "_company_financials_data",
                new=AsyncMock(
                    return_value={
                        "financial_facts": {
                            "revenue": {"observations": [{"value": 1000}]}
                        }
                    }
                ),
            ),
            patch.object(internet, "_search_company_news_data", new=AsyncMock(return_value={"count": 0})),
        ):
            payload = json.loads(await internet.analyze_stock("JNJ"))

        self.assertEqual(payload["scenario_evidence_status"], "sufficient")
        self.assertEqual(payload["missing_scenario_evidence"], [])

    async def test_analyze_stock_does_not_choose_ambiguous_company(self):
        profile = {
            "query": "Example",
            "source": "Yahoo Finance Search",
            "companies": [
                {"symbol": "EXA", "name": "Example A"},
                {"symbol": "EXB", "name": "Example B"},
            ],
        }
        with (
            patch.object(internet, "_search_financial_company_data", new=AsyncMock(return_value=profile)),
            patch.object(internet, "_finance_quote_data", new=AsyncMock()) as quote,
        ):
            payload = json.loads(await internet.analyze_stock("Example"))

        self.assertEqual(payload["workflow_status"], "needs_clarification")
        self.assertEqual(len(payload["candidates"]), 2)
        quote.assert_not_awaited()

    async def test_finance_quote_reports_all_sources_failing(self):
        RoutingFakeClient.requests = []
        RoutingFakeClient.routes = [
            ("qt.gtimg.cn", RuntimeError("Tencent blocked")),
            ("hq.sinajs.cn", RuntimeError("Sina blocked")),
            ("query1.finance.yahoo.com", RuntimeError("Yahoo 403")),
        ]
        with patch.object(internet.httpx, "AsyncClient", RoutingFakeClient):
            with self.assertRaisesRegex(RuntimeError, "所有公开行情源均未返回"):
                await internet.finance_quote("NOTREAL")
        self.assertEqual(len(RoutingFakeClient.requests), 3)

    def test_tencent_code_mapping_covers_cn_hk_us_and_indices(self):
        self.assertEqual(internet._tencent_code("AAPL"), "usAAPL")
        self.assertEqual(internet._tencent_code("600519"), "sh600519")
        self.assertEqual(internet._tencent_code("000001"), "sz000001")
        self.assertEqual(internet._tencent_code("00700"), "hk00700")
        self.assertEqual(internet._tencent_code("SH000001"), "sh000001")

    async def test_finance_tools_reject_unsafe_symbols_and_bad_period(self):
        FakeClient.requests = []
        with patch.object(internet.httpx, "AsyncClient", FakeClient):
            for unsafe in ("../../etc/passwd", "AAPL?x=1", "a/b", "A APL", ""):
                with self.subTest(unsafe=unsafe), self.assertRaises(ValueError):
                    await internet.finance_quote(unsafe)
            with self.assertRaisesRegex(ValueError, "period must be"):
                await internet.finance_history("AAPL", "100y")
        self.assertEqual(FakeClient.requests, [])

    async def test_commodity_forecast_fetches_world_bank_series_and_reports_evidence(self):
        page_url = internet.WORLD_BANK_COMMODITY_MARKETS_PAGE
        workbook_url = (
            "https://thedocs.worldbank.org/en/doc/example/related/"
            "CMO-Historical-Data-Monthly.xlsx"
        )
        RoutingFakeClient.requests = []
        RoutingFakeClient.routes = [
            (
                "www.worldbank.org/en/research",
                FakeResponse(
                    None,
                    content=f'<a href="{workbook_url}">Monthly prices</a>'.encode(),
                    url=page_url,
                ),
            ),
            (
                "thedocs.worldbank.org",
                FakeResponse(None, content=_world_bank_workbook(), url=workbook_url),
            ),
        ]
        with patch.object(internet.httpx, "AsyncClient", RoutingFakeClient):
            payload = json.loads(
                await internet.forecast_commodity_price("copper price next three months", 6)
            )

        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["commodity_series"], "Copper")
        self.assertEqual(payload["unit"], "($/mt)")
        self.assertEqual(payload["latest_observation"]["date"], "2019-12")
        self.assertEqual(payload["source_url"], workbook_url)
        self.assertEqual(payload["forecast"]["horizon"], 3)
        self.assertIn("backtest", payload["forecast"])
        self.assertIn("not a country-specific spot quote", payload["scope"])
        self.assertEqual(len(RoutingFakeClient.requests), 2)

    async def test_nad_price_uses_regional_catalog_quotes_without_requesting_missing_details(self):
        china_search = (
            '<a href="/compound/nad%2B">NAD+</a>'
        )
        us_search = (
            '<a href="/compound/nad%2B">NAD+</a>'
        )
        china_product = (
            "<html><body><h1>NAD+</h1><p>纯度: 99.47%</p>"
            "<table><tr><td>10 mg</td><td>¥ 99</td><td>现货</td></tr>"
            "<tr><td>1 g</td><td>¥ 543</td><td>现货</td></tr></table></body></html>"
        )
        us_product = (
            "<html><body><h1>NAD+</h1><p>Purity: 99.47%</p>"
            "<table><tr><td>500 mg</td><td>$41</td><td>In Stock</td></tr>"
            "<tr><td>1 g</td><td>$48</td><td>In Stock</td></tr></table></body></html>"
        )
        RoutingFakeClient.requests = []
        RoutingFakeClient.routes = [
            (
                "www.targetmol.cn/search",
                FakeResponse(
                    None,
                    text=china_search,
                    headers={"content-type": "text/html"},
                    url="https://www.targetmol.cn/search?keyword=NAD%2B",
                ),
            ),
            (
                "www.targetmol.com/search",
                FakeResponse(
                    None,
                    text=us_search,
                    headers={"content-type": "text/html"},
                    url="https://www.targetmol.com/search?keyword=NAD%2B",
                ),
            ),
            (
                "www.targetmol.cn/compound",
                FakeResponse(
                    None,
                    text=china_product,
                    headers={"content-type": "text/html"},
                    url="https://www.targetmol.cn/compound/nad%2B",
                ),
            ),
            (
                "www.targetmol.com/compound",
                FakeResponse(
                    None,
                    text=us_product,
                    headers={"content-type": "text/html"},
                    url="https://www.targetmol.com/compound/nad%2B",
                ),
            ),
            (
                "www.medchemexpress.com/search.html",
                FakeResponse(
                    None,
                    text="<html><body><p>no matching product</p></body></html>",
                    headers={"content-type": "text/html"},
                    url="https://www.medchemexpress.com/search.html?q=NAD%2B",
                ),
            ),
        ]
        with patch.object(internet.httpx, "AsyncClient", RoutingFakeClient):
            payload = json.loads(await internet.forecast_commodity_price("NAD+价格"))

        self.assertEqual(payload["status"], "market_quote_survey")
        self.assertEqual(payload["vendors_checked"], ["TargetMol", "MedChemExpress"])
        self.assertEqual(payload["source_errors"], [])
        self.assertEqual(payload["quote_count"], 4)
        self.assertEqual(
            {(item["region"], item["currency"]) for item in payload["quotes"]},
            {("中国官网", "CNY"), ("美国/全球官网", "USD")},
        )
        self.assertEqual(
            {(item["pack_size"], item["price"]) for item in payload["quotes"]},
            {("10 mg", 99.0), ("1 g", 543.0), ("500 mg", 41.0), ("1 g", 48.0)},
        )
        self.assertTrue(all("99.47%" in item["grade"] for item in payload["quotes"]))

        # The survey now keeps a per-milligram spread and an archived series.
        usd = payload["current_quote_range"]["USD"]
        self.assertAlmostEqual(usd["per_mg_min"], 0.048)
        self.assertAlmostEqual(usd["per_mg_max"], 0.082)
        cny = payload["current_quote_range"]["CNY"]
        self.assertAlmostEqual(cny["per_mg_min"], 0.543)
        self.assertAlmostEqual(cny["per_mg_max"], 9.9)
        self.assertFalse(payload["forecast_ready"])
        self.assertEqual(payload["archived_history"]["observation_days"], 1)
        self.assertEqual(
            payload["archived_history"]["forecast_status"], "insufficient_history"
        )

    async def test_mce_catalog_quotes_use_global_page_usd_and_rmb_prices(self):
        search_page = (
            '<html><body>'
            '<div class="search_type_list_content list-product-info" data-catalogno="HY-B0627">'
            '<div class="pro-name"><a href="metformin.html"><span>Metformin</span></a></div>'
            "</div>"
            '<div class="search_type_list_content list-product-info" data-catalogno="HY-B0620">'
            '<div class="pro-name"><a href="metformin-impurity.html">'
            "<span>Metformin Impurity</span></a></div>"
            "</div>"
            '<div class="search_type_list_content list-product-info" data-catalogno="HY-110228">'
            '<div class="pro-name"><a href="metformin-d6.html">'
            "<span>Metformin -d6 hydrochloride</span></a></div>"
            "</div>"
            "</body></html>"
        )
        product_page = (
            "<html><body><script>var sizes = ["
            '{"catalogNo":"HY-B0627","originalSize":"5 mg","packageQuality":"1.0",'
            '"packageRequire":"5 mg/$32","packageType":"In-stock",'
            '"preciousMetalsProduct":false,"price":"32","priceCn":"312"},'
            '{"catalogNo":"HY-B0627","originalSize":"1 g","packageQuality":"1.0",'
            '"packageRequire":"1 g/$120","packageType":"In-stock",'
            '"preciousMetalsProduct":false,"price":"120","priceCn":"1,080"}'
            "];</script></body></html>"
        )
        RoutingFakeClient.requests = []
        RoutingFakeClient.routes = [
            (
                "www.medchemexpress.com/search.html",
                FakeResponse(
                    None,
                    text=search_page,
                    headers={"content-type": "text/html"},
                    url="https://www.medchemexpress.com/search.html?q=Metformin",
                ),
            ),
            (
                "www.medchemexpress.com/metformin.html",
                FakeResponse(
                    None,
                    text=product_page,
                    headers={"content-type": "text/html"},
                    url="https://www.medchemexpress.com/metformin.html",
                ),
            ),
        ]
        with patch.object(internet.httpx, "AsyncClient", RoutingFakeClient):
            quotes, error = await internet._mce_region_prices("Metformin")

        self.assertIsNone(error)
        fetched = [url for url, _params, _options in RoutingFakeClient.requests]
        self.assertEqual(fetched[0], "https://www.medchemexpress.com/search.html?q=Metformin")
        self.assertEqual(fetched[1:], ["https://www.medchemexpress.com/metformin.html"])
        self.assertTrue(all(item["vendor"] == "MedChemExpress" for item in quotes))
        self.assertTrue(all(item["catalog_no"] == "HY-B0627" for item in quotes))
        self.assertTrue(all(item["availability"] == "有现货标记" for item in quotes))
        self.assertEqual(
            {(item["region"], item["currency"], item["pack_size"], item["price"]) for item in quotes},
            {
                ("美国/全球官网", "USD", "5 mg", 32.0),
                ("美国/全球官网", "USD", "1 g", 120.0),
                ("中国区目录价", "CNY", "5 mg", 312.0),
                ("中国区目录价", "CNY", "1 g", 1080.0),
            },
        )

    async def test_mce_failure_does_not_discard_targetmol_quotes(self):
        search_page = '<a href="/compound/nad%2B">NAD+</a>'
        product_page = (
            "<html><body><h1>NAD+</h1>"
            "<table><tr><td>1 g</td><td>$48</td><td>In Stock</td></tr></table></body></html>"
        )
        RoutingFakeClient.requests = []
        RoutingFakeClient.routes = [
            (
                "www.targetmol.cn/search",
                FakeResponse(
                    None,
                    text="",
                    headers={"content-type": "text/html"},
                    url="https://www.targetmol.cn/search?keyword=NAD%2B",
                ),
            ),
            (
                "www.targetmol.com/search",
                FakeResponse(
                    None,
                    text=search_page,
                    headers={"content-type": "text/html"},
                    url="https://www.targetmol.com/search?keyword=NAD%2B",
                ),
            ),
            (
                "www.targetmol.com/compound",
                FakeResponse(
                    None,
                    text=product_page,
                    headers={"content-type": "text/html"},
                    url="https://www.targetmol.com/compound/nad%2B",
                ),
            ),
            ("www.medchemexpress.com/search.html", ZeroDivisionError("unexpected")),
        ]
        with patch.object(internet.httpx, "AsyncClient", RoutingFakeClient):
            payload = json.loads(await internet.forecast_commodity_price("NAD+价格"))

        self.assertEqual(payload["status"], "market_quote_survey")
        self.assertEqual(payload["quote_count"], 1)
        self.assertEqual(payload["quotes"][0]["vendor"], "TargetMol")
        self.assertEqual(
            payload["source_errors"],
            ["MedChemExpress 全球站目录查询失败：ZeroDivisionError"],
        )

    async def test_mce_skips_chinese_only_queries_without_a_request(self):
        RoutingFakeClient.requests = []
        RoutingFakeClient.routes = []
        with patch.object(internet.httpx, "AsyncClient", RoutingFakeClient):
            quotes, error = await internet._mce_region_prices("抑菌水")

        self.assertEqual((quotes, error), ([], None))
        self.assertEqual(RoutingFakeClient.requests, [])

    def test_mce_product_matching_rejects_unrelated_cards(self):
        markup = (
            '<div class="search_type_list_content list-product-info" data-catalogno="HY-A">'
            '<div class="pro-name"><a href="dexamethasone-water-soluble.html">'
            "<span>Dexamethasone Water Soluble</span></a></div></div>"
            '<div class="search_type_list_content list-product-info" data-catalogno="HY-B">'
            '<div class="pro-name"><a href="alpha-nad.html"><span>α-NAD</span></a></div></div>'
            '<div class="search_type_list_content list-product-info" data-catalogno="HY-C">'
            '<div class="pro-name"><a href="nad-addition.html"><span>NAD addition</span></a></div></div>'
            '<div class="search_type_list_content list-product-info" data-catalogno="HY-D">'
            '<div class="pro-name"><a href="nad-plus.html"><span>NAD +</span></a></div></div>'
        )
        search_url = "https://www.medchemexpress.com/search.html?q=NAD%2B"

        self.assertEqual(
            internet._mce_product_links(markup, search_url, "Bacteriostatic Water"), []
        )
        nad = internet._mce_product_links(markup, search_url, "NAD+")
        self.assertEqual([title for title, _url, _cat in nad], ["NAD +"])
        self.assertEqual(nad[0][1], "https://www.medchemexpress.com/nad-plus.html")

    def test_mce_product_matching_prefers_the_named_salt(self):
        markup = (
            '<div class="search_type_list_content list-product-info" data-catalogno="HY-B0627">'
            '<div class="pro-name"><a href="metformin.html"><span>Metformin</span></a></div></div>'
            '<div class="search_type_list_content list-product-info" data-catalogno="HY-17471A">'
            '<div class="pro-name"><a href="metformin-hydrochloride.html">'
            "<span>Metformin hydrochloride</span></a></div></div>"
        )
        search_url = "https://www.medchemexpress.com/search.html?q=Metformin%20HCl"

        picks = internet._mce_product_links(markup, search_url, "Metformin HCl")
        self.assertEqual(picks[0][0], "Metformin hydrochloride")
        self.assertEqual(picks[0][2], "HY-17471A")

    def test_supplier_price_query_keeps_product_name_when_horizon_is_stated(self):
        self.assertEqual(
            internet._supplier_price_query("抑菌水未来1-3个月价格预测"), "抑菌水"
        )
        self.assertEqual(
            internet._supplier_price_query("抑菌水未来三个月价格走势"), "抑菌水"
        )
        self.assertEqual(
            internet._supplier_price_query("Bacteriostatic Water price for the next 3 months"),
            "Bacteriostatic Water",
        )

    def test_commodity_horizon_parser_handles_english_and_chinese_future_periods(self):
        self.assertEqual(internet._commodity_horizon_months("未来三个月铜价"), 3)
        self.assertEqual(internet._commodity_horizon_months("next quarter copper forecast"), 3)
        self.assertEqual(internet._commodity_horizon_months("for the next 2 years"), 24)
        self.assertIsNone(internet._commodity_horizon_months("copper prices during the past three months"))

    def test_commodity_matching_does_not_match_english_substrings(self):
        self.assertIsNone(
            internet._match_world_bank_commodity("NAD+ price", ["Rice, Thai 5%"])
        )
        self.assertEqual(
            internet._match_world_bank_commodity("rice price", ["Rice, Thai 5%"]),
            "Rice, Thai 5%",
        )

    async def test_commodity_forecast_clarifies_generic_product_and_discovers_local_gaps(self):
        page_url = internet.WORLD_BANK_COMMODITY_MARKETS_PAGE
        workbook_url = (
            "https://thedocs.worldbank.org/en/doc/example/related/"
            "CMO-Historical-Data-Monthly.xlsx"
        )
        RoutingFakeClient.routes = [
            (
                "www.worldbank.org/en/research",
                FakeResponse(
                    None,
                    content=f'<a href="{workbook_url}">Monthly prices</a>'.encode(),
                    url=page_url,
                ),
            ),
            (
                "thedocs.worldbank.org",
                FakeResponse(None, content=_world_bank_workbook(), url=workbook_url),
            ),
        ]
        with patch.object(internet.httpx, "AsyncClient", RoutingFakeClient):
            generic = json.loads(await internet.forecast_commodity_price("原料产品价格预测"))
            local = json.loads(await internet.forecast_commodity_price("中国国内铜现货价格预测"))

        self.assertEqual(generic["status"], "needs_clarification")
        self.assertFalse(generic["discovery_required"])
        self.assertEqual(local["status"], "source_gap")
        self.assertTrue(local["discovery_required"])
        self.assertIn("不能代表", local["error"])
        self.assertIn("地区、等级和包装可以不提供", generic["message"])

    async def test_read_finance_page_uses_fixed_host_and_rejects_redirect(self):
        FakeClient.requests = []
        FakeClient.response = FakeResponse(
            None,
            text="<html><head><title>Google Finance: AAPL</title></head>"
            "<body><p>Apple shares <b>rose</b> today.</p><script>x()</script></body></html>",
            headers={"content-type": "text/html; charset=utf-8"},
        )
        with patch.object(internet.httpx, "AsyncClient", FakeClient):
            payload = json.loads(await internet.read_finance_page("aapl", "google", 500))
            self.assertEqual(payload["title"], "Google Finance: AAPL")
            self.assertIn("Apple shares rose today.", payload["text"])
            self.assertNotIn("x()", payload["text"])
            self.assertEqual(
                FakeClient.requests[0][0],
                internet.GOOGLE_FINANCE_QUOTE_URL.format(symbol="AAPL"),
            )
            with self.assertRaisesRegex(ValueError, "provider must be"):
                await internet.read_finance_page("AAPL", "bing")
            FakeClient.response = FakeResponse(
                None, text="<html></html>", headers={"content-type": "text/html"},
                url="https://evil.example.org/quote/AAPL",
            )
            with self.assertRaisesRegex(ValueError, "unapproved host"):
                await internet.read_finance_page("AAPL", "yahoo")


if __name__ == "__main__":
    unittest.main()
