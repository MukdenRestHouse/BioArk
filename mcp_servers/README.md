# 八大领域 MCP

`config/mcp_servers.json` 定义八个独立的 stdio MCP 进程。它们共用
`domain_server.py` 的实现，但每个进程由不同的 `--domain` 参数启动，拥有
独立的名称、工具发现结果和访问边界。

| 领域 ID | 已暴露的实时工具 |
|---|---|
| `biomedical-knowledge` | 资源注册表检索 |
| `research-drug-discovery` | 资源检索、Europe PMC 文献检索 |
| `clinical-omics` | 资源检索、ClinicalTrials.gov 检索 |
| `biomanufacturing` | 资源注册表检索 |
| `public-environmental-health` | 资源检索、World Bank 指标查询 |
| `health-emergency` | 资源注册表检索 |
| `health-policy-industry` | 资源注册表检索 |
| `platform-data` | 资源注册表检索 |

所有领域都提供：

- `domain_info`：能力边界、映射数量、已登记数量和可用外部工具；
- `list_domain_resources(limit?)`：列出该领域在 SQLite 注册表中已登记的资源；
- `search_domain_resources(keyword, limit?)`：只在该领域内检索资源。

例如，直接启动临床与组学 MCP：

```powershell
python -m mcp_servers.domain_server --domain clinical-omics
```

工具返回的 `connector_status` 表示资源登记状态，不能解释为其 API 或数据已经
核验。三个外部查询工具调用的是现有真实 API；其余五个领域目前只暴露安全的
本地资源发现能力，后续在对应 Adapter 完成后再增加外部调用工具。

运行下列命令可核对反思表映射是否与 SQLite 注册表关联：

```powershell
python -m scripts.check_domain_catalog
```

## 互联网研究 MCP

`internet-research` 暴露 `search_europe_pmc`、`search_crossref`、`search_openalex`、
`search_wikipedia` 与 `read_public_page`。搜索源固定；页面读取仅接受公网 HTTPS
域名，拒绝 IP 字面量、localhost、内嵌凭据、非 443 端口和跳转，下载上限 1 MB，
只处理 text/html 与 text/plain。返回文本一律按不可信外部数据处理。

## 已学 Agent 复用 MCP

`learned-agents` 暴露 `list_learned_agents` 与 `invoke_learned_agent(agent_id, task)`。
只有 `reusable_agents` 中状态为 `active` 的提案可调用，且只能使用来源任务中
成功调用的 MCP 工具。已批准提案即时生效，无需重启网关；不允许调用其他已学
Agent，也不执行代码。默认必须人工批准，可通过
`GLOBALBRAIN_AUTO_APPROVE_LEARNED_AGENTS=true` 显式开启自动批准。

## 资源目录与利用桥 MCP

`resource-registry` 与 `resource-bridge` 让 619 条目录资源进入 Agent 的工具视野。
两者读取同一个 SQLite 注册表，不做网络访问、不伪造 API：

- `resource-registry`：`list_resources`、`search_resources`、`get_resource`、
  `resource_status_summary`，以及 `search_resources_by_taxonomy`、
  `resource_callability`、`list_integration_grades`、`capability_catalog`、
  `resources_for_capability`、`planned_mcp_catalog`、
  `resources_for_planned_mcp`、`resource_coverage_report`。
- `resource-bridge`：`resource_action_plan(resource_id|resource_name)` 按分级给出
  当前可执行的下一步；`list_api_candidates`、`list_installable_libraries`
  列出 L2/L1 条目；`find_resources_for_task(task_description)` 用中文二元组
  打分从全表找资源；`export_resource_catalog` 导出结构化全表；
  `resource_neighbors` 查同模块同等级资源。

分级来自 `python -m resource_registry.taxonomy` 对原表字段的确定性推断：
L3=已映射真实工具、L2=网络 API 候选待核验、L1=可安装库/模型、L0=仅目录参考、
Lx=待人工核验。每个分级保留证据串，人工改过的分级不会被重跑覆盖。
L2/L1/L0 都不是"已接通"，只有 L3 且工具调用成功才可作为数据来源。
