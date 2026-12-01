# BioArk · 全球生物医药大健康资源智能体系统

> 项目状态快照：2026-11-24（基于本目录全部代码、配置、数据与评估报告的实际核对结果）

BioArk 是一个**本地优先**的资源接入与智能体实验平台：以 `resource.xlsx` 的 619 条资源目录为起点，用 SQLite 注册中心登记资源，通过 MCP（Model Context Protocol）把少量真实公开数据源暴露为只读工具，再由本地 Ollama/Qwen 驱动的总控 Agent 与领域 Agent 在浏览器中完成检索、问答和可视化。

**核心口径：资源登记 ≠ API 接通 ≠ 数据验证 ≠ 回答可信。** 本系统刻意把这四个状态分开记录，不把 619 这个数字当作接入完成度。

---

## 1. 系统现状一览

| 维度 | 实际情况 | 证据 / 位置 |
|---|---|---|
| 资源目录 | 619 条，7 个一级域（A 通用技术底座 99 / B 地球系统层 122 / C 能源与资源层 61 / D 经济与产业层 124 / E 贸易与流通层 53 / F 社会与治理层 129 / G 生命科学层 31） | `resource_registry/registry.db`；`python -m scripts.stats` |
| 接入状态 | **619 条均为「未评估」**；评估报告中 617 条为「仅目录元数据可检索」，2 条（World Bank 相关）为「部分关联实时适配器」 | `reports/resource_callability_20261118_161321.json` |
| URL 可达性 | 527 可达 / 47 请求错误 / 30 权限拦截 / 11 未找到 / 3 服务端错误 / 1 限流（2026-11-18 审计） | `reports/resource_url_audit.csv` |
| 真实外部数据源 | 仅 3 个：Europe PMC、ClinicalTrials.gov、World Bank API（前两者未映射到资源表具体行） | `mcp_servers/sample_sources_server.py` |
| 资源利用分级 | 619 条已全部自动分类分级：L3 已接通 2 / L2 API 候选 61 / L1 可安装库 220 / L0 仅参考 327 / 待核验 9；591 条映射到 12 能力域 | `python -m resource_registry.taxonomy`；`/api/resource-utilization` |
| MCP 工具 | 10 类服务、14 个已配置 stdio 进程；8 个业务域进程中 3 个带外部实时工具；目录与资源桥共 18 个工具 | `config/mcp_servers.json` |
| Agent | 1 个总控 + 9 个专业 Agent（含资源智能、模型智能与互联网研究）+ 可审查启用的「可复用 Agent」机制 | `web_gateway.py` |
| 资源自治 | 候选发现、模型评估、只读 REST 脚手架生成、人工审批、HEAD 监控、带溯源的图谱入库已实现；当前数据库表中**尚无实际候选/提案/图谱记录** | `resource_registry/lifecycle.py` |
| 模型问答增益 | 3 组配对测试工具均成功调用，其中 2 组回答引用了返回数据标记；Europe PMC 组 0/6 标记命中——**调用成功不等于正确引用** | `reports/mcp_answer_gain_20261118_102431.json` |
| 测试 | 77 个单元测试全部通过（约 2.2 秒） | `python -m unittest discover -s tests -v` |
| 数据库演进 | SQLite 为当前唯一运行库；PostgreSQL + PostGIS 仅提供建表 SQL 与 Docker Compose，未接入运行链路 | `knowledge_base/sql/001_init_postgres.sql` |
| 版本管理 | 当前目录**不是 Git 仓库**；修改前请自行备份 | — |

> 本地环境快照：Ollama 正在运行，已安装 `qwen3.5:9b`（默认）与 `qwen3-vl:4b`，旧的 `qwen3:4b` 已移除；`127.0.0.1:8765` 上存在一个旧网关进程时，启动器会检查 API 版本并提示重启。

---

## 2. 已实现能力

### 2.1 资源注册与目录检索
- `scripts/import_excel.py` 从 `resource.xlsx` 的「资源总表（619项）」导入，以源行内容生成稳定 `GB-XXXXXXXXXXXX` ID，重复导入为幂等更新；保留原始行 JSON。
- `mcp_servers/registry_server.py` 提供 12 个工具：基础 4 个（`list_resources`、`search_resources`、`get_resource`、`resource_status_summary`）+ 分类筛选 `search_resources_by_taxonomy`、可调用性诊断 `resource_callability`、分级说明 `list_integration_grades`、能力目录 `capability_catalog` / `resources_for_capability`、规划 MCP 目录 `planned_mcp_catalog` / `resources_for_planned_mcp`、覆盖报告 `resource_coverage_report`。
- `resource_registry/taxonomy.py` 按原表 13 列 + 映射表 25 列确定性地回填 `resource_type` / `access_method` / `auth_type`，并新增 `resource_taxonomy`（含证据串）、`resource_capability_map`、`capability_domains`、`planned_mcp_servers` 四张表。运行 `python -m resource_registry.taxonomy`（`--dry-run` 预览；幂等；人工改过的分级不会被覆盖）。**自动分级仅供分诊，需人工复核**。
- `mcp_servers/domain_catalog.py` 读取 `resource_reflection.xlsx` 的「619资源能力映射」，把 12 个能力域（CAP-01～CAP-12）聚合为 8 个业务域；619 条映射与 SQLite 注册表可一一关联（`python -m scripts.check_domain_catalog` 已验证）。
- **注意**：7 个「一级域」来自资源总表，8 个「业务域」来自能力映射，是两套不同口径，不可混用。

