# -*- coding: utf-8 -*-
from __future__ import annotations

import html
import re
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    ListFlowable,
    ListItem,
    PageBreak,
    Paragraph,
    Preformatted,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "产品总体设计文档.md"
OUT_DIR = ROOT / "output" / "pdf"
OUT_FILE = OUT_DIR / "灵山胜境AI智慧导游系统产品总体设计文档.pdf"


def register_fonts() -> tuple[str, str]:
    font_dir = Path("C:/Windows/Fonts")
    normal_candidates = [
        font_dir / "NotoSansSC-Regular.ttf",
        font_dir / "Deng.ttf",
        font_dir / "simhei.ttf",
    ]
    bold_candidates = [
        font_dir / "Dengb.ttf",
        font_dir / "msyhbd.ttc",
        font_dir / "simhei.ttf",
    ]
    normal = next(path for path in normal_candidates if path.exists())
    bold = next(path for path in bold_candidates if path.exists())
    pdfmetrics.registerFont(TTFont("DocCN", str(normal)))
    pdfmetrics.registerFont(TTFont("DocCN-Bold", str(bold)))
    serif = font_dir / "NotoSerifSC-VF.ttf"
    if serif.exists():
        pdfmetrics.registerFont(TTFont("CoverSerif", str(serif)))
    else:
        pdfmetrics.registerFont(TTFont("CoverSerif", str(normal)))
    return "DocCN", "DocCN-Bold"


def inline_markdown(text: str) -> str:
    text = html.escape(text.strip())
    text = re.sub(r"`([^`]+)`", r"<font name='DocCN-Bold'>\1</font>", text)
    text = re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", text)
    text = re.sub(r"\*([^*]+)\*", r"<i>\1</i>", text)
    return text


def is_table_start(lines: list[str], i: int) -> bool:
    if i + 1 >= len(lines):
        return False
    return "|" in lines[i] and re.match(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?\s*$", lines[i + 1]) is not None


def parse_table_row(line: str) -> list[str]:
    line = line.strip()
    if line.startswith("|"):
        line = line[1:]
    if line.endswith("|"):
        line = line[:-1]
    return [cell.strip() for cell in line.split("|")]


def make_table(rows: list[list[str]], styles: dict[str, ParagraphStyle], doc_width: float) -> Table:
    max_cols = max(len(row) for row in rows)
    norm_rows = [row + [""] * (max_cols - len(row)) for row in rows]
    data = []
    for row_idx, row in enumerate(norm_rows):
        style = styles["table_header"] if row_idx == 0 else styles["table_cell"]
        data.append([Paragraph(inline_markdown(cell), style) for cell in row])
    col_widths = [doc_width / max_cols] * max_cols
    table = Table(data, colWidths=col_widths, repeatRows=1, hAlign="LEFT")
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#8B0000")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "DocCN-Bold"),
                ("FONTNAME", (0, 1), (-1, -1), "DocCN"),
                ("FONTSIZE", (0, 0), (-1, -1), 8.2),
                ("LEADING", (0, 0), (-1, -1), 11),
                ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#D8C7A3")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 5),
                ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#FBF7EF")]),
            ]
        )
    )
    return table


