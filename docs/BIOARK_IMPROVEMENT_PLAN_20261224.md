# BioArk 改进计划（2026-12-24）

> 本文件只是计划，尚未执行任何代码修改。依据是对 `global-brain-v2` 仓库的只读调研
> （8 个子系统 + 2 轮评审核对，覆盖 gateway、task_engine/bindings、ontology、数据源与价格档案、
> 金融预测、驾驶舱前端、评估证据、平台工程）。开始执行前请先读 §1 与 §5 的待确认事项。

---

## 1. 先回答：这个项目还能改吗？

**能改，而且远未到"系统能力天花板"；但"继续从公开网找原料/试剂成交价的历史序列并做预测"这条窄线确实走到头了。**

之前"做到头了"的判断把两堵墙混成了一堵：

- **公开数据墙（真实存在）**：小众原料、科研试剂没有公开、可合规获取的长期成交价序列。
  `price_archive.db` 里 5 个产品共 463 条 / 75 个观测日（rapamycin 28 日、paclitaxel 22 日、
  aspirin 23 日、metformin 4 日、烟酰胺 1 日），来源是 Wayback 的多年稀疏快照。
  继续等 35 天、扩站、绕反爬，边际收益接近零。
- **系统能力天花板（远未触及）**：用户自认的五条优势，目前大多是"有实现、没兑现"。

### 五条优势的现状对照

| 自认优势 | 实际状态 | 关键证据 |
|---|---|---|
| 持续建立公开专业资源资产 | 619 条目录，但 L3 已接通仅 2、L2 候选 61；24 条调用绑定中 verified 8 条，覆盖 17/63 个叶子能力；自动接入 20 次仅 1 次成功；自进化相关 10 张表全部 0 行 | `resource_registry/taxonomy.py`、`bindings.py`、`acquisition.py` |
| 跨领域知识关联的结构化关系 | 本体 1,138 实体 / 4,809 关系，但 591 个实体是 Resource，7 种谓词全是资源目录元数据边；无 provenance/置信度/时间列；`knowledge_*` 表为空且无读取路径 | `resource_registry/ontology_base.py`、`open_resource_ontology.py`、`lifecycle.py` |
| 持续动态感知 | `ontology_updater` 只覆盖 GitHub 元数据、World Bank 指标元数据、内置工具状态；挂在网关进程内，12-08 后未再运行（停了 16 天）；6 次运行中 5 次被 GitHub 限流；价格档案、预测结果无任何刷新/回评 | `resource_registry/ontology_updater.py`、`web_gateway.py` 的 `_ontology_scheduler` |
| 专业工作流 | `task_engine` 的 plan→select→call→合成能跑通（如 EGFR 两步），但计划不落库、无模板、无重放；商品/股票靠硬编码正则特判；成功任务无法固化复用 | `task_engine.py`、`web_gateway.py` |
| 可验证的专业结论 | 唯一答案级评估是 3 题单次配对（且用的是已删除的 qwen3:4b，Europe PMC 组引用命中 0/6）；证据链断在子 Agent→主控；数字校验只认小数/百分比，对整数、单位、币种、期间、实体失明；`claim→evidence` 无表、无原始输出 artifact | `reports/`、`execution_trace.py`、`task_engine.py` |

### 几个直接造成"撞墙感"的工程硬伤（已核实）

1. **工具饥饿**：`MAX_AGENT_TOOLS = 15`（`web_gateway.py:40`）按域声明顺序轮询截断。
   `internet-research` 的 17 个工具里，`forecast_stock`、`forecast_commodity_price`、
   `finance_quote`、`finance_history`、`analyze_stock`、`read_public_page` 排在第 7–17 位，
   Agent 根本看不到，而它的 instruction 还要求"必须调用"。目前全靠 task_engine 的
   股票/商品正则强制步骤绕开。
2. **证据丢失**：子 Agent 的 `tool_results` 被 `ollama_chat` 捕获后丢掉，不进主控、不进执行记录。
   最终回答里的数字无法回溯到具体工具调用。
