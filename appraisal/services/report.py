"""Assemble the final critical appraisal report (sections A–K) from the database.

One dictionary feeds the on-screen preview, the PDF export and the DOCX export,
so all three always show the same content.
"""
from __future__ import annotations

from django.utils import timezone

from . import evidence as ev, scoring

PROVENANCE_LABELS = {"ai": "AI-generated", "human_confirmed": "Human-confirmed", "human_edited": "Human-edited"}
REPORT_SECTIONS = [
    ("A", "Publication Overview"), ("B", "Executive Summary"), ("C", "Study Design Classification"),
    ("D", "Structured Study Summary"), ("E", "CASP Checklist Assessment"),
    ("F", "Section-by-Section Quality Scores"), ("G", "Overall Publication Score"),
    ("H", "Study Strengths and Limitations"), ("I", "Potential Sources of Bias"),
    ("J", "Overall Critical Appraisal and Clinical Relevance"),
    ("K", "Recommendations and Areas for Further Investigation"),
]


def calculation_text(row) -> str:
    """Plain-language arithmetic behind one section score."""
    if not row.applicable:
        return "Not applicable — excluded from the overall score and not penalised."
    counts = {}
    for c in row.criteria:
        counts[c["effective_rating"]] = counts.get(c["effective_rating"], 0) + 1
    scoreable = sum(counts.get(k, 0) for k in scoring.RATING_VALUES)
    if row.ai_score is None or not scoreable:
        return "Not scored — no criterion could be rated on evidence verified in the publication."
    parts = [f"{counts[k]} {scoring.RATING_LABELS[k].lower()} (×{scoring.RATING_VALUES[k]:g})"
             for k in scoring.RATING_VALUES if counts.get(k)]
    text = (f"AI-derived score {row.ai_score:g} = 100 × weighted mean of {scoreable} scoreable criteria: "
            + ", ".join(parts) + ".")
    extras = []
    if counts.get("not_applicable"):
        extras.append(f"{counts['not_applicable']} not applicable (excluded)")
    if counts.get("unverified"):
        extras.append(f"{counts['unverified']} excluded because the supporting quotation could not be verified")
    if counts.get("missing"):
        extras.append(f"{counts['missing']} not rated")
    if extras:
        text += " " + "; ".join(extras).capitalize() + "."
    if row.provenance == "human_edited" and row.score != row.ai_score:
        text += f" A reviewer set the score to {row.score:g}."
    return text


