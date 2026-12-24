"""Build the manual: docs/USER_MANUAL.md -> resources/manual/USER_MANUAL.html (built-in help)
and docs/VDT_ILI_Data_Studio_User_Manual.pdf (also copied into resources/manual)."""
import os, re, shutil, sys
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
from vdt_studio import __version__, COMPANY

MD = os.path.join(ROOT, "docs", "USER_MANUAL.md")
RES = os.path.join(ROOT, "vdt_studio", "resources", "manual")
PDF = os.path.join(ROOT, "docs", "VDT_ILI_Data_Studio_User_Manual.pdf")
CSS = """body{font-family:Segoe UI,Arial,sans-serif;font-size:10pt;max-width:1000px;margin:auto;color:#111}
h1{color:#123a5c;border-bottom:2px solid #123a5c}h2{color:#123a5c;margin-top:24px}h3{color:#1f5f8b}
table{border-collapse:collapse;margin:8px 0}td,th{border:1px solid #999;padding:3px 6px;vertical-align:top}
th{background:#123a5c;color:#fff}code,pre{font-family:Consolas,monospace;background:#f2f4f6}
pre{padding:8px;white-space:pre-wrap}img{max-width:100%;border:1px solid #bbb}"""


def html():
    import markdown
    txt = open(MD, encoding="utf-8").read()
    body = markdown.markdown(txt, extensions=["tables", "fenced_code"])
    body = re.sub(r'<img alt="([^"]*)" src="([^"]*)" />', r'<p><img src="\2" width="900"><br><i>\1</i></p>', body)
    os.makedirs(os.path.join(RES, "img"), exist_ok=True)
    for f in os.listdir(os.path.join(ROOT, "docs", "img")):
        shutil.copy(os.path.join(ROOT, "docs", "img", f), os.path.join(RES, "img", f))
    open(os.path.join(RES, "USER_MANUAL.html"), "w", encoding="utf-8", newline="\n").write(
        f"<html><head><meta charset='utf-8'><title>VDT ILI Data Studio manual</title><style>{CSS}</style></head><body>{body}</body></html>")


def inline(s):
    s = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    s = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)
    s = re.sub(r"`([^`]+)`", r"<font face='Courier'>\1</font>", s)
    s = re.sub(r"(?<![\w*])\*([^*]+)\*(?!\w)", r"<i>\1</i>", s)
    return s


def pdf():
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import (Image, KeepTogether, ListFlowable, ListItem, PageBreak, Paragraph, Preformatted,
                                    SimpleDocTemplate, Spacer, Table, TableStyle)
    ss = getSampleStyleSheet()
    body = ParagraphStyle("b", parent=ss["Normal"], fontSize=9.5, leading=12.5, spaceAfter=4)
    cell = ParagraphStyle("c", parent=body, fontSize=8, leading=10, spaceAfter=0)
    cellh = ParagraphStyle("ch", parent=cell, textColor=colors.white, fontName="Helvetica-Bold")
    h1 = ParagraphStyle("h1", parent=ss["Title"], textColor=colors.HexColor("#123a5c"))
    h2 = ParagraphStyle("h2", parent=ss["Heading2"], textColor=colors.HexColor("#123a5c"), spaceBefore=10)
    h3 = ParagraphStyle("h3", parent=ss["Heading3"], textColor=colors.HexColor("#1f5f8b"))
    code = ParagraphStyle("code", parent=ss["Code"], fontSize=7, leading=8.5, backColor=colors.HexColor("#f2f4f6"))
    W = A4[0] - 36 * mm
    el, lines, i = [], open(MD, encoding="utf-8").read().splitlines(), 0
    bullets, numbered = [], []

    def flush():
        nonlocal bullets, numbered
        if bullets:
            el.append(ListFlowable([ListItem(Paragraph(inline(b), body), leftIndent=10) for b in bullets],
                                   bulletType="bullet", start="•", leftIndent=12))
        if numbered:
            el.append(ListFlowable([ListItem(Paragraph(inline(b), body)) for b in numbered], bulletType="1",
                                   leftIndent=14))
        bullets, numbered = [], []

    first_h2 = True
    while i < len(lines):
        ln = lines[i]
        if ln.startswith("```"):
            flush(); j = i + 1; buf = []
            while j < len(lines) and not lines[j].startswith("```"):
                buf.append(lines[j]); j += 1
            el.append(Preformatted("\n".join(buf), code)); i = j + 1; continue
        if ln.startswith("|"):
            flush(); rows = []
            while i < len(lines) and lines[i].startswith("|"):
                cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                if not all(re.fullmatch(r":?-+:?", c) for c in cells):
                    rows.append(cells)
                i += 1
            n = max(len(r) for r in rows)
            data = [[Paragraph(inline(c), cellh if k == 0 else cell) for c in r + [""] * (n - len(r))]
                    for k, r in enumerate(rows)]
            t = Table(data, colWidths=[W / n] * n if n > 2 else [W * 0.32, W * 0.68], repeatRows=1)
            t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.3, colors.grey),
                                   ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#123a5c")),
                                   ("VALIGN", (0, 0), (-1, -1), "TOP")]))
            el += [t, Spacer(1, 4)]; continue
        m = re.match(r"!\[(.*)\]\((.*)\)", ln)
        if m:
            flush()
            p = os.path.join(ROOT, "docs", m.group(2))
            from reportlab.lib.utils import ImageReader
            iw, ih = ImageReader(p).getSize()
            w = W; h = w * ih / iw
            if h > 150 * mm:
                h = 150 * mm; w = h * iw / ih
            el.append(KeepTogether([Image(p, w, h), Paragraph(f"<i>{inline(m.group(1))}</i>", cell), Spacer(1, 6)]))
            i += 1; continue
        if ln.startswith("# "):
            flush(); el += [Spacer(1, 40 * mm), Paragraph(inline(ln[2:]), h1)]
        elif ln.startswith("## "):
            flush()
            if first_h2:
                el.append(PageBreak()); first_h2 = False
            el.append(Paragraph(inline(ln[3:]), h2))
        elif ln.startswith("### "):
            flush(); el.append(Paragraph(inline(ln[4:]), h3))
        elif re.match(r"^\s*- ", ln):
            bullets.append(re.sub(r"^\s*- ", "", ln))
        elif re.match(r"^\d+\. ", ln):
            numbered.append(re.sub(r"^\d+\. ", "", ln))
        elif ln.strip() == "":
            flush()
        else:
            flush(); el.append(Paragraph(inline(ln), body))
        i += 1
    flush()

    def footer(c, d):
        c.saveState(); c.setFont("Helvetica", 7.5)
        c.drawString(18 * mm, 10 * mm, f"VDT ILI Data Studio v{__version__} - User Manual - {COMPANY}")
        c.drawRightString(A4[0] - 18 * mm, 10 * mm, f"{d.page}")
        c.restoreState()

    SimpleDocTemplate(PDF, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=16 * mm,
                      bottomMargin=16 * mm, title="VDT ILI Data Studio - User Manual", author=COMPANY
                      ).build(el, onFirstPage=footer, onLaterPages=footer)
    shutil.copy(PDF, os.path.join(RES, os.path.basename(PDF)))


if __name__ == "__main__":
    html(); pdf(); print("manual built:", PDF)