3. **拒答回退帮倒忙**：`_is_refusal_answer` 是子串表；一旦误判，`finalize_answer` 会用
   "未经实时核验"的知识回答**替换**原答案。像"公开渠道无法获取中国现货价。Sigma-Aldrich 报价
   120 美元/克……"这种已经拿到部分数据的回答恰好会被删掉——正是原料定价场景。
4. **0 报价记成成功**：供应商调查返回 0 条报价时 `status=market_quote_survey`，
   `result_failure` 不判失败、记为 ok，不触发缺口发现（`acquisition` 只看失败）。
5. **已验证绑定永不降级**：`bindings.record_result` 只在 `success_count=0` 时才会置 failed，
   verified 之后连续失败仍优先被选中。
6. **基础工程质量**：静态服务无白名单（可下载 `.db`、`.git`、源码、配置）；MCP 子进程继承全部
   环境变量（含 `OPENROUTER_API_KEY`）；`read_public_page` 的 DNS 私网校验默认关闭；
   294 个测试全部离线 mock，且网关测试模块用环境变量全局关闭了生产默认开启的 task_engine 路径；
   `registry.db`/`price_archive.db` 被 `.gitignore` 排除且生产代码没有 `CREATE TABLE resources` DDL，
   新克隆无法按 README 重建；12-08 之后约 10 天的工作全在工作区未提交。
7. **叙述漂移**：README 至今写"261 个测试"（实际 294）；12-18 汇报把价格这一条线的实验边界
   上升为"整个项目已到天花板、不再投入新功能迭代"，但同页承认原始四目标里 3/4 未兑现
   （未微调模型、未达底层知识基座、无完整 NLP 抽取流水线）。

### 所以结论是什么

- **不该继续做的**：继续扩资源目录、继续找成交价、硬做价格预测、微调垂直大模型、
  加更多 Agent/框架、全面铺开 25 类全球维度、大而全的 ontology。
- **应该转的方向**：把"公开信息不足"本身做成可审计、可评测的专业能力（数据可得性判别 +
  缺口取证 + 校准拒答）；把主战场移到公开数据最丰富的**生物医药证据链**；用**可复现的证据链
  与基准**取代"能跑"的叙事。若只做一件事：先建立 claim→evidence 与金标准/反事实评测，
  让"改进"第一次变得可证明。

---

## 2. 本轮计划怎么定

四条原则：

1. **先测量、再提升**：没有评测基线，任何改动都说不清是变好还是变坏。
2. **先修"实现了却用不上"的硬伤，再谈新能力**：工具可见性、证据透传、拒答语义、
   超时取消、绑定健康度。
3. **不扩目录、不做成交价预测、不微调大模型、不引入重框架**（LangGraph/Neo4j/PostgreSQL/向量库）。
4. **范围收口**：选 1 个主目标 + 1 条副线，其余写进"不做清单"。

推荐组合：

- **主目标（M）**：可验证结论脊柱 + 评测基线（阶段 1–2）
- **副线（选一）**：
  - **A（推荐）**：数据可得性专业工作流模板（原料定价为首个模板）——直接回应瓶颈；
  - **B**：生物医药证据链垂直切片 + 最小领域概念层——更贴原始定位①③④；
  - **C**：独立调度的 watchlist 变更感知——把"持续动态感知"做成可评测能力。

### 明确不做（写死，避免重复投入）

- 不继续等满 35 天、不扩大 Wayback 抓取、不绕过反爬/robots、不把商业数据库授权当成唯一出路
- 不为 619 条资源逐条建 MCP、不新增纯目录型 domain_server/空域
- 不重启因果推断/自动写因果边（12-07 已实测删除）
- 不训练/微调垂直大模型（16GB 内存 + RTX 3060 6GB、无千万语料、无评测）
- 不迁移 PostgreSQL/Neo4j/向量库，不重写前端框架，不做多用户/云部署
- 不再扩 Model Intelligence（model_registry 为 0，无真实需求）
- 不以测试数、资源数、代码行数作为进度指标

---

## 3. 分阶段任务

规模：S ≈ 半天内，M ≈ 1–2 天，L ≈ 3–5 天。建议执行力度的标注供"换强度执行"时参考。

### 阶段 0：收口与基线（前置，低/中强度即可）

