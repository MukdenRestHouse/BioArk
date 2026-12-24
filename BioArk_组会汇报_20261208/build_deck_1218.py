"""Generate the 2026-12-18 update of the BioArk group-meeting deck.

Requires python-pptx (installed outside the project venv, e.g.
``.venv/Scripts/python.exe -m pip install --target .tmp/pylibs python-pptx``)
and is run with PYTHONPATH=.tmp/pylibs.

    python build_deck_1218.py

Output: BioArk近期进展汇报_20261218.pptx (6 slides, 1280x720 px canvas).
"""

from __future__ import annotations

from pathlib import Path

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Emu, Pt

PX = 9525  # EMU per pixel at 96 dpi
FONT = "Microsoft YaHei"

PRIMARY = "1E4FA8"
DARK = "0E3F8C"
MID = "3D7BD9"
LIGHT = "E8EFF8"
PALE = "F0F5FC"
BG = "F7F9FC"
INK = "1A2230"
SUB = "4A5568"
MUTED = "8B97A8"
LINE = "D6DCE5"
WARN = "D9534F"
YELLOW = "FFC107"
WHITE = "FFFFFF"


def E(px: float) -> Emu:
    return Emu(int(round(px * PX)))


def rgb(hex_str: str) -> RGBColor:
    return RGBColor.from_string(hex_str)


def _set_fonts(run, size_px: float, color: str, bold: bool, font: str) -> None:
    run.font.size = Pt(size_px * 0.75)
    run.font.bold = bold
    run.font.color.rgb = rgb(color)
    run.font.name = font
    r_pr = run._r.get_or_add_rPr()
    for tag in ("a:ea", "a:cs"):
        el = r_pr.find(qn(tag))
        if el is None:
            el = r_pr.makeelement(qn(tag), {})
            r_pr.append(el)
        el.set("typeface", font)


def add_text(
    slide,
    x: float,
    y: float,
    w: float,
    h: float,
    text: str,
    *,
    size: float = 18,
    color: str = INK,
    bold: bool = False,
    align=PP_ALIGN.LEFT,
    anchor=MSO_ANCHOR.TOP,
    line_spacing: float = 1.3,
    space_after: float = 0,
    font: str = FONT,
):
    box = slide.shapes.add_textbox(E(x), E(y), E(w), E(h))
    frame = box.text_frame
    frame.word_wrap = True
    frame.margin_left = frame.margin_right = 0
    frame.margin_top = frame.margin_bottom = 0
    frame.vertical_anchor = anchor
    for index, line in enumerate(str(text).split("\n")):
        paragraph = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
        paragraph.alignment = align
        paragraph.line_spacing = line_spacing
        paragraph.space_after = Pt(space_after)
        run = paragraph.add_run()
        run.text = line
        _set_fonts(run, size, color, bold, font)
    return box


def add_rect(
    slide,
    x: float,
    y: float,
    w: float,
    h: float,
    *,
    fill: str | None = None,
    line: str | None = None,
    line_width: float = 1,
    shape=MSO_SHAPE.ROUNDED_RECTANGLE,
    radius: float = 0.06,
):
    if shape == MSO_SHAPE.ROUNDED_RECTANGLE:
        rect = slide.shapes.add_shape(shape, E(x), E(y), E(w), E(h))
        try:
            rect.adjustments[0] = radius
        except Exception:
            pass
    else:
        rect = slide.shapes.add_shape(shape, E(x), E(y), E(w), E(h))
    if fill is None:
        rect.fill.background()
    else:
        rect.fill.solid()
        rect.fill.fore_color.rgb = rgb(fill)
    if line is None:
        rect.line.fill.background()
    else:
        rect.line.color.rgb = rgb(line)
        rect.line.width = Pt(line_width * 0.75)
    rect.shadow.inherit = False
    return rect


def add_circle(slide, x: float, y: float, d: float, fill: str, text: str = "", size: float = 18):
    circle = slide.shapes.add_shape(MSO_SHAPE.OVAL, E(x), E(y), E(d), E(d))
    circle.fill.solid()
    circle.fill.fore_color.rgb = rgb(fill)
    circle.line.fill.background()
    circle.shadow.inherit = False
    if text:
        frame = circle.text_frame
        frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
        frame.vertical_anchor = MSO_ANCHOR.MIDDLE
        paragraph = frame.paragraphs[0]
        paragraph.alignment = PP_ALIGN.CENTER
        run = paragraph.add_run()
        run.text = text
        _set_fonts(run, size, WHITE, True, FONT)
    return circle