def build_styles(normal_font: str, bold_font: str) -> dict[str, ParagraphStyle]:
    sample = getSampleStyleSheet()
    styles = {
        "title": ParagraphStyle(
            "DocTitle",
            parent=sample["Title"],
            fontName=bold_font,
            fontSize=22,
            leading=30,
            alignment=TA_CENTER,
            textColor=colors.HexColor("#8B0000"),
            spaceAfter=14,
        ),
        "cover_kicker": ParagraphStyle(
            "CoverKicker",
            fontName=bold_font,
            fontSize=10,
            leading=14,
            alignment=TA_CENTER,
            textColor=colors.HexColor("#666666"),
            spaceAfter=0,
        ),
        "cover_title": ParagraphStyle(
            "CoverTitle",
            fontName=bold_font,
            fontSize=28,
            leading=36,
            alignment=TA_CENTER,
            textColor=colors.black,
            spaceAfter=0,
        ),
        "cover_subtitle": ParagraphStyle(
            "CoverSubtitle",
            fontName=bold_font,
            fontSize=22,
            leading=30,
            alignment=TA_CENTER,
            textColor=colors.black,
        ),
        "h2": ParagraphStyle(
            "H2",
            fontName=bold_font,
            fontSize=15,
            leading=21,
            textColor=colors.HexColor("#8B0000"),
            spaceBefore=12,
            spaceAfter=8,
            keepWithNext=True,
        ),
        "h3": ParagraphStyle(
            "H3",
            fontName=bold_font,
            fontSize=12.5,
            leading=18,
            textColor=colors.HexColor("#9B6A1F"),
            spaceBefore=8,
            spaceAfter=6,
            keepWithNext=True,
        ),
        "h4": ParagraphStyle(
            "H4",
            fontName=bold_font,
            fontSize=10.5,
            leading=15,
            textColor=colors.HexColor("#5A4B3A"),
            leftIndent=18,
            spaceBefore=6,
            spaceAfter=5,
            keepWithNext=True,
        ),
        "body": ParagraphStyle(
            "Body",
            fontName=normal_font,
            fontSize=10,
            leading=16,
            firstLineIndent=18,
            alignment=TA_LEFT,
            textColor=colors.HexColor("#262626"),
            spaceAfter=6,
        ),
        "bullet": ParagraphStyle(
            "Bullet",
            fontName=normal_font,
            fontSize=10,
            leading=15,
            leftIndent=12,
            textColor=colors.HexColor("#262626"),
            spaceAfter=3,
        ),
        "table_cell": ParagraphStyle(
            "TableCell",
            fontName=normal_font,
            fontSize=8.2,
            leading=11.5,
            textColor=colors.HexColor("#262626"),
        ),
        "table_header": ParagraphStyle(
            "TableHeader",
            fontName=bold_font,
            fontSize=8.2,
            leading=11.5,
            textColor=colors.white,
        ),
        "code": ParagraphStyle(
            "Code",
            fontName=normal_font,
            fontSize=8.5,
            leading=12,
            textColor=colors.HexColor("#333333"),
            backColor=colors.HexColor("#F4EFE5"),
            borderColor=colors.HexColor("#D8C7A3"),
            borderWidth=0.4,
            borderPadding=7,
            leftIndent=4,
            rightIndent=4,
            spaceBefore=4,
            spaceAfter=8,
        ),
    }
    return styles


def build_cover(styles: dict[str, ParagraphStyle], doc_width: float) -> list:
    return [Spacer(1, 1)]


def draw_cover(canvas):
    width, height = A4
    canvas.setFillColor(colors.white)
    canvas.rect(0, 0, width, height, fill=1, stroke=0)

    # Corner crop marks.
    canvas.setStrokeColor(colors.HexColor("#BFBFBF"))
    canvas.setLineWidth(0.45)
    mark = 8 * mm
    left = 72
    right = width - 72
    top = height - 56
    bottom = 70
    canvas.line(left, top, left + mark, top)
    canvas.line(left + mark, top, left + mark, top + mark)
    canvas.line(right - mark, top, right, top)
    canvas.line(right - mark, top + mark, right - mark, top)
    canvas.line(left, bottom, left + mark, bottom)
    canvas.line(left + mark, bottom, left + mark, bottom - mark)
    canvas.line(right - mark, bottom, right, bottom)
    canvas.line(right - mark, bottom - mark, right - mark, bottom)

    # Left decorative dots.
    canvas.setFillColor(colors.HexColor("#777777"))
    dot_x = 62
    dot_y = 142
    for row in range(3):
        for col in range(2):
            canvas.circle(dot_x + col * 5, dot_y - row * 5, 1.25, fill=1, stroke=0)

    # Main title and subtitle.
    canvas.setFillColor(colors.black)
    canvas.setFont("CoverSerif", 23)
    canvas.drawCentredString(width / 2, height - 112, "灵山胜境  AI  智慧导游系统")
    canvas.setFont("CoverSerif", 16)
    canvas.drawCentredString(width / 2, height - 270, "产品总体设计文档")

    labels = ["团队名称：", "参赛队员：", "指导老师：", "日期："]
    values = ["星火", "张驰  林世浩  赵研均", "祝森", "2026 年 7 月 16 日"]
    row_ys = [218, 180, 142, 104]
    label_x = 138
    line_x1 = 206
    line_x2 = 442
    canvas.setFillColor(colors.black)
    for label, value, y in zip(labels, values, row_ys):
        canvas.setFont("CoverSerif", 12.5)
        canvas.drawString(label_x, y, label)
        canvas.setStrokeColor(colors.black)
        canvas.setLineWidth(0.55)
        canvas.line(line_x1, y - 3, line_x2, y - 3)
        canvas.setFont("CoverSerif", 11.5 if label == "参赛队员：" else 12.5)
        canvas.drawCentredString((line_x1 + line_x2) / 2, y, value)
    canvas.line(line_x2, row_ys[2] - 3, line_x2, row_ys[2] + 10)


