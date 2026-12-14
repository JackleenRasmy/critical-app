"""Extract CASP checklists from the official PDF files into structured JSON.

Design goals
------------
* Wording is never invented or paraphrased: every string placed in the JSON is
  text read from the PDF (only line-wraps are joined and runs of whitespace
  collapsed).
* The document structure is preserved: sections, question numbering
  (including sub-questions such as 4(a), 6.1 and parent stems), the guidance
  label ("CONSIDER:" / "CONSIDER WHETHER:"), bullet vs paragraph guidance,
  interleaved "Notes to support interpretation" blocks, and the response
  options printed for each question.
* ``validate_checklist`` re-reads the PDF with a *second, independent* text
  extractor (pdfminer via pdfplumber) and checks every extracted string
  verbatim, plus a coverage check proving no checklist text was dropped.

This module is only used at import/administration time. The running
application reads checklists from the database.
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf

EXTRACTOR_VERSION = "1.0"

# Filename fragment -> (design key, human label). Most specific first.
DESIGN_REGISTRY = [
    ("systematic-reviews-meta-analysis-rct", "systematic_review_meta_analysis_rct",
     "Systematic Review with Meta-Analysis of RCTs"),
    ("systematic-reviews-observational", "systematic_review_observational",
     "Systematic Review of Observational Studies"),
    ("systematic-reviews", "systematic_review", "Systematic Review"),
    ("randomised-controlled-trials", "rct", "Randomised Controlled Trial"),
    ("cohort", "cohort", "Cohort Study"),
    ("case-control", "case_control", "Case-Control Study"),
    ("cross-sectional", "cross_sectional", "Descriptive / Cross-Sectional Study"),
    ("qualitative", "qualitative", "Qualitative Study"),
    ("diagnostic", "diagnostic", "Diagnostic Test Study"),
    ("economic-evaluation", "economic_evaluation", "Economic Evaluation"),
    ("clinical-prediction-rule", "clinical_prediction_rule", "Clinical Prediction Rule"),
]

BULLETS = "••●‣"
RE_SECTION = re.compile(r"^Section\s+([A-Z])\s*:?\s*(.*)$")
RE_CONSIDER = re.compile(r"^CONSIDER(\s+WHETHER)?\s*:?$")
RE_STOP = re.compile(r"^(APPRAISAL SUMMARY|CASP General SR Checklist: Collation|Referencing recommendation)")
RE_NOTES = re.compile(r"^Notes to support")
RE_REMEMBER = re.compile(r"^Remember:")
RE_OPTION = re.compile(r"^(Yes|No|Can[’']t\s+Tell)$", re.I)
RE_Q_DEC = re.compile(r"^(\d{1,2})\.(\d)\s+(\S.*)$")
RE_Q_SUB = re.compile(r"^(\d{1,2})\s*\.?\s*\(?([a-d])\)\s*(.*)$")
RE_Q_NUM = re.compile(r"^(\d{1,2})\.\s*(.*)$")
RE_SUB = re.compile(r"^\(?([a-d])\)\s*(.*)$")
RE_BARE_NUM = re.compile(r"^\d{1,2}$")
RE_MARKER = re.compile(r"^(\d{1,2}\.?|\(?[a-d]\))$")
MONTHS = "January|February|March|April|May|June|July|August|September|October|November|December"


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


@dataclass
class Line:
    page: int
    text: str
    x0: float
    x1: float
    y0: float
    y1: float
    bullet: bool = False
    gap_before: bool = False  # blank line / vertical gap precedes this line


@dataclass
class Buffer:
    """Accumulates guidance / note lines and turns them into items."""
    lines: list = field(default_factory=list)

    def add(self, line: Line):
        self.lines.append(line)

    def pop_trailing_paragraph(self) -> list:
        """Remove and return the last run of lines not separated by a gap."""
        if not self.lines:
            return []
        idx = len(self.lines) - 1
        while idx > 0 and not self.lines[idx].gap_before and not self.lines[idx].bullet:
            idx -= 1
        tail = self.lines[idx:]
        self.lines = self.lines[:idx]
        return tail

    def items(self, right_edge: float) -> list:
        """Group lines into bullet / paragraph items using layout geometry."""
        out, cur, cur_line, marker_x = [], None, None, None
        for ln in self.lines:
            if ln.bullet:
                if not ln.text:
                    continue  # stray empty bullet marker
                cur = {"type": "bullet", "text": ln.text, "page": ln.page}
                out.append(cur)
                marker_x = ln.x0
            elif cur is not None and cur["type"] == "bullet" and ln.x0 > marker_x + 4:
                cur["text"] = _join(cur["text"], ln.text)  # wrapped bullet text is indented
            elif (cur is not None and cur["type"] == "text" and cur_line is not None
                  and not ln.gap_before and _wrapped(cur_line, ln, right_edge)):
                cur["text"] = _join(cur["text"], ln.text)
            else:
                cur = {"type": "text", "text": ln.text, "page": ln.page}
                out.append(cur)
            cur_line = ln
        for it in out:
            it["text"] = _clean(it["text"])
        return [it for it in out if it["text"]]


def _join(a: str, b: str) -> str:
    """Join two wrapped lines; a word hyphenated at the line end stays unspaced."""
    if re.search(r"\w-$", a) and b[:1].isalpha():
        return a + b
    return (a + " " + b).strip()


def _wrapped(prev: Line, nxt: Line, right_edge: float) -> bool:
    """True if ``nxt`` continues ``prev``'s paragraph (first word did not fit)."""
    if prev.page != nxt.page:
        return True
    if prev.text[-1:] in ".?:" and nxt.text[:1].isupper():
        return False  # a finished sentence followed by a new one: separate paragraph
    first = nxt.text.split(" ")[0]
    char_w = (prev.x1 - prev.x0) / max(len(prev.text), 1)
    return prev.x1 + char_w * (len(first) + 1) > right_edge - 6