def build(appraisal) -> dict:
    pub, checklist = appraisal.publication, appraisal.checklist
    answers = list(appraisal.casp_answers.select_related("question"))
    scores = list(appraisal.section_scores.all())
    overall = appraisal.overall or {}
    synthesis = appraisal.synthesis or {}
    summary = (appraisal.summary or {}).get("fields", [])

    # E. CASP assessment grouped by checklist section, with parent stems kept.
    casp_sections, counts = [], {a: 0 for a in ["Yes", "No", "Can't Tell", "Not Applicable", "Unanswered"]}
    if checklist:
        by_q = {a.question_id: a for a in answers}
        stems = {q.question_id: q.text for q in checklist.questions.all() if not q.is_answerable}
        current = None
        for q in checklist.questions.all():
            if current is None or current["letter"] != q.section_letter:
                current = {"letter": q.section_letter, "title": q.section_title, "items": []}
                casp_sections.append(current)
            if not q.is_answerable:
                continue
            a = by_q.get(q.pk)
            answer = a.answer if a else ""
            is_open = q.is_open_question
            if not is_open:
                counts[answer if answer in counts else "Unanswered"] += 1
            current["items"].append({
                "id": a.pk if a else None, "question_id": q.question_id, "label": q.label, "text": q.text,
                "parent_text": stems.get(q.parent_id, ""), "guidance_label": q.guidance_label,
                "guidance": q.guidance, "supplementary": q.supplementary, "is_open": is_open,
                "answer": "Narrative" if is_open and a and a.explanation else answer,
                "ai_answer": a.ai_answer if a else "", "explanation": a.explanation if a else "",
                "missing": a.ai_missing_information if a else "", "evidence": a.evidence if a else [],
                "provenance": a.provenance if a else "ai",
                "provenance_label": PROVENANCE_LABELS[a.provenance if a else "ai"],
                "reviewed_by": a.reviewed_by if a else "", "reviewer_note": a.reviewer_note if a else "",
                "attention": a.error if a else "No assessment has been generated for this question.",
                "deep_analysis": a.deep_analysis if a else "", "deep_evidence": a.deep_evidence if a else [],
                "modified": a.is_modified if a else False,
            })

    # F. Section scores
    weights = {r["key"]: r for r in overall.get("rows", [])}
    score_rows = []
    for s in scores:
        w = weights.get(s.section_key, {})
        score_rows.append({
            "id": s.pk, "key": s.section_key, "label": scoring.SECTION_LABELS.get(s.section_key, s.section_key),
            "applicable": s.applicable, "not_applicable_reason": s.not_applicable_reason,
            "score": s.score, "ai_score": s.ai_score, "band": scoring.band(s.score),
            "methodology_score": s.methodology_score, "reporting_score": s.reporting_score,
            "criteria": [dict(c, rating_label=scoring.RATING_LABELS.get(c["effective_rating"], "Not rated"))
                         for c in s.criteria],
            "explanation": s.explanation, "calculation": calculation_text(s),
            "methodology_vs_reporting": s.methodology_vs_reporting, "strengths": s.strengths,
            "weaknesses": s.weaknesses, "missing_information": s.missing_information,
            "recommendations": s.recommendations, "flags": s.flags, "attention": s.error,
            "provenance": s.provenance, "provenance_label": PROVENANCE_LABELS[s.provenance],
            "reviewed_by": s.reviewed_by, "reviewer_note": s.reviewer_note,
            "deep_analysis": s.deep_analysis, "deep_evidence": s.deep_evidence,
            "weight": w.get("weight"), "normalised_weight": w.get("normalised_weight"),
            "contribution": w.get("contribution"), "excluded_reason": w.get("excluded_reason", ""),
            "evidence_count": s.evidence_count,
        })
    labels = scoring.SECTION_LABELS
    all_evidence = ([a.evidence for a in answers] + [c["evidence"] for s in scores for c in s.criteria]
                    + [f.get("evidence", []) for f in summary]
                    + [i.get("evidence", []) for k in ("strengths", "limitations", "biases")
                       for i in synthesis.get(k, [])] + [appraisal.design_evidence])
    human_items = sum(1 for a in answers if a.provenance != "ai") + sum(1 for s in scores if s.provenance != "ai")

    return {
        "sections_index": REPORT_SECTIONS,
        "generated_at": timezone.now(),
        "appraisal_id": appraisal.pk,
        "status": {
            "review_status": appraisal.review_status, "label": appraisal.get_review_status_display(),
            "approved": appraisal.is_approved, "approved_by": appraisal.approved_by,
            "approved_at": appraisal.approved_at, "approval_note": appraisal.approval_note,
            "human_items": human_items, "total_items": len(answers) + len(scores),
            "banner": (f"Human-approved by {appraisal.approved_by}" if appraisal.is_approved else
                       "Under human review — not yet approved" if appraisal.review_status == "in_review" else
                       "AI-generated draft — not reviewed by a human"),
        },
        "publication": {
            "title": pub.display_title, "authors": pub.authors, "journal": pub.journal, "year": pub.year,
            "doi": pub.doi, "pmid": pub.pmid, "file": pub.original_name, "pages": pub.page_count,
            "tables": len(pub.tables), "figures": len(pub.figures), "sections": pub.sections,
            "warnings": pub.extraction_warnings, "provenance": pub.metadata_provenance,
        },
        "design": {
            "label": checklist.design_label if checklist else "", "description": appraisal.design_description,
            "confidence": appraisal.design_confidence, "rationale": appraisal.design_rationale,
            "evidence": appraisal.design_evidence, "alternatives": appraisal.design_alternatives,
            "source": appraisal.design_source,
            "source_label": "Confirmed by the user" if appraisal.design_source == "user" else "Identified by the AI",
        },
        "checklist": {
            "name": checklist.name if checklist else "", "version": checklist.version if checklist else "",
            "publisher": checklist.publisher if checklist else "", "licence": checklist.licence if checklist else "",
            "source_file": checklist.source_file if checklist else "",
            "preamble": checklist.preamble if checklist else "",
        },
        "local_context": appraisal.local_context,
        "summary": summary, "summary_provenance": PROVENANCE_LABELS.get(
            (appraisal.part_status or {}).get("summary", "ai"), "AI-generated"),
        "casp": {"sections": [s for s in casp_sections if s["items"]], "counts": counts},
        "scores": score_rows,
        "overall": dict(overall, strongest_labels=[labels[k] for k in overall.get("strongest", [])],
                        weakest_labels=[labels[k] for k in overall.get("weakest", [])]),
        "synthesis": synthesis, "synthesis_provenance": PROVENANCE_LABELS.get(
            (appraisal.part_status or {}).get("synthesis", "ai"), "AI-generated"),
        "evidence_stats": ev.summarise(all_evidence),
        "evidence_labels": ev.STATUS_LABELS,
        "disclaimer": scoring.DISCLAIMER,
        "usage": appraisal.usage,
    }