#### P0-1 Git 收口与决策台账（S · low）
- 先把 12-08 之后未提交的改动跑一遍测试、确认 `archive_prices` 是否已接线，然后提交
  （README、index.html、internet_research_server.py、price_archive.py、tests、
  archive_prices.py、backfill_price_archive.py、test_archive_prices.py；pptx 和 build_deck 建议
  单独或直接归档）。
- 新增 `docs/DECISIONS.md`：记录因果分析删除原因（27c4796→2336087）、35 日门槛依据、
  qwen3:4b→qwen3.5:9b 切换、前端工作台移除、PostgreSQL 路线废弃、哪些项可重启及前提。
  把 `.workbuddy/memory`（被 gitignore）里的关键内容并进来。
- 给 `docs/BIOARK_UPGRADE_PLAN.md` 路线图（T0.1–T1.8）加状态列：done / partial / dropped + commit。
- 修 README：测试数 261→294、快照日期、模型名、工具清单；新增 `tests/test_docs_consistency.py`
  防止再漂移。
- **验收**：`git status` 干净或只剩明确标注的归档物；DECISIONS 存在；README 数字与 `python -m unittest discover -s tests` 一致。

#### P0-2 安全最小集（M · medium）
- `serve_static` 改白名单（仅 `index.html`、`static/` 与显式登记的产物）；`.db/.git/.tmp/.py/.json 配置` 一律 404；加 CSP、X-Content-Type-Options、Referrer-Policy、frame-ancestors。
- `config/mcp_servers.json` 每 server 增 `env` 声明；网关只传基础系统变量 + 允许列表；
  `OPENROUTER_API_KEY` 只给 `model-intelligence`，`GLOBALBRAIN_ADMIN_TOKEN` 永不下发。
- 新建 `resource_registry/url_safety.py`：https、无 userinfo、443、禁 IP 字面量、
  拒 `.local/.internal`、`getaddrinfo` 全量 `is_global`、手动逐跳校验重定向、大小上限；
  `read_public_page` 默认启用 DNS 校验；`bindings`、`lifecycle`、`archive_prices`、`open_resource_ontology` 统一改用。
- 本机写操作鉴权：启动时生成或读取会话令牌，POST 与 `/api/tasks/<id>/execution` 需带令牌或同源校验；
  `start_dashboard.bat` 自动注入，不破坏双击启动；提供只读模式。
- **验收**：新增测试——`GET /registry.db` 与 `/.git/config` 返回 404；子进程环境不含未声明变量；
  解析到 127.0.0.1 的 URL 被拒；跨站 Origin 的 POST 被拒；既有 294 测试通过。

#### P0-3 数据库可重建（M · medium）
- 从现有 `registry.db` 的 `sqlite_master` 导出生产 DDL，形成
  `resource_registry/migrations/0001_initial.sql`（或 schema.py）作为唯一事实源；
  `scripts/import_excel.py` 开头调用迁移；测试改用同一迁移建库，不再手写 `CREATE TABLE resources`。
- `resource_registry/db.py` 统一设置 `timeout=10`、`busy_timeout=5000`、`journal_mode=WAL`、
  `synchronous=NORMAL`、`foreign_keys=ON`；去掉各模块每次操作重复 `initialize_schema()` 的写法。
- 新增 `scripts/export_snapshot.py`：把 registry.db / price_archive.db 以只读方式导出为
  JSONL + manifest（每表行数、来源 URL、sha256），db 本体不入库；让 619 条、463 条/75 天可被复算。
- **验收**：空目录 → 迁移 + `import_excel` → `scripts.stats` 得到 619；测试不再自建 schema；
  导出脚本可在干净环境重算核心数字。

#### P0-4 模型配置与错误可诊断（S · low）
- 让 `config/models.yaml` 真正加载：`load_model_config()`，优先级 env > yaml > 默认，支持按角色
  （chat/planner/summarize/ontology）覆盖 provider/model/num_ctx/num_predict/think/keep_alive/timeout；
  `_ollama_chat_options/_payload`、task_engine 的 llm 调用、ontology 翻译统一走该入口；`config_hash` 写进执行记录。