def add_header(slide, title: str, subtitle: str, *, accent: str = PRIMARY) -> None:
    add_rect(slide, 0, 0, 1280, 10, fill=accent, shape=MSO_SHAPE.RECTANGLE)
    add_text(slide, 60, 48, 1160, 48, title, size=36, color=DARK, bold=True, line_spacing=1.1)
    add_text(slide, 60, 102, 1160, 28, subtitle, size=18, color=SUB)
    add_rect(slide, 60, 140, 1160, 1, fill=LINE, shape=MSO_SHAPE.RECTANGLE)


def add_footer(slide, page: str, total: str = "06") -> None:
    add_text(slide, 60, 674, 400, 22, "BioArk · 组会汇报", size=15, color=SUB)
    add_text(slide, 1010, 674, 210, 22, f"{page} / {total}", size=15, color=PRIMARY, align=PP_ALIGN.RIGHT)


def add_bottom_bar(slide, text: str, *, y: float = 596, height: float = 50, size: float = 19) -> None:
    add_rect(slide, 60, y, 1160, height, fill=PRIMARY, radius=0.12)
    add_text(
        slide,
        84,
        y,
        1112,
        height,
        text,
        size=size,
        color=WHITE,
        bold=True,
        anchor=MSO_ANCHOR.MIDDLE,
        line_spacing=1.15,
    )


def new_slide(prs: Presentation, background: str = WHITE):
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    fill = slide.background.fill
    fill.solid()
    fill.fore_color.rgb = rgb(background)
    return slide


def slide_cover(prs: Presentation) -> None:
    slide = new_slide(prs, BG)
    add_rect(slide, 0, 0, 12, 720, fill=PRIMARY, shape=MSO_SHAPE.RECTANGLE)
    add_rect(slide, 940, 0, 340, 720, fill=LIGHT, shape=MSO_SHAPE.RECTANGLE)
    add_circle(slide, 1006, 92, 264, "D9E5F5")
    add_circle(slide, 1058, 144, 160, WHITE)
    add_rect(slide, 86, 96, 96, 6, fill=PRIMARY, shape=MSO_SHAPE.RECTANGLE)
    add_text(slide, 86, 124, 800, 28, "GROUP MEETING · BIOARK SYSTEM", size=18, color=MID, bold=True)
    add_text(
        slide,
        86,
        166,
        820,
        140,
        "BioArk 近期进展与终局判断",
        size=54,
        color=DARK,
        bold=True,
        line_spacing=1.15,
    )
    add_text(slide, 86, 302, 820, 40, "12/03–12/18：公开信息边界内的最后一项改进", size=25, color=SUB)
    add_rect(slide, 86, 372, 820, 1, fill=LINE, shape=MSO_SHAPE.RECTANGLE)

    add_rect(slide, 86, 404, 820, 132, fill=WHITE, line=LINE, radius=0.05)
    add_rect(slide, 86, 404, 5, 132, fill=PRIMARY, shape=MSO_SHAPE.RECTANGLE)
    add_text(
        slide,
        110,
        420,
        780,
        104,
        "本期新增：用 Internet Archive 公开快照回填供应商历史目录价（新增 10 项测试，294 项全部通过）。"
        "价格档案由 22 条 / 1 个观测日扩展到 463 条 / 75 个观测日；"
        "但最好的产品也只有 28 个观测日，仍低于 35 日门槛 —— 公开信息边界已经摸清。",
        size=18,
        color=INK,
        line_spacing=1.45,
    )

    add_text(slide, 86, 664, 500, 26, "课题组组会汇报　|　汇报人：研究生", size=16, color=SUB)
    add_text(slide, 606, 664, 300, 26, "2026-12-18", size=16, color=SUB, align=PP_ALIGN.RIGHT)