def read_lines(pdf_path: Path) -> list:
    """Read layout lines (reading order) with coordinates from the PDF."""
    lines = []
    with pymupdf.open(pdf_path) as doc:
        for pno, page in enumerate(doc, start=1):
            raw = []
            for block in page.get_text("dict")["blocks"]:
                for ln in block.get("lines", []):
                    text = "".join(s["text"] for s in ln["spans"])
                    x0, y0, x1, y1 = ln["bbox"]
                    raw.append((text, x0, y0, x1, y1))
            first_text_seen, gap, prev = False, False, None
            for text, x0, y0, x1, y1 in raw:
                stripped = text.strip()
                if not stripped:
                    gap = True
                    continue
                if not first_text_seen:
                    first_text_seen = True
                    if stripped == str(pno):  # running page number
                        gap = False
                        continue
                if prev is not None and y0 - prev.y1 > 1.2 * (y1 - y0):
                    gap = True
                bullet = stripped[0] in BULLETS
                body = stripped.lstrip(BULLETS).strip() if bullet else stripped
                # A marker ("•", "4.", "a)") laid out as its own line on the same
                # baseline as the following text belongs to that text.
                if prev is not None and prev.page == pno and abs(prev.y0 - y0) < 3 and x0 > prev.x0 and (
                        (prev.bullet and not prev.text) or RE_MARKER.match(prev.text)):
                    prev.text = _clean(prev.text + " " + body) if not prev.bullet else body
                    prev.x1 = x1
                    if not prev.bullet:
                        prev.x0 = min(prev.x0, x0)
                    gap = False
                    continue
                prev = Line(pno, _clean(body), x0, x1, y0, y1, bullet=bullet, gap_before=gap)
                lines.append(prev)
                gap = False
    return lines


def _design_from_filename(name: str):
    low = name.lower()
    for frag, key, label in DESIGN_REGISTRY:
        if frag in low:
            return key, label
    return None, None


def _version_from_filename(name: str) -> str:
    stem = Path(name).stem
    m = re.search(rf"(?:({MONTHS})\s+)?(20\d{{2}})\s*$", stem)
    if not m:
        return "unversioned"
    return f"{m.group(1)} {m.group(2)}" if m.group(1) else m.group(2)


