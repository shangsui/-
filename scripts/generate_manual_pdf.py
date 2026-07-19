from pathlib import Path
import html
import os
import re

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    HRFlowable,
    PageBreak,
    Paragraph,
    Preformatted,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)


BASE_DIR = Path(__file__).resolve().parents[1]
MD_PATH = BASE_DIR / "产品部署和使用手册.md"
OUT_DIR = BASE_DIR / "output" / "pdf"
OUT_PATH = Path(os.environ.get(
    "MANUAL_PDF_OUTPUT",
    OUT_DIR / "灵山胜境AI智慧导游平台-产品部署和使用手册.pdf",
))


def register_fonts():
    font_candidates = [
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
        r"C:\Windows\Fonts\simsun.ttc",
    ]
    font_path = next((p for p in font_candidates if Path(p).exists()), None)
    if not font_path:
        raise RuntimeError("No Chinese font found")
    bold_path = r"C:\Windows\Fonts\simhei.ttf"
    pdfmetrics.registerFont(TTFont("CN", font_path))
    pdfmetrics.registerFont(TTFont("CN-Bold", bold_path if Path(bold_path).exists() else font_path))


def build_styles():
    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle(
        name="CoverKicker", fontName="CN", fontSize=12, leading=18,
        alignment=TA_CENTER, textColor=colors.HexColor("#111827"),
        wordWrap="CJK",
    ))
    styles.add(ParagraphStyle(
        name="CoverTitle", fontName="CN-Bold", fontSize=22, leading=34,
        alignment=TA_CENTER, textColor=colors.black,
        wordWrap="CJK",
    ))
    styles.add(ParagraphStyle(
        name="CoverSubTitle", fontName="CN-Bold", fontSize=18, leading=28,
        alignment=TA_CENTER, textColor=colors.black,
        wordWrap="CJK",
    ))
    styles.add(ParagraphStyle(
        name="CoverMeta", fontName="CN", fontSize=12.5, leading=20,
        alignment=TA_CENTER, textColor=colors.HexColor("#334155"),
        wordWrap="CJK",
    ))
    styles.add(ParagraphStyle(
        name="H1CN", fontName="CN-Bold", fontSize=18, leading=24,
        textColor=colors.HexColor("#991b1b"), spaceBefore=6 * mm,
        spaceAfter=3 * mm, keepWithNext=True, wordWrap="CJK",
    ))
    styles.add(ParagraphStyle(
        name="H2CN", fontName="CN-Bold", fontSize=14, leading=20,
        textColor=colors.HexColor("#b45309"), spaceBefore=4 * mm,
        spaceAfter=2 * mm, keepWithNext=True, wordWrap="CJK",
    ))
    styles.add(ParagraphStyle(
        name="H3CN", fontName="CN-Bold", fontSize=12, leading=18,
        textColor=colors.HexColor("#374151"), spaceBefore=3 * mm,
        spaceAfter=1.5 * mm, keepWithNext=True, wordWrap="CJK",
    ))
    styles.add(ParagraphStyle(
        name="BodyCN", fontName="CN", fontSize=10.2, leading=17,
        textColor=colors.HexColor("#1f2937"), spaceAfter=2.2 * mm,
        wordWrap="CJK", alignment=TA_LEFT,
    ))
    styles.add(ParagraphStyle(
        name="ListCN", parent=styles["BodyCN"], leftIndent=6 * mm,
        firstLineIndent=-3.5 * mm, spaceAfter=1.4 * mm,
    ))
    styles.add(ParagraphStyle(
        name="CodeBlockCN", fontName="CN", fontSize=8.5, leading=12,
        textColor=colors.HexColor("#111827"), backColor=colors.HexColor("#f8fafc"),
        borderColor=colors.HexColor("#e5e7eb"), borderWidth=0.6,
        borderPadding=5, wordWrap="CJK", splitLongWords=True,
    ))
    styles.add(ParagraphStyle(
        name="TableCellCN", fontName="CN", fontSize=8.6, leading=12,
        textColor=colors.HexColor("#1f2937"), wordWrap="CJK",
    ))
    styles.add(ParagraphStyle(
        name="TableHeadCN", fontName="CN-Bold", fontSize=8.8, leading=12,
        textColor=colors.white, wordWrap="CJK",
    ))
    return styles


