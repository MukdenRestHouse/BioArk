# BioArk 本周进展组会汇报 — 设计方案

## Step 1 需求对齐
- **主题**：BioArk 资源智能体系统本周代码进展（2026-11-30 ~ 12-02）
- **目标**：向导师与同门汇报本周工程实现：从"资源目录"升级为"自主执行闭环"
- **受众**：研究生导师 + 课题组同学（学术场景）
- **页数**：15 页（含封面/目录/3 个章节页/封底）
- **风格**：学术风（科研进展汇报），学术宝蓝 + 白底
- **核心叙事**：本周新增约 1.38 万行代码，围绕"能力本体 → 缺口发现 → 自动补齐 → 证据追溯"形成闭环，配套任务引擎、量化预测、联网检索三条能力支线；全部结论来自代码与测试结果，不夸大。

## Step 2 素材（已核实）
- git 相对初始提交 0416db6：新增 13792 行、删除 735 行，24 个新增文件
- `python -m unittest discover`：248 tests，OK，12.662s
- `config/mcp_servers.json`：14 个 stdio MCP 服务；`internet_research_server.py` 16 个工具
- `GATEWAY_API_VERSION = 10`；种子文件 5 个（能力 74 / 行业 134 / 模块 49 / 内置工具 14 / HTTP 绑定 8）
- 新增模块：task_engine(628) / ontology_base(756) / ontology_updater(1031) / bindings(570) / acquisition(404) / forecasting(391) / execution_trace / model_intelligence / open_resource_ontology
-  Niemeyer 来源：`docs/BIOARK_UPGRADE_PLAN.md`（D1–D8 缺陷、P0/MVP 路线图）

## 全局视觉约定

### ① 画布与安全区
- 画布 1280×720；padding 上下 60 / 左右 60；内容区 1160×600
- 页尾条 y=670（仅内容页），封面/目录/章节页/封底无页尾

### ② 配色（学术宝蓝 + 白底）
| 槽位 | Hex | 用途 |
|---|---|---|
| 主色 | `#1E4FA8` | 顶条、编号、章节号、强调 |
| 辅色 | `#3D7BD9` / `#E8EFF8` | 描边、图表第二色、浅底横条 |
| 强调色 | `#D9534F` | 关键发现/局限（≤3%） |
| 数据黄 | `#FFC107` | 图表第二序列（≤3%） |
| 正文色 | `#1A2230` / `#4A5568` / `#8B97A8` | 主/副/辅助 |
| 底色 | `#FFFFFF` | 主背景 |
| 辅底 | `#F7F9FC` | 局部卡片底 |
| 线框 | `#D6DCE5` / `#E5E7EB` | 卡片描边、表格线 |

### ③ 字体
- 中文：思源黑体（Source Han Sans SC）；西文/数字：Arial
- 阶梯：封面主标 60 / 章节号 160 / 页主标 34 / 卡小标 24 / 正文 20 / KPI 72 / 表 16 / 脚注 14

### ④ 视觉母题
- 内容页：顶部深蓝标题条（高 72，左侧白色主标 + 右侧章节号）；标题条下 1px 贯通细线
- 页脚：左"BioArk 资源智能体系统 · 本周进展汇报"，右"NN / 15"
- 章节页：左侧巨型编号（160px 浅蓝）+ 右侧章节名与一句话概括，全篇统一版式

### ⑤ 配图清单
- 不使用 ImageGen：本汇报为工程实现，视觉载体用内联 SVG 流程图 / 架构图 / 编号矩阵，保证数据准确、无水印、无 AI 味
- L3 母版徽标：无（学术场景不加装饰性图标）

## 逐页设计

### P01 封面
- type: cover / role: hero / rhythm: peak
- layout: 白底，左侧竖向主标 + 下方副标与信息层，右侧 SVG 抽象闭环线稿（40% 面积）
- visual: L1 内联 SVG 闭环示意图；visual_role: anchor
- density: 字数约 60 / 图 1 / 留白约 45%
- anti_pattern: 禁止数据指标；禁止顶条页脚；禁止 emoji
- description: 主标"BioArk 资源智能体系统"+"本周进展汇报"，副标"从资源目录到自主执行闭环"，信息层日期 2026.12.02、汇报人、课题组