def slide_progress(prs: Presentation) -> None:
    slide = new_slide(prs)
    add_header(
        slide,
        "01　12/03–12/18 进展总览",
        "从 Markdown 呈现、任务引擎与价格档案，到公开存档回填：工程侧能做的已基本做完",
    )

    events = [
        ("12/05", "Markdown 渲染", "助手回复支持粗体、列表、表格与链接；先 HTML 转义再渲染，防脚本注入。"),
        ("12/07", "因果分析试后移除", "上线实测判定不可靠，整体删除（7 个文件，净减 662 行），不保留半可信功能。"),
        ("12/07", "任务引擎与价格档案", "1207 提交 41 个文件、+2086 / -954 行；每次公开目录报价写入本地价格档案。"),
        ("12/08", "MedChemExpress 目录价", "补全 USD + 人民币目录价解析；修复长对话切换滚动耗时；产出 1208 组会 PPT。"),
        ("12/18", "Wayback 历史目录价回填", "今天新增 archive_prices.py + 回填脚本 + 10 项测试；测试总数 284 → 294。"),
    ]
    top = 162
    card_h = 74
    gap = 10
    for index, (date, title, desc) in enumerate(events):
        y = top + index * (card_h + gap)
        highlight = index == len(events) - 1
        add_rect(slide, 60, y, 760, card_h, fill=LIGHT if highlight else BG, line=LINE, radius=0.08)
        add_text(
            slide,
            76,
            y + 10,
            86,
            28,
            date,
            size=20,
            color=PRIMARY if not highlight else DARK,
            bold=True,
        )
        add_text(slide, 168, y + 8, 640, 26, title, size=18, color=INK, bold=True)
        add_text(slide, 168, y + 36, 640, 32, desc, size=14, color=SUB, line_spacing=1.25)

    stats = [
        ("294", "项", "单元测试全部通过（较 12/08 增加 10 项）"),
        ("21", "版", "网关 API 版本，健康接口自检运行环境"),
        ("463", "条", "价格档案观测（75 个观测日；回填前 22 条 / 1 天）"),
    ]
    right_top = 162
    stat_h = 128
    stat_gap = 13
    for index, (value, unit, label) in enumerate(stats):
        y = right_top + index * (stat_h + stat_gap)
        add_rect(slide, 844, y, 376, stat_h, fill=PALE, line=LINE, radius=0.08)
        add_text(slide, 864, y + 10, 150, 62, value, size=46, color=PRIMARY if index < 2 else MID, bold=True, line_spacing=1.0)
        add_text(slide, 864 + (len(value) * 30), y + 36, 60, 24, unit, size=17, color=SUB)
        add_text(slide, 864, y + 78, 340, 44, label, size=14, color=SUB, line_spacing=1.25)

    add_bottom_bar(slide, "判断：工程侧可做的增量已经很少，剩下的瓶颈全部在公开数据供给。")
    add_footer(slide, "02")


def slide_backfill(prs: Presentation) -> None:
    slide = new_slide(prs)
    add_header(
        slide,
        "02　今天的改动：用公开网页存档回填历史目录价",
        "Internet Archive 的供应商产品页快照 → 本地价格档案的历史观测日",
    )

    steps = [
        ("1", "列快照", "Wayback CDX 接口列出产品页历史快照，按天去重、均匀抽样（最多 40 张）。"),
        ("2", "逐张读取", "仅允许 TargetMol / MedChemExpress 域名；间隔 ≥1 秒、单页 ≤4 MiB，不绕过任何访问控制。"),
        ("3", "解析价格", "兼容旧版隐藏表单（USD）、新版内嵌 JSON（USD + 人民币）与 TargetMol 表格（$）。"),
        ("4", "写入档案", "以快照日期为观测日，按产品 / 供应商 / 地区 / 包装 / 币种归组写入 price_archive.db。"),
    ]
    top = 162
    step_h = 92
    gap = 14
    for index, (no, title, desc) in enumerate(steps):
        y = top + index * (step_h + gap)
        add_rect(slide, 60, y, 600, step_h, fill=BG, line=LINE, radius=0.08)
        add_circle(slide, 78, y + 16, 34, PRIMARY, no, 16)
        add_text(slide, 128, y + 10, 510, 26, title, size=19, color=INK, bold=True)
        add_text(slide, 128, y + 38, 510, 48, desc, size=14, color=SUB, line_spacing=1.3)

    add_text(slide, 684, 158, 536, 30, "实测结果（2026-12-18 回填）", size=20, color=DARK, bold=True)
    results = [
        ("Rapamycin", "38 张快照 → 28 个观测日 · 269 条"),
        ("Aspirin", "25 张快照 → 23 个观测日 · 77 条"),
        ("Paclitaxel", "30 张快照 → 22 个观测日 · 85 条"),
    ]
    card_top = 198
    card_h = 78
    card_gap = 10
    for index, (name, detail) in enumerate(results):
        y = card_top + index * (card_h + card_gap)
        add_rect(slide, 684, y, 536, card_h, fill=PALE, line=LINE, radius=0.08)
        add_text(slide, 702, y + 10, 500, 26, name, size=19, color=PRIMARY, bold=True)
        add_text(slide, 702, y + 42, 500, 24, detail, size=15, color=INK)

    note_y = card_top + 3 * (card_h + card_gap) + 2
    add_rect(slide, 684, note_y, 536, 572 - note_y, fill="FFF5F5", line="F0C4C4", radius=0.08)
    add_text(slide, 702, note_y + 10, 500, 24, "仍然不够：全部为 insufficient_history", size=16, color="A31F34", bold=True)
    add_text(
        slide,
        702,
        note_y + 36,
        500,
        64,
        "门槛 35 个观测日；5 次快照抓取失败如实记入 errors，不补数、不造趋势。",
        size=14,
        color=SUB,
        line_spacing=1.3,
    )

    add_bottom_bar(slide, "意义：把“从零等 35 天”变成“已有 22–28 天底子”；但改变不了公开数据的天花板。")
    add_footer(slide, "03")