INLINE_CODE_RE = re.compile(r"`([^`]+)`")
BOLD_RE = re.compile(r"\*\*([^*]+)\*\*")


def fmt_inline(text):
    text = html.escape(text.strip())
    text = BOLD_RE.sub(r"<b>\1</b>", text)
    text = INLINE_CODE_RE.sub(
        lambda m: '<font name="CN" backColor="#f3f4f6">%s</font>' % m.group(1),
        text,
    )
    return text.replace("  ", "&nbsp;&nbsp;")


def make_table(table_lines, styles):
    rows = []
    for line in table_lines:
        if re.match(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?\s*$", line):
            continue
        rows.append([cell.strip() for cell in line.strip().strip("|").split("|")])
    if not rows:
        return None

    max_cols = max(len(row) for row in rows)
    for row in rows:
        while len(row) < max_cols:
            row.append("")

    data = []
    for i, row in enumerate(rows):
        style = styles["TableHeadCN"] if i == 0 else styles["TableCellCN"]
        data.append([Paragraph(fmt_inline(cell), style) for cell in row])

    available = A4[0] - 36 * mm
    widths = [available / max_cols] * max_cols
    if max_cols == 2:
        widths = [available * 0.32, available * 0.68]
    elif max_cols == 3:
        widths = [available * 0.26, available * 0.36, available * 0.38]

    table = Table(data, colWidths=widths, repeatRows=1, hAlign="LEFT")
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#991b1b")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "CN-Bold"),
        ("FONTNAME", (0, 1), (-1, -1), "CN"),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#d1d5db")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f9fafb")]),
        ("LEFTPADDING", (0, 0), (-1, -1), 5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 5),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))
    return table


def add_cover(story, styles):
    story.append(Spacer(1, 28 * mm))
    story.append(Paragraph("灵山胜境 AI 智慧导游系统", styles["CoverTitle"]))
    story.append(Spacer(1, 34 * mm))
    story.append(Paragraph("部署使用手册", styles["CoverSubTitle"]))
    story.append(Spacer(1, 145 * mm))
    story.append(PageBreak())


def draw_cover_field(canvas, label, value, x, y, label_width=23 * mm, line_width=90 * mm):
    canvas.setFont("CN", 11)
    canvas.setFillColor(colors.black)
    canvas.drawString(x, y, label)
    canvas.setStrokeColor(colors.black)
    canvas.setLineWidth(0.45)
    line_x = x + label_width
    canvas.line(line_x, y - 1.5 * mm, line_x + line_width, y - 1.5 * mm)
    if value:
        canvas.drawCentredString(line_x + line_width / 2, y + 0.2 * mm, value)


