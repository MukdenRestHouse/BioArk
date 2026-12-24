import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from resource_registry import archive_prices, price_archive


class FakeResponse:
    def __init__(self, payload=None, text=None, content=None, url=None):
        self.payload = payload
        if content is None:
            content = (text or "").encode("utf-8")
        self.content = content
        self.text = text if text is not None else content.decode("utf-8", "replace")
        self.headers = {"content-type": "text/html"}
        if url is not None:
            self.url = url

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class RoutingFakeClient:
    routes = []
    requests = []

    def __init__(self, **kwargs):
        self.options = kwargs

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def get(self, url, params=None):
        self.requests.append((url, params))
        for fragment, outcome in self.routes:
            if fragment in url:
                if isinstance(outcome, Exception):
                    raise outcome
                return outcome
        raise RuntimeError(f"no fake route for {url}")


class ParseArchivedPricesTests(unittest.TestCase):
    def test_parses_old_hidden_input_format_and_skips_solution_sizes(self):
        markup = (
            '<input value="Metformin;10 mM * 1 mL in DMSO;HY-B0627;USD 55;metformin;55;621;10;14" />'
            '<input value="Metformin;5 mg;HY-B0627;USD 32;metformin;32;621;44;1" />'
            '<input value="Metformin;1 g;HY-B0627;USD 1,080;metformin;1080;621;0;0" />'
        )
        rows = archive_prices.parse_archived_prices(markup)
        self.assertEqual(
            rows,
            [
                {"pack_size": "5 mg", "price": 32.0, "currency": "USD"},
                {"pack_size": "1 g", "price": 1080.0, "currency": "USD"},
            ],
        )

    def test_parses_escaped_json_with_usd_and_rmb_prices(self):
        markup = (
            "&quot;originalSize&quot;:&quot;500 mg&quot;,&quot;packageQuality&quot;:&quot;1.0&quot;,"
            "&quot;packageType&quot;:&quot;In-stock&quot;,&quot;price&quot;:&quot;55&quot;,"
            "&quot;priceCn&quot;:&quot;400&quot;"
            "&quot;originalSize&quot;:&quot;10mM/1mL&quot;,&quot;price&quot;:&quot;60&quot;,"
            "&quot;priceCn&quot;:&quot;440&quot;"
        )
        rows = archive_prices.parse_archived_prices(markup)
        self.assertEqual(
            rows,
            [
                {"pack_size": "500 mg", "price": 55.0, "currency": "USD"},
                {"pack_size": "500 mg", "price": 400.0, "currency": "CNY"},
            ],
        )

    def test_parses_targetmol_table_rows(self):
        markup = (
            "<table>"
            "<tr><td>10 mg</td><td class='price'><b>$39</b></td><td>In Stock</td></tr>"
            "<tr><td>1 g</td><td class='price'><b>$1,080</b></td><td>In Stock</td></tr>"
            "<tr><td>1 mL x 10 mM (in DMSO)</td><td class='price'><b>$29</b></td><td>In Stock</td></tr>"
            "<tr><td>Description</td><td>Metformin is an AMPK activator ($5 reagent)</td></tr>"
            "</table>"
        )
        rows = archive_prices.parse_archived_prices(markup)
        self.assertEqual(
            rows,
            [
                {"pack_size": "10 mg", "price": 39.0, "currency": "USD"},
                {"pack_size": "1 g", "price": 1080.0, "currency": "USD"},
            ],
        )

    def test_parse_cdx_rows_skips_header_and_collapses_same_day(self):
        payload = [
            ["timestamp", "original"],
            ["20210101000000", "https://www.medchemexpress.com/a.html"],
            ["20210101120000", "https://www.medchemexpress.com/a.html"],
            ["20220102000000", "https://www.medchemexpress.com/a.html"],
        ]
        entries = archive_prices.parse_cdx_rows(payload)
        self.assertEqual(len(entries), 3)
        selected = archive_prices.select_snapshots(entries, 2)
        self.assertEqual(
            [ts for ts, _ in selected],
            ["20210101000000", "20220102000000"],
        )

    def test_select_snapshots_keeps_first_and_last_when_sampling(self):
        entries = [(f"2024{m:02d}01000000", f"u{m}") for m in range(1, 13)]
        selected = archive_prices.select_snapshots(entries, 3)
        self.assertEqual(len(selected), 3)
        self.assertEqual(selected[0][0], "20240101000000")
        self.assertEqual(selected[-1][0], "20241201000000")

    def test_supplier_identity_maps_allowed_hosts_and_rejects_others(self):
        mce = archive_prices.supplier_identity("https://www.medchemexpress.com/aspirin.html")
        self.assertEqual(mce["vendor"], "MedChemExpress")
        tm = archive_prices.supplier_identity("https://www.targetmol.com/compound/metformin")
        self.assertEqual(tm["vendor"], "TargetMol")
        self.assertEqual(tm["regions"]["USD"], "美国/全球官网")
        self.assertIsNone(archive_prices.supplier_identity("https://example.com/x"))
        self.assertIsNone(archive_prices.supplier_identity("http://www.medchemexpress.com/x"))


class BackfillProductTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._temp = TemporaryDirectory()
        self._env = patch.dict(
            os.environ,
            {"GLOBALBRAIN_PRICE_ARCHIVE_DB": str(Path(self._temp.name) / "prices.db")},
        )
        self._env.start()
        self.addCleanup(self._env.stop)
        self.addCleanup(self._temp.cleanup)
        RoutingFakeClient.requests = []

    def _cdx_payload(self):
        return [
            ["timestamp", "original"],
            ["20210127193159", "https://www.medchemexpress.com/rapamycin.html"],
            ["20220120171855", "https://www.medchemexpress.com/rapamycin.html"],
            ["20230921084843", "https://www.medchemexpress.com/rapamycin.html"],
        ]

    def _snapshot(self, price):
        return FakeResponse(
            text=(
                f'&quot;originalSize&quot;:&quot;50 mg&quot;,&quot;packageType&quot;:&quot;In-stock&quot;,'
                f'&quot;price&quot;:&quot;{price}&quot;,&quot;priceCn&quot;:&quot;{price * 10}&quot;'
            )
        )

    async def test_backfill_records_archived_days_and_is_idempotent(self):
        RoutingFakeClient.routes = [
            (
                "web.archive.org/cdx/search/cdx",
                FakeResponse(payload=self._cdx_payload()),
            ),
            ("web.archive.org/web/20210127193159id_/", self._snapshot("50")),
            ("web.archive.org/web/20220120171855id_/", self._snapshot("52")),
            ("web.archive.org/web/20230921084843id_/", self._snapshot("54")),
        ]
        with patch.object(archive_prices.httpx, "AsyncClient", RoutingFakeClient):
            summary = await archive_prices.backfill_product(
                "Rapamycin",
                "https://www.medchemexpress.com/rapamycin.html",
                delay=0,
            )

        self.assertEqual(summary["snapshots_available"], 3)
        self.assertEqual(summary["snapshots_fetched"], 3)
        self.assertEqual(summary["quotes_inserted"], 6)
        self.assertEqual(summary["errors"], [])
        archive = price_archive.series("Rapamycin")
        self.assertEqual(archive["observation_days"], 3)
        self.assertEqual(archive["observation_count"], 6)
        self.assertEqual(archive["first_observed"], "2021-01-27T19:31:59+00:00")
        self.assertEqual(archive["last_observed"], "2023-09-21T08:48:43+00:00")
        self.assertEqual(archive["forecast_status"], "insufficient_history")

        with patch.object(archive_prices.httpx, "AsyncClient", RoutingFakeClient):
            again = await archive_prices.backfill_product(
                "Rapamycin",
                "https://www.medchemexpress.com/rapamycin.html",
                delay=0,
            )
        self.assertEqual(again["quotes_inserted"], 0)
        self.assertEqual(price_archive.series("Rapamycin")["observation_count"], 6)

    async def test_snapshot_failure_does_not_discard_other_days(self):
        RoutingFakeClient.routes = [
            ("web.archive.org/cdx/search/cdx", FakeResponse(payload=self._cdx_payload())),
            ("web.archive.org/web/20210127193159id_/", self._snapshot("50")),
            ("web.archive.org/web/20220120171855id_/", RuntimeError("archive hiccup")),
            ("web.archive.org/web/20230921084843id_/", self._snapshot("54")),
        ]
        with patch.object(archive_prices.httpx, "AsyncClient", RoutingFakeClient):
            summary = await archive_prices.backfill_product(
                "Rapamycin",
                "https://www.medchemexpress.com/rapamycin.html",
                delay=0,
            )

        self.assertEqual(summary["snapshots_fetched"], 2)
        self.assertEqual(summary["quotes_inserted"], 4)
        self.assertEqual(len(summary["errors"]), 1)
        self.assertIn("20220120171855", summary["errors"][0])

    async def test_backfill_rejects_unsupported_supplier_url(self):
        with self.assertRaises(ValueError):
            await archive_prices.backfill_product(
                "anything", "https://example.com/product.html", delay=0
            )


class LatestSourceUrlTests(unittest.TestCase):
    def setUp(self):
        self._temp = TemporaryDirectory()
        self._env = patch.dict(
            os.environ,
            {"GLOBALBRAIN_PRICE_ARCHIVE_DB": str(Path(self._temp.name) / "prices.db")},
        )
        self._env.start()
        self.addCleanup(self._env.stop)
        self.addCleanup(self._temp.cleanup)

    def test_returns_latest_quote_source_url(self):
        self.assertIsNone(price_archive.latest_source_url("Rapamycin"))
        quote = {
            "vendor": "MedChemExpress",
            "region": "美国/全球官网",
            "grade": "科研试剂",
            "pack_size": "50 mg",
            "price": 50.0,
            "currency": "USD",
            "source_url": "https://www.medchemexpress.com/rapamycin.html",
        }
        price_archive.record_quotes(
            "Rapamycin",
            [quote],
            observed_at=archive_prices.parse_snapshot_time("20210127193159"),
        )
        self.assertEqual(
            price_archive.latest_source_url("Rapamycin"),
            "https://www.medchemexpress.com/rapamycin.html",
        )


if __name__ == "__main__":
    unittest.main()
