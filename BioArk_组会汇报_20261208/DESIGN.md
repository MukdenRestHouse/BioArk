# BioArk 近期进展与价格预测数据困境 · 组会汇报

## 一、需求对齐

| 维度 | 结论 |
| :-- | :-- |
| 主题 | 最近几天（12/1–12/8）系统改进 + 原料/试剂价格预测的数据可得性困难 |
| 目标 | 向导师与同门汇报：系统已从"能调用工具"升级为"有边界的能力闭环"；价格预测受限于公开数据，采取如实降级而非编造 |
| 受众 | 导师、同门（组会） |
| 场合 | 研究生组会，学术风 |
| 页数 | 8 页（封面 / 目录 / 改进总览 / 能力闭环 / 界面工程 / 价格困难 / 三级应对 / 结论） |
| 核心叙事 | 改进把可用性做实 → 但原料价格预测卡在"公开数据只有目录快照、没有历史序列" → 用三级策略和价格档案给出有边界的答案 → 下一步是观测累积与外部数据授权 |

## 二、全局视觉约定

### ① 画布与安全区
- 画布 1280×720，padding 左右 60、上下 60，内容区 1160×600（y 60–660）
- 四区：页眉 y 60–150（A3 顶条 + 主标 34–38px）、正文 y 165–650、页脚 y 670–700
- 内容页顶条：主色 `#1E4FA8` 8px 实色 + 低透明细线；封面/结束页可全出血

### ② 配色（学术蓝，全篇锁定）
- 主色 `#1E4FA8`；深色 `#0E3F8C`；中色 `#3D7BD9`
- 浅色 `#E8EFF8` / `#F0F5FC`；底色 `#FFFFFF` / `#F7F9FC`
- 正文 `#1A2230`、副文 `#4A5568`、辅助 `#8B97A8`；线框 `#D6DCE5`
- 警示 `#D9534F`（仅用于"数据缺口/不可合规"标记，单页 ≤3%）；数据黄 `#FFC107`（≤3%）

### ③ 字体
- 中文思源黑（Source Han Sans）；西文 Arial
- 封面主标 62px；页面主标 36px；卡内小标 25px；正文 22px；巨数 80px；注解 15px

### ④ 视觉母题
- 页眉主色顶条 + 标题下 1px 贯通细线（只落主标题一处）
- 页脚左"BioArk · 组会汇报"灰字 + 右页码主色
- 卡片统一 1px 淡描边 + 8px 圆角，浅底 `#F7F9FC`

### ⑤ 配图清单
- 全篇不用位图：数据图表用 Chart/SVG，关系图用 SVG/Box 流程节点，L1 视觉类型统一为"证据型流程/结构图"
- 不生成图片文件，assets/ 留空

## 三、逐页设计

### P1 封面（cover / hero / peak）
- 全出血浅底 + 左侧主色竖条；中文主标"BioArk 近期进展与价格预测的数据困境"，英文副标 "From Tool Invocation to Bounded Capability Closure"
- 底部信息条：课题组 / 汇报人 / 2026-12-08
- anti_pattern：禁金色装饰、禁人物照、禁大段正文

### P2 目录（catalog / supporting / valley）
- 四条目编号块：01 近期改进总览 / 02 能力闭环如何形成 / 03 原料价格预测的困难 / 04 已落地的应对与下一步
- 每条附一句摘要（总计 ≥30 字）
- anti_pattern：禁圆球编号、禁英文比中文醒目

### P3 近期改进总览（content / hero / peak）
- 版式：左侧巨型数字三联（12/1–12/8 新增约 2086 行、284 项测试通过、API v21），右侧 4 条能力清单
- 数据锚点：1207 提交 41 文件变更、+2086/-954 行；测试 261→284；价格档案 22 条观测
- 结论条：这几天的工作把"能用"变成"有边界、可核验"
- anti_pattern：禁等宽卡片横排；禁把核心数字塞进卡片角落

### P4 能力闭环如何形成（content / supporting / valley）
- 版式：F1 流程链 5 步（规划 → 找工具 → 调用 → 校验 → 汇总）+ 下方两个支撑说明卡（调用绑定 15 个内置工具 + 8 个已验证 HTTP 绑定；缺工具自动接入需文档校验+真实调用）
- 数据锚点：最多 4 步规划；未匹配主体不编造；自动接入失败来源 7 天内不再重试
- anti_pattern：禁用大段文字代替流程节点；禁把校验环节省略

### P5 检索与呈现的改进（content / supporting / valley）
- 版式：2×2 关键词矩阵（文献三源 Europe PMC/Crossref/OpenAlex；公开页面读取；Markdown 渲染；启动器自愈 + 解释器自检）
- 每格：编号 + 标题 + 一句具体说明；底部结论条
- anti_pattern：禁四张等宽大卡堆砌；禁只列工具名不说解决什么问题

