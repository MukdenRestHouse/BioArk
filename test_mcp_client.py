import asyncio
import json
import os
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def print_tool_text(result):
    texts = []
    for item in result.content:
        if hasattr(item, "text"):
            print(item.text)
            texts.append(item.text)
    if result.isError:
        print("\n工具调用返回了错误。")
    return texts


async def main():
    # MCP Server 是子进程；显式继承当前终端的环境变量。
    env = os.environ.copy()

    if not env.get("PGPASSWORD"):
        raise RuntimeError(
            "当前 PowerShell 没有设置 PGPASSWORD。\n"
            '请先执行：$env:PGPASSWORD = "你的PostgreSQL密码"\n'
            "然后在同一个 PowerShell 窗口重新运行本脚本。"
        )

    server_params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "mcp_servers.registry_server"],
        env=env,
    )

    print("正在启动 MCP Server...")

    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            print("MCP 连接成功！")

            tools = await session.list_tools()
            print("\n服务端提供的工具：")
            for tool in tools.tools:
                print(f"- {tool.name}: {tool.description}")

            print("\n========== 测试 list_resources ==========")
            list_result = await session.call_tool(
                "list_resources",
                arguments={"limit": 5},
            )
            await print_tool_text(list_result)

            print("\n========== 测试 search_resources ==========")
            search_result = await session.call_tool(
                "search_resources",
                arguments={"keyword": "PyTorch", "limit": 5},
            )
            search_texts = await print_tool_text(search_result)

            # 使用本次搜索返回的真实 ID，避免使用旧 SQLite 的硬编码 ID。
            resource_id = None
            if not search_result.isError:
                for text_block in search_texts:
                    try:
                        parsed = json.loads(text_block)
                        if isinstance(parsed, list) and parsed:
                            resource_id = parsed[0].get("resource_id")
                            if resource_id:
                                break
                    except json.JSONDecodeError:
                        continue

            if not resource_id:
                print(
                    "\n搜索结果中没有找到资源 ID，暂时跳过 get_resource。"
                    "请检查搜索结果是否为空或是否报错。"
                )
                return

            print(f"\n使用搜索结果中的资源 ID：{resource_id}")
            print("\n========== 测试 get_resource ==========")
            get_result = await session.call_tool(
                "get_resource",
                arguments={"resource_id": resource_id},
            )
            await print_tool_text(get_result)


if __name__ == "__main__":
    asyncio.run(main())