### 2.2 MCP 服务（stdio 传输，浏览器不直接访问）

| 服务 ID | 实现 | 对外工具 | 状态 |
|---|---|---|---|
| 8 个业务域（`biomedical-knowledge` 等） | `mcp_servers/domain_server.py --domain <id>` | 各域 `domain_info` / `list_domain_resources` / `search_domain_resources`；科研域加 `search_literature`，临床域加 `search_clinical_trials`，公共卫生域加 `get_world_bank_indicator` | 资源检索为本地数据；3 个外部工具为实时 API |
| `resource-registry` | `registry_server.py` | 12 个目录/分类/诊断/能力映射工具 | 已接入网关；示例客户端配置见 `config/openworker_mcp.example.json` |
| `resource-bridge` | `resource_bridge_server.py` | `resource_action_plan`、`list_api_candidates`、`list_installable_libraries`、`find_resources_for_task`、`export_resource_catalog`、`resource_neighbors` | 每条资源给出可执行的下一步；不伪造 API |
| `sample-sources` | `sample_sources_server.py` | `search_europe_pmc`、`search_clinical_trials`、`get_world_bank_indicator` | 真实公开 API，带来源与时间元数据；World Bank 日期范围校验严格 |
| `resource-expansion-agents` | `resource_agents_server.py` | `resource_expansion_status`、`discover_resource`、`discover_resources_from_gap`、`evaluate_resource_candidate`、`build_connector_scaffold`、`monitor_registered_sources`、`ingest_knowledge_records`、`register_causal_relationships`、本体搜索/查重/登记/关联工具 | 支持从能力缺口自动发现候选；因果关系与来源证据独立持久化；本体只存实体类型、名称与用途 |
| `internet-research` | `internet_research_server.py` | `search_europe_pmc`、`search_crossref`、`search_openalex`、`search_wikipedia`、`read_public_page`、`search_public_resources` 及通用/金融检索 | 公开资源目录固定为 GitHub、GitLab、Hugging Face、Zenodo；页面读取仅接受公网 HTTPS，禁跳转、1 MB 上限；详见 §2.6 |
| `model-intelligence` | `model_intelligence_server.py` | `search_model_catalogs`、`list_free_hosted_models`、`register_model_candidate`、`search_model_registry`、`invoke_free_hosted_model` | 搜索 Hugging Face、GitHub、OpenRouter；在线调用只允许实时目录中零价且 `:free` 的模型，需配置 `OPENROUTER_API_KEY`；详见 §2.8 |
| `learned-agents` | `learned_agents_server.py` | `list_learned_agents`、`invoke_learned_agent` | 让已批准的复用 Agent 可被任意 MCP 客户端直接调用，详见 §2.6 |

网关每次调用按请求拉起子进程，**不接受浏览器传入任意命令、模块路径或 shell 表达式**；允许列表来自 `config/mcp_servers.json`。