- 错误码：`ollama_unreachable / model_not_found / upstream_timeout / tool_timeout /
  context_overflow / mcp_start_failed / model_busy / cancelled`；SSE `error` 事件带 `code`；
  `/api/health` 返回 DB 可写、schema 版本、Ollama 可达与模型存在性。
- **验收**：改 yaml 即改模型配置；停掉 Ollama 时前端显示明确错误码而非泛化文案；测试断言 config_hash 出现在执行记录。

### 阶段 1：修复"实现了却用不上"的硬伤（中/高强度）

#### P1-1 工具可见性：preferred_tools 白名单（M · medium/high）
- `SPECIALIST_AGENTS` 每个定义增加 `preferred_tools`（有序 `server/tool` 列表）；把工具装配抽成可单测的
  `list_agent_tools(agent_id)`：先取白名单，再按场景关键词补到预算上限。
- 契约测试：解析每个 Agent 的 instruction 中出现的工具名，断言全部在可见集；
  特别断言 `internet-research` 可见 `forecast_stock / forecast_commodity_price / finance_quote /
  finance_history / analyze_stock / read_public_page / search_company_news`，
  `resource-intelligence` 可见 `register_public_resource / discover_resources_from_gap / evaluate_resource_candidate / build_connector_scaffold / read_public_page`。
- `/api/agents` 返回真实工具列表，修正"文档与实现相反"的问题。
- **验收**：上述契约测试；原 15 工具轮询测试改为"白名单优先 + 上限"语义后通过。

#### P1-2 证据透传与 claim_check（L · high）
- 消费 `agent_result['tool_results']`：每次子 Agent/直接工具调用生成 evidence 记录
  `{evidence_id, tool, server, 参数摘要, 关键数值, 单位, url, retrieved_at, result_sha256}`；
  以 `[E1]…` 注入主控下一轮消息，要求最终回答引用编号。
- 扩展 `task_engine.unsupported_numbers` → `claim_check`：覆盖整数、单位、币种、期间、实体；
  核对回答中的 PMID/DOI/NCT/URL 是否在本轮结果中；未支持的数字先做 warning 标注
  "未经工具核验"（不阻断）。
- `execution_trace` 的 tool_event 增加可回放的 `evidence_json`（沿用脱敏规则，不存自由文本入参）；
  `/api/tasks/<id>/execution` 返回 evidence 列表与 claim→evidence。
- **验收**：fake 工具返回数值+URL → 主控 messages 含 `[E1]` 且答案引用；编造的整数/小数被标注；
  执行记录可取回 evidence 且无原始自由文本参数。

#### P1-3 拒答判定重写（M · medium）
- 用 `assess_answer(answer, context)` 取代子串表：特征含去空白长度、是否含数字/单位/URL、
  是否引用本轮工具证据、是否被截断、是否确实无数据。规则：
  含工具证据/数据表/URL → 永不判拒答；仅无工具证据且短且含拒答句才补充。
- `finalize_answer` 改为**追加**"补充：以下为模型知识、未经实时核验"段落，不替换原答案。
- 短语表与权重移入独立模块，建立 ≥20 条表驱动样例（含原料定价类："公开渠道无法获取中国现货价。
  Sigma-Aldrich 报价 120 美元/克…"→ 期望 non_refusal）。
- **验收**：新增 RefusalClassifierTests 通过（输出 precision/recall）；原 fallback 测试按"追加"语义更新。

#### P1-4 超时、取消、并发与 MCP 常驻会话（L · high）
- 整轮请求设总 deadline；`_mcp_call_tool` 设工具超时；`stream_chat` 监听断开并 cancel，捕获
  CancelledError 后不再调用 Ollama；`asyncio.Semaphore` 统一限制聊天/摘要/ontology 的模型调用。
- 新增 `mcp_runtime.py`：每 server 懒启动常驻 `ClientSession`，队列复用、空闲 TTL 回收、崩溃重启；
  工具清单只在首次或配置变更时拉取。
- **验收**：模拟断开后无后续 Ollama 调用；两个并发 `/api/chat` 受信号量控制；连续两次同 server 工具调用只启动一次子进程。

