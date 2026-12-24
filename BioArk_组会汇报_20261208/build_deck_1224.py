"""Generate the 2026-12-24 BioArk improvement deck.

Run from this folder:
    PYTHONPATH=../.tmp/pylibs ../.venv/Scripts/python.exe build_deck_1224.py
"""

from __future__ import annotations

from pathlib import Path

import build_deck_1218 as base
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.util import Emu

E = base.E
rgb = base.rgb
add_text = base.add_text
add_rect = base.add_rect
add_circle = base.add_circle
add_header = base.add_header
add_bottom_bar = base.add_bottom_bar
new_slide = base.new_slide
FONT = base.FONT
PRIMARY, DARK, MID, LIGHT, PALE, BG, INK, SUB, MUTED, LINE, WARN, YELLOW, WHITE = (
    base.PRIMARY, base.DARK, base.MID, base.LIGHT, base.PALE, base.BG, base.INK,
    base.SUB, base.MUTED, base.LINE, base.WARN, base.YELLOW, base.WHITE,
)
GREEN = "1F8A4C"
GREEN_BG = "E6F4EA"
AMBER_BG = "FFF4D6"


def add_footer(slide, page: str, total: str = "08") -> None:
    add_text(slide, 60, 674, 400, 22, "BioArk · 组会汇报", size=15, color=SUB)
    add_text(slide, 1010, 674, 210, 22, f"{page} / {total}", size=15, color=PRIMARY, align=PP_ALIGN.RIGHT)


def card(slide, x, y, w, h, title, body, *, accent=PRIMARY, fill=BG, title_size=20, body_size=15):
    add_rect(slide, x, y, w, h, fill=fill, line=LINE, radius=0.06)
    add_rect(slide, x, y, 5, h, fill=accent, shape=MSO_SHAPE.RECTANGLE)
    add_text(slide, x + 20, y + 12, w - 36, 30, title, size=title_size, color=DARK, bold=True)
    add_text(slide, x + 20, y + 44, w - 36, h - 54, body, size=body_size, color=INK, line_spacing=1.35)


def slide_cover(prs: Presentation) -> None:
    slide = new_slide(prs, BG)
    add_rect(slide, 0, 0, 12, 720, fill=PRIMARY, shape=MSO_SHAPE.RECTANGLE)
    add_rect(slide, 940, 0, 340, 720, fill=LIGHT, shape=MSO_SHAPE.RECTANGLE)
    add_circle(slide, 1006, 92, 264, "D9E5F5")
    add_circle(slide, 1058, 144, 160, WHITE)
    add_rect(slide, 86, 96, 96, 6, fill=PRIMARY, shape=MSO_SHAPE.RECTANGLE)
    add_text(slide, 86, 124, 800, 28, "GROUP MEETING · BIOARK SYSTEM", size=18, color=MID, bold=True)
    add_text(slide, 86, 166, 820, 140, "BioArk 系统改进落地", size=54, color=DARK, bold=True, line_spacing=1.15)
    add_text(slide, 86, 302, 820, 40, "按 12/24 改进计划完成 P0–P3 代码、评测与文档", size=25, color=SUB)
    add_rect(slide, 86, 372, 820, 1, fill=LINE, shape=MSO_SHAPE.RECTANGLE)
    add_rect(slide, 86, 404, 820, 142, fill=WHITE, line=LINE, radius=0.05)
    add_rect(slide, 86, 404, 5, 142, fill=PRIMARY, shape=MSO_SHAPE.RECTANGLE)
    add_text(
        slide, 110, 418, 780, 116,
        "本期按改进计划落地 17 项改动：工具可见性、证据透传与 [E] 编号、拒答判定重写、"
        "绑定健康度降级、价格语义修正、数据缺口表、静态白名单与同源校验、MCP 环境白名单、"
        "数据库迁移与快照导出、金标准评测集与运行脚本、claim→evidence 持久化、前端入口与 KPI 修复、"
        "数据可得性工作流模板。测试 294 → 315，全部通过。",
        size=17, color=INK, line_spacing=1.42,
    )
    add_text(slide, 86, 664, 500, 26, "课题组组会汇报　|　汇报人：研究生", size=16, color=SUB)
    add_text(slide, 606, 664, 300, 26, "2026-12-24", size=16, color=SUB, align=PP_ALIGN.RIGHT)


