# 619 项资源 MCP 接入与回答增益评估

评估日期：2026-11-18

## 结论

- 619/619 条资源都与能力映射、接入分类、登记表和 URL 审计结果一对一关联。
- 619 项都可通过 MCP 搜索资源目录元数据；这不代表底层软件、模型、数据集或 API 已连接。
- 当前仅 2 项资源与已有的 World Bank 查询工具部分关联；617 项仍是“仅目录元数据”状态。
- 已有 3 个外部数据源工具：Europe PMC、ClinicalTrials.gov 和 World Bank。前两个没有映射到 `resource.xlsx` 的具体资源行；World Bank 工具也只覆盖指标查询。
- `resource.xlsx` 实际有 7 个非空一级域；系统按能力映射配置了 8 个 MCP 服务域。两者不是同一分类口径。

## 全量资源与 URL 审计

| 项目 | 结果 |
|---|---:|
| 唯一资源行 | 619 |
| 可经 MCP 搜索目录元数据 | 619 |
| 已部分关联底层外部 API | 2 |
| 仅目录元数据、未接入底层 API | 617 |
| URL reachable | 527 |
| URL auth_required | 30 |
| URL request_error | 47 |
| URL not_found | 11 |
| URL server_error | 3 |
| URL rate_limited | 1 |

URL 检查只测试登记入口的 HTTP 可达性，不能证明 API 存在、鉴权可用、许可允许调用或数据适合模型使用。

### 接入优先级分布

| 优先级 | 数量 | 分类概况 |
|---|---:|---|
| P0 | 111 | repository_adapter 79、web_adapter 30、documentation_adapter 1、model_hub_adapter 1 |
| P1 | 178 | web_adapter 115、repository_adapter 51、documentation_adapter 4、manual_discovery 3、dataset_adapter 2、standards_adapter 2、model_hub_adapter 1 |
| P2 | 269 | web_adapter 201、repository_adapter 51、manual_discovery 13、dataset_adapter 2、documentation_adapter 2 |
| P3 | 61 | web_adapter 36、repository_adapter 22、manual_discovery 2、documentation_adapter 1 |

建议先对 P0 逐条核验官方接口/SDK、许可、认证与限额；只有证据确认可自动化后，再按稳定性和可返回结构化数据的程度开发只读 MCP 适配器。不要把网页链接直接当作 API，也不要对未授权网站做抓取。

## 本地 Qwen 配对测试

使用 `qwen3:4b` 对每个来源各运行一次无工具基线和一次仅开放对应 MCP 域的增强回答。三个工具调用均成功并返回了数据行。

| 来源 | MCP 实际结果 | 回答中的返回数据标记 | 评估 |
|---|---|---:|---|
| Europe PMC | 检索到 3 条文献 | PMID/DOI 0/6 | 工具确实执行，但回答没有给出任何检索到的 PMID/DOI；回答中的数值和结论无法从这次检索结果追溯，不能据此认定有可靠增益。 |
| ClinicalTrials.gov | 检索到 3 项试验 | NCT 编号 3/3 | 回答中的编号与返回记录一致，且列出相应标题、状态和研究类型；本样例表现出可追溯的检索增益。 |
| World Bank | 返回中国 2020–2025 年人口数据 | 年份和值 12/12 | 回答包含所有 6 个年份和值，表现出可追溯的数据增益；回答另称 2025 年为“预测值”，但工具返回内容没有这一说明，不应保留该额外断言。 |

这是一组小型集成验证，不是统计显著性或全面答案质量评测。标记匹配只验证回答是否引用了部分返回数据，不验证解释是否正确、完整或适合决策；文献回答的结果也表明，调用成功不等于模型正确使用了结果。

## 本轮修复

World Bank 工具原先把 API 返回的错误结构包装成普通 JSON，导致 MCP 层可能报告工具调用成功。本轮改为接受并规范化 `YYYY:YYYY` / `YYYY-YYYY` 日期范围，并将非数据响应作为工具错误返回。修复后复测实际返回了 2020–2025 年数据。

## 详细证据

- [逐项资源接入评估 JSON](./resource_callability_20261118_095305.json)
- [逐项资源接入评估 CSV](./resource_callability_20261118_095305.csv)
- [619 条 URL 审计结果](./resource_url_audit.csv)
- [Qwen 无 MCP / 有 MCP 配对测试原始记录](./mcp_answer_gain_20261118_102431.json)
- [World Bank 修复后的单源复测](./mcp_answer_gain_20261118_101812.json)
