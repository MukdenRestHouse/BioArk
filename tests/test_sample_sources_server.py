import asyncio
import json
import unittest
from unittest.mock import patch

from mcp_servers import sample_sources_server


class WorldBankToolTests(unittest.TestCase):
    def test_normalizes_hyphenated_date_range_for_api(self):
        requests = []

        class FakeResponse:
            def raise_for_status(self):
                pass

            def json(self):
                return [
                    {},
                    [
                        {
                            "country": {"value": "China"},
                            "countryiso3code": "CHN",
                            "indicator": {"value": "Population, total"},
                            "date": "2024",
                            "value": 1_409_000_000,
                        }
                    ],
                ]

        class FakeClient:
            def __init__(self, **_kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def get(self, url, params):
                requests.append((url, params))
                return FakeResponse()

        with patch.object(sample_sources_server.httpx, "AsyncClient", FakeClient):
            result = json.loads(
                asyncio.run(
                    sample_sources_server.get_world_bank_indicator(
                        "CHN", "SP.POP.TOTL", "2020-2025"
                    )
                )
            )

        self.assertEqual(requests[0][1]["date"], "2020:2025")
        self.assertEqual(result["results"][0]["date"], "2024")

    def test_rejects_unexpected_api_shape_as_tool_error(self):
        class FakeResponse:
            def raise_for_status(self):
                pass

            def json(self):
                return {"message": [{"value": "Invalid date range"}]}

        class FakeClient:
            def __init__(self, **_kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def get(self, _url, params):
                return FakeResponse()

        with patch.object(sample_sources_server.httpx, "AsyncClient", FakeClient):
            with self.assertRaisesRegex(RuntimeError, "Invalid date range"):
                asyncio.run(
                    sample_sources_server.get_world_bank_indicator(
                        "CHN", "SP.POP.TOTL", "2020:2025"
                    )
                )

    def test_rejects_reversed_or_invalid_date_range(self):
        for value in ("2025:2020", "latest"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    asyncio.run(
                        sample_sources_server.get_world_bank_indicator(
                            "CHN", "SP.POP.TOTL", value
                        )
                    )


if __name__ == "__main__":
    unittest.main()