def slide_overview(prs: Presentation) -> None:
    slide = new_slide(prs)
    add_header(slide, "01　改进总览：从「能跑」到「可验证」", "围绕改进计划的四条主线，全部改动已进入代码库并通过测试")
    cards = [
        ("P0 工程收口与安全", "· 静态服务白名单 + 安全响应头\n· POST 同源校验\n· MCP 子进程环境白名单\n· models.yaml 真正加载\n· 迁移 0001_initial.sql + WAL\n· export_snapshot 快照导出\n· DECISIONS.md 决策台账", PRIMARY),
        ("P1 修复「实现了却用不上」", "· preferred_tools 白名单优先\n· 子 Agent 证据透传 [E1]\n· assess_answer 重写拒答判定\n· 补充答案改为追加而非替换\n· verified 绑定连续 3 次失败降级\n· 0 报价记 source_gap + data_gaps\n· 包装规格归一与同规格价差", MID),
        ("P2 可验证结论与评测", "· golden_qa 20 题 + 拒答 8 题\n· scripts/run_eval.py 可重跑\n· claim_check 数字/PMID/DOI/NCT/URL\n· claim_evidence 与 artifact 表\n· 执行详情返回 evidence/claims\n· 前端入口恢复、KPI/等级/by_domain 修复", "7C3AED"),
        ("P3 数据可得性工作流", "· workflows/data_availability_pricing.yaml\n· workflow_templates 加载与关键词匹配\n· 输出 findings / gaps / method / next_steps\n· 0 报价不产生虚构数字\n· 缺口可写入 data_gaps 并触发发现", GREEN),
    ]
    positions = [(60, 168), (650, 168), (60, 418), (650, 418)]
    for (title, body, accent), (x, y) in zip(cards, positions):
        card(slide, x, y, 570, 226, title, body, accent=accent, body_size=14.5)
    add_footer(slide, "02")


def slide_security(prs: Presentation) -> None:
    slide = new_slide(prs)
    add_header(slide, "02　P0：安全最小集与数据库可重建", "新克隆可按 README 重建 619 条数据库；浏览器请求与子进程权限收窄")
    items = [
        ("静态服务白名单", "仅允许 index.html、static/ 与 reports/resource_audit_data.js；\nGET /registry.db、/.git/config、/config/models.yaml 均返回 404。", "web_gateway.py:3416"),
        ("同源 POST 校验", "Host 必须为 127.0.0.1 / localhost / [::1]；Origin 存在时必须与 Host 一致，\n跨站请求返回 403。", "web_gateway.py:3195"),
        ("MCP 环境白名单", "子进程只继承基础系统变量 + 每 server 声明的密钥；\nOPENROUTER_API_KEY 仅给 model-intelligence，管理令牌永不下发。", "web_gateway.py:966"),
        ("模型配置加载", "config/models.yaml 成为默认配置源，环境变量优先；\n模型名/num_ctx/num_predict/think/keep_alive 统一入口。", "web_gateway.py:508"),
        ("迁移与 WAL", "resource_registry/migrations/0001_initial.sql 导出 52 个对象；\nconnect() 统一 WAL、busy_timeout、foreign_keys；import_excel 先迁移。", "resource_registry/db.py"),
        ("快照与台账", "scripts/export_snapshot.py 输出 JSONL + manifest（行数/sha256）；\nDECISIONS.md 记录 10 条决策及可重启前提；README 数字同步。", "scripts/export_snapshot.py"),
    ]
    for index, (title, body, ref) in enumerate(items):
        col, row = index % 2, index // 2
        x = 60 + col * 590
        y = 160 + row * 164
        card(slide, x, y, 570, 152, title, body, accent=PRIMARY, body_size=14.5)
        add_text(slide, x + 20, y + 124, 530, 20, ref, size=12, color=MUTED)
    add_footer(slide, "03")


