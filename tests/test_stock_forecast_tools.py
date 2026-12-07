import json
import math
import random
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from mcp_servers import internet_research_server as internet


def smartbox(*rows):
    body = "^".join("~".join(row) for row in rows)
    return f'v_hint="{body}"'


def bars(count, start=100.0, seed=3):
    generator = random.Random(seed)
    price = start
    records = []
    for index in range(count):
        price *= math.exp(generator.gauss(0, 0.015))
        records.append(
            {
                "date": f"2024-{index // 28 % 12 + 1:02d}-{index % 28 + 1:02d}#{index}",
                "open": price,
                "high": price,
                "low": price,
                "close": price,
                "adjusted_close": price,
                "volume": 1000.0,
            }
        )
    return records


class ListingResolutionTests(unittest.IsolatedAsyncioTestCase):
    def test_codes_map_to_each_source_format(self):
        cases = {
            "600519": ("600519.SH", "sh600519", "600519.SS"),
            "sz300760": ("300760.SZ", "sz300760", "300760.SZ"),
            "600519.SS": ("600519.SH", "sh600519", "600519.SS"),
            "00700": ("00700.HK", "hk00700", "0700.HK"),
            "700.HK": ("00700.HK", "hk00700", "0700.HK"),
            "hk09988": ("09988.HK", "hk09988", "9988.HK"),
            "sh000300": ("000300.SH", "sh000300", "000300.SS"),
        }
        for text, (symbol, tencent_code, yahoo_symbol) in cases.items():
            listing = internet._listing_from_code(text)
            self.assertEqual(
                (listing["symbol"], listing["tencent_code"], listing["yahoo_symbol"]),
                (symbol, tencent_code, yahoo_symbol),
                text,
            )
        for text in ("AAPL", "贵州茅台", "12", "1234567", "sh12345"):
            self.assertIsNone(internet._listing_from_code(text), text)

    def test_us_listing_keeps_exchange_suffix_only_for_tencent(self):
        listing = internet._make_listing("us", "aapl.oq", "苹果", "stock")

        self.assertEqual(listing["symbol"], "AAPL")
        self.assertEqual(listing["quote_symbol"], "AAPL")
        self.assertEqual(listing["tencent_code"], "usAAPL.OQ")
        self.assertIsNone(internet._make_listing("us", "../etc", None, "stock"))
        self.assertIsNone(internet._make_listing("xx", "600519", None, "stock"))

    async def test_chinese_name_resolves_to_mainland_listing_and_lists_alternatives(self):
        response = smartbox(
            ("sh", "603259", r"药明康德", "ymkd", "GP-A"),
            ("hk", "02359", r"药明康德", "ymkd", "GP"),
        )
        with patch.object(internet, "_fetch_text", new=AsyncMock(return_value=response)) as fetch:
            result = await internet._resolve_listing("药明康德")

        self.assertEqual(result["status"], "resolved")
        self.assertEqual(result["match"], "exact_name")
        self.assertEqual(result["listing"]["symbol"], "603259.SH")
        self.assertEqual(result["listing"]["name"], "药明康德")
        self.assertEqual([item["symbol"] for item in result["alternatives"]], ["02359.HK"])
        self.assertIn("smartbox.gtimg.cn", fetch.await_args.args[0])
        self.assertIn("%E8%8D%AF", fetch.await_args.args[0])

    async def test_location_and_legal_company_prefixes_are_retried_without_autoguessing(self):
        response = smartbox(("sz", "002001", "新和成", "xhcgf", "GP-A"))
        with patch.object(
            internet,
            "_fetch_text",
            new=AsyncMock(side_effect=['v_hint="N"', 'v_hint="N"', response]),
        ) as fetch:
            result = await internet._resolve_listing("浙江新和成股份有限公司")

        self.assertEqual(result["status"], "resolved")
        self.assertEqual(result["listing"]["symbol"], "002001.SZ")
        self.assertEqual(result["match"], "normalized_name")
        self.assertEqual(fetch.await_count, 3)

    async def test_partial_name_prefers_stock_over_index_and_skips_warrants(self):
        response = smartbox(
            ("sh", "000847", "腾讯济安", "txja", "ZS"),
            ("hk", "13005", "腾讯法兴七三购A", "x", "QZ"),
            ("hk", "00700", "腾讯控股", "txkg", "GP"),
            ("us", "tme.n", "腾讯音乐", "txyl", "GP"),
        )
        with patch.object(internet, "_fetch_text", new=AsyncMock(return_value=response)):
            result = await internet._resolve_listing("腾讯")

        self.assertEqual(result["listing"]["symbol"], "00700.HK")
        self.assertEqual(result["match"], "best_guess")
        self.assertEqual(
            {item["symbol"] for item in result["alternatives"]}, {"000847.SH", "TME"}
        )

    async def test_index_query_prefers_index(self):
        response = smartbox(
            ("sh", "510300", "沪深300ETF华泰柏瑞", "x", "ETF"),
            ("sh", "000300", "沪深300", "hs300", "ZS"),
        )
        with patch.object(internet, "_fetch_text", new=AsyncMock(return_value=response)):
            result = await internet._resolve_listing("沪深300")

        self.assertEqual(result["listing"]["symbol"], "000300.SH")
        self.assertEqual(result["listing"]["kind"], "index")

    async def test_us_ticker_resolves_by_code_with_exchange_suffix(self):
        response = smartbox(
            ("us", "aapl.oq", "苹果", "pg", "GP"),
            ("us", "aapd.oq", "做空苹果ETF", "x", "ETF"),
        )
        with patch.object(internet, "_fetch_text", new=AsyncMock(return_value=response)):
            result = await internet._resolve_listing("aapl")

        self.assertEqual(result["match"], "code")
        self.assertEqual(result["listing"]["tencent_code"], "usAAPL.OQ")
        self.assertEqual(result["alternatives"], [])

    async def test_bare_code_resolves_even_when_name_lookup_fails(self):
        with patch.object(
            internet, "_fetch_text", new=AsyncMock(side_effect=RuntimeError("offline"))
        ):
            result = await internet._resolve_listing("600519")

        self.assertEqual(result["status"], "resolved")
        self.assertEqual(result["listing"]["symbol"], "600519.SH")
        self.assertIsNone(result["listing"]["name"])

    async def test_unknown_name_is_unresolved_without_guessing(self):
        with patch.object(internet, "_fetch_text", new=AsyncMock(return_value='v_hint="N"')):
            result = await internet._resolve_listing("不存在的公司")

        self.assertEqual(result["status"], "unresolved")
        self.assertNotIn("listing", result)

    async def test_typo_is_not_silently_mapped_to_a_different_company(self):
        with patch.object(internet, "_fetch_text", new=AsyncMock(return_value='v_hint="N"')) as fetch:
            result = await internet._resolve_listing("浙江新合成")

        self.assertEqual(result["status"], "unresolved")
        self.assertNotIn("listing", result)
        self.assertEqual(fetch.await_count, 2)

    def test_secondary_listings_of_same_company_are_collapsed(self):
        candidates = [
            {"symbol": "MRNA", "name": "Moderna, Inc."},
            {"symbol": "MRNA.MX", "name": "Moderna, Inc."},
            {"symbol": "0QF.F", "name": "Moderna Inc"},
            {"symbol": "SAN.PA", "name": "Sanofi"},
        ]

        collapsed = internet._collapse_secondary_listings(candidates)

        self.assertEqual([item["symbol"] for item in collapsed], ["MRNA", "SAN.PA"])

    def test_distinct_companies_are_not_collapsed(self):
        candidates = [
            {"symbol": "AAPL", "name": "Apple Inc."},
            {"symbol": "APLE", "name": "Apple Hospitality REIT, Inc."},
        ]

        self.assertEqual(internet._collapse_secondary_listings(candidates), candidates)