class _Parser:
    def __init__(self, lines):
        self.lines = lines
        self.items = []          # document-order sequence of section/question/note
        self.unparsed = []
        self.section = {"letter": "", "title": ""}
        self.q = None            # question currently being built
        self.buf = None          # active Buffer (guidance or note)
        self.buf_owner = None
        self.state = "idle"
        self.last_num = 0
        self.last_sub = ""
        self.q_gap = False
        self.guidance_right = max((l.x1 for l in lines), default=0)

    # -- helpers ---------------------------------------------------------
    def _new_question(self, number, sub, text, line, decimal=None):
        qid = f"{number}.{decimal}" if decimal else f"{number}{sub}"
        self.q = {
            "kind": "question", "id": qid, "number": number, "sub_id": sub or (decimal or ""),
            "parent_id": "", "section_letter": self.section["letter"],
            "section_title": self.section["title"], "text": text, "is_answerable": True,
            "response_options": [], "guidance_label": "", "guidance": [],
            "supplementary": [], "page": line.page,
        }
        if decimal or sub:
            self.q["parent_id"] = str(number)
        self.items.append(self.q)
        self.last_num, self.last_sub = number, sub
        self.state, self.q_gap = "qtext", False

    def _flush_buffer(self):
        if self.buf is not None and self.buf_owner is not None:
            key = "guidance" if self.buf_owner["kind"] == "question" else "content"
            self.buf_owner[key] = self.buf.items(self.guidance_right)
        self.buf, self.buf_owner = None, None

    def _question_start(self, line, i):
        """Return True if ``line`` opens a new (sub-)question; guards on sequence."""
        t = line.text
        m = RE_Q_DEC.match(t)
        if m and int(m.group(1)) == self.last_num:
            self._flush_buffer()
            self._new_question(int(m.group(1)), "", m.group(3), line, decimal=m.group(2))
            return True
        m = RE_Q_SUB.match(t)
        if m and int(m.group(1)) in (self.last_num, self.last_num + 1):
            self._flush_buffer()
            self._new_question(int(m.group(1)), m.group(2), m.group(3), line)
            return True
        m = RE_Q_NUM.match(t)
        if m and not RE_Q_DEC.match(t) and int(m.group(1)) == self.last_num + 1:
            self._flush_buffer()
            self._new_question(int(m.group(1)), "", m.group(2), line)
            return True
        if RE_BARE_NUM.match(t) and int(t) in (self.last_num, self.last_num + 1):
            nxt = self.lines[i + 1] if i + 1 < len(self.lines) else None
            if nxt is not None and RE_SUB.match(nxt.text):
                self.last_num = int(t)
                self.pending_bare = True
                return "skip"
        return False

    def _options_ahead(self, i) -> bool:
        for nxt in self.lines[i + 1:i + 10]:
            if RE_OPTION.match(nxt.text):
                return True
            if RE_CONSIDER.match(nxt.text) or RE_SECTION.match(nxt.text):
                return False
        return False

    # -- main loop -------------------------------------------------------
    def run(self):
        i, started = 0, False
        while i < len(self.lines):
            line = self.lines[i]
            t = line.text
            if not started:
                if RE_SECTION.match(t):
                    started = True
                else:
                    i += 1
                    continue
            if RE_STOP.match(t) and not line.bullet:
                break
            m = RE_SECTION.match(t)
            if m and not line.bullet:
                self._flush_buffer()
                self.section = {"letter": m.group(1), "title": m.group(2).strip()}
                self.sec_item = {"kind": "section", "letter": m.group(1),
                                 "title": m.group(2).strip(), "page": line.page}
                self.items.append(self.sec_item)
                self.q, self.state = None, "section"
                i += 1
                continue
            if RE_NOTES.match(t) or RE_REMEMBER.match(t):
                self._flush_buffer()
                note = {"kind": "note", "section_letter": self.section["letter"],
                        "after_question_id": self.q["id"] if self.q else "",
                        "content": [], "page": line.page}
                self.items.append(note)
                self.buf, self.buf_owner = Buffer(), note
                line.bullet = False
                self.buf.add(line)
                self.state = "note"
                i += 1
                continue
            if RE_OPTION.match(t) and not line.bullet:
                opts = []
                while i < len(self.lines) and RE_OPTION.match(self.lines[i].text):
                    opts.append(self.lines[i].text)
                    i += 1
                if self.state in ("guidance", "note") and self.buf is not None:
                    # Response boxes with no numbered stem: the preceding
                    # paragraph is an un-numbered question.
                    tail = self.buf.pop_trailing_paragraph()
                    self._flush_buffer()
                    if tail:
                        self._new_question(0, "", " ".join(l.text for l in tail), tail[0])
                        self.q["id"], self.q["number"] = "final", None
                        self.last_num = self.q_prev_num
                if self.q is not None:
                    self.q["response_options"] = opts
                self.state = "after_options"
                continue
            if RE_CONSIDER.match(t) and self.q is not None and not line.bullet:
                self._flush_buffer()
                self.q["guidance_label"] = t
                self.buf, self.buf_owner = Buffer(), self.q
                self.state = "guidance"
                i += 1
                continue

            self.q_prev_num = self.last_num
            if self.state in ("idle", "section", "after_options", "guidance", "note", "qtext") and not line.bullet:
                started_q = self._question_start(line, i)
                if started_q == "skip":
                    i += 1
                    continue
                if started_q:
                    i += 1
                    continue
                msub = RE_SUB.match(t)
                if msub and self.last_num and (
                        self.state in ("qtext", "after_options")
                        or getattr(self, "pending_bare", False) or self._options_ahead(i)):
                    self.pending_bare = False
                    if self.state == "qtext" and self.q is not None and not self.q["text"]:
                        # "5." immediately followed by "(a) ..." -> question 5a
                        self.q["id"] = f"{self.q['number']}{msub.group(1)}"
                        self.q["sub_id"], self.q["parent_id"] = msub.group(1), str(self.q["number"])
                        self.q["text"] = msub.group(2)
                        self.last_sub = msub.group(1)
                    else:
                        if self.state == "qtext" and self.q is not None:
                            self.q["is_answerable"] = False  # parent stem
                        self._flush_buffer()
                        self._new_question(self.last_num, msub.group(1), msub.group(2), line)
                    i += 1
                    continue

            if self.state == "qtext":
                if line.gap_before and self.q["text"]:
                    self.q["text"] += "\n" + t
                else:
                    self.q["text"] = _join(self.q["text"], t)
            elif self.state == "section":
                if line.gap_before:
                    self.state = "idle"
                    self.unparsed.append({"page": line.page, "text": t})
                else:
                    self.sec_item["title"] = _clean(_join(self.sec_item["title"], t))
                    self.section["title"] = self.sec_item["title"]
            elif self.state in ("guidance", "note"):
                self.buf.add(line)
            elif self.state == "after_options" and self.q is not None:
                self.q["supplementary"].append(t)
            else:
                self.unparsed.append({"page": line.page, "text": t})
            i += 1
        self._flush_buffer()
        for it in self.items:
            if it["kind"] == "question":
                it["text"] = "\n".join(_clean(p) for p in it["text"].split("\n") if p.strip())
        return self.items, self.unparsed