def slide_p1(prs: Presentation) -> None:
    slide = new_slide(prs)
    add_header(slide, "03　P1：工具可见性、证据链与拒答语义", "修掉「工具看不到、证据被丢掉、有效答案被误删」三处硬伤")
    rows = [
        ("工具饥饿", "旧：MAX_AGENT_TOOLS=15 按域顺序轮询，internet-research 的\nforecast_stock / finance_quote 排在第 7–17 位，Agent 根本看不到。",
         "新：AGENT_PREFERRED_TOOLS 白名单优先，再轮询补足；\n_select_agent_tools 可单测，19 个工具中首选全部可见。"),
        ("证据丢失", "旧：子 Agent 的 tool_results 被丢弃，最终数字无法回溯。",
         "新：_evidence_records 生成 E1…E8 摘要注入主控消息，\n结果附带 evidence 与 evidence_rule，回答要求标注 [E1]。"),
        ("拒答误判", "旧：子串表命中即判拒答，finalize_answer 用模型知识\n替换原答案，删掉了「公开渠道无法获取…120 美元/克」。",
         "新：assess_answer 综合工具证据/URL/数字/长度/截断；\n含数据的回答判 partial_data；补充段落改为追加不替换。"),
    ]
    for index, (title, old, new) in enumerate(rows):
        y = 162 + index * 166
        add_rect(slide, 60, y, 1160, 152, fill=BG, line=LINE, radius=0.05)
        add_text(slide, 78, y + 14, 140, 30, title, size=21, color=DARK, bold=True)
        add_text(slide, 78, y + 56, 520, 82, old, size=14, color=SUB, line_spacing=1.35)
        add_rect(slide, 622, y + 22, 2, 108, fill=LINE, shape=MSO_SHAPE.RECTANGLE)
        add_text(slide, 648, y + 56, 550, 82, new, size=14, color=INK, line_spacing=1.35)
    add_bottom_bar(slide, "结果：工具可见性有契约测试；回答数字可追到 E 编号；含部分数据的回答不再被误删。", y=630, height=38, size=16)
    add_footer(slide, "04")


def slide_p1b(prs: Presentation) -> None:
    slide = new_slide(prs)
    add_header(slide, "04　P1：绑定健康度、数据缺口与价格口径", "让失败可见、让缺口可查、让价格可比")
    cards = [
        ("绑定健康度降级", "invocation_bindings 新增 consecutive_failures。\nverified/synthesized 绑定连续失败 3 次自动置 failed；\n任意一次成功清零。修复「验证过就永不降级」。", PRIMARY),
        ("接入结果防假阳性", "find_data_path 跳过 errors / *_errors / error* 键，\n避免把错误体当成数据；空列表与仅错误体不判成功。", MID),
        ("0 报价记 source_gap", "供应商调查 0 条报价不再记 status=ok：\n返回 source_gap，写入 data_gaps（产品/原因/已试来源/查询），\n响应含 gap 与 gap_id，可触发缺口发现。", "7C3AED"),
        ("价格口径可比", "normalize_pack 归一包装（1mg → 1 mg）；\nquote_range 在币种汇总内新增 by_pack：同规格跨供应商\n每 mg 区间、价差比，旧字段保留兼容。", GREEN),
    ]
    positions = [(60, 168), (650, 168), (60, 390), (650, 390)]
    for (title, body, accent), (x, y) in zip(cards, positions):
        card(slide, x, y, 570, 200, title, body, accent=accent, body_size=14.5)
    add_bottom_bar(slide, "对应测试：verified 连续失败降级、错误键跳过、data_gaps 记录与汇总、pack 归一与 by_pack 价差。", y=622, height=42, size=16)
    add_footer(slide, "05")


