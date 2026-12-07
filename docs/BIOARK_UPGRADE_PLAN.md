# BioArk 深度架构诊断与升级方案

> 面向读者：项目负责人，以及后续按任务编号（T0.x / T1.x）执行的开发 Agent。
> 版本：2026-12-02，已并入三项确认决策（见第 0 节）。诊断基于 2026-12-01 的只读代码审阅，当时未改任何文件。

**一句话结论：** BioArk 现在是一个治理严谨的"资源目录 + 少量固定工具 + 本地小模型聊天编排"系统。"发现→登记→适配→调用→验证"这条链在"适配/调用"处被设计性切断，且发现环节并不真正联网。升级主线是补四样东西：能力本体、统一调用绑定、真实发现管线、计划-执行-验证状态机。

**核对范围：** 全部核心代码已读，并只读查询了 `registry.db`。`index.html` 只核对了它调用的 API，`registry_server.py` 等只看了工具签名，测试未运行。最后一条统计查询被权限模式拦截，受影响的数字已标"抽样"。

---

## 0. 已确认的三项决策

| # | 决策 | 对方案的影响 |
|---|---|---|
| 1 | **所有 LLM 环节只用本地 `qwen3.5:9b`**，全程免费，不接外部付费或云端端点 | 计划规模压到每个计划 ≤4 步，用分层规划、计划模板和 schema 约束输出弥补（5.1 节）；模型路由简化为单模型多配置（第 6 节） |
| 2 | **发现的资源全自动启用，不设人工审核**，只用存储配额兜底 | 取消 `needs_review` 状态和审批界面；策略门改为全自动（第 4 节）；新增存储配额管理器（4.1 节、T1.8） |
| 3 | **"360 行"指各行各业**，不是文件行数 | 行业基座按国民经济行业分类做全行业覆盖，每个节点只存名称和用途（第 3 节） |

---

## 1. 现状诊断

### 1.1 真实可用的能力