### P02 目录
- type: catalog / role: supporting / rhythm: valley
- layout: 3 行编号章节清单（01/02/03 + 中文名 + 页码），无统计块
- visual: L3 无；visual_role: none
- density: 字数约 60 / 图 0 / 留白约 35%
- anti_pattern: 禁止"3 个章节"统计块；禁止阅读顺序条；禁止页脚
- description: 01 本周工作总览 / 02 核心系统实现 / 03 验证结果与展望

### P03 本周工作总览（Hero 数据页）
- type: content / role: hero / rhythm: peak
- layout: 顶部 4 个 KPI 巨数字横排（13792 / 24 / 248 / 14），下方一条结论横幅
- visual: 大数字（72px）；visual_role: anchor
- density: 字数约 110 / 图 0 / 留白约 30%
- anti_pattern: 禁止等宽四卡都做重点（主次：13792 为锚点，其余降权）；禁止把单位放数字上方
- description: 本周新增 1.38 万行代码、24 个新模块文件、248 个单测通过、14 个 MCP 服务；结论条："本周把"资源目录"重构为可规划、可执行、可追溯的能力闭环"

### P04 章节页 01
- type: section / role: transition / rhythm: transition
- layout: 左巨型"01"（160px 浅蓝）+ 右章节名"本周工作总览"与三关键词
- visual: L1 章节编号；visual_role: anchor
- density: 字数约 30 / 图 0 / 留白约 50%
- anti_pattern: 禁止四卡预览；禁止导语段落；禁止页脚
- description: 章节 01 扉页，关键词"规模 / 结构 / 验证"

### P05 本周新增代码的结构分布
- type: content / role: supporting / rhythm: valley
- layout: 左横向条形图（各模块新增行数）+ 右三行要点
- visual: L2 Chart(条形图)；visual_role: evidence
- density: 字数约 180 / 图 1 / 留白约 20%
- anti_pattern: 禁止饼图；禁止只摆数字不给判断
- description: ontology_updater 1031、ontology_base 756、bindings 570、acquisition 404、forecasting 391、task_engine 628 行；判断："新增代码集中在能力本体与执行绑定，而非界面层——本周是架构周不是功能周"

### P06 章节页 02
- type: section / role: transition / rhythm: transition
- layout: 同 P04，编号"02"，章节名"核心系统实现"
- visual: L1 章节编号；visual_role: anchor
- density: 字数约 30 / 图 0 / 留白约 50%
- anti_pattern: 同 P04
- description: 关键词"本体 / 引擎 / 闭环"

### P07 能力本体：从资源目录到语义网络
- type: content / role: supporting / rhythm: valley
- layout: 上方信息横幅（一句论断）+ 下方左 17/16/74/134 四个数据 + 右 SVG 关系图
- visual: L2 SVG（实体-关系示意图）；visual_role: evidence
- density: 字数约 200 / 图 1 / 留白约 18%
- anti_pattern: 禁止把 17/16/74/134 做成四个同等强调卡；禁止纯文字清单
- description: 17 实体类型/16 关系/74 能力词/134 行业代码；FTS5 检索 + LIKE 回退；"可调用"状态由真实执行证据驱动，不靠模型自报

### P08 无能力的资源只能算候选：缺口发现机制
- type: content / role: supporting / rhythm: valley
- layout: 上方流程 SVG（任务→能力打分→资源映射→gap 判定）+ 下方结论条
- visual: L1 SVG 流程图；visual_role: anchor
- density: 字数约 190 / 图 1 / 留白约 20%
- anti_pattern: 禁止把流程图压成小图；禁止 emoji 节点
- description: score_capabilities 中英双语关键词打分、find_resources_for_task 输出 gap；判断："先把'没有能力'显式标出来，才谈得上自动补齐"