### 2.3 Web 网关与前端
- `web_gateway.py`（API **v8**）：仅绑定 `127.0.0.1`，默认端口 8765（`GLOBALBRAIN_WEB_PORT` 可覆盖）；同时提供静态页面与同源 API。
- **BioArk 系统提示词框架**：`bioark_prompt.py` 是全系统"基础版"提示词的单一事实来源，集中定义 BioArk 角色定位、基本回答原则、工具调用原则、专业分析原则（生命科学/生物医药 + 金融企业分析）、金融分析规则与回答风格六大部分。总控 Agent、基础问答与专业 Agent 三层提示词统一经 `with_foundation()` 把这些基础原则置于各自运行细则之前——要调整 BioArk 的基础行为，只改这一个文件即可全系统生效，无需逐处修改网关代码。运行细则（智能路由触发条件、拒绝检测降级、MCP 工具约束、安全边界）仍保留在 `web_gateway.py`。提示词已按本地模型速度做过精简：基础框架 1363→744 字，总控细则约 2400→1223 字，并加入“默认 300 字内、用户要求深入再展开”的简洁约束——实测同一问题生成 token 数明显下降，端到端耗时随之缩短。
- **对话链路（智能路由）**：总控 Agent 默认直接回答——通用常识、企业背景、科普、概念解释、基于上下文的追问、写作翻译等一律不委派；仅当用户明确要求实时数据/最新论文/最新审批、点名 Agent、确需额外专业模型能力时才委派专业 Agent。委派后专业 Agent 自主从共享 MCP 工具池选择工具；当专业 Agent 返回"无法提供"类拒绝回答时，系统会确定性检测（`_is_refusal_answer`，中英文拒绝短语且无实质内容）并在工具结果中标注 `refusal_detected`，总控据此用自身知识补充回答；若总控仍复述拒绝语，会再执行一次有界补充轮次，并明确标注哪些结论未经实时核验。带有边界说明的回答（如"无法核验最新数据，但一般而言……"）不会被误判为拒绝。显示真实执行阶段、当前 Agent 与工具调用，不展示模型思维链。单轮限制：20 条消息 × 8000 字、工具 4 轮/8 次、Agent 3 轮/6 次、请求体 64 KiB。
- **工具使用方式**：工具通过对话链路自动调用（专业 Agent 从共享工具池选择）；原「MCP 工具工作台」手动调用面板与「资源自治中心」操作面板已从前端移除——两者面向开发者调试，对终端用户无实际意义。后端 MCP 服务与 HTTP API 全部保留，可继续通过对话或外部 MCP 客户端调用。
- **执行详情与因果关系图**：每次通过网关实际执行的 MCP 工具调用都会记录到 SQLite，并关联聊天 `task_id`、步骤、MCP 服务版本（服务未提供时记录 `unknown`）、状态、耗时、脱敏参数摘要、结果摘要、错误类别与可追溯来源。聊天回复提供「执行详情」和「因果关系图」两个入口；详情只展示已脱敏记录，不包含原始对话、模型思维链、API Key 或工具原始输出。自由文本参数不保留原文；来源 URL 移除查询和片段，并拒绝本地、私有 IP 与疑似患者/用户路径。因果关系单独存储，只有本次工具成功结果中出现过的 HTTPS 来源可作为证据；置信等级由固定规则结合研究设计、证据等级、验证状态、混杂控制和来源域名多样性计算，不接受模型自行给分，也不等同于因果证明。管理员审计 API 需要设置 `GLOBALBRAIN_ADMIN_TOKEN`。
- **资源驾驶舱**：左侧七个资源一级域视图；可拖动/缩放世界地图与指标图表，指标经公共卫生 MCP 实时查询 World Bank（18 个白名单指标，取各国 2020–2024 最新非空值），并标注来源与检索时间；不展示资源总数、领域数量或实时数据状态面板。
- **资源利用视图**（顶部「资源利用 · 619」按钮）：展示 619 条分级分布、12 个能力域、16 个规划 MCP，并支持自然语言从全表找资源（经 `/api/mcp/call` 调 `resource-bridge`）。
- **审计视图**：读取 `reports/resource_audit_data.js` 展示 619 条 URL 审计结果（静态构建数据，需重跑脚本+重建 JS 才更新）。
- **聊天记录**：多对话创建/切换/删除，保存在浏览器 localStorage；模型每轮最多接收最近 20 条消息。

### 2.4 资源自治与自进化（治理边界）
- 三类职责：Resource Intelligence（候选评估）、MCP Builder（只读 REST 脚手架 + `compile`/AST 静态检查）、Resource Monitor（最多 25 个 HTTPS URL、并发 5、仅 HEAD、禁跳转、ETag/Last-Modified/Content-Type 指纹比对）。
- 候选 URL 只接受公网 HTTPS 域名（拒绝 IP 字面量、本地地址、内嵌凭据）；知识图谱记录必须关联已登记资源并提供每条证据，写入幂等。
- 生命周期：`discovered → candidate/investigate/defer → review_required → approved_for_manual_release`。**人工批准也不会修改 `config/mcp_servers.json`、执行生成代码或自动启用服务**；仍需本地代码审查、契约测试与手工注册。
- 复杂任务成功调用 MCP 后，总控可提交**无代码**可复用 Agent 提案；只有人工批准后才参与路由，且仅能调用证据中成功用过的 server/tool 对，不能安装依赖或扩大权限。
- 所有状态持久化到 SQLite：`resource_candidates`、`connector_proposals`、`mcp_registry_entries`、`resource_agent_runs`、`reusable_agents`、`source_health_checks`、`knowledge_entities/relations/events`。

### 2.5 离线分析与评估流水线

| 脚本 | 作用 | 主要输出 / 前置条件 |
|---|---|---|
| `scripts/audit_resource_urls.py` | 619 条入口 URL 的 HEAD/流式 GET 可达性审计；4 并发、12 s 超时、5 s 心跳、25 条原子检查点 | `reports/resource_url_audit.csv`；中断保留 `.progress.csv`，重跑从头开始 |
| `scripts/evaluate_resource_callability.py` | 连接注册表、能力映射、接入分类、上架台账与 URL 审计，生成逐项评估 | 需 `resource_classification_final_20261110_142956.csv`、`resource_onboarding_ledger.csv`、URL 审计 CSV；输出带时间戳的 `resource_callability_*.csv/json` |
| `scripts/agent_resource_onboarding.py` | 本地 Qwen 分批（默认 10/批）评估接入候选，带结构化 Schema、一次纠错重试与质量门（缺机器接口证据强制降为 investigate） | 支持 `--max-batches 1` 试跑、`--batch-size`、`--model`；检查点可续跑；只产出待审提案 |
| `scripts/benchmark_mcp_answer_gain.py` | 固定 3 个来源做「无 MCP / 有 MCP」配对测试，机械检查 PMID/DOI、NCT 号、年份数值是否出现在回答中 | 需 Ollama；输出 `reports/mcp_answer_gain_*.json`；`--case world-bank` 可单源复测 |
| `scripts/check_domain_catalog.py` | 核验 8 个业务域映射能否与 SQLite 一一关联 | 控制台报告：映射合计 619，全部可关联 |
| `scripts/stats.py` | 按一级域与接入状态统计注册中心 | 控制台报告 |

