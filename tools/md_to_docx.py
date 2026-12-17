"""Convert the solution Markdown into a styled .docx (subset of CommonMark)."""

import os
import re
import sys
from pathlib import Path

TRACE = os.environ.get("MD2DOCX_TRACE")

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor, Cm

BODY_FONT = "宋体"
HEAD_FONT = "微软雅黑"
MONO_FONT = "Consolas"

INLINE_RE = re.compile(r"(\*\*.+?\*\*|\*[^*`\n]+\*|`[^`]+`)")


def set_run_font(run, name, size=None, bold=None, color=None):
    run.font.name = name
    rpr = run._element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.append(rfonts)
    for attr in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
        rfonts.set(qn(attr), name)
    if size is not None:
        run.font.size = Pt(size)
    if bold is not None:
        run.bold = bold
    if color is not None:
        run.font.color.rgb = color


def shade(paragraph, fill):
    ppr = paragraph._p.get_or_add_pPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill)
    ppr.append(shd)


def shade_cell(cell, fill):
    tcpr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill)
    tcpr.append(shd)


def fix_table_pagination(table):
    """Repeat the header row on every page and stop rows splitting mid-page."""
    header_tr_pr = table.rows[0]._tr.get_or_add_trPr()
    tbl_header = OxmlElement("w:tblHeader")
    tbl_header.set(qn("w:val"), "true")
    header_tr_pr.append(tbl_header)
    for row in table.rows:
        tr_pr = row._tr.get_or_add_trPr()
        tr_pr.append(OxmlElement("w:cantSplit"))


def add_footer_page_numbers(doc):
    paragraph = doc.sections[0].footer.paragraphs[0]
    paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    lead = paragraph.add_run("第 ")
    set_run_font(lead, BODY_FONT, 9, color=RGBColor(0x88, 0x88, 0x88))
    run = paragraph.add_run()
    set_run_font(run, BODY_FONT, 9, color=RGBColor(0x88, 0x88, 0x88))
    begin = OxmlElement("w:fldChar")
    begin.set(qn("w:fldCharType"), "begin")
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = " PAGE "
    end = OxmlElement("w:fldChar")
    end.set(qn("w:fldCharType"), "end")
    run._r.append(begin)
    run._r.append(instr)
    run._r.append(end)
    tail = paragraph.add_run(" 页")
    set_run_font(tail, BODY_FONT, 9, color=RGBColor(0x88, 0x88, 0x88))


def emit_toc(doc, headings):
    title = doc.add_paragraph()
    title.paragraph_format.space_before = Pt(0)
    title.paragraph_format.space_after = Pt(10)
    run = title.add_run("目　录")
    set_run_font(run, HEAD_FONT, 16, bold=True, color=RGBColor(0x11, 0x11, 0x11))

    for level, text in headings:
        p = doc.add_paragraph()
        p.paragraph_format.space_before = Pt(0)
        p.paragraph_format.space_after = Pt(1 if level == 2 else 0)
        p.paragraph_format.line_spacing = 1.0
        p.paragraph_format.left_indent = Cm(0 if level == 2 else 0.9)
        run = p.add_run(text)
        if level == 2:
            set_run_font(run, HEAD_FONT, 10, bold=True, color=RGBColor(0x1A, 0x1A, 0x1A))
        else:
            set_run_font(run, BODY_FONT, 9, color=RGBColor(0x60, 0x60, 0x60))


def add_inline(paragraph, text, base_font=BODY_FONT, size=10.5):
    for part in INLINE_RE.split(text):
        if not part:
            continue
        if part.startswith("**") and part.endswith("**") and len(part) > 4:
            run = paragraph.add_run(part[2:-2])
            set_run_font(run, base_font, size, bold=True)
        elif part.startswith("*") and part.endswith("*") and len(part) > 2:
            run = paragraph.add_run(part[1:-1])
            set_run_font(run, base_font, size, color=RGBColor(0x55, 0x55, 0x55))
            run.italic = True
        elif part.startswith("`") and part.endswith("`") and len(part) > 2:
            run = paragraph.add_run(part[1:-1])
            set_run_font(run, MONO_FONT, size - 0.5, color=RGBColor(0xA0, 0x30, 0x30))
        else:
            run = paragraph.add_run(part)
            set_run_font(run, base_font, size)


