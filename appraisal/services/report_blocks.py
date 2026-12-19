"""Turn the report dictionary into a flat list of layout blocks.

The PDF and DOCX exporters both render this list, which keeps the two formats
identical in content and order.

Block shapes
    ("title", title, [meta lines])        ("banner", text, tone)
    ("h1", letter, text)  ("h2", text)    ("h3", text)
    ("p", text)  ("small", text)          ("bullets", [text])
    ("kv", [(key, value)])                ("evidence", [evidence dict])
    ("table", [headers], [[cells]], [column fractions])
    ("question", label, question text, answer, provenance label)
    ("image", key, width in cm)           ("pagebreak",)
"""
from __future__ import annotations

import re

from django.utils import timezone

DETAILS = ("summary", "full")


def _fmt(v, suffix=""):
    return "—" if v is None else f"{v:g}{suffix}"


def _dt(value):
    return timezone.localtime(value).strftime("%d %B %Y, %H:%M") if value else ""


def _brief(text: str, limit: int = 220) -> str:
    """First sentence of ``text``, shortened at a word boundary if still long."""
    text = " ".join((text or "").split())
    first = re.split(r"(?<=[.!?])\s+(?=[A-Z(])", text, maxsplit=1)[0]
    if len(first) <= limit:
        return first
    return first[:limit].rsplit(" ", 1)[0].rstrip(",;:") + "…"


def _header(r: dict) -> list:
    pub, st = r["publication"], r["status"]
    meta = []
    if pub["authors"]:
        meta.append(", ".join(pub["authors"][:12]) + (" et al." if len(pub["authors"]) > 12 else ""))
    cite = " · ".join(x for x in [pub["journal"], pub["year"], f"DOI {pub['doi']}" if pub["doi"] else "",
                                  f"PMID {pub['pmid']}" if pub["pmid"] else ""] if x)
    if cite:
        meta.append(cite)
    return [("title", pub["title"], meta),
            ("small", f"Report generated {_dt(r['generated_at'])} · Appraisal #{r['appraisal_id']} · "
                      f"{st['human_items']} of {st['total_items']} assessed items reviewed by a human · "
                      f"Checklist: {r['checklist']['name']} (version {r['checklist']['version']})")]