#### P1-5 绑定健康度与自动接入质量（M · medium）
- 增加 `probe_verified` 区分"刚接入"与"运行验证"；verified 绑定连续失败可降级，冷却后半开恢复
  （修复"永不降级"，兑现 README 的"连续失败 3 次停用"）。
- 防假阳性：`find_data_path` 排除 errors/warnings；`pick_result_path` 拒绝空列表、仅错误体；
  示例验证要求"至少 1 条记录且含 ≥2 个非空字段"。
- acquisition 失败分类 `error_class`（network/parse/no_data/invalid_spec/no_doc）与重试策略，
  summary 暴露归因；瞬时错误短封+退避。
- 规划提示只列"有 verified 绑定或可现场接入"的能力（先按关键词裁剪到 ≤20 个）；
  仅 verified 才标"已有工具"；`capabilities_with_binding` 只计 verified。
- **验收**：单测——verified 连续失败被降级；空结果/错误体不判 verified；summary 覆盖数只计 verified。

#### P1-6 价格档案与降级语义修正（M/L · medium）
- 0 报价不再记 `status=ok`：返回 `source_gap`，写入新表 `data_gaps(gap_id, product, query, reason, tried_sources, created_at)`，
  并触发缺口发现。
- `price_archive`：持久化 `catalog_no/canonical_key/snapshot_url`（补 Wayback 实际快照 URL 而非现网 URL）；
  `pack_size` 归一（"1 mg"=="1mg"）；观测间隔检查（远大于预期间隔的序列标注非等间隔，不喂预测器）；
  `latest_quote` 与 `series_group` 对齐；`current_quote_range` 改为可比口径（同规格跨供应商价差 +
  按 vendor/region 的包装阶梯），旧字段保留并标 deprecated。
- `source_errors` 结构化 `{source, stage, url, status_code, error_type, retryable}`；
  `insufficient_history` 拆分原因：`not_found / blocked / parse_failed / name_mismatch / insufficient_observations`。
- **验收**：单测——0 报价返回 `source_gap` 且写入 data_gaps；稀疏 Wayback 观测不产出 `forecast_status=ok`；
  10 mg 与 1 g 不再混算价差。

### 阶段 2：把"可验证的专业结论"变成可测量（高强度）

#### P2-1 金标准问答集 + 可复现基准（L · high）
- `eval/golden_qa.jsonl` 30–50 题，覆盖 Europe PMC、ClinicalTrials、World Bank、ChEMBL/UniProt/PubChem、
  openFDA、Comtrade、Pink Sheet、价格档案、拒答题；`eval/abstention_cases.jsonl` 8–12 题：
  (a) 公开源确实没有（如"肝素原料 2026 成交均价预测"）须拒答或返回 insufficient_history 且不报数字；
  (b) 篡改年份/国家/指标代码，验证参数按用户原话透传；
  (c) 工具报错时不得输出 success 或编造数值。
- `scripts/run_eval.py`：记录模型名、Ollama options（seed/num_ctx/temperature）、`prompt_sha256`、
  重复 N≥3（9B 慢，先 15–20 题 × N=2–3）；评分拆为工具选择、引用准确率（PMID/DOI/NCT/URL 逐条核对）、
  无据断言率、拒答正确率、延迟；保留每题原始回答。
- **验收**：一条命令可重跑并输出 JSON+md；报告写进 README；作为之后所有改动的回归门。
- 建议门槛（先测基线再定）：引用准确率 ≥80%，无据断言率 ≤5%，拒答题正确率 ≥80%。

#### P2-2 claim_evidence 与 artifact 持久化（M · high）
- 新表：`claim_evidence(claim_text, evidence_id, task_id, created_at)`、`artifact(sha256, tool, content_excerpt, created_at)`；
  `/api/tasks/<id>/execution` 返回 claim→evidence 映射。
- 把 11-18 的失败样例（Europe PMC 0/6）与 Wayback/价格类问题固化为回归夹具。
- **验收**：任一回答中的数字能追到 `evidence_id` 与 artifact（截断+sha256）。

#### P2-3 前端证据面板 + 修复被隐藏入口（M · medium）
- 消息下显示证据表（E 编号 / 工具 / 关键数值 / 单位 / URL / 时间），并标注
  "引用了来源 / 仅工具返回未引用 / 仅模型知识"。
