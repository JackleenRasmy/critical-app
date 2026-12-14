"""Export the critical appraisal report as PDF (ReportLab) and DOCX (python-docx)."""
from __future__ import annotations

import io
import threading
from pathlib import Path
from xml.sax.saxutils import escape

import matplotlib
from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import cm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (Image, KeepTogether, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table,
                                TableStyle)

from . import charts
from .evidence import STATUS_LABELS
from .report_blocks import build_blocks

_chart_lock = threading.Lock()
INK, MUTED, RULE, ACCENT, PAPER = "#14233b", "#6b7686", "#d9dde3", "#1f5f6b", "#f6f4ef"
ANSWER_COLOURS = {"Yes": "#1f6b54", "No": "#9b3a32", "Can't Tell": "#a8741a", "Not Applicable": "#6b7686",
                  "Narrative": "#1f5f6b", "Unanswered": "#6b7686"}


def render_charts(report: dict) -> dict:
    with _chart_lock:  # pyplot is not thread-safe
        images = {"sections": charts.section_scores_png(report["scores"]) if report["scores"] else None}
        ov = report["overall"]
        if ov.get("score") is not None:
            images["gauge"] = charts.gauge_png(ov["score"], ov.get("band", ""))
            images["contribution"] = charts.contribution_png(ov)
    return images


def _evidence_line(e: dict) -> str:
    where = f"p. {e['page']}" if e.get("page") else "page not given"
    if e.get("section"):
        where += f", {e['section']}"
    return f"{where} · {STATUS_LABELS.get(e.get('verification'), 'Not verified')}"


# ---------------------------------------------------------------------------
# PDF
# ---------------------------------------------------------------------------
def _register_fonts():
    if "AppSans" in pdfmetrics.getRegisteredFontNames():
        return
    d = Path(matplotlib.get_data_path()) / "fonts" / "ttf"
    for name, file in [("AppSans", "DejaVuSans.ttf"), ("AppSans-Bold", "DejaVuSans-Bold.ttf"),
                       ("AppSans-Italic", "DejaVuSans-Oblique.ttf"), ("AppSans-BoldItalic", "DejaVuSans-BoldOblique.ttf"),
                       ("AppSerif", "DejaVuSerif.ttf"), ("AppSerif-Bold", "DejaVuSerif-Bold.ttf"),
                       ("AppSerif-Italic", "DejaVuSerif-Italic.ttf"), ("AppSerif-BoldItalic", "DejaVuSerif-BoldItalic.ttf")]:
        pdfmetrics.registerFont(TTFont(name, str(d / file)))
    for fam in ("AppSans", "AppSerif"):
        pdfmetrics.registerFontFamily(fam, normal=fam, bold=f"{fam}-Bold", italic=f"{fam}-Italic",
                                      boldItalic=f"{fam}-BoldItalic")


def _styles():
    ink, muted = colors.HexColor(INK), colors.HexColor(MUTED)
    base = dict(fontName="AppSans", fontSize=9, leading=13.2, textColor=ink, alignment=TA_LEFT)
    return {
        "title": ParagraphStyle("title", fontName="AppSerif", fontSize=19, leading=24, textColor=ink, spaceAfter=6),
        "meta": ParagraphStyle("meta", **dict(base, textColor=muted, spaceAfter=2)),
        "h1": ParagraphStyle("h1", fontName="AppSerif", fontSize=14, leading=18, textColor=ink, spaceBefore=16,
                             spaceAfter=6, keepWithNext=1),
        "h2": ParagraphStyle("h2", fontName="AppSans-Bold", fontSize=10.2, leading=14, textColor=ink,
                             spaceBefore=11, spaceAfter=4, keepWithNext=1),
        "h3": ParagraphStyle("h3", fontName="AppSans-Bold", fontSize=8.6, leading=12, spaceBefore=7, spaceAfter=2,
                             textColor=colors.HexColor(ACCENT), keepWithNext=1),
        "p": ParagraphStyle("p", **dict(base, spaceAfter=5)),
        "small": ParagraphStyle("small", **dict(base, fontSize=7.8, leading=11, textColor=muted, spaceAfter=4)),
        "bullet": ParagraphStyle("bullet", **dict(base, leftIndent=12, bulletIndent=2, spaceAfter=2)),
        "quote": ParagraphStyle("quote", fontName="AppSerif-Italic", fontSize=8.6, leading=12.4, textColor=ink,
                                leftIndent=12, spaceAfter=1, borderPadding=0),
        "cite": ParagraphStyle("cite", **dict(base, fontSize=7.2, leading=10, textColor=muted, leftIndent=12,
                                              spaceAfter=5)),
        "cell": ParagraphStyle("cell", **dict(base, fontSize=8, leading=10.8)),
        "cellb": ParagraphStyle("cellb", **dict(base, fontSize=8, leading=10.8, fontName="AppSans-Bold")),
        "banner": ParagraphStyle("banner", **dict(base, fontName="AppSans-Bold", fontSize=8.6,
                                                  textColor=colors.white)),
    }


