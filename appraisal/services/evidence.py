"""Verify that evidence quoted by the AI really appears in the publication.

Every quote the model returns is checked against the extracted page text. The
result is stored with the quote and shown in the UI and the exported report,
so an appraisal conclusion can always be traced to (or shown not to be
traceable to) the source document.

Statuses
    verified             quote found on the cited page
    verified_other_page  quote found, but on a different page (page corrected)
    approximate          most of the quote's wording found (paraphrase / OCR noise)
    unverified           not found in the publication text
"""
from __future__ import annotations

import re
import unicodedata

STATUS_LABELS = {
    "verified": "Verified in source",
    "verified_other_page": "Verified (page corrected)",
    "approximate": "Approximate match",
    "unverified": "Not found in source text",
}
SUPPORTING = ("verified", "verified_other_page", "approximate")
_ELLIPSIS = re.compile(r"\s*(?:\[\s*(?:\.\.\.|…)\s*\]|\.\.\.+|…)\s*")


def _key(text: str) -> str:
    """Letters and digits only, lower-case: robust to line wraps, hyphenation and quote styles."""
    text = unicodedata.normalize("NFKC", text or "").lower()
    return "".join(ch for ch in text if ch.isalnum())


class PageIndex:
    def __init__(self, pages: list):
        self.pages = [(p["number"], _key(p["text"])) for p in pages]
        self.count = len(self.pages)

    def find(self, fragment_key: str, prefer: int | None):
        for number, key in self.pages:
            if number == prefer and fragment_key in key:
                return number
        for number, key in self.pages:
            if fragment_key in key:
                return number
        return None

    def shingle_ratio(self, quote: str) -> tuple[float, int | None]:
        words = re.findall(r"\w+", unicodedata.normalize("NFKC", quote).lower())
        if len(words) < 6:
            return 0.0, None
        shingles = ["".join(words[i:i + 5]) for i in range(len(words) - 4)]
        best, best_page = 0.0, None
        for number, key in self.pages:
            hit = sum(1 for s in shingles if s in key) / len(shingles)
            if hit > best:
                best, best_page = hit, number
        return best, best_page


def verify_one(item: dict, index: PageIndex) -> dict:
    quote = (item.get("quote") or "").strip().strip("\"“”'")
    try:
        cited = int(item.get("page") or 0)
    except (TypeError, ValueError):
        cited = 0
    out = {"quote": quote, "page": cited, "cited_page": cited, "section": (item.get("section") or "").strip(),
           "verification": "unverified"}
    fragments = [f for f in (_key(part) for part in _ELLIPSIS.split(quote)) if len(f) >= 12]
    if not fragments:
        return out
    hits = [index.find(f, cited) for f in fragments]
    if all(h is not None for h in hits):
        page = hits[0]
        out["page"] = page
        out["verification"] = "verified" if page == cited else "verified_other_page"
        return out
    ratio, page = index.shingle_ratio(quote)
    if ratio >= 0.7 and page:
        out["page"], out["verification"] = page, "approximate"
    return out


def verify_list(evidence, index: PageIndex) -> list:
    seen, out = set(), []
    for item in evidence or []:
        if not isinstance(item, dict):
            continue
        checked = verify_one(item, index)
        if not checked["quote"] or checked["quote"] in seen:
            continue
        seen.add(checked["quote"])
        out.append(checked)
    return out


def text_occurs(value: str, index: PageIndex) -> bool:
    """True when ``value`` (e.g. a DOI or title) is present in the publication text."""
    key = _key(value)
    return bool(key) and index.find(key, None) is not None


def summarise(evidence_lists) -> dict:
    counts = {k: 0 for k in STATUS_LABELS}
    for ev in evidence_lists:
        for e in ev or []:
            counts[e.get("verification", "unverified")] = counts.get(e.get("verification", "unverified"), 0) + 1
    total = sum(counts.values())
    counts["total"] = total
    counts["supported"] = sum(counts[k] for k in SUPPORTING)
    counts["supported_pct"] = round(100 * counts["supported"] / total) if total else None
    return counts


def locate(page_text: str, quote: str):
    """Character span of ``quote`` inside ``page_text`` (ignoring spacing/punctuation), or None."""
    positions, chars = [], []
    for i, ch in enumerate(page_text):
        for sub in unicodedata.normalize("NFKC", ch).lower():
            if sub.isalnum():
                positions.append(i)
                chars.append(sub)
    key = "".join(chars)
    spans = []
    for part in _ELLIPSIS.split(quote or ""):
        frag = _key(part)
        if len(frag) < 12:
            continue
        at = key.find(frag)
        if at >= 0:
            spans.append((positions[at], positions[at + len(frag) - 1] + 1))
    return spans