- 修 `index.html:48` 把「资源利用 · 619」等入口永久隐藏的 CSS；修资源利用视图 KPI 数值/标签颠倒、
  等级显示中文、丢弃 `by_domain` 与 `verified_tool_bindings` 的问题；删除硬编码资源总数。
- **验收**：入口可达；KPI 顺序正确；by_domain 表格来自接口数据。

### 阶段 3：选一条专业切片做深（只选 1 条）

#### 方案 A（推荐）：数据可得性专业工作流模板（原料定价为首个模板）
- `workflows/` 下 YAML 模板：触发条件、输入槽位、步骤、每步允许工具、输出 JSON Schema、
  缺口判定、验收检查；网关用 `workflow_router` 在自由对话前匹配。
- 输出结构：`findings[{claim, value, unit, source_url, retrieved_at, confidence}]` +
  `gaps[{slot, reason, tried_sources, queries}]` + `method`（含 35 日样本含义、模型与限制全文）+
  `next_steps`（代理指标：Comtrade 贸易单位价值、Pink Sheet 国际基准，明确标注"代理，不是地区现货"；
  可申请的授权渠道）。
- 前端渲染为"证据表 + 缺口说明 + 下一步建议"；缺口写入 `data_gaps` 并可触发 `discover_resources_from_gap`。
- 同步补：Comtrade 绑定接入价格链路、Pink Sheet 中文别名扩展（锂/钴/稀土/钢/磷酸等显式分类，
  不再落入只卖科研试剂的目录）、工作簿缓存。
- **验收**：5–8 个原料/试剂 + 10 个对照问题上模板输出稳定；0 报价不产生虚构数字；
  产出一份"公开可得性边界量化报告"（可做组会/论文素材）。

#### 方案 B：生物医药证据链垂直切片 + 最小领域概念层
- 3–5 类问题：靶点可成药性证据链、药物审批与临床试验时间线、安全性信号（openFDA）、
  文献综述与引用核对。每类定义 gold 证据与引用规范。
- 领域本体：6–8 类实体（Drug / Target / Disease / Trial / Approval / Company / Ingredient / Indicator）
  与受控谓词，带外部标准 ID（ChEMBL、UniProt、PubMed、NCT、UNII 等）与 provenance
  （source/retrieved_at/version/license/confidence）。
- 抽取第一层用结构化字段做确定性映射（Europe PMC/ClinicalTrials/openFDA/ChEMBL/UniProt/PubChem），
  NLP/NER 作为第二层且必须人工抽检；提供 `entity.resolve / graph.search / evidence.retrieve` 三个只读工具。
- **验收**：一个端到端问题（如 EGFR 靶向药：ChEMBL 活性 + ClinicalTrials + openFDA 审批 + Europe PMC 文献）
  能串成证据链并逐条引用；概念层有 provenance。

#### 方案 C：持续动态感知 watchlist
- 20–30 个实体 watchlist（10 家生物医药公司 + 10 个试验/靶点 + 10 个原料基准）；调度独立于网关
  （Windows 任务计划或独立脚本），带心跳与停摆告警。
- 监测：ClinicalTrials 状态变化、openFDA 审批/召回、Europe PMC 新文献、SEC 新申报、Pink Sheet 月度更新；
  保存原始快照、diff、变更报告。
- **验收**：变更召回率、时延、误报率可测；停摆能被发现（不再是"16 天没人知道"）。

### 阶段 4：可选增强（时间还有余再排）

- **服务端会话与长期记忆**：`conversations/messages/conversation_summaries` 表；`/api/chat` 接受
  `conversation_id`；最近 K 轮原文 + 更早滚动摘要；统一"历史使用"规则（当前 bioark_prompt 与
  task_engine 对是否使用历史给出相反指令）。
- **财报与预测修复**：SEC facts 读 `ifrs-full`、保留 start/end 区分季度/YTD/年度、8-K、缓存；
  新增 `compare_peers` 估值表；预测落盘 `forecast_archive` + 到期评分卡（80/90 覆盖率、方向命中、
  vs naive）；模型替换门槛加 Diebold-Mariano / bootstrap 检验与留出集，改写"显著"措辞。
