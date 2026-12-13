"""Build a single .docx from the REPORT markdown chapters using python-docx.

Usage (from cpu_spike_predictor/):  python REPORT/build_docx.py
Output: REPORT/CPU_SPIKE_PREDICTOR_REPORT.docx
Handles: headings (#..####), bullet lists, blockquotes, tables, fenced code,
and inline **bold** / `code` / [text](url).
"""
import os
import re
import sys
from docx import Document
from docx.shared import Pt, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH

HERE = os.path.dirname(os.path.abspath(__file__))
ORDER = [
    "01_abstract.md", "02_introduction.md", "03_problem_and_scope.md",
    "04_literature_review.md", "05_requirements.md", "06_architecture.md",
    "07_technology.md", "08_implementation.md", "09_testing_evaluation.md",
    "10_security_ethics.md", "11_commercialization.md", "12_conclusion.md",
    "99_references.md", "100_appendix_evidence.md",
]
OUT = os.path.join(HERE, "CPU_SPIKE_PREDICTOR_REPORT.docx")

LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")
BOLD_RE = re.compile(r"(\*\*.+?\*\*)")
CODE_RE = re.compile(r"(`[^`]+`)")


def clean_text(t):
    t = LINK_RE.sub(lambda m: f"{m.group(1)} ({m.group(2)})", t)
    return t


def add_inline(par, text):
    text = clean_text(text)
    # split into bold / code / plain segments
    tokens = re.split(r"(\*\*.+?\*\*|`[^`]+`)", text)
    for tok in tokens:
        if not tok:
            continue
        if tok.startswith("**") and tok.endswith("**") and len(tok) >= 4:
            run = par.add_run(tok[2:-2]); run.bold = True
        elif tok.startswith("`") and tok.endswith("`") and len(tok) >= 2:
            run = par.add_run(tok[1:-1]); run.font.name = "Consolas"
        else:
            par.add_run(tok)


def is_table_sep(line):
    return bool(re.fullmatch(r"\|[\s:|-]+\|", line.strip()))


def split_row(line):
    cells = line.strip().strip("|").split("|")
    return [c.strip() for c in cells]


def add_table(doc, rows):
    # rows: list of raw markdown lines (with header, sep, body)
    body = [r for r in rows if not is_table_sep(r)]
    if not body:
        return
    parsed = [split_row(r) for r in body]
    ncols = max(len(p) for p in parsed)
    table = doc.add_table(rows=0, cols=ncols)
    table.style = "Light Grid Accent 1"
    for i, p in enumerate(parsed):
        cells = table.add_row().cells
        for j in range(ncols):
            txt = p[j] if j < len(p) else ""
            par = cells[j].paragraphs[0]
            add_inline(par, txt)
            if i == 0:
                for run in par.runs:
                    run.bold = True


def render_md(doc, path):
    with open(path, encoding="utf-8") as fh:
        lines = fh.read().splitlines()
    i, in_code, table_buf = 0, False, []
    while i < len(lines):
        line = lines[i]
        if line.strip().startswith("```"):
            if table_buf:
                add_table(doc, table_buf); table_buf = []
            in_code = not in_code
            i += 1
            continue
        if in_code:
            par = doc.add_paragraph()
            run = par.add_run(line)
            run.font.name = "Consolas"; run.font.size = Pt(9)
            i += 1
            continue
        if line.strip().startswith("|") and line.strip().endswith("|"):
            table_buf.append(line); i += 1; continue
        if table_buf:
            add_table(doc, table_buf); table_buf = []
        s = line.strip()
        if not s:
            i += 1; continue
        m = re.match(r"(#{1,6})\s+(.*)", s)
        if m:
            level = len(m.group(1))
            doc.add_heading(clean_text(m.group(2)), level=min(level, 4))
        elif s.startswith(">"):
            par = doc.add_paragraph(style="Intense Quote")
            add_inline(par, s.lstrip(">").strip())
        elif re.match(r"[-*]\s+", s):
            par = doc.add_paragraph(style="List Bullet")
            add_inline(par, re.sub(r"^[-*]\s+", "", s))
        elif re.match(r"\d+\.\s+", s):
            par = doc.add_paragraph()
            add_inline(par, s)  # keep explicit numbering
        else:
            par = doc.add_paragraph()
            add_inline(par, s)
        i += 1
    if table_buf:
        add_table(doc, table_buf)


def main():
    doc = Document()
    # Title page
    t = doc.add_heading("CPU Spike Predictor", level=0)
    t.alignment = WD_ALIGN_PARAGRAPH.CENTER
    sub = doc.add_paragraph("Evidence-Based Academic Project Report (Draft)")
    sub.alignment = WD_ALIGN_PARAGRAPH.CENTER
    note = doc.add_paragraph(
        "Prepared against the university marking rubric. All quantitative results "
        "are reproducible and verified 2026-10-22; items marked [VERIFY] / [UNVALIDATED] "
        "require confirmation before submission."
    )
    note.alignment = WD_ALIGN_PARAGRAPH.CENTER
    for run in note.runs:
        run.italic = True
    doc.add_page_break()
    for fname in ORDER:
        path = os.path.join(HERE, fname)
        if not os.path.exists(path):
            print(f"skip missing {fname}"); continue
        render_md(doc, path)
        doc.add_page_break()
    doc.save(OUT)
    print("WROTE", OUT, os.path.getsize(OUT), "bytes")


if __name__ == "__main__":
    main()