class TencentHistoryTests(unittest.IsolatedAsyncioTestCase):
    async def test_daily_bars_parse_adjusted_rows_and_skip_bad_ones(self):
        payload = {
            "code": 0,
            "data": {
                "sh600519": {
                    "qfqday": [
                        ["2026-11-30", "1465.000", "1465.500", "1490.000", "1456.360", "47754.000"],
                        ["bad-date", "1", "2", "3", "4", "5"],
                        ["2026-12-01", "1464.330", "0", "1486.430", "1450.100", "1"],
                        ["2026-12-01", "1464.330", "1481.060", "1486.430", "1450.100", "38560.000", {}],
                    ]
                }
            },
        }
        with patch.object(
            internet, "_fetch_text", new=AsyncMock(return_value=json.dumps(payload))
        ) as fetch:
            records = await internet._tencent_daily_bars("sh600519", 800)

        self.assertEqual([record["date"] for record in records], ["2026-11-30", "2026-12-01"])
        self.assertEqual(records[1]["open"], 1464.33)
        self.assertEqual(records[1]["close"], 1481.06)
        self.assertEqual(records[1]["high"], 1486.43)
        self.assertEqual(records[1]["low"], 1450.1)
        self.assertIn("param=sh600519,day,,,800,qfq", fetch.await_args.args[0])

    async def test_daily_bars_use_unadjusted_key_for_indices(self):
        payload = {"data": {"sh000300": {"day": [["2026-12-01", "1", "4080.88", "2", "1", "9"]]}}}
        with patch.object(internet, "_fetch_text", new=AsyncMock(return_value=json.dumps(payload))):
            records = await internet._tencent_daily_bars("sh000300", 10)

        self.assertEqual(records[0]["close"], 4080.88)

    async def test_daily_bars_reject_unsafe_codes_before_network(self):
        with patch.object(internet, "_fetch_text", new=AsyncMock()) as fetch:
            for code in ("sh600519&x=1", "usAAPL", "../x", "hk700", "us../..OQ"):
                with self.assertRaises(ValueError):
                    await internet._tencent_daily_bars(code, 10)
            with self.assertRaises(ValueError):
                await internet._tencent_daily_bars("sh600519", 5000)
        fetch.assert_not_awaited()

    async def test_daily_bars_report_empty_history(self):
        payload = {"code": 0, "data": {"bj430047": {"day": []}}}
        with patch.object(internet, "_fetch_text", new=AsyncMock(return_value=json.dumps(payload))):
            with self.assertRaisesRegex(RuntimeError, "no daily history"):
                await internet._tencent_daily_bars("bj430047", 10)

    async def test_finance_history_uses_tencent_for_mainland_codes(self):
        with (
            patch.object(
                internet, "_tencent_daily_bars", new=AsyncMock(return_value=bars(66))
            ) as tencent,
            patch.object(internet, "_yahoo_history_data", new=AsyncMock()) as yahoo,
        ):
            payload = json.loads(await internet.finance_history("600519", "3mo"))

        tencent.assert_awaited_once_with("sh600519", 66)
        yahoo.assert_not_awaited()
        self.assertEqual(payload["symbol"], "600519.SH")
        self.assertEqual(payload["count"], 66)
        self.assertIn("Tencent", payload["source"])
        self.assertIn("forward-adjusted", payload["limitations"])

    async def test_finance_history_falls_back_to_yahoo_suffix_when_tencent_fails(self):
        yahoo_payload = {"symbol": "0700.HK", "count": 5, "records": []}
        with (
            patch.object(
                internet, "_tencent_daily_bars", new=AsyncMock(side_effect=RuntimeError("down"))
            ),
            patch.object(
                internet, "_yahoo_history_data", new=AsyncMock(return_value=yahoo_payload)
            ) as yahoo,
        ):
            payload = json.loads(await internet.finance_history("00700", "1mo"))

        yahoo.assert_awaited_once_with("0700.HK", "1mo")
        self.assertEqual(payload["symbol"], "0700.HK")

    async def test_finance_history_falls_back_to_tencent_when_yahoo_fails_for_us_ticker(self):
        response = smartbox(("us", "pfe.n", "辉瑞", "hr", "GP"))
        with (
            patch.object(
                internet, "_yahoo_history_data", new=AsyncMock(side_effect=RuntimeError("403"))
            ),
            patch.object(internet, "_fetch_text", new=AsyncMock(return_value=response)),
            patch.object(
                internet, "_tencent_daily_bars", new=AsyncMock(return_value=bars(22))
            ) as tencent,
        ):
            payload = json.loads(await internet.finance_history("PFE", "1mo"))

        tencent.assert_awaited_once_with("usPFE.N", 22)
        self.assertEqual(payload["failed_sources"], ["Yahoo: 403"])

    async def test_finance_history_reports_both_sources_when_all_fail(self):
        with (
            patch.object(
                internet, "_yahoo_history_data", new=AsyncMock(side_effect=RuntimeError("yahoo down"))
            ),
            patch.object(internet, "_fetch_text", new=AsyncMock(return_value='v_hint="N"')),
            patch.object(
                internet,
                "_search_financial_company_data",
                new=AsyncMock(return_value={"companies": []}),
            ),
        ):
            with self.assertRaisesRegex(RuntimeError, "Yahoo: yahoo down; Tencent: "):
                await internet.finance_history("ZZZZ", "1mo")