评估报告中固定引用的分类结果与台账文件必须保留，否则逐项评估脚本会拒绝运行（防止在证据缺失时生成看似完整的报告）。

### 2.6 自进化闭环：自动发现 → 互联网核验 → 复用

本轮补齐了三个原本缺失的环节，使系统可以超出 `resource.xlsx` 的能力边界：

1. **从难题自动发现资源候选**
   - 总控 Agent 的工具列表现已直接包含 `discover_resources_from_gap`：当模型确认现有工具无法覆盖用户问题暴露的能力缺口时，可以由模型在对话中主动登记候选（此前 prompt 提到了该工具但总控工具列表未暴露，导致只能空谈"无法增添"）。
   - `resource-expansion-agents` 的 `discover_resources_from_gap(gap_description, max_candidates)`，或 `POST /api/resource-agents/discover-from-gap`。
   - 本地 Qwen 按结构化 Schema 提出候选，所有 URL 必须是真实存在的公网 HTTPS 官方地址；校验拒绝 IP 字面量、localhost、内嵌凭据、非 443 端口和重复 URL。
   - 候选写入 `resource_candidates`（`discovered`），保留缺口描述与发现依据，随后进入既有的 `evaluate → build → 人工审批` 流程。**模型提案不是已核验接口**：实测中它就提出过没有公开 API 的 Google Scholar，必须由质量门降级为 `investigate`。
   - 模型不确定时可返回空数组；这是预期行为，不要把它当作故障。

2. **受限但可用的互联网检索**
   - `internet-research` 提供 9 个工具：Europe PMC、Crossref、OpenAlex（文献），Wikipedia（背景），`read_public_page`（公开页面纯文本），`search_public_resources`（GitHub、GitLab、Hugging Face、Zenodo 固定目录），以及通用/金融能力 —— `search_duckduckgo`、`finance_quote`、`read_finance_page`。
   - `search_duckduckgo` 使用免费、无需 Key 的 DuckDuckGo Instant Answer API，覆盖即时答案、定义与相关主题，适合非学术的一般性问题；它**不是完整网页索引**，很多查询会返回空结果，工具如实返回而不伪造。
   - 金融数据由 `finance_quote(symbol, range)` 与 `read_finance_page(symbol, provider)`（固定 Google Finance / Yahoo Finance 公司页 URL，含新闻标题）提供。`finance_quote` 采用**多源自动回退**：腾讯财经（主）→ 新浪财经（备，仅美股）→ Yahoo Finance（末，另提供近期收盘序列），单个数据源被限流或封禁不会导致行情不可用；支持美股（`AAPL`）、A 股（`600519`）、港股（`00700`）、A 股指数（`sh000001`）及显式市场前缀。返回价格、昨收、涨跌额/幅、开盘、日内高低、成交量、行情时间与来源。股票代码严格校验（1–24 位字母数字与 `.` `^` `-`），不接受任意 URL，跳转仅限原域名；数据可能延迟，明确标注为不可信外部数据且不构成投资建议。
   - 页面读取不接受内网/本地/带凭据/非标准端口地址，禁止跳转到未批准域名，1 MB 下载上限，仅 `text/html`、`text/plain`、`application/json`，返回内容明确标记为不可信数据。
   - 搜索工具仍只访问固定 API，不接受模型自定义 URL。默认遵循系统代理；在不受代理拦截的环境可设 `GLOBALBRAIN_STRICT_DNS=true` 增加 DNS 全公网解析检查。
   - 外网可用性取决于数据源策略：受限网络/共享代理可能返回 403（Wikipedia robot policy、Yahoo Finance 反爬）、429（OpenAlex 限流）或 502（DuckDuckGo），工具会如实报错，不会伪造结果。行情类查询已通过多源回退规避单点封锁，但若三个来源同时不可用，`finance_quote` 会明确列出每个源的失败原因，而不是返回空数据。

### 2.7 全球开放资源智能发现与本体

- **Resource Intelligence Agent** 可由总控按需委派，也可在对话中明确点名；面向 `resource.xlsx` 七个一级域及金融、企业、产业、地理、能源、环境等领域，不局限于生命科学。
- 先检索 BioArk 现有资源目录/本体，确认能力缺口后才搜索固定公开目录：GitHub、GitLab、Hugging Face、Zenodo。另可使用现有 Europe PMC、Crossref、OpenAlex 学术搜索与受限的官方网页读取。**当前不是全网爬虫，也未接入所有用户列举的目录**；不支持的目录不会假称已搜索。
- 候选结果只是待核验线索；仅凭仓库元数据、文档或搜索结果，不会判定免费、许可明确或可调用。认证、价格、免费额度、许可证和维护信息未知时保留 `unknown`，候选默认 `candidate_unverified`。
- 本体实体仅保存类型、名称和用途；详细注册中心另存官方地址、提供方、领域/能力、输入输出 schema、访问与认证、价格/免费额度、许可证、依赖、安装/API 文档、MCP 状态、维护状态、安全风险、信心及验证证据。支持 `PROVIDES`、`BELONGS_TO`、`HAS_CAPABILITY`、`DEPENDS_ON`、`LICENSED_UNDER`、`EVALUATED_BY` 等关系，并可查重、显式关联实体。
- `verified_callable` 仅接受成功的运行时 API/MCP 调用证据；文档检查不能替代运行验证。资源发现和登记不会安装依赖、执行外部代码、绕过鉴权或自动启用 MCP；构建/发布仍须审查与批准。

