"""Extract text, tables, figure captions, metadata and section map from a publication PDF."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

import pymupdf


class PdfError(Exception):
    """The uploaded file cannot be used; the message is safe to show to the user."""


SECTION_PATTERNS = [
    ("abstract", r"abstract|summary"),
    ("introduction", r"introduction|background"),
    ("methods", r"(?:materials?\s+and\s+|patients\s+and\s+|subjects\s+and\s+)?methods?|methodology|study\s+design"),
    ("statistical_analysis", r"statistical\s+(?:analysis|analyses|methods)|data\s+analysis|statistics"),
    ("results", r"results|findings"),
    ("discussion", r"discussion|comment"),
    ("limitations", r"(?:strengths\s+and\s+)?limitations(?:\s+of\s+(?:the|this)\s+study)?"),
    ("conclusion", r"conclusions?|concluding\s+remarks"),
]
SECTION_LABELS = {
    "abstract": "Abstract", "introduction": "Introduction", "methods": "Methodology",
    "statistical_analysis": "Statistical Analysis", "results": "Results", "discussion": "Discussion",
    "limitations": "Limitations", "conclusion": "Conclusion",
}
RE_DOI = re.compile(r"\b(10\.\d{4,9}/[^\s\"<>\]\)]+)", re.I)
RE_PMID = re.compile(r"\bPMID:?\s*(\d{5,9})\b", re.I)
RE_CAPTION = re.compile(r"^\s*((?:Supplementary\s+)?(?:Figure|Fig\.?|Table)\s*S?\d+[A-Za-z]?)\s*[.:|\-–]?\s*(.{0,220})", re.I)


def validate_upload(uploaded, max_mb: int) -> None:
    """Reject files that are not usable PDFs before anything is stored."""
    name = (uploaded.name or "").lower()
    if not name.endswith(".pdf"):
        raise PdfError("Only PDF files are accepted.")
    if uploaded.size == 0:
        raise PdfError("The uploaded file is empty.")
    if max_mb and uploaded.size > max_mb * 1024 * 1024:  # 0 = no limit
        raise PdfError(f"The file is larger than the {max_mb} MB limit.")
    head = uploaded.read(1024)
    uploaded.seek(0)
    if b"%PDF-" not in head:
        raise PdfError("The file does not look like a PDF (missing PDF header).")


def sha256_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _table_markdown(rows) -> str:
    rows = [[("" if c is None else str(c)).replace("\n", " ").strip() for c in r] for r in rows]
    rows = [r for r in rows if any(r)]
    if len(rows) < 2 or max(len(r) for r in rows) < 2:
        return ""
    width = max(len(r) for r in rows)
    rows = [r + [""] * (width - len(r)) for r in rows]
    out = ["| " + " | ".join(rows[0]) + " |", "|" + "---|" * width]
    out += ["| " + " | ".join(r) + " |" for r in rows[1:]]
    return "\n".join(out)


def _guess_title(page) -> str:
    """Largest-font text block in the upper part of the first page."""
    best, best_size = [], 0
    for block in page.get_text("dict")["blocks"]:
        for line in block.get("lines", []):
            spans = [s for s in line["spans"] if s["text"].strip()]
            if not spans or line["bbox"][1] > page.rect.height * 0.6:
                continue
            size = round(max(s["size"] for s in spans), 1)
            text = "".join(s["text"] for s in spans).strip()
            if len(text) < 4:
                continue
            if size > best_size + 0.4:
                best, best_size = [text], size
            elif abs(size - best_size) <= 0.4:
                best.append(text)
    title = re.sub(r"\s+", " ", " ".join(best)).strip()
    return title if 15 <= len(title) <= 400 else ""


def detect_sections(pages: list) -> list:
    """Heuristic section map from headings. The AI profile step refines this."""
    found = {}
    for p in pages:
        for raw in p["text"].splitlines():
            line = raw.strip()
            if not line or len(line) > 60:
                continue
            core = re.sub(r"^(?:\d{1,2}(?:\.\d)?\.?\s+|[IVX]{1,4}\.\s+)", "", line).rstrip(":. ")
            for key, pat in SECTION_PATTERNS:
                if key not in found and re.fullmatch(pat, core, re.I):
                    found[key] = {"key": key, "label": SECTION_LABELS[key], "present": True,
                                  "start_page": p["number"], "end_page": p["number"], "heading": line,
                                  "source": "heading"}
    ordered = sorted(found.values(), key=lambda s: s["start_page"])
    for cur, nxt in zip(ordered, ordered[1:]):
        cur["end_page"] = max(cur["start_page"], nxt["start_page"])
    if ordered:
        ordered[-1]["end_page"] = max(ordered[-1]["start_page"], pages[-1]["number"])
    return [found.get(k) or {"key": k, "label": SECTION_LABELS[k], "present": False, "start_page": 0,
                             "end_page": 0, "heading": "", "source": "heading"} for k, _ in SECTION_PATTERNS]


def ingest(path) -> dict:
    """Read the whole publication. Raises PdfError for unusable files."""
    path = Path(path)
    try:
        doc = pymupdf.open(path)
    except Exception as exc:
        raise PdfError(f"The PDF could not be opened: {exc}") from exc
    with doc:
        if doc.needs_pass:
            raise PdfError("The PDF is password-protected. Upload an unprotected copy.")
        if doc.page_count == 0:
            raise PdfError("The PDF has no pages.")
        warnings, pages, tables, figures = [], [], [], []
        for number, page in enumerate(doc, start=1):
            text = page.get_text("text")
            pages.append({"number": number, "text": text, "chars": len(text.strip()),
                          "images": len(page.get_images(full=True))})
            for line in text.splitlines():
                m = RE_CAPTION.match(line)
                if m and len(line) > len(m.group(1)) + 3:
                    kind = "table" if "table" in m.group(1).lower() else "figure"
                    entry = {"page": number, "label": m.group(1).strip(), "caption": m.group(2).strip()}
                    if kind == "figure" and not any(f["label"] == entry["label"] for f in figures):
                        figures.append(entry)
            try:
                for idx, tab in enumerate(page.find_tables().tables, start=1):
                    md = _table_markdown(tab.extract())
                    if md and len(tables) < 60:
                        tables.append({"page": number, "index": idx, "markdown": md[:8000],
                                       "rows": tab.row_count, "cols": tab.col_count})
            except Exception as exc:  # table detection is best-effort
                warnings.append(f"Table detection failed on page {number}: {exc}")
        meta = dict(doc.metadata or {})
        title_guess = _guess_title(doc[0])

    total_chars = sum(p["chars"] for p in pages)
    if total_chars < 200:
        raise PdfError("No extractable text was found. The PDF appears to be a scanned image; "
                       "run OCR on it first so that evidence can be quoted and verified.")
    low = [p["number"] for p in pages if p["chars"] < 80]
    if low and len(low) >= max(2, len(pages) // 3):
        warnings.append(f"Pages {', '.join(map(str, low[:12]))} contain little or no extractable text "
                        "(possibly scanned). Evidence from those pages cannot be verified.")
    front = "\n".join(p["text"] for p in pages[:2])
    doi = RE_DOI.search(front) or RE_DOI.search("\n".join(p["text"] for p in pages))
    pmid = RE_PMID.search("\n".join(p["text"] for p in pages))
    meta_title = (meta.get("title") or "").strip()
    if len(meta_title) < 15 or meta_title.lower().endswith((".pdf", ".doc", ".docx")):
        meta_title = ""
    return {
        "page_count": len(pages), "pages": pages, "tables": tables, "figures": figures,
        "sections": detect_sections(pages), "warnings": warnings,
        "metadata": {
            "title": meta_title or title_guess, "doi": doi.group(1).rstrip(".,;") if doi else "",
            "pmid": pmid.group(1) if pmid else "",
        },
    }


def publication_text(publication) -> str:
    """Page-tagged text given to the model; page numbers are what evidence must cite."""
    parts = [f'<publication file="{publication.original_name}" pages="{publication.page_count}">']
    for p in publication.pages:
        parts.append(f'<page number="{p["number"]}">\n{p["text"].strip()}\n</page>')
    if publication.tables:
        parts.append("<extracted_tables note=\"machine-extracted; verify against the page\">")
        for t in publication.tables:
            parts.append(f'<table page="{t["page"]}" index="{t["index"]}">\n{t["markdown"]}\n</table>')
        parts.append("</extracted_tables>")
    if publication.figures:
        parts.append("<figure_captions>")
        parts += [f'<figure page="{f["page"]}" label="{f["label"]}">{f["caption"]}</figure>' for f in publication.figures]
        parts.append("</figure_captions>")
    parts.append("</publication>")
    return "\n".join(parts)