def slide_p2(prs: Presentation) -> None:
    slide = new_slide(prs)
    add_header(slide, "05　P2：金标准评测与 claim→evidence 持久化", "把「改进」第一次变成可测量、可复现的结果")
    left_x, right_x = 60, 650
    add_rect(slide, left_x, 164, 570, 440, fill=BG, line=LINE, radius=0.05)
    add_text(slide, left_x + 20, 180, 530, 32, "评测集与运行脚本", size=22, color=DARK, bold=True)
    add_text(
        slide, left_x + 20, 224, 530, 350,
        "· eval/golden_qa.jsonl：20 题，覆盖 Europe PMC、\n"
        "  ClinicalTrials、World Bank、ChEMBL/UniProt/PubChem、\n"
        "  openFDA、Comtrade、行情/预测、价格档案与拒答场景\n"
        "· eval/abstention_cases.jsonl：8 题，含不可得价格、\n"
        "  非法指标、伪造 PMID/NCT，逐题给出 forbidden 词\n"
        "· scripts/run_eval.py：记录模型、prompt_sha256、\n"
        "  重复次数、逐题回答与延迟；输出 JSON 报告\n"
        "· --dry-run 已通过：题号唯一、字段完整\n"
        "· 评分拆为引用命中、禁用词、拒答判定、通过率",
        size=15.5, color=INK, line_spacing=1.42,
    )
    add_rect(slide, right_x, 164, 570, 440, fill=BG, line=LINE, radius=0.05)
    add_text(slide, right_x + 20, 180, 530, 32, "claim_check 与证据落库", size=22, color=DARK, bold=True)
    add_text(
        slide, right_x + 20, 224, 530, 350,
        "· task_engine.claim_check：保留小数/百分比校验，\n"
        "  新增 PMID、DOI、NCT、URL 对照工具证据的逐条核对\n"
        "· 未支持的标识写入 warning，不阻断回答\n"
        "· execution_trace 新增表：\n"
        "  claim_evidence(task_id, claim_text, evidence_id)\n"
        "  artifact(sha256, tool, content_excerpt)\n"
        "· 任务引擎在活动任务内自动记录 claim 与结果摘要\n"
        "· /api/tasks/<id>/execution 返回 evidence 与 claims\n"
        "· 原始自由文本参数仍按脱敏规则处理",
        size=15.5, color=INK, line_spacing=1.42,
    )
    add_bottom_bar(slide, "下一步：在有 Ollama 的环境跑一次 live 评测，把基线分数写进 README 作为回归门槛。", y=622, height=42, size=16)
    add_footer(slide, "06")


def slide_frontend(prs: Presentation) -> None:
    slide = new_slide(prs)
    add_header(slide, "06　P2：前端修复与 P3 工作流模板", "恢复被隐藏的入口，修正数据展示，并落地数据可得性模板")
    add_rect(slide, 60, 164, 560, 440, fill=BG, line=LINE, radius=0.05)
    add_text(slide, 80, 180, 520, 32, "index.html 修复", size=22, color=DARK, bold=True)
    add_text(
        slide, 80, 224, 520, 350,
        "· 删除第 48 行隐藏规则：资源利用 / 资源接入实况 /\n"
        "  当前运行链路按钮恢复可达\n"
        "· 修复 KPI 数值与标签颠倒（<b>数值</b><span>标签</span>）\n"
        "· 接入等级显示中文标签（L3 已接通 / L2 API 候选…）\n"
        "· 分布条分母改用 util.total_resources，去掉硬编码 619\n"
        "· 新增「一级领域 × 接入等级」表格，渲染 by_domain\n"
        "· 保留原有对话、驾驶舱、资源利用三块结构",
        size=15.5, color=INK, line_spacing=1.45,
    )
    add_rect(slide, 660, 164, 560, 440, fill=BG, line=LINE, radius=0.05)
    add_text(slide, 680, 180, 520, 32, "P3-A：数据可得性工作流", size=22, color=DARK, bold=True)
    add_text(
        slide, 680, 224, 520, 350,
        "· workflows/data_availability_pricing.yaml：\n"
        "  触发关键词、输入槽位、三步（档案查询/公开调查/\n"
        "  缺口判定）、输出 JSON Schema、验收检查\n"
        "· 输出：findings（claim/value/unit/source_url/\n"
        "  retrieved_at/confidence）+ gaps + method + next_steps\n"
        "· 明确规则：0 报价不产生虚构数字；代理指标必须\n"
        "  标注「代理，不是地区现货」\n"
        "· resource_registry/workflow_templates.py：\n"
        "  轻量 YAML 子集解析、list_templates、match_template\n"
        "· 测试：原料价格问题命中模板，普通文献问题不命中",
        size=15.5, color=INK, line_spacing=1.45,
    )
    add_footer(slide, "07")