def _para(text, style):
    return Paragraph(escape(str(text)).replace("\n", "<br/>"), style)


def build_pdf(report: dict) -> bytes:
    _register_fonts()
    st = _styles()
    images = render_charts(report)
    width = A4[0] - 4.2 * cm
    rule = colors.HexColor(RULE)
    flow = []

    def table(headers, rows, fracs):
        data = [[_para(h, st["cellb"]) for h in headers]] + [[_para(c, st["cell"]) for c in row] for row in rows]
        t = Table(data, colWidths=[width * f for f in fracs], repeatRows=1, splitInRow=1)
        t.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eef1f3")),
            ("LINEBELOW", (0, 0), (-1, -1), 0.4, rule), ("LINEABOVE", (0, 0), (-1, 0), 0.8, colors.HexColor(INK)),
            ("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4), ("LEFTPADDING", (0, 0), (-1, -1), 5),
            ("RIGHTPADDING", (0, 0), (-1, -1), 5),
        ]))
        return t

    for blk in build_blocks(report):
        kind = blk[0]
        if kind == "title":
            flow.append(_para("CRITICAL APPRAISAL REPORT", ParagraphStyle(
                "eyebrow", fontName="AppSans-Bold", fontSize=7.5, leading=10, textColor=colors.HexColor(ACCENT),
                spaceAfter=8)))
            flow.append(_para(blk[1], st["title"]))
            flow += [_para(m, st["meta"]) for m in blk[2]]
            flow.append(Spacer(1, 6))
        elif kind == "banner":
            t = Table([[_para(blk[1], st["banner"])]], colWidths=[width])
            t.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#1f6b54" if blk[2] == "approved" else "#8a5a12")),
                ("LEFTPADDING", (0, 0), (-1, -1), 9), ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
            flow += [t, Spacer(1, 7)]
        elif kind == "h1":
            head = f'<font color="{ACCENT}">{escape(blk[1])}</font>&nbsp;&nbsp;{escape(blk[2])}' if blk[1] else escape(blk[2])
            flow.append(Paragraph(head, st["h1"]))
            line = Table([[""]], colWidths=[width], rowHeights=[2])
            line.setStyle(TableStyle([("LINEABOVE", (0, 0), (-1, 0), 0.8, colors.HexColor(INK))]))
            flow.append(line)
        elif kind in ("h2", "h3", "p", "small"):
            if blk[1]:
                flow.append(_para(blk[1], st[kind]))
        elif kind == "bullets":
            flow += [Paragraph(escape(str(x)), st["bullet"], bulletText="•") for x in blk[1] if x]
        elif kind == "kv":
            data = [[_para(k, st["cellb"]), _para(v, st["cell"])] for k, v in blk[1]]
            t = Table(data, colWidths=[width * 0.24, width * 0.76])
            t.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -1), 0.4, rule), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                                   ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                                   ("LEFTPADDING", (0, 0), (0, -1), 0)]))
            flow += [t, Spacer(1, 6)]
        elif kind == "evidence":
            for e in blk[1]:
                flow.append(KeepTogether([_para(f"“{e['quote']}”", st["quote"]),
                                          _para(_evidence_line(e), st["cite"])]))
        elif kind == "table":
            flow += [table(blk[1], blk[2], blk[3]), Spacer(1, 7)]
        elif kind == "question":
            colour = ANSWER_COLOURS.get(blk[3], MUTED)
            left = Paragraph(f"<b>{escape(blk[1])}</b>&nbsp;&nbsp;{escape(blk[2])}", st["cell"])
            right = Paragraph(f'<font color="{colour}"><b>{escape(blk[3])}</b></font><br/>'
                              f'<font size="6.6" color="{MUTED}">{escape(blk[4])}</font>', st["cell"])
            t = Table([[left, right]], colWidths=[width * 0.78, width * 0.22])
            t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), colors.HexColor(PAPER)),
                                   ("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, -1), 6),
                                   ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                                   ("LINEBEFORE", (0, 0), (0, -1), 2, colors.HexColor(colour))]))
            flow += [Spacer(1, 7), t, Spacer(1, 4)]
        elif kind == "image" and images.get(blk[1]):
            img = Image(io.BytesIO(images[blk[1]]))
            w = min(blk[2] * cm, width)
            img.drawHeight, img.drawWidth = img.imageHeight * w / img.imageWidth, w
            img.hAlign = "LEFT"
            flow += [img, Spacer(1, 6)]
        elif kind == "pagebreak":
            flow.append(PageBreak())

    def decorate(canvas, doc):
        canvas.saveState()
        canvas.setFont("AppSans", 6.8)
        canvas.setFillColor(colors.HexColor(MUTED))
        canvas.drawString(2.1 * cm, A4[1] - 1.25 * cm, "AI Critical Appraisal Assistant")
        canvas.setStrokeColor(rule)
        canvas.line(2.1 * cm, 1.5 * cm, A4[0] - 2.1 * cm, 1.5 * cm)
        canvas.drawRightString(A4[0] - 2.1 * cm, 1.1 * cm, f"Page {doc.page}")
        canvas.restoreState()

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=2.1 * cm, rightMargin=2.1 * cm, topMargin=1.9 * cm,
                            bottomMargin=2.0 * cm, title=f"Critical appraisal — {report['publication']['title'][:120]}",
                            author="AI Critical Appraisal Assistant")
    doc.build(flow, onFirstPage=decorate, onLaterPages=decorate)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# DOCX