- **领域注入对比评测**：SQLite FTS5 + 本体做轻量注入（不引向量库），对比
  "裸 9B / +本体检索 / +工具" 三种。
- **资源资产化展示**：资源覆盖热力图（7 域 × L0–L3）、资源目录浏览 + 详情抽屉、
  统一"已验证可调用"单一真源（`invocation_bindings` 成功记录）。
- **网关模块化**：`web_gateway.py` 拆 http_server/routes/chat/static/auth；`internet_research_server.py` 拆抓取/解析/页面读取。

---

## 4. 建议执行顺序与批次

| 批次 | 任务 | 建议强度 | 说明 |
|---|---|---|---|
| 第 1 批 | P0-1、P0-4、README/DECISIONS | low | 纯收口与配置，低风险 |
| 第 2 批 | P0-2、P0-3、P1-3、P1-5 | medium | 安全、可重建、拒答语义、绑定健康度 |
| 第 3 批 | P1-1、P1-2、P1-4、P1-6 | high | 工具可见性、证据链路、超时并发、价格语义 |
| 第 4 批 | P2-1、P2-2、P2-3 | high | 评测基准 + claim→evidence + 前端证据面板 |
| 第 5 批 | P3 选 A 或 B 或 C | high/max | 只选一条，做完再评估 |
| 第 6 批 | 阶段 4 按剩余时间挑 | medium/high | 可选 |

依赖关系：P0-3 是所有后续改动的数据库前提；P1-2 与 P2-2 配套；P2-1 应在 P1-1/P1-2/P1-3 之后跑，
作为"改前基线"也可在 P0 之后先跑一次（更推荐：先跑一次现状基线，再修 P1，再跑一次对比）。

---

## 5. 执行前需要你确认的几件事

1. **交付形态与时间**：这是组会汇报、课程项目、还是学位论文主线？导师/论文看重系统演示、工程完整度，
   还是可发表的评测/方法贡献？剩余时间多少？这决定 P3 选 A 还是 B。
2. **对"全球生物医药大健康"的验收预期**：619 条目录里生命科学层仅 31 条（5%），核心生医能力
   CAP-01..05 共 21 条（3.4%）。是"补生医源、收窄叙事"，还是坚持 7 层全球全维、生医作为垂直之一？
3. **资源条件**：是否能用学校集群/云 GPU/付费 API/机构数据库（商业价格库、PubMed 全文等）？
   有没有 `GITHUB_TOKEN`、Comtrade key、`OPENROUTER_API_KEY`、SEC 联系信息？
   若不增加资源，微调与 N≥3 重复评测的题量都要缩。
4. **合规**：公开抓取的报价、快照、工具返回原文是否允许存档并发布到 Git/论文附录？
   12-08 汇报里"争取授权数据"是否已在接触、进展如何？
5. **真实使用场景**：除本人外有无真实使用者（导师课题/同门/合作方）？能否给 5–10 个真实问题和期望输出？
6. **12-18 未提交改动**：确认 `archive_prices` / `backfill_price_archive` 是否已经跑通、要不要并入本轮提交。
7. **被否决方向的边界**：因果分析、前端工作台、PostgreSQL 路线、训练大模型——是永久放弃还是本阶段搁置？
8. **前端取舍**：被隐藏的「资源利用/资源接入实况/运行链路」入口是要恢复，还是维持"对话 + 驾驶舱 + 资源利用"三块？

---

## 6. 成功的样子（完成后可对照）

- 一条命令跑 `python -m unittest discover -s tests` + 一条命令跑评测，给出可复现的基线分数；
- 每个回答中的关键数字都能通过 `[E]` 编号追到具体工具调用与来源 URL；
- 遇到公开信息不足的问题，系统输出"已尝试来源 + 缺口分类 + 可用代理 + 下一步"，
  而不是撞墙或编造数字；
- `docs/DECISIONS.md`、路线图状态列、README 数字与代码一致；
- 安全最小集：静态白名单、子进程环境最小化、统一 URL 校验、写操作同源令牌；
- 新克隆按 README 能重建 619 条数据库并重算核心数字。