def build_blocks(r: dict, detail: str = "summary") -> list:
    """``detail``: "summary" (short report, the default) or "full" (every explanation and quotation)."""
    if detail != "full":
        return _summary_blocks(r)
    pub, st, ov, syn = r["publication"], r["status"], r["overall"], r["synthesis"]
    b = _header(r)

    # A
    b.append(("h1", "A", "Publication Overview"))
    b.append(("kv", [
        ("Title", pub["title"]), ("Authors", ", ".join(pub["authors"]) or "Not identified in the publication"),
        ("Journal", pub["journal"] or "Not identified"), ("Year", pub["year"] or "Not identified"),
        ("DOI", pub["doi"] or "Not found in the publication"), ("PMID", pub["pmid"] or "Not found in the publication"),
        ("Source file", f"{pub['file']} ({pub['pages']} pages; {pub['tables']} tables and "
                        f"{pub['figures']} figure captions detected)"),
    ]))
    present = [s for s in pub["sections"] if s.get("present")]
    if present:
        b.append(("table", ["Publication section", "Heading as printed", "Pages"],
                  [[s["label"], s["heading"] or "(no separate heading)",
                    f"{s['start_page']}" + (f"–{s['end_page']}" if s["end_page"] != s["start_page"] else "")]
                   for s in present], [0.3, 0.5, 0.2]))
    absent = [s["label"] for s in pub["sections"] if not s.get("present")]
    if absent:
        b.append(("small", "Not identified as a distinct section: " + ", ".join(absent) + "."))
    for w in pub["warnings"]:
        b.append(("small", "Extraction note: " + w))

    # B
    b.append(("h1", "B", "Executive Summary"))
    b.append(("p", syn.get("executive_summary") or "Not generated."))

    # C
    d = r["design"]
    b.append(("h1", "C", "Study Design Classification"))
    conf = f"{round(d['confidence'] * 100)}%" if d["confidence"] is not None else "—"
    b.append(("kv", [("Study design", d["label"]), ("Description", d["description"] or "—"),
                     ("Classification", f"{d['source_label']} (AI confidence {conf})"),
                     ("CASP checklist applied", f"{r['checklist']['name']} — version {r['checklist']['version']}")]))
    if d["rationale"]:
        b.append(("p", d["rationale"]))
    b.append(("evidence", d["evidence"]))

    # D
    b.append(("h1", "D", "Structured Study Summary"))
    b.append(("small", r["summary_provenance"]))
    for f in r["summary"]:
        b.append(("h3", f["label"]))
        b.append(("p", f["text"] or f.get("note") or "Not generated."))
        if not f.get("reported", True):
            b.append(("small", "Not reported in the publication."))
        b.append(("evidence", f["evidence"]))

    # E
    c = r["casp"]
    b.append(("h1", "E", "CASP Checklist Assessment"))
    b.append(("small", f"{r['checklist']['name']} (version {r['checklist']['version']}), "
                       f"{r['checklist']['publisher']}. Question wording is reproduced from the original checklist. "
                       "Answers, explanations and evidence are produced by this application, not by CASP."))
    cnt = c["counts"]
    b.append(("table", ["Yes", "No", "Can't Tell", "Not Applicable", "Unanswered"],
              [[str(cnt[k]) for k in ["Yes", "No", "Can't Tell", "Not Applicable", "Unanswered"]]],
              [0.2, 0.2, 0.2, 0.2, 0.2]))
    if r["local_context"]:
        b.append(("small", "Reader's population / setting supplied for applicability questions: " + r["local_context"]))
    for sec in c["sections"]:
        b.append(("h2", f"Section {sec['letter']}: {sec['title']}"))
        for it in sec["items"]:
            q = (it["parent_text"] + " — " if it["parent_text"] else "") + it["text"].replace("\n", " ")
            b.append(("question", it["label"], q, it["answer"] or "Unanswered", it["provenance_label"]))
            if it["explanation"]:
                b.append(("p", it["explanation"]))
            if it["missing"]:
                b.append(("small", "Missing information: " + it["missing"]))
            if it["reviewer_note"]:
                b.append(("small", f"Reviewer note ({it['reviewed_by'] or 'reviewer'}): {it['reviewer_note']}"))
            if it["modified"] and it["ai_answer"] and it["ai_answer"] != it["answer"]:
                b.append(("small", f"Original AI answer: {it['ai_answer']}."))
            if it["attention"]:
                b.append(("small", "Attention: " + it["attention"]))
            b.append(("evidence", it["evidence"]))

    # F
    b.append(("h1", "F", "Section-by-Section Quality Scores"))
    b.append(("small", "Application-defined criteria; each is rated from quoted evidence and the score is computed "
                       "from the ratings (met = 1, partially met = 0.5, not met = 0, not reported = 0; not applicable "
                       "criteria excluded). M = methodology sub-score, R = reporting sub-score."))
    b.append(("image", "sections", 16.0))
    b.append(("table", ["Section", "Score", "M", "R", "Status"],
              [[s["label"], _fmt(s["score"]) if s["applicable"] else "N/A", _fmt(s["methodology_score"]),
                _fmt(s["reporting_score"]), s["provenance_label"]] for s in r["scores"]],
              [0.42, 0.12, 0.1, 0.1, 0.26]))
    for s in r["scores"]:
        head = "Not applicable" if not s["applicable"] else ("Not scored" if s["score"] is None else f"{s['score']:g} / 100")
        b.append(("h2", f"{s['label']} — {head}"))
        b.append(("small", s["provenance_label"] + (f" by {s['reviewed_by']}" if s["reviewed_by"] else "")))
        if not s["applicable"]:
            b.append(("p", s["not_applicable_reason"] or "Not applicable to this publication."))
            continue
        if s["attention"]:
            b.append(("small", "Attention: " + s["attention"]))
        if s["explanation"]:
            b.append(("p", s["explanation"]))
        b.append(("small", s["calculation"]))
        if s["methodology_vs_reporting"]:
            b.append(("p", "Methodology versus reporting: " + s["methodology_vs_reporting"]))
        if s["criteria"]:
            b.append(("table", ["Criterion", "Type", "Rating", "Justification"],
                      [[cr["text"], cr["kind"].capitalize(), cr["rating_label"], cr["justification"]]
                       for cr in s["criteria"]], [0.36, 0.13, 0.15, 0.36]))
        for title, key in [("Strengths", "strengths"), ("Weaknesses", "weaknesses"),
                           ("Missing or insufficient information", "missing_information"),
                           ("Recommendations for improvement", "recommendations")]:
            if s[key]:
                b.append(("h3", title))
                b.append(("bullets", s[key]))
        for f in s["flags"]:
            b.append(("small", "Note: " + f))
        if s["reviewer_note"]:
            b.append(("small", f"Reviewer note: {s['reviewer_note']}"))
        ev = [e for cr in s["criteria"] for e in cr["evidence"]]
        if ev:
            b.append(("h3", "Supporting evidence"))
            b.append(("evidence", ev))

    # G
    b.append(("h1", "G", "Overall Publication Score"))
    if ov.get("score") is None:
        b.append(("p", "An overall score could not be calculated because no section was scored."))
    else:
        b.append(("image", "gauge", 5.0))
        b.append(("p", f"Overall publication score: {ov['score']:g} out of 100 ({ov['band']})."
                       + (" Includes reviewer-adjusted section scores." if ov.get("human_adjusted") else "")))
        b.append(("small", ov["formula"]))
        b.append(("table", ["Section", "Score", "Weight", "Normalised weight", "Contribution"],
                  [[row["label"], _fmt(row["score"]) if not row["excluded_reason"] else "Excluded",
                    _fmt(row["weight"]), _fmt(row["normalised_weight"], "%"), _fmt(row["contribution"])]
                   for row in ov["rows"]] + [["Overall", "", "", "100%", f"{ov['score']:g}"]],
                  [0.4, 0.13, 0.13, 0.19, 0.15]))
        b.append(("image", "contribution", 16.0))
        if ov.get("strongest_labels"):
            b.append(("p", "Strongest sections: " + ", ".join(ov["strongest_labels"]) + ". Weakest sections: "
                           + ", ".join(ov["weakest_labels"]) + "."))
        if syn.get("score_justification"):
            b.append(("p", syn["score_justification"]))
        b.append(("small", "Bands (application-defined descriptors): High ≥ 85, Good 70–84, Moderate 50–69, "
                           "Low < 50." + (" Section weights have been customised by an administrator."
                                          if ov.get("weights_customised") else "")))

    # H
    b.append(("h1", "H", "Study Strengths and Limitations"))
    for title, key in [("Strengths", "strengths"), ("Limitations", "limitations")]:
        b.append(("h2", title))
        if not syn.get(key):
            b.append(("p", "None identified." if syn else "Not generated."))
        for item in syn.get(key, []):
            b.append(("bullets", [item["point"]]))
            b.append(("evidence", item["evidence"]))

    # I
    b.append(("h1", "I", "Potential Sources of Bias"))
    if not syn.get("biases"):
        b.append(("p", "None identified." if syn else "Not generated."))
    for item in syn.get("biases", []):
        b.append(("h3", item["bias_type"]))
        b.append(("p", item["explanation"]))
        b.append(("small", "Likely impact: " + item["likely_impact"]))
        b.append(("evidence", item["evidence"]))

    # J
    b.append(("h1", "J", "Overall Critical Appraisal and Clinical Relevance"))
    b.append(("h2", "Overall critical appraisal"))
    b.append(("p", syn.get("overall_appraisal") or "Not generated."))
    b.append(("h2", "Clinical relevance"))
    b.append(("p", syn.get("clinical_relevance") or "Not generated."))

    # K
    b.append(("h1", "K", "Recommendations and Areas for Further Investigation"))
    b.append(("h2", "Recommendations"))
    b.append(("bullets", syn.get("recommendations") or ["Not generated."]))
    b.append(("h2", "Areas requiring further investigation"))
    b.append(("bullets", syn.get("further_investigation") or ["Not generated."]))

    # Provenance
    es = r["evidence_stats"]
    b.append(("h1", "", "Provenance and Verification"))
    b.append(("kv", [
        ("Review status", st["banner"] + (f" ({_dt(st['approved_at'])})" if st["approved"] else "")),
        ("Approval note", st["approval_note"] or "—"),
        ("Evidence quotations", f"{es['total']} in total; {es['verified'] + es['verified_other_page']} verified "
                                f"verbatim in the publication text, {es['approximate']} approximate matches, "
                                f"{es['unverified']} not found in the extracted text"),
        ("Checklist source", f"{r['checklist']['source_file']} — {r['checklist']['publisher']}"),
        ("Checklist licence", r["checklist"]["licence"] or "—"),
    ]))
    return b