### 2.8 全球垂直领域模型发现与调度

- **Model Intelligence Agent** 可在用户点名、明确要求在线模型，或本地模型/现有工具确实缺少任务能力时由总控委派；按任务能力筛选，而非只按模型所属领域。
- `search_model_catalogs` 当前直接查询 Hugging Face、GitHub 与 OpenRouter 公共目录；Hugging Face 支持 Google/DeepMind、Meta、Microsoft、Allen Institute 等发布方筛选。ModelScope 的常见公开 API 路径实测返回 404，当前未接入稳定机器检索；不声称已搜索。开源权重、研究代码和网页 Demo 只作候选，除非单独验证，不会当作可调用 API。
- `list_free_hosted_models` 实时检查 OpenRouter 公共目录，只列出模型 ID 以 `:free` 结尾且输入/输出价格都为 0 的项目。该免费状态、限额和可用性会变化；实际推理仍需用户自行配置 OpenRouter API Key：

  ```powershell
  $env:OPENROUTER_API_KEY = "你的 OpenRouter API Key"
  .\.venv\Scripts\python.exe -u -m web_gateway
  ```

- `invoke_free_hosted_model` 每次调用前重新核对零价目录；只向固定 OpenRouter HTTPS 端点发起调用，不允许任意 URL 或模型服务地址。Key 仅从进程环境读取，不保存到 SQLite 或日志；日志只记录模型 ID、成功/失败类型和耗时，不记录提示词与回答。无 Key、价格变化、额度耗尽、限流或服务失败时会明确返回失败，不伪造输出。
- 外部推理仅允许公开或匿名化任务内容；不得发送患者可识别信息、隐私/机密材料或凭据。Hosted API 实际调用成功后才标记 `hosted_api_verified`。Benchmark、许可、参数量、硬件需求等未核实内容保留 `unknown`；模型输出须独立核验，不能用于临床诊断或治疗决策。

3. **已学 Agent 成为可复用 MCP 工具**
   - 新增 `learned-agents` MCP：`list_learned_agents` 列出已批准 Agent 及其工具白名单；`invoke_learned_agent(agent_id, task)` 可被网关或**任意外部 MCP 客户端**直接调用。
   - 审批后即时生效（每次调用实时读 SQLite），无需改配置或重启；已批准 Agent 同时仍会参与网关内总控路由。
   - 权限不变：只能调用来源任务中确实成功使用过的 MCP 工具；禁止递归调用其他已学 Agent、安装依赖或执行代码；每次调用累加 `usage_count`。
   - 默认仍需人工批准。若确需自动进化，可显式设置 `GLOBALBRAIN_AUTO_APPROVE_LEARNED_AGENTS=true`：只有工具证据全部来自本轮成功调用的提案才会自动 `active`，并写入审查说明。生产环境建议保持默认关闭。

---

## 3. 快速开始（Windows / PowerShell）

建议 Python 3.11 或 3.12。以下路径均在项目根目录执行。

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
```

若激活脚本被策略阻止：

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
```

导入资源目录并验证：

```powershell
python -m scripts.import_excel --excel .\resource.xlsx
python -m scripts.stats                 # 期望：619 条，7 个一级域
python -m scripts.check_domain_catalog  # 期望：619 条映射全部可关联
```

### 启动面板

**最简单**：双击 `start_dashboard.bat`。它会检查 `/api/health` 的 API 版本、在独立可见窗口启动网关，并打开 `http://127.0.0.1:8765`。若提示旧版网关占用端口，先关闭旧网关窗口再重试。

启动器还会检测 8765 端口是否被**其他项目或环境**的网关占用：若占用者不是从本目录 `.venv` 派生（沿父进程链判断），会自动结束它再启动，避免浏览器连到错误进程。注意 `.venv` 基于 Anaconda 创建（`pyvenv.cfg` 的 `home = C:\Users\huang\Anaconda3`），所以网关子进程显示为 `Anaconda3\python.exe` 是**正常**的，不是故障。

手动启动：

```powershell
.\.venv\Scripts\python.exe -u -m web_gateway
```

出现 `[ready] Gateway is listening ...` 即成功；这是常驻服务，按 `Ctrl+C` 停止。健康检查：`http://127.0.0.1:8765/api/health`。

**如果页面打不开，且网关控制台出现 `ConnectionResetError: [WinError 10054]`**：这条日志本身只是浏览器提前断开连接（刷新、关闭标签页），通常无害。真正原因多是**两个网关进程同时抢 8765**——浏览器连到了旧进程。排查命令：

```powershell
# 看 8765 被谁占用，以及有几个 python -m web_gateway 进程
Get-NetTCPConnection -LocalPort 8765 -State Listen | Select-Object OwningProcess
Get-CimInstance Win32_Process -Filter "name='python.exe'" | Select-Object ProcessId,ParentProcessId,CommandLine
```