def slide_hard_problems(prs: Presentation) -> None:
    slide = new_slide(prs)
    add_header(
        slide,
        "03　现在难以解决的问题（硬伤）",
        "表层是“查不到历史价”，底层是公开数据供给不足 —— 不是工程问题",
        accent=WARN,
    )

    problems = [
        ("目录价 ≠ 成交价", "公开页面只有科研包装目录价，不代表批量成交价、税费、运费或到岸价。"),
        ("没有公开历史序列", "历史价格沉淀在商业数据库，没有可合规抓取的公开时间序列 API，无法做统计回测。"),
        ("反爬不能绕过", "TargetMol 中国站 412、阿拉丁 WAF、麦克林签名校验、APExBIO robots 禁止搜索路径；不绕过。"),
        ("公开存档也稀疏", "Wayback 最好产品仅 22–28 个可解析观测日（<35 日门槛），多数产品不足 10 天，且多年价格基本不变、信息量低。"),
    ]
    top = 162
    card_h = 94
    gap = 12
    for index, (title, desc) in enumerate(problems):
        y = top + index * (card_h + gap)
        add_rect(slide, 60, y, 760, card_h, fill=BG, line=LINE, radius=0.08)
        add_circle(slide, 78, y + 30, 32, WARN, str(index + 1), 16)
        add_text(slide, 126, y + 10, 676, 26, title, size=19, color=INK, bold=True)
        add_text(slide, 126, y + 40, 676, 48, desc, size=14, color=SUB, line_spacing=1.3)

    add_rect(slide, 848, 162, 372, 412, fill="FFF5F5", line="F0C4C4", radius=0.06)
    add_text(slide, 868, 178, 332, 30, "为什么说已经到顶", size=20, color="A31F34", bold=True)
    bullets = [
        "35 日门槛 = 24 个训练点 + 3 步预测 + 8 个滚动窗口，公开渠道连门槛都凑不齐。",
        "回填后最好 28 天；继续等观测要再等约 1 个月，且存档价多年不变，预测价值有限。",
        "不绕过反爬、不编造趋势是硬约束，因此没有“再优化一下”的空间。",
    ]
    for index, text in enumerate(bullets):
        y = 220 + index * 112
        add_text(slide, 868, y, 332, 96, "•  " + text, size=15, color=INK, line_spacing=1.4)

    add_bottom_bar(slide, "结论：公开信息不足是硬伤 —— 属于数据供给问题，不是工程问题。")
    add_footer(slide, "04")