def _summary_blocks(r: dict) -> list:
    """Short report: the conclusions and the answers, without the per-item explanations and quotations."""
    pub, st, ov, syn, d, c = r["publication"], r["status"], r["overall"], r["synthesis"], r["design"], r["casp"]
    b = _header(r)
    b.append(("small", "Summary report. The full report adds the reasoning and quoted evidence for every answer, "
                       "the scoring criteria and the score calculation."))

    # A
    b.append(("h1", "A", "Publication and Study Design"))
    conf = f"{round(d['confidence'] * 100)}%" if d["confidence"] is not None else "—"
    b.append(("kv", [
        ("Authors", (", ".join(pub["authors"][:6]) + (" et al." if len(pub["authors"]) > 6 else ""))
                    or "Not identified in the publication"),
        ("Source", " · ".join(x for x in [pub["journal"], pub["year"]] if x) or "Not identified"),
        ("Study design", d["label"] + (f" — {d['description']}" if d["description"] else "")),
        ("Classification", f"{d['source_label']} (AI confidence {conf})"),
        ("CASP checklist", f"{r['checklist']['name']} (version {r['checklist']['version']})"),
    ]))

    # B
    b.append(("h1", "B", "Executive Summary"))
    b.append(("p", syn.get("executive_summary") or "Not generated."))

    # C
    b.append(("h1", "C", "Study at a Glance"))
    b.append(("kv", [(f["label"], (_brief(f["text"], 320) if f["text"] else (f.get("note") or "Not generated."))
                      + ("" if f.get("reported", True) else " (Not reported in the publication.)"))
                     for f in r["summary"]]))

    # D
    b.append(("h1", "D", "CASP Checklist"))
    cnt = c["counts"]
    b.append(("table", ["Yes", "No", "Can't Tell", "Not Applicable", "Unanswered"],
              [[str(cnt[k]) for k in ["Yes", "No", "Can't Tell", "Not Applicable", "Unanswered"]]],
              [0.2, 0.2, 0.2, 0.2, 0.2]))
    rows = []
    for sec in c["sections"]:
        for it in sec["items"]:
            q = (it["parent_text"] + " — " if it["parent_text"] else "") + it["text"].replace("\n", " ")
            rows.append([it["label"], q, it["answer"] or "Unanswered", _brief(it["explanation"])])
    b.append(("table", ["#", "Question", "Answer", "Key reason"], rows, [0.07, 0.43, 0.14, 0.36]))

    # E
    b.append(("h1", "E", "Quality Scores"))
    if ov.get("score") is None:
        b.append(("p", "An overall score could not be calculated because no section was scored."))
    else:
        b.append(("image", "gauge", 5.0))
        b.append(("p", f"Overall publication score: {ov['score']:g} out of 100 ({ov['band']})."
                       + (" Includes reviewer-adjusted section scores." if ov.get("human_adjusted") else "")
                       + (" Strongest: " + ", ".join(ov["strongest_labels"]) + ". Weakest: "
                          + ", ".join(ov["weakest_labels"]) + "." if ov.get("strongest_labels") else "")))
    b.append(("table", ["Section", "Score", "Methodology", "Reporting"],
              [[s["label"], _fmt(s["score"]) if s["applicable"] else "N/A", _fmt(s["methodology_score"]),
                _fmt(s["reporting_score"])] for s in r["scores"]], [0.46, 0.18, 0.18, 0.18]))

    # F
    b.append(("h1", "F", "Strengths, Limitations and Bias"))
    for title, key in [("Strengths", "strengths"), ("Limitations", "limitations")]:
        b.append(("h2", title))
        b.append(("bullets", [i["point"] for i in syn.get(key, [])] or ["None identified." if syn else "Not generated."]))
    b.append(("h2", "Potential sources of bias"))
    if syn.get("biases"):
        b.append(("table", ["Bias", "Likely impact", "Why"],
                  [[i["bias_type"], _brief(i["likely_impact"], 120), _brief(i["explanation"])] for i in syn["biases"]],
                  [0.22, 0.30, 0.48]))
    else:
        b.append(("p", "None identified." if syn else "Not generated."))

    # G
    b.append(("h1", "G", "Conclusion and Recommendations"))
    b.append(("h2", "Overall appraisal"))
    b.append(("p", syn.get("overall_appraisal") or "Not generated."))
    b.append(("h2", "Clinical relevance"))
    b.append(("p", syn.get("clinical_relevance") or "Not generated."))
    b.append(("h2", "Recommendations"))
    b.append(("bullets", syn.get("recommendations") or ["Not generated."]))

    return b

