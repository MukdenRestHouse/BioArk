"""Validate all eight domain mappings against the local resource registry."""

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from mcp_servers.domain_catalog import DOMAIN_DEFINITIONS, domain_summary


def main() -> None:
    print("八大领域 MCP 映射核验")
    print("=" * 72)
    total_mapped = 0
    total_registered = 0
    for domain_id in DOMAIN_DEFINITIONS:
        summary = domain_summary(domain_id)
        total_mapped += summary["mapped_resource_count"]
        total_registered += summary["registered_resource_count"]
        print(
            f"{domain_id:30} "
            f"映射 {summary['mapped_resource_count']:3}  "
            f"已登记 {summary['registered_resource_count']:3}  "
            f"外部工具: {', '.join(summary['external_tools']) or '—'}"
        )
    print("-" * 72)
    print(f"映射记录合计: {total_mapped}; 可与 SQLite 注册表关联: {total_registered}")


if __name__ == "__main__":
    main()