class NewsAndCacheTests(unittest.IsolatedAsyncioTestCase):
    async def test_chinese_news_uses_eastmoney_and_sanitises_links(self):
        body = {
            "result": {
                "cmsArticleWebOld": [
                    {
                        "title": "<em>药明康德</em>最受青睐",
                        "mediaName": "界面新闻",
                        "date": "2026-12-02 09:16:39",
                        "url": "http://stock.eastmoney.com/a/1.html?x=1",
                    },
                    {"title": "外站", "url": "https://evil.example.com/a"},
                    {"title": "", "url": "https://stock.eastmoney.com/a/2.html"},
                    {"title": "脚本", "url": "javascript:alert(1)"},
                ]
            }
        }
        with (
            patch.object(
                internet,
                "_fetch_text",
                new=AsyncMock(return_value=f"cb({json.dumps(body, ensure_ascii=False)})"),
            ) as fetch,
            patch.object(internet, "_get_json_any", new=AsyncMock()) as yahoo,
        ):
            payload = await internet._search_company_news_data("药明康德", 5)

        yahoo.assert_not_awaited()
        self.assertEqual(payload["count"], 1)
        self.assertEqual(payload["articles"][0]["title"], "药明康德最受青睐")
        self.assertEqual(
            payload["articles"][0]["source_url"], "https://stock.eastmoney.com/a/1.html"
        )
        self.assertIn("search-api-web.eastmoney.com", fetch.await_args.args[0])

    async def test_eastmoney_unexpected_shape_is_an_error(self):
        with patch.object(internet, "_fetch_text", new=AsyncMock(return_value="<html>")):
            with self.assertRaisesRegex(RuntimeError, "unexpected response shape"):
                await internet._eastmoney_news_data("茅台", 3)

    async def test_sec_directory_is_cached_on_disk_between_processes(self):
        directory = {"0": {"ticker": "AAPL", "cik_str": 320193, "title": "Apple Inc."}}
        with tempfile.TemporaryDirectory() as cache_dir:
            with patch.dict("os.environ", {"GLOBALBRAIN_CACHE_DIR": cache_dir}):
                internet._SEC_TICKER_INDEX = None
                with patch.object(
                    internet, "_get_sec_json", new=AsyncMock(return_value=directory)
                ) as first:
                    await internet._sec_ticker_index()
                internet._SEC_TICKER_INDEX = None  # simulate a new MCP process
                with patch.object(internet, "_get_sec_json", new=AsyncMock()) as second:
                    index = await internet._sec_ticker_index()
                internet._SEC_TICKER_INDEX = None
                with (
                    patch.object(internet, "SEC_TICKER_CACHE_SECONDS", -1),
                    patch.object(
                        internet, "_get_sec_json", new=AsyncMock(return_value=directory)
                    ) as expired,
                ):
                    await internet._sec_ticker_index()
        internet._SEC_TICKER_INDEX = None

        first.assert_awaited_once()
        second.assert_not_awaited()
        expired.assert_awaited_once()
        self.assertEqual(index["AAPL"]["cik"], "0000320193")