若出现多个 `web_gateway` 进程，全部结束后重新双击 `start_dashboard.bat`。

> 不要直接双击 `index.html`：`file://` 页面受浏览器安全策略限制，无法访问网关，MCP 与 Qwen 功能不可用。

### 本地模型

默认连接 `http://127.0.0.1:11434`，模型 `qwen3.5:9b`（6.6 GB，256K 上下文，支持工具调用；16 GB 内存 / 6 GB 显存的笔记本可运行）。可用环境变量覆盖为任意已安装的 Ollama 模型：

```powershell
$env:OLLAMA_BASE_URL = "http://127.0.0.1:11434"
$env:GLOBALBRAIN_OLLAMA_MODEL = "qwen3.5:9b"
ollama list
ollama pull qwen3.5:9b # 如未安装
```

选型说明：Qwen3.8 官方 Ollama 库只有 27B（约 18 GB，需 24 GB 显存/32 GB 统一内存），Qwen3.6 只有 27B/35B，两者都无法在本机 16 GB 内存 + RTX 3060 Laptop 6 GB 显存上实际运行；Qwen3.5 是仍提供 4B/9B 小尺寸的最新一代官方 Qwen，因此选 9B 作为“8B 级”的可用替代。若以后升级硬件，只需设置 `GLOBALBRAIN_OLLAMA_MODEL=qwen3.8:27b` 即可切换，无需改代码。

**关键运行时选项（防止"模型没有返回文本"）**：`qwen3.5:9b` 是混合思考模型，Ollama 默认只给 4096 token 上下文。主 prompt（约 1700 字）+ 9 个工具 schema + 对话历史很容易占满它——实测用户请求在 4052/4063 token 被截断（`truncated=1`），仅生成 33–44 个 token 且全部被 `thinking` 吃掉，`content` 为空，前端就显示"模型没有返回文本。"。网关现在统一通过 `_ollama_chat_payload()` 给三个 Ollama 调用点设置 `options.num_ctx`（默认 16384）并默认 `think:false`（答案直接写入 `content`，不再消耗思考预算，也更快）；工具调用在该模式下仍正常。可按需覆盖：

```powershell
$env:GLOBALBRAIN_OLLAMA_NUM_CTX = "32768"  # 更长对话/更多工具时调大，范围 2048–131072
$env:GLOBALBRAIN_OLLAMA_THINK = "true"     # 需要思考链时重新开启（会占用输出预算并变慢）
$env:GLOBALBRAIN_OLLAMA_NUM_PREDICT = "2048" # 单轮生成 token 上限，仅作失控保护（范围 256–8192）
$env:GLOBALBRAIN_OLLAMA_KEEP_ALIVE = "30m"   # 模型驻留时间，避免每次提问重新加载 9B 模型（冷加载约 10–20 s）
$env:GLOBALBRAIN_OLLAMA_MODEL = "qwen3.5:4b" # 切换聊天模型，只需改这一个变量
```

**回答被截断的排查**：早期把 `num_predict` 设成 640 会导致回答在句子中间停住。判断方法是在 Ollama 响应里看 `done_reason`——等于 `length` 且 `eval_count` 正好落在上限，即为输出预算耗尽；等于 `stop` 才是模型自然收尾。现在默认上限提到 2048，并且网关会把 `done_reason` 记进流式统计：一旦发生截断，`/api/chat` 的 `done` 事件会带 `truncated: true`，正文末尾追加“回复‘继续’我会接着往下写”的提示，不再静默断尾。

**9B 与 4B 实测对比**（同一道长题、`num_ctx=16384`、`num_predict=2048`、RTX 3060 Laptop 6 GB）：

| 模型 | 显存驻留 | 生成速度 | 2048 token 用时 | 事实准确性抽查 |
|---|---|---|---|---|
| qwen3.5:9b | 3.5 / 6.7 GB（约 3.2 GB 溢出到内存） | 6.2–8.6 tok/s | 约 4 min | 较好，合作方等事实题答对 |
| qwen3.5:4b | 3.6 / 3.6 GB（全量进显存） | 77.6 tok/s | 约 39 s | 明显下降，LNP 组分名称出现编造 |

6 GB 显存是分水岭：9B 因部分权重溢出到内存而慢一个数量级，4B 可全量驻留。速度优先可用 4B，准确性优先保留 9B。

**流式输出与耗时**：`POST /api/chat` 支持 `stream: true`，网关用 SSE 把模型生成的内容逐段推给前端；工具调用或委派发生时先缓冲、必要时发送 `reset` 撤回前缀，最终回答再逐字显示。实测同一问题首字从 13–30 s 降到约 2 s（模型已驻留时），总生成时间不变但不必空等。响应 `done` 事件携带 `elapsed_ms` 与 `first_token_ms`，前端在每条回答下显示时间与用时。

其他环境变量：`GLOBALBRAIN_DB` 覆盖 SQLite 路径，`GLOBALBRAIN_WEB_PORT` 覆盖网关端口；仅管理员配置 `GLOBALBRAIN_ADMIN_TOKEN` 后，才能使用管理员审计 API。不要把此令牌放入前端或聊天记录。

---

## 4. API 速查（网关 v8）