def extract_checklist(pdf_path) -> dict:
    """Parse one CASP PDF into the structured checklist dictionary."""
    pdf_path = Path(pdf_path)
    lines = read_lines(pdf_path)
    design_key, design_label = _design_from_filename(pdf_path.name)

    # Title block and preamble (page 1)
    p1 = [l for l in lines if l.page == 1]
    title_parts, preamble_parts, mode = [], [], None
    for l in p1:
        if l.text.startswith("CASP Checklist"):
            mode = "title"
            title_parts.append(l.text)
        elif l.text.startswith("During critical appraisal"):
            mode = "preamble"
            preamble_parts.append(l.text)
        elif l.text.startswith("Reviewer Name"):
            break
        elif mode == "title":
            title_parts.append(l.text)
        elif mode == "preamble":
            preamble_parts.append(l.text)
    full_text = "\n".join(l.text for l in lines)
    flat = _clean(full_text)
    cite = re.search(r"Critical Appraisal Skills Programme \((\d{4})\)\..*?Accessed: insert date accessed\.", flat)
    licence = re.search(r"©CASP this work is licensed.*?by-nc-sa/4\.0/", flat)
    attribution = re.search(r"This material has been developed by .*?\(CASP\)", flat)

    items, unparsed = _Parser(lines).run()
    with pymupdf.open(pdf_path) as doc:
        meta, page_count = dict(doc.metadata or {}), doc.page_count
    return {
        "schema": "casp-checklist/1",
        "extractor_version": EXTRACTOR_VERSION,
        "design_key": design_key,
        "design_label": design_label,
        "name": _clean(" ".join(title_parts)),
        "version": _version_from_filename(pdf_path.name),
        "citation_year": cite.group(1) if cite else "",
        "citation_example": cite.group(0) if cite else "",
        "licence": licence.group(0) if licence else "",
        "attribution_note": attribution.group(0) if attribution else "",
        "preamble": _clean(" ".join(preamble_parts)),
        "source": {
            "publisher": "Critical Appraisal Skills Programme (CASP)",
            "file": pdf_path.name,
            "sha256": hashlib.sha256(pdf_path.read_bytes()).hexdigest(),
            "page_count": page_count,
            "pdf_created": (meta.get("creationDate") or "")[2:10],
            "pdf_title": meta.get("title") or "",
        },
        "items": items,
        "unparsed": unparsed,
    }