class ForecastStockTests(unittest.IsolatedAsyncioTestCase):
    def listing(self, market="sh", code="600519", name="贵州茅台", kind="stock"):
        return internet._make_listing(market, code, name, kind)

    def resolution(self, listing, match="exact_name", alternatives=()):
        return {
            "status": "resolved",
            "listing": listing,
            "match": match,
            "alternatives": list(alternatives),
            "source": "Tencent Finance smartbox (public search endpoint)",
        }

    async def test_forecast_combines_history_quote_and_news_into_compact_payload(self):
        listing = self.listing()
        quote_data = {
            "name": "贵州茅台",
            "price": 101.5,
            "change_percent": 0.4,
            "previous_close": 101.1,
            "market_time": "2026-12-02 10:00:00",
            "currency": "CNY",
            "source": "Tencent Finance (public quote endpoint)",
            "source_url": "https://gu.qq.com/sh600519",
        }
        news = {
            "source": "Eastmoney news search (public endpoint)",
            "articles": [
                {
                    "title": "标题",
                    "publisher": "媒体",
                    "published_at": "2026-12-01",
                    "source_url": "https://stock.eastmoney.com/a/1.html",
                    "related_tickers": [],
                }
            ],
        }
        with (
            patch.object(
                internet, "_resolve_listing", new=AsyncMock(return_value=self.resolution(listing))
            ),
            patch.object(
                internet, "_tencent_daily_bars", new=AsyncMock(return_value=bars(800))
            ) as history,
            patch.object(internet, "_finance_quote_data", new=AsyncMock(return_value=quote_data)) as quote,
            patch.object(internet, "_search_company_news_data", new=AsyncMock(return_value=news)) as headlines,
            patch.object(internet, "_company_financials_data", new=AsyncMock()) as financials,
        ):
            text = await internet.forecast_stock("贵州茅台", 20)
        payload = json.loads(text)

        history.assert_awaited_once_with("sh600519", 800)
        quote.assert_awaited_once_with("sh600519")
        headlines.assert_awaited_once_with("贵州茅台", 5)
        financials.assert_not_awaited()
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["company"]["symbol"], "600519.SH")
        self.assertEqual(payload["horizon_trading_days"], 20)
        self.assertEqual(payload["observations"], 800)
        self.assertEqual(payload["price_basis"], "前复权日线收盘价")
        self.assertEqual(len(payload["forecast"]["scenarios"]), 3)
        self.assertEqual(len(payload["models"]), 5)
        self.assertEqual(payload["quote"]["price"], 101.5)
        self.assertEqual(payload["news"]["articles"][0]["title"], "标题")
        self.assertEqual(payload["fundamentals"]["status"], "not_covered")
        self.assertEqual(
            [source["used_for"] for source in payload["sources"]], ["daily history", "quote"]
        )
        self.assertNotIn("records", text)
        self.assertLess(len(text), 9000)

    async def test_us_listing_adds_compact_fundamentals_and_filters_unrelated_headlines(self):
        listing = self.listing("us", "mrna.oq", "Moderna", "stock")
        financial_data = {
            "company_name": "Moderna, Inc.",
            "source": "SEC EDGAR Company Facts / Submissions API",
            "sources": [{"name": "SEC", "url": "https://data.sec.gov/x.json"}],
            "financial_facts": {
                "revenue": {
                    "unit": "USD",
                    "observations": [
                        {"period_end": f"2026-0{n}-30", "fiscal_period": "Q", "form": "10-Q", "value": n}
                        for n in (9, 6, 3)
                    ],
                },
                "total_assets": {"unit": "USD", "observations": [{"value": 1}]},
                "net_income": {"unit": "USD", "observations": []},
            },
        }
        news = {
            "source": "Yahoo Finance Search news (public endpoint)",
            "articles": [
                {"title": "Moderna Stock Rose Again", "related_tickers": [], "source_url": "https://a.example/1"},
                {"title": "Tagged story", "related_tickers": ["MRNA"], "source_url": "https://a.example/2"},
                {"title": "Unrelated market wrap", "related_tickers": ["SPY"], "source_url": "https://a.example/3"},
            ],
        }
        with (
            patch.object(
                internet, "_resolve_listing", new=AsyncMock(return_value=self.resolution(listing))
            ),
            patch.object(internet, "_tencent_daily_bars", new=AsyncMock(return_value=bars(800))),
            patch.object(internet, "_finance_quote_data", new=AsyncMock(return_value={"price": 1.0})),
            patch.object(internet, "_search_company_news_data", new=AsyncMock(return_value=news)) as headlines,
            patch.object(
                internet, "_company_financials_data", new=AsyncMock(return_value=financial_data)
            ) as financials,
        ):
            payload = await internet._forecast_stock_data("Moderna", 10)

        headlines.assert_awaited_once_with("MRNA", 5)
        financials.assert_awaited_once_with("MRNA")
        self.assertEqual(
            [article["title"] for article in payload["news"]["articles"]],
            ["Moderna Stock Rose Again", "Tagged story"],
        )
        self.assertEqual(list(payload["fundamentals"]["metrics"]), ["revenue"])
        self.assertEqual(len(payload["fundamentals"]["metrics"]["revenue"]["latest"]), 2)
        self.assertEqual(payload["fundamentals"]["source_url"], "https://data.sec.gov/x.json")

    async def test_optional_sources_failing_do_not_block_the_forecast(self):
        listing = self.listing("us", "aapl.oq", "苹果", "stock")
        with (
            patch.object(
                internet, "_resolve_listing", new=AsyncMock(return_value=self.resolution(listing, "code"))
            ),
            patch.object(internet, "_tencent_daily_bars", new=AsyncMock(return_value=bars(800))),
            patch.object(
                internet, "_finance_quote_data", new=AsyncMock(side_effect=RuntimeError("quote down"))
            ),
            patch.object(
                internet, "_search_company_news_data", new=AsyncMock(side_effect=RuntimeError("news down"))
            ),
            patch.object(
                internet, "_company_financials_data", new=AsyncMock(side_effect=RuntimeError("sec down"))
            ),
        ):
            payload = await internet._forecast_stock_data("AAPL", 5)

        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["quote"], {"status": "unavailable", "error": "RuntimeError: quote down"})
        self.assertEqual(payload["news"]["status"], "unavailable")
        self.assertEqual(payload["fundamentals"]["status"], "unavailable")

    async def test_history_falls_back_to_yahoo_and_reports_the_failed_source(self):
        listing = self.listing()
        yahoo_payload = {
            "records": bars(800),
            "source": "Yahoo Finance (public chart endpoint)",
            "source_url": "https://finance.yahoo.com/quote/600519.SS/history/",
        }
        with (
            patch.object(
                internet, "_resolve_listing", new=AsyncMock(return_value=self.resolution(listing))
            ),
            patch.object(
                internet, "_tencent_daily_bars", new=AsyncMock(side_effect=RuntimeError("tencent down"))
            ),
            patch.object(
                internet, "_yahoo_history_data", new=AsyncMock(return_value=yahoo_payload)
            ) as yahoo,
            patch.object(internet, "_finance_quote_data", new=AsyncMock(return_value={"price": 1.0})),
            patch.object(
                internet, "_search_company_news_data", new=AsyncMock(return_value={"articles": []})
            ),
        ):
            payload = await internet._forecast_stock_data("贵州茅台", 20)

        yahoo.assert_awaited_once_with("600519.SS", "5y")
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["failed_sources"], ["Tencent: tencent down"])
        self.assertEqual(payload["price_basis"], "复权日线收盘价")

    async def test_no_history_returns_status_instead_of_a_number(self):
        listing = self.listing("bj", "430047", "某公司", "stock")
        with (
            patch.object(
                internet, "_resolve_listing", new=AsyncMock(return_value=self.resolution(listing))
            ),
            patch.object(
                internet, "_tencent_daily_bars", new=AsyncMock(side_effect=RuntimeError("empty"))
            ),
            patch.object(internet, "_finance_quote_data", new=AsyncMock(return_value={"price": 1.0})),
            patch.object(
                internet, "_search_company_news_data", new=AsyncMock(return_value={"articles": []})
            ),
        ):
            payload = await internet._forecast_stock_data("430047", 20)

        self.assertEqual(payload["status"], "history_unavailable")
        self.assertNotIn("forecast", payload)
        self.assertIn("empty", payload["error"])

    async def test_short_history_is_insufficient_not_forecast(self):
        with (
            patch.object(
                internet, "_resolve_listing", new=AsyncMock(return_value=self.resolution(self.listing()))
            ),
            patch.object(internet, "_tencent_daily_bars", new=AsyncMock(return_value=bars(90))),
            patch.object(internet, "_finance_quote_data", new=AsyncMock(return_value={"price": 1.0})),
            patch.object(
                internet, "_search_company_news_data", new=AsyncMock(return_value={"articles": []})
            ),
        ):
            payload = await internet._forecast_stock_data("新股", 20)

        self.assertEqual(payload["status"], "insufficient_history")
        self.assertEqual(payload["observations"], 90)
        self.assertNotIn("forecast", payload)

    async def test_unresolved_company_skips_all_data_requests(self):
        with (
            patch.object(
                internet,
                "_resolve_listing",
                new=AsyncMock(return_value={"status": "unresolved", "source": "x"}),
            ),
            patch.object(internet, "_tencent_daily_bars", new=AsyncMock()) as history,
        ):
            payload = await internet._forecast_stock_data("不存在", 20)

        history.assert_not_awaited()
        self.assertEqual(payload["status"], "company_unresolved")

    async def test_horizon_and_query_are_validated_before_network(self):
        with patch.object(internet, "_resolve_listing", new=AsyncMock()) as resolve:
            for horizon in (0, 251, 2.5, True, "20"):
                with self.assertRaises(ValueError):
                    await internet._forecast_stock_data("AAPL", horizon)
            with self.assertRaises(ValueError):
                await internet._forecast_stock_data("  ", 20)
        resolve.assert_not_awaited()

    async def test_generic_series_tool_validates_and_forecasts(self):
        values = [50 + index * 1.5 + (index % 3) for index in range(40)]

        payload = json.loads(await internet.forecast_time_series(values, 3))

        self.assertEqual(payload["status"], "ok")
        self.assertIn("volatility_pct_per_period", payload["stats"])
        with self.assertRaises(ValueError):
            await internet.forecast_time_series(values[:10], 3)
        with self.assertRaises(ValueError):
            await internet.forecast_time_series(values, 3, dates=["x" * 41] * 40)
        with self.assertRaises(ValueError):
            await internet.forecast_time_series(values, 3, periods_per_year=1000)