### P09 能力缺口自动补齐：从文档学到可调用绑定
- type: content / role: supporting / rhythm: valley
- layout: 左侧 4 步流程链（读文档→模型写 GET 规格→真实调用验证→存 verified 绑定）+ 右侧安全约束清单
- visual: L1 SVG 流程链；visual_role: anchor
- density: 字数约 220 / 图 1 / 留白约 15%
- anti_pattern: 禁止只说"自动接入"不写验证与安全边界；禁止把安全约束做成装饰
- description: 两轮纠错、域名必须在文档中、7 天失败冷却、禁私网/凭据/重定向、2MB 上限；判断："自动但不放行——没通过真实调用的绑定不会上线"

### P10 任务引擎：把模型约束在 plan/select/synthesise
- type: content / role: supporting / rhythm: valley
- layout: 横向阶段流程链（plan→resolve→call→verify→synthesise）+ 下方配额条
- visual: L1 SVG 流程图；visual_role: anchor
- density: 字数约 200 / 图 1 / 留白约 18%
- anti_pattern: 禁止五卡等宽平铺；禁止省略配额数字
- description: MAX_STEPS 4 / 每步 3 次尝试 / 每任务最多 1 次缺口接入 / 结果预算 3800 字符；验证层 unsupported_numbers 与空结果检测；判断："模型只做需要语言能力的三件事，其余交给确定性代码"

### P11 量化预测：默认随机游走，跑赢基准才替换
- type: content / role: supporting / rhythm: valley
- layout: 左侧模型清单（naive/drift/ar1/holt_damped/ma_reversion）+ 右侧回测与区间要点
- visual: L2 SVG（5 模型标签 + 80% 区间示意）；visual_role: evidence
- density: 字数约 210 / 图 1 / 留白约 18%
- anti_pattern: 禁止宣称预测准确率高；禁止把"跑赢基准"写成绝对收益
- description: 最多 250 个滚动起点、beats_naive 门槛 5% 且 ≥20 独立窗口、EWMA 波动率外推 80% 校准区间、输出 limitations；判断："宁可不给方向，也不给无证据的方向"

### P12 执行追溯：把"可审计"做成证据链
- type: content / role: supporting / rhythm: valley
- layout: 上方三类记录（工具/模型/证据）+ 下方因果置信规则条
- visual: L2 SVG（证据链示意）；visual_role: evidence
- density: 字数约 210 / 图 1 / 留白约 18%
- anti_pattern: 禁止"全链路日志"这类空话；禁止不写脱敏边界
- description: 模型只存 prompt SHA-256 与 token 数；参数/URL 脱敏；因果必须引用本任务工具返回过的 HTTPS URL，按研究设计/证据等级/复现/混杂确定性打分；判断："因果置信不是模型说了算"

### P13 章节页 03
- type: section / role: transition / rhythm: transition
- layout: 同 P04，编号"03"，章节名"验证结果与展望"
- visual: L1 章节编号；visual_role: anchor
- density: 字数约 30 / 图 0 / 留白约 50%
- anti_pattern: 同 P04
- description: 关键词"通过 / 边界 / 下一步"

### P14 验证结果与工程稳定性
- type: content / role: supporting / rhythm: valley
- layout: 左侧测试结果表（248/OK/12.662s）+ 右侧稳定性修复要点
- visual: L2 Table；visual_role: evidence
- density: 字数约 190 / 图 1 / 留白约 20%
- anti_pattern: 禁止只写"全部通过"不写口径；禁止把启动器修复写成小事
- description: 248 unittest 全通过；启动器 API 版本死锁修复并改为从源码动态读取版本；判断："工程可用性已经进入回归验证阶段"

### P15 结论、局限与下一步
- type: ending / role: hero / rhythm: peak
- layout: 左侧 3 条结论 + 右侧局限与下一步（2+2），底部署名条
- visual: L3 无；visual_role: none
- density: 字数约 240 / 图 0 / 留白约 22%
- anti_pattern: 禁止致谢条塞进内容页（本页为独立封底）；禁止"未来可期"空话
- description: 结论 3 条（闭环成立/证据驱动/工程可用）；局限（自进化仅登记候选不自动上线、预测不覆盖事件冲击）；下一步（独立执行沙箱、多源证据一致性检验）