def add_body(story, styles):
    lines = MD_PATH.read_text(encoding="utf-8").splitlines()
    i = 0
    in_code = False
    code_buf = []

    while i < len(lines):
        line = lines[i]
        if line.strip().startswith("```"):
            if not in_code:
                in_code = True
                code_buf = []
            else:
                story.append(Preformatted("\n".join(code_buf).rstrip() or " ", styles["CodeBlockCN"], maxLineLength=95))
                story.append(Spacer(1, 2 * mm))
                in_code = False
            i += 1
            continue

        if in_code:
            code_buf.append(line)
            i += 1
            continue

        if not line.strip():
            i += 1
            continue

        if line.startswith("|") and "|" in line[1:]:
            table_lines = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                table_lines.append(lines[i])
                i += 1
            table = make_table(table_lines, styles)
            if table:
                story.append(table)
                story.append(Spacer(1, 3 * mm))
            continue

        heading = re.match(r"^(#{1,6})\s+(.*)$", line)
        if heading:
            level = len(heading.group(1))
            title = heading.group(2).strip()
            if level == 1:
                i += 1
                continue
            style_name = "H1CN" if level == 2 else "H2CN" if level == 3 else "H3CN"
            story.append(Paragraph(fmt_inline(title), styles[style_name]))
            i += 1
            continue

        if re.match(r"^\s*[-*]\s+", line):
            item = re.sub(r"^\s*[-*]\s+", "", line).strip()
            story.append(Paragraph("- " + fmt_inline(item), styles["ListCN"]))
            i += 1
            continue

        if re.match(r"^\s*\d+\.\s+", line):
            story.append(Paragraph(fmt_inline(line.strip()), styles["ListCN"]))
            i += 1
            continue

        parts = [line.strip()]
        i += 1
        while i < len(lines):
            nxt = lines[i]
            if (
                not nxt.strip()
                or nxt.strip().startswith("```")
                or nxt.startswith("|")
                or re.match(r"^(#{1,6})\s+", nxt)
                or re.match(r"^\s*[-*]\s+", nxt)
                or re.match(r"^\s*\d+\.\s+", nxt)
            ):
                break
            parts.append(nxt.strip())
            i += 1
        story.append(Paragraph(fmt_inline(" ".join(parts)), styles["BodyCN"]))


def draw_cover(canvas, doc):
    canvas.saveState()
    width, height = A4
    margin = 21 * mm
    corner = 7 * mm

    canvas.setStrokeColor(colors.HexColor("#bfbfbf"))
    canvas.setLineWidth(0.45)
    canvas.line(margin, margin, margin + corner, margin)
    canvas.line(margin, margin, margin, margin + corner)
    canvas.line(width - margin, margin, width - margin - corner, margin)
    canvas.line(width - margin, margin, width - margin, margin + corner)
    canvas.line(margin, height - margin, margin + corner, height - margin)
    canvas.line(margin, height - margin, margin, height - margin - corner)
    canvas.line(width - margin, height - margin, width - margin - corner, height - margin)
    canvas.line(width - margin, height - margin, width - margin, height - margin - corner)

    x = 46 * mm
    draw_cover_field(canvas, "团队名称：", "星火", x, 76 * mm)
    draw_cover_field(canvas, "参赛队员：", "张驰  林世浩  赵研均", x, 61 * mm)
    draw_cover_field(canvas, "指导老师：", "祝森", x, 46 * mm)
    draw_cover_field(canvas, "日期：", "2026 年 7 月 16 日", x, 31 * mm)
    canvas.restoreState()


def draw_body_page(canvas, doc):
    canvas.saveState()
    width, height = A4
    canvas.setStrokeColor(colors.HexColor("#e5e7eb"))
    canvas.setLineWidth(0.5)
    canvas.line(18 * mm, height - 14 * mm, width - 18 * mm, height - 14 * mm)
    canvas.setFont("CN", 8.5)
    canvas.setFillColor(colors.HexColor("#6b7280"))
    canvas.drawString(18 * mm, height - 10 * mm, "灵山胜境 AI 智慧导游平台 - 产品部署和使用手册")
    canvas.drawRightString(width - 18 * mm, 10 * mm, f"第 {doc.page} 页")
    canvas.restoreState()


def main():
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    register_fonts()
    styles = build_styles()
    story = []
    add_cover(story, styles)
    add_body(story, styles)

    doc = SimpleDocTemplate(
        str(OUT_PATH),
        pagesize=A4,
        rightMargin=18 * mm,
        leftMargin=18 * mm,
        topMargin=20 * mm,
        bottomMargin=18 * mm,
        title="灵山胜境AI智慧导游平台-产品部署和使用手册",
        author="星火",
    )
    doc.build(story, onFirstPage=draw_cover, onLaterPages=draw_body_page)
    print(OUT_PATH)


if __name__ == "__main__":
    main()