def slide_summary(prs: Presentation) -> None:
    slide = new_slide(prs)
    add_header(slide, "07　验证结果与下一步", "所有改动已通过测试；下一阶段从「结构」走向「实测」")
    add_rect(slide, 60, 164, 560, 250, fill=PRIMARY, radius=0.06)
    add_text(slide, 86, 184, 508, 40, "本轮验证", size=24, color=YELLOW, bold=True)
    add_text(
        slide, 86, 232, 508, 160,
        "· 单元测试：294 → 315，全部通过\n"
        "· 新增测试文件：test_improvement_20261224.py（21 项）\n"
        "· 覆盖：拒答判定、工具白名单、静态白名单、同源、\n"
        "  环境白名单、模型配置、迁移、绑定降级、缺口、价格、\n"
        "  claim_check、claim/artifact、工作流匹配、评测 dry-run、\n"
        "  文档一致性",
        size=15.5, color=WHITE, line_spacing=1.42,
    )
    add_rect(slide, 660, 164, 560, 250, fill=BG, line=LINE, radius=0.06)
    add_text(slide, 686, 184, 508, 40, "下一步（按计划顺序）", size=24, color=DARK, bold=True)
    add_text(
        slide, 686, 232, 508, 160,
        "1. 启动网关 + Ollama，运行 run_eval live 基线\n"
        "2. 把基线分数（引用准确率/无据断言率/拒答率）\n"
        "   写入 README 作为回归门槛\n"
        "3. 用 5–8 个原料/试剂问题验证工作流输出\n"
        "4. 视结果推进 P1-4 常驻 MCP 会话与超时取消\n"
        "5. 评估是否启动方案 B（生物医药证据链）",
        size=15.5, color=INK, line_spacing=1.42,
    )
    add_bottom_bar(
        slide,
        "结论：公开数据墙仍在，但系统能力天花板已上移——证据可追溯、缺口可审计、评测可重跑。",
        y=470, height=56, size=19,
    )
    add_text(slide, 86, 560, 1100, 60, "改进计划原文：docs/BIOARK_IMPROVEMENT_PLAN_20261224.md　|　决策台账：docs/DECISIONS.md", size=16, color=SUB)
    add_footer(slide, "08")


def main() -> None:
    prs = Presentation()
    prs.slide_width = Emu(12192000)
    prs.slide_height = Emu(6858000)
    slide_cover(prs)
    slide_overview(prs)
    slide_security(prs)
    slide_p1(prs)
    slide_p1b(prs)
    slide_p2(prs)
    slide_frontend(prs)
    slide_summary(prs)
    output = Path(__file__).with_name("BioArk系统改进汇报_20261224.pptx")
    prs.save(output)
    print(f"saved {output} ({output.stat().st_size} bytes, {len(prs.slides)} slides)")


if __name__ == "__main__":
    main()