# ---------------------------------------------------------------------------
def _rgb(hex_colour):
    return RGBColor.from_string(hex_colour.lstrip("#").upper())


def _shade(cell, hex_colour):
    tc = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), hex_colour.lstrip("#"))
    tc.append(shd)


def _borders(table, colour="D9DDE3"):
    tbl_pr = table._tbl.tblPr
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "bottom", "insideH"):
        el = OxmlElement(f"w:{edge}")
        el.set(qn("w:val"), "single")
        el.set(qn("w:sz"), "4")
        el.set(qn("w:color"), colour)
        borders.append(el)
    tbl_pr.append(borders)


def build_docx(report: dict) -> bytes:
    images = render_charts(report)
    doc = Document()
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Cm(21), Cm(29.7)
    sec.left_margin = sec.right_margin = Cm(2.1)
    sec.top_margin = sec.bottom_margin = Cm(2.0)
    usable = 21 - 4.2
    normal = doc.styles["Normal"]
    normal.font.name, normal.font.size = "Calibri", Pt(10)
    normal.font.color.rgb = _rgb(INK)
    for name, size, font in [("Title", 20, "Georgia"), ("Heading 1", 15, "Georgia"), ("Heading 2", 11.5, "Calibri"),
                             ("Heading 3", 9.5, "Calibri")]:
        s = doc.styles[name]
        s.font.name, s.font.size, s.font.bold = font, Pt(size), name in ("Heading 2", "Heading 3")
        s.font.color.rgb = _rgb(ACCENT if name == "Heading 3" else INK)
        s.element.rPr.rFonts.set(qn("w:eastAsia"), font)

    def para(text, size=10, colour=INK, italic=False, bold=False, indent=0.0, after=4, style=None):
        p = doc.add_paragraph(style=style)
        run = p.add_run(str(text))
        run.font.size, run.italic, run.bold = Pt(size), italic, bold
        run.font.color.rgb = _rgb(colour)
        p.paragraph_format.space_after = Pt(after)
        if indent:
            p.paragraph_format.left_indent = Cm(indent)
        return p

    def table(headers, rows, fracs):
        t = doc.add_table(rows=1, cols=len(headers))
        t.alignment = WD_TABLE_ALIGNMENT.CENTER
        t.autofit = False
        _borders(t)
        for i, h in enumerate(headers):
            cell = t.rows[0].cells[i]
            cell.text = ""
            r = cell.paragraphs[0].add_run(str(h))
            r.bold, r.font.size = True, Pt(8.5)
            _shade(cell, "EEF1F3")
        for row in rows:
            cells = t.add_row().cells
            for i, value in enumerate(row):
                cells[i].text = ""
                cells[i].paragraphs[0].add_run(str(value)).font.size = Pt(8.5)
        for row in t.rows:
            for i, f in enumerate(fracs):
                row.cells[i].width = Cm(usable * f)
        doc.add_paragraph().paragraph_format.space_after = Pt(2)
        return t

    for blk in build_blocks(report):
        kind = blk[0]
        if kind == "title":
            para("CRITICAL APPRAISAL REPORT", 8, ACCENT, bold=True, after=6)
            doc.add_paragraph(blk[1], style="Title")
            for m in blk[2]:
                para(m, 9.5, MUTED, after=2)
        elif kind == "banner":
            t = doc.add_table(rows=1, cols=1)
            cell = t.rows[0].cells[0]
            _shade(cell, "1F6B54" if blk[2] == "approved" else "8A5A12")
            cell.text = ""
            r = cell.paragraphs[0].add_run(blk[1])
            r.bold, r.font.size, r.font.color.rgb = True, Pt(9.5), RGBColor(255, 255, 255)
            doc.add_paragraph().paragraph_format.space_after = Pt(2)
        elif kind == "h1":
            doc.add_heading(f"{blk[1]}   {blk[2]}" if blk[1] else blk[2], level=1)
        elif kind == "h2":
            doc.add_heading(blk[1], level=2)
        elif kind == "h3":
            doc.add_heading(blk[1], level=3)
        elif kind == "p" and blk[1]:
            para(blk[1], after=6)
        elif kind == "small" and blk[1]:
            para(blk[1], 8.5, MUTED)
        elif kind == "bullets":
            for x in blk[1]:
                if x:
                    doc.add_paragraph(str(x), style="List Bullet").paragraph_format.space_after = Pt(2)
        elif kind == "kv":
            table(["Item", "Detail"], blk[1], [0.24, 0.76])
        elif kind == "evidence":
            for e in blk[1]:
                para(f"“{e['quote']}”", 9.5, INK, italic=True, indent=0.6, after=0)
                para(_evidence_line(e), 8, MUTED, indent=0.6, after=6)
        elif kind == "table":
            table(blk[1], blk[2], blk[3])
        elif kind == "question":
            t = doc.add_table(rows=1, cols=2)
            t.autofit = False
            left, right = t.rows[0].cells
            for c in (left, right):
                _shade(c, PAPER)
                c.text = ""
            r = left.paragraphs[0].add_run(blk[1] + "  ")
            r.bold, r.font.size = True, Pt(9.5)
            left.paragraphs[0].add_run(blk[2]).font.size = Pt(9.5)
            a = right.paragraphs[0].add_run(blk[3])
            a.bold, a.font.size, a.font.color.rgb = True, Pt(9.5), _rgb(ANSWER_COLOURS.get(blk[3], MUTED))
            right.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.RIGHT
            pv = right.add_paragraph()
            pv.alignment = WD_ALIGN_PARAGRAPH.RIGHT
            pr = pv.add_run(blk[4])
            pr.font.size, pr.font.color.rgb = Pt(7.5), _rgb(MUTED)
            left.width, right.width = Cm(usable * 0.76), Cm(usable * 0.24)
            doc.add_paragraph().paragraph_format.space_after = Pt(0)
        elif kind == "image" and images.get(blk[1]):
            doc.add_picture(io.BytesIO(images[blk[1]]), width=Cm(min(blk[2], usable)))
        elif kind == "pagebreak":
            doc.add_page_break()

    doc.core_properties.title = f"Critical appraisal — {report['publication']['title'][:200]}"
    doc.core_properties.author = "AI Critical Appraisal Assistant"
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
