"""Backfill the local price archive with archived public catalog snapshots.

Usage (from the project root):

    .venv/Scripts/python.exe -m scripts.backfill_price_archive --product "Rapamycin"
    .venv/Scripts/python.exe -m scripts.backfill_price_archive \
        --product "Aspirin" --url https://www.medchemexpress.com/aspirin.html

When --url is omitted, the most recent supplier product URL recorded in
price_archive for that product query is reused (run the normal price query in
the dashboard first to record one). Only allow-listed supplier hosts are read,
through public Wayback Machine snapshots.
"""

from __future__ import annotations

import argparse
import asyncio
import json

from resource_registry import archive_prices, price_archive


def main() -> None:
    parser = argparse.ArgumentParser(
        description="用 Internet Archive 公开网页快照回填供应商目录历史价格"
    )
    parser.add_argument(
        "--product",
        action="append",
        required=True,
        help="产品查询词（与对话中的查询保持一致，可重复）",
    )
    parser.add_argument(
        "--url",
        action="append",
        default=None,
        help="供应商产品页 HTTPS URL（可重复，数量须与 --product 一致；省略时用价格档案中的最近来源 URL）",
    )
    parser.add_argument("--max-snapshots", type=int, default=40, help="每个产品最多读取的快照数")
    parser.add_argument("--delay", type=float, default=1.0, help="快照之间的间隔秒数")
    args = parser.parse_args()

    urls = args.url or []
    if urls and len(urls) != len(args.product):
        parser.error("--url 的数量必须与 --product 一致")

    results = []
    for index, product in enumerate(args.product):
        url = urls[index] if urls else price_archive.latest_source_url(product)
        if not url:
            results.append(
                {
                    "product_query": product,
                    "error": "价格档案中没有该产品的来源 URL，请先用 --url 指定供应商产品页",
                }
            )
            continue
        try:
            summary = asyncio.run(
                archive_prices.backfill_product(
                    product,
                    url,
                    max_snapshots=args.max_snapshots,
                    delay=args.delay,
                )
            )
        except ValueError as exc:
            summary = {"product_query": product, "product_url": url, "error": str(exc)}
        results.append(summary)
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