# ---------------------------------------------------------------------------
# Validation against the original PDF
# ---------------------------------------------------------------------------
def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = text.translate({ord(c): None for c in BULLETS})
    return re.sub(r"\s+", "", text)


def _independent_text(pdf_path: Path) -> str:
    import pdfplumber
    with pdfplumber.open(pdf_path) as pdf:
        return "\n".join((p.extract_text() or "") for p in pdf.pages)


def _pieces(checklist: dict):
    """Yield (owner_id, field, text) for every extracted string, in document order."""
    for it in checklist["items"]:
        if it["kind"] == "section":
            yield f"section {it['letter']}", "title", it["title"]
        elif it["kind"] == "question":
            qid = f"Q{it['id']}"
            yield qid, "text", it["text"]
            for s in it["supplementary"]:
                yield qid, "supplementary", s
            if it["guidance_label"]:
                yield qid, "guidance_label", it["guidance_label"]
            for g in it["guidance"]:
                yield qid, "guidance", g["text"]
        else:
            for c in it["content"]:
                yield f"note after Q{it['after_question_id']}", "note", c["text"]


RESIDUAL_OK = re.compile(r"^(\d+|\.|\(?[a-d]\)|Yes|No|Can[’']tTell|Section[A-Z]:?)*$", re.I)