def flush_paragraph(buffer: list[str], story: list, styles: dict[str, ParagraphStyle]) -> None:
    if not buffer:
        return
    text = " ".join(part.strip() for part in buffer if part.strip())
    if text:
        story.append(Paragraph(inline_markdown(text), styles["body"]))
    buffer.clear()


def build_story(markdown_text: str, styles: dict[str, ParagraphStyle], doc_width: float) -> list:
    lines = markdown_text.splitlines()
    story: list = []
    para: list[str] = []
    i = 0
    in_code = False
    code_lines: list[str] = []

    while i < len(lines):
        line = lines[i]

        if line.startswith("```"):
            if not in_code:
                flush_paragraph(para, story, styles)
                in_code = True
                code_lines = []
            else:
                story.append(Preformatted("\n".join(code_lines), styles["code"], maxLineLength=86))
                in_code = False
            i += 1
            continue

        if in_code:
            code_lines.append(line)
            i += 1
            continue

        if not line.strip():
            flush_paragraph(para, story, styles)
            story.append(Spacer(1, 2))
            i += 1
            continue

        if is_table_start(lines, i):
            flush_paragraph(para, story, styles)
            table_rows = [parse_table_row(lines[i])]
            i += 2
            while i < len(lines) and "|" in lines[i] and lines[i].strip():
                table_rows.append(parse_table_row(lines[i]))
                i += 1
            story.append(make_table(table_rows, styles, doc_width))
            story.append(Spacer(1, 8))
            continue

        if line.startswith("# "):
            flush_paragraph(para, story, styles)
            story.append(Paragraph(inline_markdown(line[2:]), styles["title"]))
            story.append(Spacer(1, 5))
            i += 1
            continue

        if line.startswith("## "):
            flush_paragraph(para, story, styles)
            story.append(Paragraph(inline_markdown(line[3:]), styles["h2"]))
            i += 1
            continue

        if line.startswith("### "):
            flush_paragraph(para, story, styles)
            story.append(Paragraph(inline_markdown(line[4:]), styles["h3"]))
            i += 1
            continue

        if line.startswith("#### "):
            flush_paragraph(para, story, styles)
            story.append(Paragraph(inline_markdown(line[5:]), styles["h4"]))
            i += 1
            continue

        list_match = re.match(r"^\s*(\d+\.\s+|- |\* )(.+)$", line)
        if list_match:
            flush_paragraph(para, story, styles)
            bullet_text = list_match.group(2).strip()
            story.append(
                ListFlowable(
                    [ListItem(Paragraph(inline_markdown(bullet_text), styles["bullet"]))],
                    bulletType="bullet",
                    start="circle",
                    leftIndent=18,
                    bulletFontName="DocCN",
                    bulletFontSize=7,
                )
            )
            i += 1
            continue

        para.append(line)
        i += 1

    flush_paragraph(para, story, styles)
    return story


def draw_page(canvas, doc):
    canvas.saveState()
    width, height = A4
    if doc.page == 1:
        draw_cover(canvas)
        canvas.restoreState()
        return
    canvas.setFont("DocCN", 8)
    canvas.setFillColor(colors.HexColor("#7A6A55"))
    canvas.drawString(20 * mm, 12 * mm, "灵山胜境 AI 智慧导游系统产品总体设计文档")
    canvas.drawRightString(width - 20 * mm, 12 * mm, f"第 {doc.page} 页")
    canvas.setStrokeColor(colors.HexColor("#D8C7A3"))
    canvas.setLineWidth(0.4)
    canvas.line(20 * mm, 17 * mm, width - 20 * mm, 17 * mm)
    canvas.restoreState()


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    normal_font, bold_font = register_fonts()
    styles = build_styles(normal_font, bold_font)
    markdown_text = SOURCE.read_text(encoding="utf-8")
    body_start = markdown_text.find("\n## 1. ")
    body_text = markdown_text[body_start + 1 :] if body_start >= 0 else markdown_text
    output = OUT_FILE
    while True:
        doc = SimpleDocTemplate(
            str(output),
            pagesize=A4,
            rightMargin=18 * mm,
            leftMargin=18 * mm,
            topMargin=18 * mm,
            bottomMargin=22 * mm,
            title="灵山胜境 AI 智慧导游系统产品总体设计文档",
            author="Codex",
        )
        story = build_cover(styles, doc.width) + [PageBreak()] + build_story(body_text, styles, doc.width)
        try:
            doc.build(story, onFirstPage=draw_page, onLaterPages=draw_page)
            break
        except PermissionError:
            output = OUT_FILE.with_name(OUT_FILE.stem + "-新版.pdf")
            if output.exists():
                output = OUT_FILE.with_name(OUT_FILE.stem + "-新版2.pdf")
    print(output)


if __name__ == "__main__":
    main()
