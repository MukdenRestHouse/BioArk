
import asyncio
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def main():
    server_params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "mcp_servers.sample_sources_server"],
    )

    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            tools = await session.list_tools()

            print("已发现的数据源工具：")
            for tool in tools.tools:
                print("-", tool.name)

            print("\n开始检索 Europe PMC...")

            result = await session.call_tool(
                "search_europe_pmc",
                arguments={
                    "query": "Alzheimer disease",
                    "page_size": 5
                }
            )

            for item in result.content:
                if hasattr(item, "text"):
                    print(item.text)

            if result.isError:
                print("工具调用出现错误")


if __name__ == "__main__":
    asyncio.run(main())