| 能力 | 位置 | 判定 |
|---|---|---|
| 619 条资源目录、确定性分级、12 能力域映射 | [taxonomy.py](../resource_registry/taxonomy.py)、[resource_bridge_server.py](../mcp_servers/resource_bridge_server.py) | 真实，但只是目录 |
| 文献/学术检索（Europe PMC、Crossref、OpenAlex）、ClinicalTrials、World Bank | [internet_research_server.py:671-820](../mcp_servers/internet_research_server.py#L671-L820)、`sample_sources_server.py` | 真实联网 |
| 行情三源回退、Yahoo 日线、SEC 财报、新闻、`analyze_stock` 数据汇集 | [internet_research_server.py:963-1411](../mcp_servers/internet_research_server.py#L963-L1411) | 真实，是最完整的纵向切片 |
| 总控→专业 Agent 委派、拒答检测、股票预测证据门槛 | [web_gateway.py:1288-2062](../web_gateway.py#L1288-L2062) | 真实 |
| MCP 工具调用的脱敏持久审计 | [execution_trace.py](../resource_registry/execution_trace.py) | 真实，但覆盖面窄 |
| SSRF 防护、白名单、只读约束 | 各处 `_public_https_url` | 真实且扎实，应保留 |

### 1.2 有代码但从未产生数据

数据库实测行数：

| 表 | 行数 | 含义 |
|---|---|---|
| `resource_ontology_entities` / `relations` / `open_resource_registry` | **表不存在** | 本体代码从未对真实库运行过 |
| `resource_candidates`、`connector_proposals`、`mcp_registry_entries`、`resource_agent_runs` | 0 | 资源自治流程从未走通一次 |
| `model_registry`、`model_invocation_log` | 0 | 没有登记或调用过任何模型 |
| `reusable_agents`、`source_health_checks` | 0 | 已学 Agent、监控未用过 |
| `knowledge_entities/relations/events`、`causal_relationships` | 0 | 图谱与因果为空 |
| `execution_events` | 7 | 全部是驾驶舱的 World Bank 调用，没有一条来自对话 |

PostgreSQL/PostGIS 只有建表 SQL，未接入运行链路。

### 1.3 关键缺陷（按对目标的阻断程度排序）

**D1 "自动发现"不联网。** `discover_resources_from_gap` 是让本地 Qwen 凭记忆写 URL（[capability_gap_discovery.py:124-153](../scripts/capability_gap_discovery.py#L124-L153)），只校验 URL 格式，不校验存在性。

**D2 GitHub 搜索基本不可用。** 排序是 `sort=updated`，返回的是最近有人 push 的任意仓库，而不是相关或高质量的（[internet_research_server.py:469](../mcp_servers/internet_research_server.py#L469)、[model_intelligence_server.py:207](../mcp_servers/model_intelligence_server.py#L207)）。它不取 stars、topics、README、release、archived，不带 token，每次最多 10 条。

**D3 没有通用执行层。** 唯一能执行的是 `config/mcp_servers.json` 白名单里的 stdio MCP 工具。
- 没有 HTTP、Python、CLI 的通用执行器，没有沙箱和依赖安装。
- `build_connector` 只生成一个把参数原样透传的 GET 脚手架，从不运行（[lifecycle.py:398-453](../resource_registry/lifecycle.py#L398-L453)）。
- 审批后也不启用（[lifecycle.py:582-586](../resource_registry/lifecycle.py#L582-L586)）。
- venv 里只有 `mcp/httpx/openpyxl/requests/pydantic`，没有 numpy/pandas，任何数值计算都做不了。

**D4 没有"专业模型"。** 模型调用只有本地 Ollama 和 OpenRouter `:free` 通用聊天模型（[model_intelligence_server.py:333-467](../mcp_servers/model_intelligence_server.py#L333-L467)）。没有时间序列、分子、蛋白模型的调用路径。`analyze_stock` 只汇集数据，"预测"是 9B 模型的文字叙述，没有算法、回测和误差度量。

**D5 编排是无计划的 ReAct 循环。**
- 没有任务拆解、计划状态、步骤依赖和结果校验；上限是工具 4 轮/8 次、Agent 3 轮/6 次（[web_gateway.py:35-38](../web_gateway.py#L35-L38)）。
- 9 个专业 Agent 拿到的是同一个全量工具池，约 78 个工具 schema，差别只在提示词（[web_gateway.py:1925-1932](../web_gateway.py#L1925-L1932)）。78 个 schema 塞进 16K 上下文的 9B 模型，选错工具和截断是必然的。
- 每次 Agent 运行要为 14 个服务各起一个子进程列工具（[web_gateway.py:1067-1078](../web_gateway.py#L1067-L1078)），每次工具调用再起一次并重新列工具（[web_gateway.py:898-910](../web_gateway.py#L898-L910)）。
- 进程每次重启，使 `_SEC_TICKER_INDEX` 缓存失效，每次都重新下载 SEC 全量代码表（[internet_research_server.py:367-386](../mcp_servers/internet_research_server.py#L367-L386)）。

**D6 四套互不相通的登记体系。** `resources`+`resource_taxonomy`、`resource_candidates`、`resource_ontology_*`+`open_resource_registry`、`model_registry` 各自为政。
- 能力是自由字符串，没有受控词表（[open_resource_ontology.py:365-367](../resource_registry/open_resource_ontology.py#L365-L367)）。
- 检索是 `LIKE` 或二元组打分，没有语义检索。
- 分类口径有三套：7 一级域、12 能力域、8 业务域。

**D7 Trace 不足以复现和归因。**
- 不记录模型调用（哪个模型、提示词哈希、token）、计划步骤和产物。
- 输出只存"工具返回 N 条记录"（[execution_trace.py:349-361](../resource_registry/execution_trace.py#L349-L361)）。
- 自由文本参数被整体丢弃（[execution_trace.py:312-314](../resource_registry/execution_trace.py#L312-L314)），无法重放。
- 答案里的论断和证据之间没有链接。

**D8 本体没有领域实体层。**
- 关系只有资源↔域/能力/许可这类元数据边，没有药物、原料、企业、商品、指标等实体，谈不上跨域关联。
- 因果置信规则只认 RCT、队列研究等医学研究设计（[execution_trace.py:62-73](../resource_registry/execution_trace.py#L62-L73)），经济和价格类因果无法登记。
- 核心域 G 生命科学只有 31/619 条（5%），是七个域里最薄的。

**顺手修复项：**
- `resources.source_url` 无协议头（抽样 6/6，如 `rdkit.org`）。审计脚本会补 `https://`（[audit_resource_urls.py:38-39](../scripts/audit_resource_urls.py#L38-L39)），监控不补（[lifecycle.py:762](../resource_registry/lifecycle.py#L762)），所以监控对这些行会全部报错。
- 存在复合条目，如 `GROMACS/OpenMM/LAMMPS` 一行三个工具。
- `learned_agents_server` 反向导入 `web_gateway`（[learned_agents_server.py:60](../mcp_servers/learned_agents_server.py#L60)）。
- `register_public_resource(payload_json: str)` 要小模型手写 JSON 字符串，很脆弱。
- README 自相矛盾：测试数写了 77 和 141，写"不是 Git 仓库"但实际是，服务数写了 13 和 14。

---

## 2. 目标架构

```
┌──────────────────────── 交互层（保留）────────────────────────┐
│ index.html   /api/chat（快路径，现状）   /api/tasks（新：深任务）│
└───────────────┬───────────────────────────────┬───────────────┘
        总控路由（保留）                  任务状态机 orchestrator/（新）
        直答 / 单工具                 Plan → Resolve → [Scout→Evaluate→Adapt]
                │                      → Execute → Verify → Synthesize
                └──────────────┬────────────────┘
┌──────────────────────────────▼────────────────────────────────┐
│ 能力解析器 resolver：能力需求 → Top-K 已验证绑定（确定性打分）   │
├───────────────────────────────────────────────────────────────┤
│ 统一调用层 runtime/：Binding → Executor                         │
│  mcp_tool │ http_api │ python_fn │ cli │ local_model               │
│  策略门 R0–R3 · 存储配额 · 超时 · 沙箱（venv / Docker）         │
├───────────────────────────────────────────────────────────────┤
│ 资源智能 resource_registry/（扩展现有）                         │
│  能力本体 │ 统一资源注册 │ 信号采集 │ 发现管线 │ 评估 │ 适配合成 │
├───────────────────────────────────────────────────────────────┤
│ 知识层：概念/变量/观测/因果边（新）   Trace：步骤/模型/产物/论断  │
├───────────────────────────────────────────────────────────────┤
│ 存储：SQLite（WAL + FTS5）+ 磁盘产物库 artifacts/               │
└───────────────────────────────────────────────────────────────┘
        ▲ 后台 Curator：定时收割 GitHub/HF/PyPI/bio.tools，刷新信号，降级失效资源
```

| 新增模块 | 必要性 | 技术选型 | 难度 | 收益 |
|---|---|---|---|---|
| 能力本体 | 没有它就无法判断"缺什么"，路由只能靠关键词 | JSONL 种子 + SQLite 表 | 低 | 解锁路由、缺口检测、去重 |
| Binding + Executor | 当前只能调白名单 MCP | 纯 Python，声明式 spec | 中 | 兼容 API/Python/CLI/模型，不必全包成 MCP |
| 声明式 HTTP 适配 | 生成代码不敢自动启用；声明式 spec 不是代码，可以 | JSON spec + 通用解释器 | 中 | 最大杠杆：多数目标数据源是 REST |
| 真实发现管线 | D1、D2 | GitHub REST/GraphQL、HF Hub、PyPI JSON、bio.tools、awesome 列表 | 中 | 资源库从静态变动态 |
| Python 运行环境 | D3、D4 | `python -m venv` 按环境隔离；Docker 29 已安装，供二阶段沙箱 | 中 | 真正跑预测、化学信息学 |
| 任务状态机 | D5 | 代码驱动流程，LLM 只在节点内做结构化输出 | 中高 | 9B 模型也能稳定完成多步任务 |
| 模型配置 | 同一个 9B 模型在路由、规划、抽取、综合各节点需要不同的上下文、温度和输出约束 | `config/models.yaml` 按节点配置，全部指向本地 Ollama | 低 | 零成本，9B 的规划质量可控 |
| 存储配额管理器 | 全自动启用后，磁盘是唯一的硬约束 | 纯 Python，`config/storage.yaml` | 低 | 自动安装不会撑爆磁盘 |
| Trace 扩展 | D7 | 扩展现有表 + 内容寻址产物 | 低 | 可复现、可归因 |
| 概念/变量层 | D8 | SQLite 表 | 中 | 跨域关联与因果基础 |

明确不做：不引入 LangGraph/Celery/Neo4j/向量数据库，不重写 `web_gateway.py`，不把每个资源包成 MCP。

---

## 3. Ontology 设计

三层结构，文件只存精简节点，细节进数据库。

**L1 行业/能力基座（种子文件）。** `ontology/seed/*.jsonl`，一行一个节点，只含 id、类型、名称、用途、父节点：

```json
{"id":"cap.ts.forecast","t":"Capability","n":"时间序列预测","p":"给定历史序列输出未来区间预测","up":["cap.ts"],"in":"TimeSeries","out":"Forecast"}
{"id":"ind.pharma.api","t":"Industry","n":"原料药","p":"化学原料药生产与贸易","up":["dom.G","dom.E"]}
```

"360 行"指各行各业，所以行业基座要做全行业覆盖，而不是只挑和医药相关的行业：

- **骨架用《国民经济行业分类》（GB/T 4754-2017）**：20 个门类、97 个大类全部建节点，并记录对应的 ISIC Rev.4 代码，方便对接国际数据源。节点数量以导入时的标准文本为准。
- **只在相关行业下钻**：医药制造、卫生、研究和试验发展、农业与畜牧（原料上游）、化学原料、专用设备（医疗器械）、金融等，下钻到中类或小类。其余行业停在大类。
- **每个节点只存 id、名称、一句话用途、父节点**，再用 `up` 挂到七大领域。预计行业节点 150–250 个，加上 7 域、现有 42 模块、约 250 个能力节点，种子文件总量在几百行、100 KB 以内，不会有文件过大的问题。
- 资源通过 `Resource —SERVES→ Industry` 挂到行业，可以回答"某个行业有哪些可用的数据源和工具"。

**L2 资源层。** 沿用 [open_resource_ontology.py](../resource_registry/open_resource_ontology.py) 的"实体只存类型/名称/用途 + 独立注册表存细节"，这个设计是对的，但要改三点：
- 能力改为引用 L1 的受控 id，自由文本进 `capability_alias` 待归一。
- 619 条导入为一等实体（`sync_existing_resource_catalog` 已实现一半），拆分复合条目。
- 新增实体类型 `Binding`，关系 `Resource —EXPOSES→ Binding —IMPLEMENTS→ Capability`，以及 `Resource —SERVES→ Industry`。

**L3 领域概念层（跨域关联的来源）。**
- 概念类型：`Drug, Target, Disease, Material, Commodity, Company, Indicator, Region, Policy, Event, HSCode`。
- 概念间关系：`DERIVED_FROM, PRODUCED_IN, CLASSIFIED_AS, REGULATED_BY, TREATS, TARGETS, SUPPLIES, PRICED_IN`。
- 资源到概念：`Resource —COVERS→ ConceptType`，回答"哪个数据源能提供这类实体的数据"。

跨域链示例：肝素钠（G）→ 猪小肠黏膜（D）→ 生猪价格（C/D 商品）→ 中国产区（B/F）→ HS 3001.90（E）。这条链上每个节点都能通过 `COVERS` 找到数据源。

**因果基础。** 概念实例化为 `Variable`（可观测时间序列）。`causal_edge` 连接两个变量，证据类型扩展为 `mechanism | statistical | intervention | expert`。现有医学评分规则保留，作为其中一种评分器。

---

## 4. 自主资源发现机制

六个阶段各自独立落库，状态不可跳级。全程没有人工审核环节：能自动通过的自动启用，不能的落到 `catalog_only`（只登记不调用）、`needs_key`（等环境变量）或 `rejected`。

```
discovered → profiled → evaluated → adapted → verified → active
                           ↓           ↓          ↓         ↓
                        rejected   catalog_only  failed   degraded → retired
                                    / needs_key
```

| 阶段 | 做什么 | 谁做 | 产出 |
|---|---|---|---|
| ① 发现 | 按能力需求生成查询，搜索多个目录 | 代码 + LLM 生成查询词 | `discovery_hit` |
| ② 画像 | 拉 README、topics、stars、最近 push/release、archived、SPDX 许可、PyPI 元数据、OpenAPI | 纯代码 | `resource_signal` |
| ③ 评估 | 硬规则过滤 + LLM 读 README 抽取调用方式 | 规则为主，LLM 只做抽取 | `evaluation` 含逐项证据 |
| ④ 适配 | 合成 Binding spec（不生成代码）| LLM 输出受 schema 约束的 JSON | `invocation_binding(status=draft)` |
| ⑤ 验证 | 用样例参数真实调用，校验输出 schema | 纯代码 | 通过才 `verified` |
| ⑥ 启用 | 策略门和存储配额检查通过后自动启用 | 纯代码 | `active`，进入解析器候选 |

**发现源（全部免费）：**
- GitHub Search：改为默认相关性排序，加 `stars:>50 pushed:>去年同日 archived:false` 限定和 topic 查询。配 `GITHUB_TOKEN` 后配额大幅提高，具体数值以运行时响应头为准。
- awesome 列表解析：精度最高的种子来源，如 awesome-bioinformatics、awesome-drug-discovery、awesome-quant、awesome-mcp-servers、awesome-public-datasets。
- Hugging Face Hub：按 `pipeline_tag` 过滤模型、数据集、Spaces。
- PyPI JSON API、bioconda 配方清单：判断"可安装"最直接的证据。
- bio.tools：生信工具注册表，自带功能本体标注。
- 公共 API 目录（APIs.guru、public-apis）。
- 保留现有 Zenodo、GitLab、OpenAlex。

**评估硬规则（纯代码判定，无人工环节）：**
- 需要安装或在本机运行的代码，许可证缺失或非 OSI/CC → `catalog_only`。
- archived，或 24 个月无 push → `rejected`。
- 需付费或无免费层 → `rejected`。
- 需 API Key → `needs_key`。系统无法自己申请密钥，这不是审核；检测到对应环境变量后自动继续验证和启用。
- "免费""可调用"只能由验证阶段的实际调用证明，文档不算。这延续了现有 `verified_callable` 的规则（[open_resource_ontology.py:325-329](../resource_registry/open_resource_ontology.py#L325-L329)）。

**策略门（全自动，级别只决定在哪里运行，不决定要不要人批）：**

| 级别 | 范围 | 处理 |
|---|---|---|
| R0 | 公网 HTTPS、只读 GET（含已配置密钥的接口）| 验证通过后自动启用 |
| R1 | PyPI 包装入隔离 venv | 配额检查通过后自动安装、验证、启用 |
| R2 | 克隆仓库运行、任意 CLI、本地模型权重 | 自动，但只在 Docker 沙箱内运行：非特权、只挂载工作目录、限制 CPU/内存/磁盘。沙箱在第二阶段落地，落地前 R2 资源停在 `catalog_only` |
| R3 | 有写副作用、付费、涉及患者数据 | 自动拒绝 |

R2 必须进沙箱和 R3 自动拒绝是方案保留的两条底线：没有人工审核之后，自动拉下来的陌生代码不能直接在宿主机上跑；付费资源也和"完全免费"的前提冲突。两条都由代码判定，不需要人参与。

### 4.1 存储配额

配置放在 `config/storage.yaml`，由 `runtime/storage_quota.py` 在每次安装、克隆、下载、写产物之前检查。以下是按本机 C 盘现状（499 GB，2026-12-02 剩余约 162 GB）给的默认值，都可以改：

| 项目 | 默认上限 | 超限处理 |
|---|---|---|
| BioArk 自动产生的全部数据 | 30 GB | 先清理，仍超限则拒绝新安装 |
| 磁盘剩余空间保护线 | 40 GB | 低于保护线时停止一切自动安装和下载 |
| 单个 Python 环境 | 2 GB | 安装前按包体积预估，超限则 `catalog_only` |
| 全部 Python 环境 | 10 GB | 淘汰最久未用的环境 |
| 单个克隆仓库 | 300 MB（浅克隆）| 超限放弃克隆，只保留元数据 |
| 全部克隆仓库 | 3 GB | 最久未用先删 |
| Docker 镜像（BioArk 标签）| 8 GB | 最久未用先删 |
| 非 Ollama 模型权重 | 单个 2 GB，合计 4 GB | 超限则 `catalog_only` |
| 单个产物 | 50 MB | 截断并标记 `truncated` |
| 产物库 `artifacts/` | 3 GB | 超过 30 天且未被 `claim_evidence` 引用的先删 |
| 单次 HTTP 响应 | 2 MB（即 spec 的 `max_bytes`）| 截断 |
| `discovery_hit.raw_json` | 单条 64 KB | 截断 |
| `registry.db` | 1 GB | 清理 90 天前的 `discovery_hit` 和 `resource_signal` 历史 |

规则：
- 被淘汰的环境、仓库、镜像只删文件，登记信息保留，绑定状态退回 `adapted`，下次用到时自动重装。
- 每次清理写入 `resource_state_log`，前端显示当前用量和各项上限。
- Ollama 自己的模型目录不归 BioArk 管，不计入 30 GB。

**双向联动：**
- 任务驱动：计划中某能力无已验证绑定 → 立即触发①–⑥，同一任务内可用。
- 定时驱动：Curator 按能力的 watchlist 查询增量收割（`pushed:>上次运行时间`），用条件请求（ETag）刷新已登记资源信号。
- 使用反馈：每次调用更新绑定的成功率和延迟；连续 3 次冒烟失败 → `degraded`，并沿 `ALTERNATIVE_TO` 找替代。

---

## 5. Agent 设计

不再增加"领域 Agent"。改成一条代码驱动的流水线，LLM 只在节点内产出受 schema 约束的 JSON，这样 9B 模型也跑得稳。

| 角色 | 职责 | LLM 用法 | 现有代码复用 |
|---|---|---|---|
| Router | 直答 / 单工具 / 升级为深任务 | 现状 | 保留总控提示词与拒答检测 |
| Planner | 任务 → 步骤列表，每步绑定能力 id、输入、期望输出、校验条件 | 本地 `qwen3.5:9b`，schema 约束输出，每个计划 ≤4 步 | 新 |
| Resolver | 能力 → Top-K 绑定 | 不用 LLM | 替代 `find_resources_for_task` |
| Scout / Evaluator / Integrator | 第 4 节的①–④ | 抽取与合成 | 复用 `assess_batch` 的校验框架 |
| Executor | 按绑定执行，写 Trace | 不用 LLM | 复用 `mcp_call_tool` |
| Verifier | 校验 schema、时效、数量、跨源一致性；失败则换绑定或重规划 | 规则为主 | 推广 `scenario_evidence_status` 门槛的思路 |
| Synthesizer | 只基于产物写答案，逐条挂证据 id | 领域视角提示词 | 现有 9 个专业 Agent 降级为这里的"视角配置" |
| Curator | 后台收割与维护 | 少量 | 复用 `monitor_resources` |

计划的数据结构：

```json
{"task_id":"…","steps":[
 {"id":"s1","capability":"cap.finance.price_history","inputs":{"symbol":"$ticker","period":"5y"},
  "expect":{"type":"TimeSeries","min_rows":250},"depends_on":[]},
 {"id":"s2","capability":"cap.ts.forecast","inputs":{"series":"@s1","horizon":20},
  "expect":{"type":"Forecast","has":["backtest"]},"depends_on":["s1"]}]}
```

现有"已学 Agent"机制建议改为保存验证通过的计划模板，比保存提示词加工具白名单更可复用。

### 5.1 让 9B 模型做好规划

规划只用本地 `qwen3.5:9b`，所以把规划难度从模型转移到代码：

- **每个计划 ≤4 步。** 更长的任务用两层规划：先拆成 ≤4 个阶段，执行到某个阶段时再把它展开成 ≤4 步。模型每次只面对一个小问题。
- **模板优先。** 先用 FTS 匹配已验证的计划模板，命中后模型只填参数。三个典型场景（第 8 节）各预置一个模板。
- **缩小选择面。** 规划前由代码检索出 Top-20 候选能力，只把这 20 个 id 和用途给模型，不给全量本体。
- **schema 约束输出。** 通过 Ollama 的 `format` 参数传 JSON Schema；规划节点关闭 thinking，避免思考 token 挤占上下文。
- **代码校验加一次重试。** 校验能力 id 是否存在、依赖是否成环、输入引用是否有效；不通过时带着错误信息重试一次，再失败则退回单步执行。
- **逐步重规划。** 某步失败时只重规划这一步，不重写整个计划。

代价是速度：9B 在本机约 7 token/s，一个计划约需 30–60 秒，所以深任务走异步的 `/api/tasks`，前端显示阶段进度。

---

## 6. 模型与工具路由

**工具路由（确定性）。** 对每个能力需求，在 `active` 绑定中打分：

`score = 能力匹配 × 验证新鲜度 × 历史成功率 × (1 − 成本) × 延迟系数 × 数据敏感度适配`

只把 Top-3 到 Top-5 暴露给模型做最终选择。这同时解决了 78 个工具 schema 的问题。

**模型配置（`config/models.yaml`，全部是本地 `qwen3.5:9b`）：**

| 节点 | 用途 | 配置要点 |
|---|---|---|
| route / extract | 路由、抽取、JSON 填充 | 关闭 thinking，schema 约束，短上下文 |
| plan / adapt | 规划、Binding 合成 | 关闭 thinking，schema 约束，候选集裁剪到 Top-20 |
| synthesize | 基于产物写答案 | 现有对话配置（`num_ctx=16384`，`num_predict=2048`）|
| S | 专业模型，本身就是注册资源 | 通过 Binding 调用，不经过 Ollama 聊天接口 |

不接任何外部 LLM 端点。现有的 OpenRouter `:free` 调用路径保留代码但默认关闭。`qwen3.5:4b` 速度快约十倍，但 11 月 26 日的实测显示它会编造专业事实，所以不用于任何节点。

专业模型的两种接入形态，都是 Binding 而非特例：
- `python_fn`：CPU 可跑的小模型和算法，如统计预测、RDKit、情感分类小模型。
- `local_model`：Ollama 或沙箱内的本地权重。

本机是 16 GB 内存、6 GB 显存，而且 9B 已经占用大部分显存。大型结构预测或对接类模型在本机跑不了，这类资源登记为 `catalog_only`；如果它有免费的公开查询接口（如 AlphaFold DB 的预计算结构），就按 R0 的 HTTP 绑定接入。

---

## 7. 数据库设计

继续用 SQLite，开启 WAL，用 FTS5 做全文检索（已确认本机 SQLite 3.41.2 支持）。新增表：

```sql
capability(capability_id PK, name, purpose, parent_id, input_type, output_type)
capability_alias(alias PK, capability_id, source)
resource_capability(resource_id, capability_id, confidence, evidence, PRIMARY KEY(resource_id, capability_id))

resource_signal(resource_id, fetched_at, stars, last_push, last_release, archived,
                license_spdx, downloads, open_issues, etag, PRIMARY KEY(resource_id, fetched_at))
discovery_query(query_id PK, capability_id, source, query, last_run_at, cursor)
discovery_hit(hit_id PK, query_id, task_id, url, raw_json, resource_id, created_at)
resource_state_log(resource_id, from_state, to_state, reason, actor, at)

runtime_env(env_id PK, kind, packages_lock, path, size_mb, status, created_at, last_used_at)
storage_usage(category PK, bytes, limit_bytes, measured_at)
invocation_binding(binding_id PK, resource_id, capability_id, kind, spec_json,
                   input_schema, output_schema, env_id, risk_tier, status,
                   verified_at, success_count, failure_count, p50_ms, last_error)

task_run(task_id PK, mode, user_goal_hash, plan_json, status, started_at, finished_at)
artifact(artifact_id PK /*sha256*/, task_id, kind, path, bytes, schema_json, created_at)
claim_evidence(task_id, claim_text, artifact_id, event_id)

concept(concept_id PK, type, name, purpose, external_ids_json)
concept_relation(subject_id, predicate, object_id, evidence, PRIMARY KEY(subject_id, predicate, object_id))
variable(variable_id PK, concept_id, name, unit, frequency, source_binding_id)
observation(variable_id, period, value, retrieved_at, artifact_id, PRIMARY KEY(variable_id, period))
causal_edge(edge_id PK, cause_var, effect_var, relation, evidence_type, method,
            effect_size, lag, confidence, artifact_id, task_id)
```

对现有表的改动：
- `execution_events` 增列：`step_kind`（tool/http/python/model/plan）、`binding_id`、`model_id`、`prompt_hash`、`tokens_in/out`、`input_artifact_id`、`output_artifact_id`、`plan_step_id`。
- 原始输入输出进 `artifacts/` 目录，按哈希存，仍对用户界面脱敏。这样既可重放又不破坏现有隐私设计。
- `resources` 与 `open_resource_registry` 合并为一套：以后者为准，619 条迁入，`resources` 保留为只读来源表。
- `resource_candidates` 并入状态机，对应 `discovered`。
- `connector_proposals` 的人工审批字段停用，由状态机和策略门取代。

`invocation_binding.spec_json` 示例（HTTP 类）：

```json
{"base_url":"https://rest.uniprot.org","path":"/uniprotkb/search","method":"GET",
 "params":{"query":"{query}","format":"json","size":"{limit}"},
 "auth":null,"rate_limit_per_min":30,"extract":"$.results[*]","max_bytes":2000000}
```

---

## 8. 典型任务方案

下面涉及的外部接口、许可和配额来自我的已有知识，未在本轮实测。它们正是第 4 节验证阶段要逐项确认的对象。

### 8.1 股票分析与预测（以生物医药个股为例）

| 步骤 | 能力 | 绑定 | 状态 |
|---|---|---|---|
| 识别标的 | `finance.resolve_ticker` | 现有 `search_financial_company` | 已有 |
| 行情与历史 | `finance.price_history` | 现有 `finance_history` | 已有 |
| 财报 | `finance.statements` | 现有 SEC；A 股缺口 → 发现 akshare 类 Python 库 | 部分 |
| 管线催化剂 | `biopharma.trials`、`regulatory.approvals` | 现有 ClinicalTrials；openFDA（HTTP，R0）| 部分 |
| 新闻情感 | `nlp.sentiment` | 金融情感小模型（python_fn，R1）| 缺 |
| 预测 | `ts.forecast`、`ts.volatility` | statsforecast 类统计模型、GARCH 类（R1）；时序基础模型为可选 | 缺 |
| 回测 | `ts.backtest` | 滚动起点回测，与朴素基线比较 | 缺 |

输出是带区间的情景，并附回测误差。如果模型没有跑赢朴素基线，答案里必须写明，而不是给出方向。现有的"证据不足不预测"门槛（[web_gateway.py:1532-1560](../web_gateway.py#L1532-L1560)）升级为"证据足够且回测可见才给情景"。

### 8.2 原料价格分析（以肝素钠为例）

1. `material.resolve`：名称 → CAS、HS 编码（PubChem，HTTP R0）。
2. 沿概念图展开上游：肝素钠 → 猪小肠 → 生猪。
3. `trade.flows`：联合国贸易数据（需免费密钥，`needs_key`；配置环境变量后自动启用）。用"贸易额 ÷ 数量"得到单位价值作为价格代理。
4. `commodity.prices`、`energy.prices`、`fx.rates`：世界银行商品价格、FRED 等。
5. `supply.manufacturers`：FDA 药物主文件、openFDA。
6. `stats.regression`、`stats.granger`：成本传导回归、滞后相关（python_fn，R1）。
7. 结果写入 `observation` 和 `causal_edge`，证据类型 `statistical`。

必须说明的限制：国内原料药现货报价基本在付费平台，没有免费 API。系统能给的是"海关单位价值代理 + 上游成本驱动"的分析，不是现货报价。这一点应由 Verifier 强制写进答案。

### 8.3 生物医药科研（以"评估靶点 X 的成药性与候选分子"为例）

| 能力 | 资源 | 形态 |
|---|---|---|
| `target.resolve` | UniProt REST | HTTP R0 |
| `target.disease_assoc` | Open Targets | HTTP R0 |
| `compound.bioactivity` | ChEMBL REST | HTTP R0 |
| `structure.predicted` | AlphaFold DB | HTTP R0 |
| `mol.descriptors`、`mol.admet` | RDKit 及 ADMET 预测库 | python_fn R1 |
| `genomics.variants` | Ensembl、GWAS Catalog | HTTP R0 |
| `safety.adverse_events` | openFDA | HTTP R0 |
| 文献、试验 | 现有工具 | 已有 |
| 分子对接 | Vina | R2，二阶段沙箱 |
| 结构预测 | 折叠模型 | 本机跑不了，`catalog_only`；用 AlphaFold DB 预计算结构代替 |

这个场景几乎全是无密钥 REST，最适合作为 MVP 的自动接入验收用例。

---

## 9. 开发路线图

### P0 地基修复（约 1 周，不新增能力）

| 任务 | 改动 | 验收 |
|---|---|---|
| T0.1 统一注册表 | 运行并修正 `sync_existing_resource_catalog`；URL 补协议头；拆复合条目；建 FTS5 索引 | 本体表存在且 ≥619 实体；监控对抽样 20 条不再因协议头报错 |
| T0.2 修 GitHub 搜索 | [internet_research_server.py:465-490](../mcp_servers/internet_research_server.py#L465-L490)：相关性排序、限定词、返回 stars/topics/archived，支持 `GITHUB_TOKEN` | 搜"molecular docking"前 5 条都是知名活跃仓库 |
| T0.3 工具目录缓存与裁剪 | `web_gateway.py`：启动时缓存工具清单；每个 Agent 配工具子集 | 单次 Agent 运行不再起 14 个子进程；暴露工具 ≤15 |
| T0.4 Trace 扩展 | `execution_trace.py` 增列 + `artifacts/` | 一次对话可查到模型调用记录，并能按产物重放工具调用 |
| T0.5 文档对齐 | README 修正矛盾数字 | — |

### MVP（约 3–4 周）

| 任务 | 新增/修改 | 依赖 | 验收 |
|---|---|---|---|
| T1.1 行业与能力本体种子 | `ontology/seed/*.jsonl`、`resource_registry/capabilities.py` | T0.1 | GB/T 4754 的全部门类和大类都有节点并挂到七大领域；619 条中 ≥80% 映射到受控能力；种子文件合计 <100 KB |
| T1.2 Binding + HTTP/MCP 执行器 | `runtime/{bindings,http_executor,mcp_executor,policy}.py` | T0.4 | 现有 MCP 工具全部以 Binding 形式可调；HTTP spec 可执行 |
| T1.3 发现与画像 | `resource_registry/{discovery,signals}.py`；重写 `discover_from_gap` 为真实搜索 | T0.2 | 给定能力，返回带信号的候选，无编造 URL |
| T1.4 评估与自动适配 | `resource_registry/{evaluation,adapter_synth}.py`；移除人工审批路径 | T1.2、T1.3 | 8.3 表中 6 个 REST 源从零到 `active` 无人工介入 |
| T1.5 Python 运行环境 | `runtime/python_executor.py`；预置两个环境（数值预测、化学信息学），其余按需自动创建 | T1.2、T1.8 | 在隔离 venv 中跑通预测和分子描述符；自动安装一个未预置的 PyPI 包并启用 |
| T1.6 任务状态机 | `orchestrator/{planner,resolver,runner,verifier}.py`；`/api/tasks` 接口；总控加一个"升级为深任务"的工具；实现 5.1 节的规划约束 | T1.1–T1.5、T1.7 | 三个场景各一个端到端用例通过，Trace 完整 |
| T1.7 模型节点配置 | `orchestrator/model_router.py`、`config/models.yaml` | — | 各节点全部走本地 `qwen3.5:9b`；20 个样例任务的规划输出全部通过 schema 校验 |
| T1.8 存储配额管理器 | `runtime/storage_quota.py`、`config/storage.yaml`、`storage_usage` 表 | T1.2 | 把总上限临时调到 1 GB 做测试：超限时自动淘汰最久未用的环境，仍超限则拒绝安装，任务不因此中断 |

**MVP 总验收：** 向系统提一个注册表里没有对应工具的科研问题，它在一次任务内完成发现、登记、适配、验证、调用，并给出每个结论可追到产物的答案。全程只用本地 `qwen3.5:9b`，没有人工操作，存储用量在配额内。

### 第二阶段

- Docker 沙箱执行任意 Python/CLI，R2 资源随之自动启用。
- Curator 定时收割与降级。
- 语义检索（Ollama 嵌入 + sqlite 向量扩展）。
- 概念/变量/观测层落地与三个场景的数据沉淀。
- 免费公开推理接口的专业模型接入（只接无需付费的）。
- 计划模板复用。
- 前端的存储用量、资源状态与 Trace 视图。

### 长期研究方向

- 基于变量图的因果发现与反事实分析。
- 同一能力下多工具的自动基准评测。
- 自动生成并发布 MCP 服务。
- 迁移到 PostgreSQL 和图存储。
- 带评测集的 Agent 自我改进。

















Ark 现在依靠“规划 → 找工具 → 调用 → 校验 → 汇总”解决复杂问题。

## 这一轮实际改了什么

**1. 通用任务引擎（`task_engine.py`，新增）**

- 每个问题先由本地 `qwen3.5:9b` 规划：直接回答，或最多 4 步，每步只填一个受控能力 id；系统会把“当前已有工具”的能力标出来给模型看。
- 模型只在代码给出的候选绑定里选一个并填参数，不能凭空发明接口；参数按名称从前一步结果继承，目标 ID 歧义时自动换备选值重试，缺必填参数时提示示例值。
- 调用结果做错误/空值检查后进入下一步；汇总只允许用工具返回的数字，自动附工具与来源，答案里出现工具数据之外的小数或百分比会附 warning。
- 规划的步骤全部失败或引擎异常时，回退到原来的主 Agent 链路，不会整轮报错。

**2. 调用绑定（`resource_registry/bindings.py` + `ontology/seed/`）**

- `mcp_tool`（14 个内置工具）与声明式 `http_get`（只读 GET：地址、路径、查询参数、结果路径）。8 个 HTTP 绑定已用真实请求验证：UniProt、ChEMBL 靶点/活性、PubChem、openFDA 不良事件/审批、Ensembl、UN Comtrade。
- 只允许公网 https，禁止 IP、凭据、非 443 端口、`..`；不安装、不执行任何生成的代码。
- 只有真实调用成功才标 `verified`；自动生成的绑定连续失败 3 次停用。新库里的种子绑定先是 `draft`，首次真实调用后才转 `verified`。

**3. 缺工具自动接入（`resource_registry/acquisition.py`，新增）**

- 能力没有可用工具时：读已登记资源的官方文档 + 模型提议的 API 文档页，由 9B 写 `http_get` 规格 → 结构校验 → 接口主机必须出现在文档中 → 用示例参数真实调用并返回非空 JSON → 才登记。失败来源 7 天内不再重试，每个任务最多接入 1 次。

**4. 本体、自动更新与驾驶舱（`ontology_base.py`、`ontology_updater.py`）**

- 行业本体来自 GB/T 4754-2017（20 门类、97 大类，共 134 节点）、74 个能力、42 个模块；资源按确定性规则挂到能力/行业。
- 每日刷新 GitHub 信号、按质量规则发现新资源、从世界银行发现驾驶舱指标；有数据库 1024 MB、磁盘剩余 40 GB、累计 5000 条等硬上限。
- 驾驶舱图层和指标改由 `/api/cockpit-config` 下发，新指标自动出现并带“新”标记。

**5. 清理与文档**

- 删除了旧的 `stock_forecast_flow.py` 和网关里的 `_stock_forecast_chat`，股票预测成为绑定表里的普通工具。
- README 第 2.9 节改写为通用引擎说明，版本号统一到 API v10、测试数 248；`start_dashboard.bat` 的版本检查同步为 v10。

## 验证结果

- `python -m unittest discover -s tests -q`：**248 个测试全部通过**（8.9 秒）。
- 网关冒烟（8798 端口、副本库）：`/api/health` 返回 `api_version: 10`；`/api/ontology/status` 含 `overview/update/bindings`；`/api/ontology/search?task=肝素价格` 正确命中“大宗商品与原料价格”能力；`/api/cockpit-config` 正常下发图层指标。验证后已停止进程。
- 此前的真实问答验证：EGFR 问题自动走 ChEMBL 靶点→活性两步并给出 IC50；股价问题由规划器选中 `forecast_stock`；“什么是 mRNA 疫苗”直接回答不调工具。

## 仍然存在的真实局限

- **自动接入成功率不高**：9B 写出的规格结构通常正确、语义常错，验证能拦住错误，但补不上缺口。实测 IMF 文档 403、FAO 重定向过多，所以肝素这类大宗商品价格能力目前仍是缺口——答案会明确写“缺少可调用工具”，不编数。

- **Comtrade 需要 hs_code**，模型不会凭空给出，贸易类问题往往停在参数缺失。

- **GitHub 未配 token 时每小时仅 60 次**（同 IP 共享），建议设置 `GITHUB_TOKEN`，否则信号刷新会经常被限流。

  