def slide_goals(prs: Presentation) -> None:
    slide = new_slide(prs)
    add_header(
        slide,
        "04　对照最初四条要求：做到哪、为什么停",
        "四项目标的落地程度与停止原因",
    )

    rows = [
        (
            "① 全球信息展示\n+ 每类子智能体",
            "619 条资源目录、资源驾驶舱（World Bank 指标）、9 个专业 Agent、10+ 公开 API 工具（Europe PMC、ClinicalTrials、ChEMBL、PubChem、UniProt、openFDA、Ensembl、UN Comtrade、金融行情等）。",
            "骨架成型；真实外部数据源有限，不是“每类全球信息都有数据”。",
        ),
        (
            "② 垂直领域大模型\n+ 自主进化",
            "本地 qwen3.5:9b + 统一提示词框架；有界自进化闭环（缺口发现 → 文档校验 → 真实调用验证 → 人工审批 → 复用）。",
            "未微调大模型：无千万级语料与算力，判断意义有限；自动接入成功率不高。",
        ),
        (
            "③ ontology",
            "本体基座：134 个行业节点、74 个能力节点、591 条资源挂接、15 个内置工具、8 个已验证 HTTP 绑定；每日更新器。",
            "可用但规模有限，未达“全球生物医药底层知识基座”。",
        ),
        (
            "④ NLP 信息提取",
            "知识实体 / 关系 / 事件登记（ingest_knowledge_records）+ 文献三源检索（Europe PMC、Crossref、OpenAlex）。",
            "只有基础登记，未集成完整 NLP 抽取流水线。",
        ),
    ]
    top = 162
    row_h = 96
    gap = 10
    for index, (goal, done, verdict) in enumerate(rows):
        y = top + index * (row_h + gap)
        add_rect(slide, 60, y, 1160, row_h, fill=BG, line=LINE, radius=0.06)
        add_rect(slide, 60, y, 5, row_h, fill=PRIMARY, shape=MSO_SHAPE.RECTANGLE)
        add_text(slide, 82, y + 12, 200, 72, goal, size=16, color=DARK, bold=True, line_spacing=1.3)
        add_text(slide, 300, y + 12, 520, 76, done, size=13.5, color=INK, line_spacing=1.35)
        add_rect(slide, 832, y + 14, 1, row_h - 28, fill=LINE, shape=MSO_SHAPE.RECTANGLE)
        add_text(slide, 850, y + 12, 356, 76, verdict, size=13.5, color=SUB, line_spacing=1.35)

    add_bottom_bar(slide, "对照结论：骨架与最小闭环已交付；继续投入的边际收益主要受公开数据供给限制。")
    add_footer(slide, "05")


def slide_conclusion(prs: Presentation) -> None:
    slide = new_slide(prs, DARK)
    add_rect(slide, 0, 0, 12, 720, fill=YELLOW, shape=MSO_SHAPE.RECTANGLE)
    add_text(slide, 86, 62, 1100, 24, "CONCLUSION & FINAL VERDICT", size=16, color="A9C6EE", bold=True)
    add_text(slide, 86, 92, 1100, 54, "结论：公开信息边界内，项目已到天花板", size=44, color=WHITE, bold=True, line_spacing=1.1)
    add_text(slide, 86, 152, 1100, 30, "能力闭环与工程稳定性到位；价格预测的瓶颈在数据供给，不在代码。", size=20, color="C8D9F0")
    add_rect(slide, 86, 194, 1100, 2, fill=MID, shape=MSO_SHAPE.RECTANGLE)

    left_items = [
        "12/03–12/18 增量已收口：Markdown 呈现、因果功能（试后移除）、任务引擎与价格档案、MedChemExpress 目录价、Wayback 历史回填；294 项测试通过、API v21。",
        "公开信息能拿到的都拿到了：目录快照 + 公开网页存档回填，最好产品 28 个观测日，仍不足 35 日门槛。",
        "公开渠道内继续优化已没有可验证的提升空间 —— 项目做到头了。",
    ]
    right_items = [
        "换数据源：机构数据授权或商业价格数据库，补齐历史序列与成交价。",
        "保持现有系统维护：价格档案按日继续累积观测，不再改动工程。",
        "拿到授权数据之前，不再投入新的功能迭代。",
    ]

    add_text(slide, 86, 216, 528, 32, "结论", size=24, color=YELLOW, bold=True)
    add_text(slide, 658, 216, 528, 32, "若还要继续（只有一条路）", size=24, color=YELLOW, bold=True)

    for column_x, items in ((86, left_items), (658, right_items)):
        for index, text in enumerate(items):
            y = 262 + index * 114
            add_rect(slide, column_x, y, 528, 102, fill=PRIMARY, radius=0.08)
            add_text(slide, column_x + 16, y + 10, 28, 30, str(index + 1), size=20, color=YELLOW, bold=True)
            add_text(
                slide,
                column_x + 48,
                y + 10,
                464,
                84,
                text,
                size=15.5,
                color=WHITE,
                line_spacing=1.4,
            )

    add_text(slide, 86, 666, 400, 24, "BioArk · 组会汇报", size=15, color="A9C6EE")
    add_text(slide, 786, 666, 400, 24, "2026-12-18", size=15, color="A9C6EE", align=PP_ALIGN.RIGHT)


def main() -> None:
    prs = Presentation()
    prs.slide_width = Emu(12192000)
    prs.slide_height = Emu(6858000)
    slide_cover(prs)
    slide_progress(prs)
    slide_backfill(prs)
    slide_hard_problems(prs)
    slide_goals(prs)
    slide_conclusion(prs)
    output = Path(__file__).with_name("BioArk近期进展汇报_20261218.pptx")
    prs.save(output)
    print(f"saved {output} ({output.stat().st_size} bytes, {len(prs.slides)} slides)")


if __name__ == "__main__":
    main()
