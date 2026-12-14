"""Checklist library: PDF -> validated JSON -> database, with versioning.

The appraisal agent only ever calls :func:`get_checklist_payload`, which reads
from the database. PDFs are touched only by :func:`extract_to_json`, run from
the ``load_casp`` management command or the Checklist Library admin upload.
"""
from __future__ import annotations

import json
from pathlib import Path

from django.conf import settings
from django.db import transaction

from ..models import CaspChecklist, CaspQuestion
from .casp_extractor import extract_checklist, validate_checklist


class ChecklistError(Exception):
    pass


def json_path_for(checklist: dict) -> Path:
    name = f"{checklist['design_key'] or 'unknown'}__{checklist['version'].replace(' ', '-')}.json"
    return Path(settings.CASP_JSON_DIR) / name


def extract_to_json(pdf_path, design_key=None, design_label=None, version=None) -> tuple[dict, Path]:
    """Extract + validate one PDF and write the JSON artefact. Returns (data, path)."""
    pdf_path = Path(pdf_path)
    data = extract_checklist(pdf_path)
    if design_key:
        data["design_key"] = design_key
    if design_label:
        data["design_label"] = design_label
    if version:
        data["version"] = version
    if not data["design_key"]:
        raise ChecklistError(
            f"Cannot tell which study design '{pdf_path.name}' covers. Provide a design key and label.")
    data["design_label"] = data["design_label"] or data["design_key"].replace("_", " ").title()
    data["validation"] = validate_checklist(data, pdf_path)
    out = json_path_for(data)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return data, out


@transaction.atomic
def import_json(data: dict, activate: str = "if_none", allow_failed: bool = False) -> tuple[CaspChecklist, bool]:
    """Store a checklist JSON document. Returns (checklist, created).

    ``activate``: "always", "never" or "if_none" (activate only when the study
    design has no active checklist yet).
    """
    validation = data.get("validation") or {}
    if validation.get("status") != "passed" and not allow_failed:
        raise ChecklistError(
            f"{data.get('name')}: validation status is '{validation.get('status', 'missing')}'. "
            "Checklists that do not match their source PDF are not imported.")
    src = data["source"]
    checklist, created = CaspChecklist.objects.get_or_create(
        design_key=data["design_key"], version=data["version"], source_sha256=src["sha256"],
        defaults={"design_label": data["design_label"], "name": data["name"], "source_file": src["file"]},
    )
    checklist.design_label = data["design_label"]
    checklist.name = data["name"]
    checklist.citation_year = data.get("citation_year", "")
    checklist.citation_example = data.get("citation_example", "")
    checklist.licence = data.get("licence", "")
    checklist.attribution_note = data.get("attribution_note", "")
    checklist.preamble = data.get("preamble", "")
    checklist.publisher = src.get("publisher", checklist.publisher)
    checklist.source_file = src["file"]
    checklist.source_pdf_created = src.get("pdf_created", "")
    checklist.source_page_count = src.get("page_count", 0)
    checklist.structure = data["items"]
    checklist.validation_status = validation.get("status", "unknown")
    checklist.validation_report = validation
    checklist.save()

    if created:
        per_q = validation.get("per_question", {})
        rows = []
        for order, item in enumerate(i for i in data["items"] if i["kind"] == "question"):
            rows.append(CaspQuestion(
                checklist=checklist, order=order, question_id=item["id"], number=item["number"],
                sub_id=item["sub_id"], parent_id=item["parent_id"], section_letter=item["section_letter"],
                section_title=item["section_title"], text=item["text"], guidance_label=item["guidance_label"],
                guidance=item["guidance"], supplementary=item["supplementary"],
                response_options=item["response_options"], is_answerable=item["is_answerable"],
                source_page=item["page"], validation=per_q.get(item["id"], "unknown"),
            ))
        CaspQuestion.objects.bulk_create(rows)

    has_active = CaspChecklist.objects.filter(design_key=checklist.design_key, is_active=True).exists()
    if activate == "always" or (activate == "if_none" and not has_active):
        checklist.activate()
    return checklist, created


def import_json_file(path, **kwargs):
    return import_json(json.loads(Path(path).read_text(encoding="utf-8")), **kwargs)


def available_designs() -> list[dict]:
    """Study designs that currently have an active checklist."""
    return [
        {"design_key": c.design_key, "label": c.design_label, "checklist": c.name, "version": c.version, "id": c.pk}
        for c in CaspChecklist.objects.filter(is_active=True).order_by("design_label")
    ]


def get_checklist_payload(checklist: CaspChecklist, question_ids=None) -> dict:
    """Checklist content for the appraisal agent, read from the database."""
    stems = {q.question_id: q.text for q in checklist.questions.filter(is_answerable=False)}
    questions = []
    for q in checklist.questions.filter(is_answerable=True):
        if question_ids is not None and q.question_id not in question_ids:
            continue
        questions.append({
            "question_id": q.question_id,
            "section": f"Section {q.section_letter}: {q.section_title}".strip(": "),
            "parent_question": stems.get(q.parent_id, ""),
            "question": q.text,
            "guidance_label": q.guidance_label,
            "guidance": [("- " if g["type"] == "bullet" else "") + g["text"] for g in q.guidance],
            "supplementary": q.supplementary,
            "response_options": q.response_options,
        })
    return {
        "checklist": checklist.name, "version": checklist.version, "design": checklist.design_label,
        "preamble": checklist.preamble, "questions": questions,
    }