def validate_checklist(checklist: dict, pdf_path) -> dict:
    """Check the extracted checklist against its source PDF.

    1. Verbatim: every extracted string must occur in the PDF text as read by
       an independent extractor (pdfminer); the primary extractor is used only
       as a fallback and reported as such.
    2. Coverage: walking the PDF's checklist region in order, the only text
       left over after removing the extracted strings may be numbering,
       page numbers and the printed response boxes.
    3. Structure: question numbering is contiguous; the number of printed
       response-box groups and "CONSIDER" labels equals what was extracted.
    """
    pdf_path = Path(pdf_path)
    errors, warnings, per_question = [], [], {}
    with pymupdf.open(pdf_path) as doc:
        primary_raw = "\n".join(p.get_text("text") for p in doc)
    primary = _norm(primary_raw)
    try:
        independent = _norm(_independent_text(pdf_path))
    except Exception as exc:  # pragma: no cover - defensive
        independent = ""
        warnings.append(f"Independent extractor unavailable: {exc}")

    if hashlib.sha256(pdf_path.read_bytes()).hexdigest() != checklist["source"]["sha256"]:
        errors.append("Source PDF checksum does not match the checksum recorded in the JSON.")

    # --- 1. verbatim -------------------------------------------------------
    n_ind = n_prim = 0
    for owner, fld, text in _pieces(checklist):
        n = _norm(text)
        if not n:
            errors.append(f"{owner}: empty {fld}")
            status = "empty"
        elif independent and n in independent:
            status, n_ind = "verified", n_ind + 1
        elif n in primary:
            status, n_prim = "verified_primary_only", n_prim + 1
        else:
            status = "mismatch"
            errors.append(f"{owner}: {fld} not found verbatim in PDF: {text[:90]!r}")
        if owner.startswith("Q"):
            cur = per_question.setdefault(owner[1:], "verified")
            rank = {"verified": 0, "verified_primary_only": 1, "mismatch": 2, "empty": 2}
            if rank[status] > rank[cur]:
                per_question[owner[1:]] = status

    # --- 2. coverage -------------------------------------------------------
    start = re.search(r"Section\s*A", primary_raw)
    stop = RE_STOP.pattern.strip("^")
    stop_m = re.search(stop, primary_raw[start.start():] if start else primary_raw)
    region_raw = primary_raw[start.start(): start.start() + stop_m.start()] if start and stop_m else primary_raw
    # drop running page numbers (first non-blank line of each page)
    region = _norm(region_raw)
    cursor, residual = 0, []
    for owner, fld, text in _pieces(checklist):
        n = _norm(text)
        if not n:
            continue
        pos = region.find(n, cursor)
        if pos < 0:
            # page numbers may split a string in the raw stream; tolerate digits
            pat = r"\d{0,2}".join(re.escape(ch) for ch in n) if len(n) < 400 else None
            m = re.compile(pat).search(region, cursor) if pat else None
            if not m:
                errors.append(f"{owner}: {fld} is out of document order or missing in coverage walk")
                continue
            pos, end = m.start(), m.end()
        else:
            end = pos + len(n)
        residual.append(region[cursor:pos])
        cursor = end
    residual.append(region[cursor:])
    leftovers = [r for r in residual if r and not RESIDUAL_OK.match(r)]
    for r in leftovers:
        errors.append(f"Checklist text present in the PDF but not extracted: {r[:120]!r}")

    # --- 3. structure ------------------------------------------------------
    questions = [it for it in checklist["items"] if it["kind"] == "question"]
    numbers = sorted({q["number"] for q in questions if q["number"]})
    if numbers != list(range(1, len(numbers) + 1)):
        errors.append(f"Question numbering is not contiguous: {numbers}")
    opt_groups = len(re.findall(r"Yes\s*No\s*Can[’']t\s*Tell", region_raw, re.I))
    with_opts = sum(1 for q in questions if q["response_options"])
    if opt_groups != with_opts:
        errors.append(f"PDF prints {opt_groups} response-box groups but {with_opts} questions carry options.")
    consider_pdf = len(re.findall(r"^\s*CONSIDER", region_raw, re.M))
    consider_json = sum(1 for q in questions if q["guidance_label"])
    if consider_pdf != consider_json:
        errors.append(f"PDF has {consider_pdf} CONSIDER blocks but {consider_json} were extracted.")
    for q in questions:
        if q["guidance_label"] and not q["guidance"]:
            errors.append(f"Q{q['id']}: guidance label without guidance text")
    if checklist.get("unparsed"):
        errors.append(f"{len(checklist['unparsed'])} line(s) could not be assigned: "
                      + "; ".join(u["text"][:60] for u in checklist["unparsed"][:5]))
    if not checklist.get("design_key"):
        warnings.append("Study design could not be derived from the file name; set it on import.")

    answerable = [q for q in questions if q["is_answerable"]]
    for q in answerable:
        if not q["response_options"]:
            warnings.append(f"Q{q['id']} has no printed response boxes in the PDF (open question).")
    return {
        "status": "passed" if not errors else "failed",
        "errors": errors,
        "warnings": warnings,
        "per_question": per_question,
        "stats": {
            "sections": sum(1 for it in checklist["items"] if it["kind"] == "section"),
            "questions_total": len(questions),
            "questions_answerable": len(answerable),
            "questions_with_guidance": consider_json,
            "notes": sum(1 for it in checklist["items"] if it["kind"] == "note"),
            "strings_verified_independent": n_ind,
            "strings_verified_primary_only": n_prim,
            "response_box_groups_in_pdf": opt_groups,
        },
    }