**GET**

| 路径 | 说明 |
|---|---|
| `/api/health` | 服务状态、API 版本、运行时间 |
| `/api/agents` | 总控、专业 Agent、已批准的可复用 Agent 与 MCP 工具池 |
| `/api/chat/status?request_id=` | 问答执行阶段（前端进度条） |
| `/api/tasks/<task_id>/execution` | 指定任务的脱敏执行记录 |
| `/api/tasks/<task_id>/causal-graph` | 指定任务已登记的因果关系、置信依据和证据来源 |
| `/api/admin/execution-events` | 管理员审计记录；需 `Authorization: Bearer <GLOBALBRAIN_ADMIN_TOKEN>`，可选 `task_id` / `limit` |
| `/api/ollama/status` | Ollama 可达性、模型是否已安装 |
| `/api/resource-domains` | 七个资源一级域与接入状态统计 |
| `/api/resource-utilization` | 619 条分类分级统计（L0～L3）、能力映射数、规划 MCP 数、已接通绑定 |
| `/api/capability-domains` | 12 个健康业务能力域及各自映射资源数 |
| `/api/planned-mcp-servers` | 映射表中的 16 个规划 MCP Server 及资源数 |
| `/api/resource-agents` | 资源自治总览（候选、提案、运行日志、监控、图谱计数） |
| `/api/world-bank-indicator?indicator=<code>` | 白名单指标的各国最新值（兼容旧路径 `/api/health-indicator`） |
| `/api/domains`、`/api/mcp/servers` | 八个业务域配置（不启动子进程） |
| `/api/tools?domain=<id>`、`/api/mcp/tools?server=<id>` | 动态发现该服务实际工具与 Schema |
| `/api/telemetry` | 当前进程的工具调用记录与统计 |

**POST**（请求体为 JSON，≤ 64 KiB）

| 路径 | 说明 |
|---|---|
| `/api/chat` | 总控 Agent 编排问答（`messages` + 可选 `request_id`；成功响应的 `task_id` 可用于读取执行记录；`stream: true` 时返回 SSE：`delta` / `reset` / `done` / `error`） |
| `/api/invoke`、`/api/mcp/call` | 手动调用白名单 MCP 工具（`<server\|domain>`, `tool`, `arguments`），响应包含新建的 `task_id` |
| `/api/resource-agents/discover` / `discover-from-gap` / `evaluate` / `build` / `approve` / `monitor` / `ingest` | 资源自治工作流（发现、评估需本地 Qwen） |
| `/api/resource-agents/agents/approve` | 批准可复用 Agent 提案（必须提供审查说明） |

`/api/telemetry` 只统计**当前网关进程**发起的调用，内存队列上限 500 条，重启后清零。独立的 `execution_tasks`、`execution_events`、`execution_evidence` 与 `causal_relationships` 表提供持久审计；自由文本参数不存原文，敏感字段和 URL 凭据会脱敏。

---

## 5. 目录结构

```
global-brain-v2/
├── index.html                  # 单页前端：对话、资源驾驶舱、资源利用、审计
├── web_gateway.py              # 本地 HTTP 网关 + Agent 编排（API v8）
├── start_dashboard.bat         # Windows 启动器（校验 API 版本并自动打开面板）
├── resource.xlsx               # 619 条资源总表（7 个工作表，原始输入）
├── resource_reflection.xlsx    # 能力映射/领域 MCP/插件契约等（代码读取「619资源能力映射」）
├── resource_registry/
│   ├── db.py                   # SQLite 连接（GLOBALBRAIN_DB 可覆盖）
│   ├── taxonomy.py             # 619 条分类分级回填 + 能力/MCP 映射入库
│   ├── lifecycle.py            # 资源自治工作流与表结构
│   ├── execution_trace.py      # 持久执行事件、脱敏、来源证据与因果关系
│   └── registry.db             # 运行库：619 资源 + 分类/能力表 + 生命周期表
├── mcp_servers/
│   ├── registry_server.py / sample_sources_server.py
│   ├── domain_server.py / domain_catalog.py
│   ├── internet_research_server.py / resource_agents_server.py
│   ├── resource_bridge_server.py  # 资源利用桥：行动建议、任务找资源、全量导出
│   ├── learned_agents_server.py   # 已批准 Agent 的 MCP 复用
│   └── README.md               # 八域工具清单
├── scripts/                    # 当前使用的离线流水线（导入/统计/审计/评估/基准）
├── tests/                      # 77 个 unittest 测试
├── agents/ connectors/         # 职责说明与连接器开发规范
├── config/
│   ├── mcp_servers.json        # 网关实际加载的 13 个服务定义（{python}/{project_root} 占位符）
│   ├── openworker_mcp.example.json  # 外部 MCP 客户端示例（需替换绝对路径）
│   ├── models.yaml / database.yaml / resources.yaml
│   └── mcp_gateway.json        # 早期示例配置，当前代码未引用
├── knowledge_base/sql/         # PostgreSQL/PostGIS 未来演进 schema
├── reports/                    # 分类、审计、接入评估与问答增益报告
└── 根目录 *.py                 # 早期 PostgreSQL 版本脚本（见下节）
```

---

## 6. 数据库与配置说明