def split_row(line):
    return [c.strip() for c in line.strip().strip("|").split("|")]


def convert(md_path: Path, out_path: Path):
    lines = md_path.read_text(encoding="utf-8").splitlines()

    doc = Document()
    for section in doc.sections:
        section.top_margin = Cm(2.2)
        section.bottom_margin = Cm(2.2)
        section.left_margin = Cm(2.4)
        section.right_margin = Cm(2.4)

    normal = doc.styles["Normal"]
    normal.font.name = BODY_FONT
    normal.font.size = Pt(10.5)
    normal.element.rPr.rFonts.set(qn("w:eastAsia"), BODY_FONT)
    pf = normal.paragraph_format
    pf.space_after = Pt(6)
    pf.line_spacing = 1.45

    for name, size, color in (
        ("Heading 1", 20, RGBColor(0x11, 0x11, 0x11)),
        ("Heading 2", 14, RGBColor(0x1A, 0x1A, 0x1A)),
        ("Heading 3", 12, RGBColor(0x33, 0x33, 0x33)),
        ("Heading 4", 11, RGBColor(0x44, 0x44, 0x44)),
    ):
        st = doc.styles[name]
        st.font.name = HEAD_FONT
        st.font.size = Pt(size)
        st.font.bold = True
        st.font.color.rgb = color
        rpr = st.element.get_or_add_rPr()
        rfonts = rpr.find(qn("w:rFonts"))
        if rfonts is None:
            rfonts = OxmlElement("w:rFonts")
            rpr.append(rfonts)
        for attr in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
            rfonts.set(qn(attr), HEAD_FONT)
        st.paragraph_format.space_before = Pt(14 if size >= 20 else 10)
        st.paragraph_format.space_after = Pt(6)
        st.paragraph_format.keep_with_next = True

    i = 0
    n = len(lines)
    headings = []
    for ln in lines:
        hm = re.match(r"^(#{2,3})\s+(.*)$", ln.strip())
        if hm:
            headings.append((len(hm.group(1)), re.sub(r"[`*]", "", hm.group(2)).strip()))
    toc_done = not headings

    while i < n:
        if TRACE:
            with open(TRACE, "a", encoding="utf-8") as fh:
                fh.write("%d\t%s\n" % (i, lines[i][:70]))
        raw = lines[i]
        line = raw.rstrip()
        stripped = line.strip()

        if not stripped:
            i += 1
            continue

        # fenced code block
        if stripped.startswith("```"):
            i += 1
            buf = []
            while i < n and not lines[i].strip().startswith("```"):
                buf.append(lines[i])
                i += 1
            i += 1
            for code_line in buf or [""]:
                p = doc.add_paragraph()
                p.paragraph_format.space_after = Pt(0)
                p.paragraph_format.space_before = Pt(0)
                p.paragraph_format.line_spacing = 1.05
                p.paragraph_format.left_indent = Cm(0.4)
                shade(p, "F4F5F7")
                run = p.add_run(code_line if code_line.strip() else " ")
                set_run_font(run, MONO_FONT, 8.5, color=RGBColor(0x22, 0x22, 0x22))
            # trailing breathing room
            spacer = doc.add_paragraph()
            spacer.paragraph_format.space_after = Pt(4)
            spacer.paragraph_format.line_spacing = 0.6
            continue

        # horizontal rule
        if re.fullmatch(r"-{3,}", stripped):
            p = doc.add_paragraph()
            ppr = p._p.get_or_add_pPr()
            borders = OxmlElement("w:pBdr")
            bottom = OxmlElement("w:bottom")
            bottom.set(qn("w:val"), "single")
            bottom.set(qn("w:sz"), "6")
            bottom.set(qn("w:space"), "1")
            bottom.set(qn("w:color"), "C9CDD4")
            borders.append(bottom)
            ppr.append(borders)
            p.paragraph_format.space_before = Pt(2)
            p.paragraph_format.space_after = Pt(8)
            i += 1
            continue

        # table
        if stripped.startswith("|") and stripped.endswith("|"):
            block = []
            while i < n and lines[i].strip().startswith("|"):
                block.append(lines[i].strip())
                i += 1
            rows = [split_row(r) for r in block]
            rows = [r for r in rows if not all(re.fullmatch(r":?-{2,}:?", c) for c in r)]
            if not rows:
                continue
            cols = max(len(r) for r in rows)
            table = doc.add_table(rows=0, cols=cols)
            table.style = "Table Grid"
            table.alignment = WD_TABLE_ALIGNMENT.CENTER
            for ri, row in enumerate(rows):
                cells = table.add_row().cells
                for ci in range(cols):
                    text = row[ci] if ci < len(row) else ""
                    cell = cells[ci]
                    cell.text = ""
                    p = cell.paragraphs[0]
                    p.paragraph_format.space_after = Pt(2)
                    p.paragraph_format.space_before = Pt(2)
                    p.paragraph_format.line_spacing = 1.15
                    if ri == 0:
                        shade_cell(cell, "EDF1F7")
                        for part in INLINE_RE.split(text):
                            if not part:
                                continue
                            run = p.add_run(part.strip("*`"))
                            set_run_font(run, HEAD_FONT, 9.5, bold=True)
                    else:
                        add_inline(p, text, size=9.5)
            fix_table_pagination(table)
            doc.add_paragraph().paragraph_format.space_after = Pt(2)
            continue

        # headings
        m = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if m:
            level = min(len(m.group(1)), 4)
            if level == 2 and not toc_done:
                doc.add_page_break()
                emit_toc(doc, headings)
                doc.add_page_break()
                toc_done = True
            p = doc.add_paragraph(style=f"Heading {level}")
            add_inline(p, m.group(2), base_font=HEAD_FONT, size=(20, 14, 12, 11)[level - 1])
            for run in p.runs:
                run.bold = True
            i += 1
            continue

        # blockquote: merge consecutive lines into one shaded block
        if stripped.startswith(">"):
            group = []
            while i < n and lines[i].strip().startswith(">"):
                text = lines[i].strip().lstrip(">").strip()
                if text:
                    group.append(text)
                i += 1
            for gi, text in enumerate(group):
                p = doc.add_paragraph()
                p.paragraph_format.left_indent = Cm(0.6)
                p.paragraph_format.right_indent = Cm(0.4)
                p.paragraph_format.space_before = Pt(6 if gi == 0 else 0)
                p.paragraph_format.space_after = Pt(6 if gi == len(group) - 1 else 0)
                shade(p, "F5F6F8")
                add_inline(p, text, size=10)
                for run in p.runs:
                    run.font.color.rgb = RGBColor(0x3C, 0x3C, 0x3C)
            continue

        # list items
        m = re.match(r"^(\s*)([-*+]|\d+\.)\s+(.*)$", line)
        if m:
            indent = len(m.group(1)) // 2
            marker = m.group(2)
            content = m.group(3)
            if marker in "-*+":
                p = doc.add_paragraph(style="List Bullet" if indent == 0 else "List Bullet 2")
                p.paragraph_format.space_after = Pt(3)
                p.paragraph_format.line_spacing = 1.35
                add_inline(p, content)
            else:
                # literal numbering: shared style numbering would keep counting across lists
                p = doc.add_paragraph()
                p.paragraph_format.left_indent = Cm(0.75 + 0.6 * indent)
                p.paragraph_format.first_line_indent = Cm(-0.55)
                p.paragraph_format.space_after = Pt(3)
                p.paragraph_format.line_spacing = 1.35
                add_inline(p, marker + " " + content)
            i += 1
            continue

        # paragraph
        p = doc.add_paragraph()
        p.paragraph_format.first_line_indent = Cm(0)
        add_inline(p, stripped)
        i += 1

    add_footer_page_numbers(doc)
    doc.save(out_path)
    print(f"WROTE {out_path}")


if __name__ == "__main__":
    src = Path(sys.argv[1])
    dst = Path(sys.argv[2])
    convert(src, dst)