class AnalyzeStockLocalMarketTests(unittest.IsolatedAsyncioTestCase):
    async def test_chinese_name_is_identified_through_tencent_not_yahoo(self):
        response = smartbox(("sh", "600519", "贵州茅台", "gzmt", "GP-A"))
        with (
            patch.object(internet, "_fetch_text", new=AsyncMock(return_value=response)),
            patch.object(internet, "_search_financial_company_data", new=AsyncMock()) as yahoo_search,
            patch.object(
                internet, "_finance_quote_data", new=AsyncMock(return_value={"price": 1470.0})
            ) as quote,
            patch.object(
                internet, "_finance_history_data", new=AsyncMock(return_value={"count": 66})
            ) as history,
            patch.object(
                internet, "_company_financials_data", new=AsyncMock(side_effect=RuntimeError("not in SEC"))
            ),
            patch.object(
                internet, "_search_company_news_data", new=AsyncMock(return_value={"count": 3})
            ) as news,
        ):
            payload = await internet._build_stock_analysis_data("贵州茅台", "3mo")

        yahoo_search.assert_not_awaited()
        quote.assert_awaited_once_with("sh600519")
        history.assert_awaited_once_with("sh600519", "3mo")
        news.assert_awaited_once_with("贵州茅台", 5)
        self.assertEqual(payload["symbol"], "sh600519")
        self.assertEqual(payload["company"]["listing_symbol"], "600519.SH")
        self.assertEqual(payload["components"]["company_profile"]["status"], "available")
        self.assertEqual(payload["scenario_evidence_status"], "sufficient")

    async def test_cross_listings_no_longer_force_clarification(self):
        profile = {
            "source": "Yahoo Finance Search (public endpoint)",
            "companies": [
                {"symbol": "MRNA", "name": "Moderna, Inc.", "short_name": "Moderna, Inc."},
                {"symbol": "MRNA.MX", "name": "Moderna, Inc.", "short_name": "MODERNA INC"},
                {"symbol": "0QF.F", "name": "Moderna, Inc.", "short_name": "MODERNA INC"},
            ],
        }
        with (
            patch.object(
                internet, "_search_financial_company_data", new=AsyncMock(return_value=profile)
            ),
            patch.object(internet, "_finance_quote_data", new=AsyncMock(return_value={"price": 1.0})),
            patch.object(internet, "_finance_history_data", new=AsyncMock(return_value={"count": 60})),
            patch.object(
                internet, "_company_financials_data", new=AsyncMock(side_effect=RuntimeError("x"))
            ),
            patch.object(
                internet, "_search_company_news_data", new=AsyncMock(return_value={"count": 1})
            ),
        ):
            payload = await internet._build_stock_analysis_data("Moderna", "3mo")

        self.assertEqual(payload["symbol"], "MRNA")
        self.assertNotEqual(payload["workflow_status"], "needs_clarification")


if __name__ == "__main__":
    unittest.main()