- **SQLite 是当前唯一运行库**。所有工具、面板、自治流程都经 `resource_registry/db.py` 访问；`import_excel.py` 用 `ON CONFLICT DO UPDATE` 保证重复导入幂等。
- **PostgreSQL/PostGIS 是规划中的演进方向**：`docker-compose.yml` 启动 `postgis/postgis:16-3.4`，`knowledge_base/sql/001_init_postgres.sql` 定义 `source_registry` / `documents` / `observations` 及空间索引。启动命令：

  ```powershell
  $env:GLOBALBRAIN_DB_PASSWORD = "<your-password>"  # 必填，仓库不含密码
  docker compose up -d
  psql "postgresql://globalbrain:<password>@localhost:5432/globalbrain" -f .\knowledge_base\sql\001_init_postgres.sql
  ```

  **`docker-compose.yml` 从环境变量读取密码，仓库中不含任何密码；启动前必须设置 `GLOBALBRAIN_DB_PASSWORD`，上线时还需配置访问控制、备份与日志。** 当前 `config/database.yaml` 的 `password_env: GLOBALBRAIN_DB_PASSWORD` 才是推荐的注入方式。
- 根目录的 `audit_resource_urls.py`、`classify_resources.py`、`import_excel_to_postgres.py`、`test_mcp_client.py` 属于**早期 PostgreSQL 路线**，依赖 `psycopg2` / `pandas`（`requirements.txt` 未包含），不是当前推荐入口；当前能力请使用 `scripts/` 下的对应脚本。
- `config/mcp_gateway.json` 无代码引用，保留作历史示例；网关只读取 `config/mcp_servers.json`。

---

## 7. 测试与验证

```powershell
python -m unittest discover -s tests -v
```

103 个测试覆盖：网关健康/API 版本、Agent 路由与工具白名单、Ollama 工具调用回环、World Bank 指标白名单与错误处理、MCP 客户端调用、URL 审计进度/中断、资源接入评估一对一连接约束、生命周期审批/SSRF 防护/知识图谱证据、Agent 批量评估续跑、问答增益基准数据提取、OpenAlex/Wikipedia/DuckDuckGo/页面读取的安全边界、行情多源回退与代码归一化（美股/A股/港股/指数，腾讯优先、Yahoo 兜底、三源全失败如实报错）、股票代码注入与金融页跳转防护、能力缺口自动发现与已学 Agent 的 MCP 调用限制、资源分类分级回填与幂等性、目录/资源桥工具诊断、资源利用 API 与缺表降级、总控智能路由 prompt（直接回答优先/强制委派触发条件/工具失败降级）与专业 Agent 工具失败降级 prompt、专业 Agent 拒绝回答的确定性检测与总控知识补充降级（含有边界回答不被误判）、Ollama 上下文/思考选项（防止空 content）、SSE 流式增量转发与工具调用缓冲、BioArk 基础提示词框架六大部分及三层注入、总控经 `discover_resources_from_gap` 登记能力缺口候选等。

常用人工核验：

```powershell
python -m scripts.stats
python -m scripts.check_domain_catalog
curl http://127.0.0.1:8765/api/health
curl http://127.0.0.1:8765/api/ollama/status
```

---

## 8. 已知限制与使用注意

1. **接入完成度低**：619 条已全部分类分级，但只有 2 条映射到真实工具、61 条为 API 候选；`connector_status` 仍全部「未评估」。目录可搜索/可推荐不代表底层资源可调用。L2 条目需逐条核验官方接口、许可、认证与限额后再开发适配器，L1/L0 不应被当作事实数据源。自动分级依据原表字段推断，需人工复核（人工改过的分级不会被回填覆盖）。
2. **URL 审计只测入口可达性**，47 条请求错误与 30 条权限拦截需复查；可达不等于存在可用 API、凭据或授权。
3. **问答增益是小型机械验证**：工具成功调用不等于模型正确引用结果；Europe PMC 样例的回答未包含任何返回的 PMID/DOI。医学与公共卫生输出必须保留来源、时间、版本和人工复核。
4. **资源自治不会自动上线**：脚手架仅支持只读 REST，批准只是「可手动发布」；无自动爬取、无依赖安装、无生成代码执行。
5. **遥测范围有限**：只记录当前网关进程，重启清零，不接收其他 MCP 客户端的遥测。
6. **网关需手动重启以应用新代码**：旧进程可能停留在旧 API 版本；启动器会拒绝打开旧版面板。
7. **安全**：默认只监听回环地址；仍应避免在配置或文档中写入 API Key，生产部署前修改数据库默认口令、设置备份与访问控制。
8. **外网与模型提案不可信**：受限网络会触发数据源 403/429；自动发现的候选与自动批准的 Agent 都只基于模型证据与本地校验，仍需核验官方接口、许可和数据内容。
9. 目录不是 Git 仓库；代码与 `registry.db` 的变更请自行备份。

详细实施路线与验收口径见 `IMPLEMENTATION_PLAN.md`；领域工具细节见 `mcp_servers/README.md`；自治与连接器治理见 `agents/README.md`、`connectors/README.md`；评估结论见 `reports/resource_mcp_evaluation_summary_20261118.md`。