### P6 原料价格预测的困难（content / hero / peak）
- 版式：S8 冰山 —— 水面上"看到的：供应商页面给规格与询价入口"，水面下三层根因
- 水下三层：① 公开目录只有科研包装标价，无批量成交价 ② 历史价格沉淀在商业数据库，无可合规抓取的公开序列 ③ 反爬与站点差异（TargetMol CN 412、阿拉丁 WAF、麦克林签名、APExBIO robots）
- 右侧警示卡：世界银行 Pink Sheet 只有国际月度基准，不等于地区现货/采购价
- 结论条：没有公开历史序列，就不能统计预测——系统选择"如实说明缺口"而不是编趋势
- anti_pattern：禁把困难写成抽象"数据不足"；禁给出虚构价格数字

### P7 已落地的三级应对（content / supporting / valley）
- 版式：S1 分层三级（基准价 → 目录快照 → 本地档案累积）+ 右侧规则卡
- 三级：① 大宗商品走世界银行 Pink Sheet，带滚动回测，明确"国际名义美元基准" ② 非大宗试剂走 TargetMol 中美站 + MedChemExpress 全球站公开目录价，按币种/包装归一化 ③ 每次报价写入价格档案，累计 35 个观测日才出区间预测，不足返回 insufficient_history
- 数据锚点：当前档案 22 条观测（未达 35 日门槛）；来源失败如实进 source_errors
- anti_pattern：禁把"目录快照"说成"预测"；禁省略 35 日门槛

### P8 结论与下一步（ending / hero / peak）
- 版式：左结论（3 条），右下一步（3 条）
- 结论：能力闭环已成型、价格预测有明确数据边界、无公开源时如实降级
- 下一步：持续累积同产品观测；争取机构数据授权或合作数据源；保留基准价与采购价区分，不把目录价当成交价
- anti_pattern：禁空洞致谢；禁提出无法验证的承诺

## 四、事实来源（讲稿依据，均来自代码实测）
- `git show --stat 794adc7`：41 文件、+2086/-954 行
- `.venv/Scripts/python.exe -m unittest discover -s tests -q`：Ran 284 tests，OK（15.619s）
- `curl /api/health`：api_version 21，uses_project_venv true
- `resource_registry/price_archive.py`：MIN_FORECAST_OBSERVATIONS = 35，forecast_series 需 24 训练点 + horizon + 8 滚动窗
- `resource_registry/price_archive.db`：当前 22 条 price_observations
- `mcp_servers/internet_research_server.py:_supplier_price_survey`：TargetMol 中美站 + MedChemExpress；limitations 明确"不代表批量成交价/税费/运费/到岸价"
- `forecast_commodity_price`：世界银行 Pink Sheet，scope 注明"Monthly international reference prices in nominal US dollars... not a country-specific spot quote"
- README 未提交段落：TargetMol CN 412 / 阿拉丁 WAF / 麦克林签名 / APExBIO robots 不绕过，失败列入 source_errors

---

# 2026-12-18 更新版 · 12/03–12/18 进展与终局判断

> 生成方式：`build_deck_1218.py`（python-pptx，1280×720，沿用本文档配色与字体约定）
> 产物：`BioArk近期进展汇报_20261218.pptx`（6 页；旧 8 页 `BioArk近期进展汇报.pptx` 保留不动）

精简原则：去掉目录页、能力闭环流程图、检索/呈现工程细节与三级应对独立页，把有效信息并入 6 页。

| 页 | 主题 | 关键内容 |
| :-- | :-- | :-- |
| 1 | 封面 | 12/03–12/18：公开信息边界内的最后一项改进；档案 22 条/1 天 → 463 条/75 天，294 测试 |
| 2 | 12/03–12/18 进展总览 | 时间线 5 条：12/05 Markdown、12/07 因果试后移除（-662 行）、12/07 任务引擎+价格档案（+2086/-954）、12/08 MCE 目录价+滚动修复、12/18 Wayback 回填；KPI：294 测试 / API v21 / 463 条观测 |
| 3 | 今天的改动：Wayback 回填 | 4 步流程 + 实测：Rapamycin 38→28 日/269 条、Aspirin 25→23 日/77 条、Paclitaxel 30→22 日/85 条；全部 insufficient_history |
| 4 | 难以解决的问题（硬伤） | 目录价≠成交价 / 无公开历史序列 / 反爬不绕过 / 公开存档也稀疏；右卡"为什么说已经到顶" |
| 5 | 对照最初四条要求 | ①全球信息+子智能体 ②垂直大模型+自主进化（未微调） ③ontology ④NLP 提取：已做 / 结论 |
| 6 | 结论：已到天花板 | 增量已收口、公开信息能拿的都拿了、公开渠道内无提升空间；继续只能换数据源 |

事实来源（2026-12-18 实测）：
- 全量单测 294 项通过（新增 `tests/test_archive_prices.py` 10 项）；`web_gateway.py` `GATEWAY_API_VERSION = 21`
- `resource_registry/price_archive.db`：463 条观测 / 75 个观测日；rapamycin 269/28、aspirin 77/23、paclitaxel 85/22、metformin 28/4、烟酰胺 4/1
- Wayback CDX 可用快照日：rapamycin 38、paclitaxel 30、resveratrol 28、aspirin 25、metformin 11；bacteriostatic water 0
- `scripts/backfill_price_archive.py` 实测回填输出（errors 如实记录，不补数）
