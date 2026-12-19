from __future__ import annotations

import logging
import re
import tempfile
from pathlib import Path

from django.conf import settings
from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.text import slugify
from django.views.decorators.http import require_GET, require_POST

from .context import reviewer_name
from .models import Appraisal, CaspAnswer, CaspChecklist, Publication, ScoringProfile, SectionScore
from .services import agent, casp_store, evidence as ev, exporters, pdf_ingest, report as report_service, scoring
from .services.report_blocks import DETAILS, build_blocks

log = logging.getLogger("appraisal.views")
TABS = [("overview", "Study information"), ("summary", "Structured summary"), ("casp", "CASP assessment"),
        ("scores", "Section scores"), ("report", "Final report")]


def _actor(request) -> str:
    return reviewer_name(request) or "Unnamed reviewer"


def _back(request, appraisal, tab="overview", anchor=""):
    url = request.POST.get("next") or f"/appraisals/{appraisal.pk}/{tab}/"
    return redirect(url + (f"#{anchor}" if anchor and "#" not in url else ""))


def _editable(request, appraisal) -> bool:
    """Guard for every change to an appraisal's content."""
    if appraisal.is_busy:
        messages.error(request, "An analysis is running for this appraisal. Wait until it finishes.")
        return False
    if appraisal.is_approved:
        messages.error(request, "This report is approved. Reopen the review to make changes.")
        return False
    if not appraisal.checklist_id:
        messages.error(request, "The study design has not been confirmed yet.")
        return False
    return True


# ---------------------------------------------------------------------------
# Workspace and upload
# ---------------------------------------------------------------------------
def workspace(request):
    if request.method == "POST":
        return _upload(request)
    appraisals = Appraisal.objects.select_related("publication", "checklist")[:100]
    for a in appraisals:
        agent.recover_if_stale(a)
    return render(request, "appraisal/workspace.html", {
        "appraisals": appraisals, "designs": casp_store.available_designs(),
        "max_mb": settings.MAX_UPLOAD_MB, "nav": "workspace"})


def _upload(request):
    uploaded = request.FILES.get("publication")
    if not uploaded:
        messages.error(request, "Choose a PDF file to upload.")
        return redirect("workspace")
    if not casp_store.available_designs():
        messages.error(request, "No CASP checklists are loaded. Run `python manage.py load_casp` first.")
        return redirect("workspace")
    try:
        pdf_ingest.validate_upload(uploaded, settings.MAX_UPLOAD_MB)
    except pdf_ingest.PdfError as exc:
        messages.error(request, str(exc))
        return redirect("workspace")
    name = Path(uploaded.name).name[:200]
    safe = (slugify(Path(name).stem)[:80] or "publication") + ".pdf"
    pub = Publication(original_name=name, size_bytes=uploaded.size)
    pub.file.save(safe, uploaded, save=False)
    pub.sha256 = pdf_ingest.sha256_file(pub.file.path)
    try:  # fail fast on unreadable PDFs, before any AI call
        data = pdf_ingest.ingest(pub.file.path)
    except pdf_ingest.PdfError as exc:
        pub.file.delete(save=False)
        messages.error(request, str(exc))
        return redirect("workspace")
    pub.page_count, pub.pages, pub.tables, pub.figures = data["page_count"], data["pages"], data["tables"], data["figures"]
    pub.sections, pub.extraction_warnings = data["sections"], data["warnings"]
    m = data["metadata"]
    pub.title, pub.doi, pub.pmid = m["title"], m["doi"], m["pmid"]
    pub.metadata_provenance = {k: "pdf" for k in ("title", "doi", "pmid") if m[k]}
    pub.save()

    appraisal = Appraisal(publication=pub, local_context=request.POST.get("local_context", "").strip()[:4000],
                          completed_stages=["ingest"])
    forced = request.POST.get("design_key", "")
    if forced:
        checklist = CaspChecklist.active_for(forced)
        if checklist:
            appraisal.design_key, appraisal.design_source = forced, "user"
    appraisal.save()
    appraisal.log(_actor(request), "uploaded", f"{name} ({pub.page_count} pages)")
    agent.start(appraisal, "pipeline")
    return redirect("appraisal", pk=appraisal.pk, tab="overview")


# ---------------------------------------------------------------------------
# Appraisal workspace
# ---------------------------------------------------------------------------
def appraisal_detail(request, pk, tab="overview"):
    appraisal = get_object_or_404(Appraisal.objects.select_related("publication", "checklist"), pk=pk)
    agent.recover_if_stale(appraisal)
    if tab not in dict(TABS):
        raise Http404
    ctx = {"appraisal": appraisal, "pub": appraisal.publication, "tab": tab, "tabs": TABS, "nav": "workspace",
           "designs": casp_store.available_designs(), "answers": CaspAnswer.ANSWERS,
           "threshold": settings.APPRAISAL["DESIGN_CONFIDENCE_THRESHOLD"]}
    if appraisal.checklist_id and not appraisal.is_busy:
        rep = report_service.build(appraisal)
        ctx["report"] = rep
        if tab == "report":
            detail = request.GET.get("detail") if request.GET.get("detail") in DETAILS else "summary"
            ctx["detail"] = detail
            ctx["blocks"] = [{"kind": b[0], "v": b[1:]} for b in build_blocks(rep, detail)]
        if tab == "scores":
            ctx["profile"] = scoring.get_profile(appraisal.checklist.design_key)
    ctx["events"] = appraisal.events.all()[:12]
    return render(request, "appraisal/appraisal.html", ctx)


@require_GET
def appraisal_status(request, pk):
    appraisal = get_object_or_404(Appraisal, pk=pk)
    agent.recover_if_stale(appraisal)
    return JsonResponse({"status": appraisal.status, "stage": appraisal.stage, "detail": appraisal.stage_detail,
                         "progress": appraisal.progress, "error": appraisal.error,
                         "completed": appraisal.completed_stages})


@require_POST
def confirm_design(request, pk):
    appraisal = get_object_or_404(Appraisal, pk=pk)
    if appraisal.is_busy:
        messages.error(request, "An analysis is already running.")
        return _back(request, appraisal)
    checklist = CaspChecklist.active_for(request.POST.get("design_key", ""))
    if not checklist:
        messages.error(request, "Select one of the available study designs.")
        return _back(request, appraisal)
    if appraisal.is_approved:
        messages.error(request, "Reopen the review before changing the study design.")
        return _back(request, appraisal)
    changed = appraisal.checklist_id not in (None, checklist.pk)
    appraisal.checklist, appraisal.design_key, appraisal.design_source = checklist, checklist.design_key, "user"
    if changed or appraisal.casp_answers.exists():
        # A different checklist invalidates everything produced with the old one.
        appraisal.casp_answers.all().delete()
        appraisal.section_scores.all().delete()
        appraisal.summary, appraisal.synthesis, appraisal.overall = {}, {}, {}
        appraisal.completed_stages = [s for s in appraisal.completed_stages if s in ("ingest", "profile")]
        appraisal.review_status = Appraisal.Review.AI_DRAFT
    appraisal.save()
    appraisal.log(_actor(request), "design_confirmed", f"{checklist.design_label} — {checklist.name}")
    agent.start(appraisal, "pipeline")
    return redirect("appraisal", pk=appraisal.pk, tab="overview")


@require_POST
def retry(request, pk):
    appraisal = get_object_or_404(Appraisal, pk=pk)
    if not appraisal.is_busy:
        appraisal.log(_actor(request), "retry", "Resumed the analysis")
        agent.start(appraisal, "pipeline")
    return redirect("appraisal", pk=appraisal.pk, tab="overview")


@require_POST
def delete_appraisal(request, pk):
    appraisal = get_object_or_404(Appraisal, pk=pk)
    if appraisal.is_busy:
        messages.error(request, "Wait for the running analysis to finish before deleting.")
        return redirect("appraisal", pk=pk, tab="overview")
    pub = appraisal.publication
    appraisal.delete()
    if not pub.appraisals.exists():
        pub.file.delete(save=False)
        pub.delete()
    messages.success(request, "The appraisal was deleted.")
    return redirect("workspace")


# ---------------------------------------------------------------------------
# Interactive review: CASP answers
# ---------------------------------------------------------------------------
@require_POST
def casp_update(request, pk, answer_id):
    appraisal = get_object_or_404(Appraisal, pk=pk)
    row = get_object_or_404(CaspAnswer.objects.select_related("question"), pk=answer_id, appraisal=appraisal)
    anchor = f"q-{row.pk}"
    if not _editable(request, appraisal):
        return _back(request, appraisal, "casp", anchor)
    action = request.POST.get("action", "save")
    who = _actor(request)
    if action in ("deep", "regenerate"):
        appraisal.log(who, f"casp_{action}", row.question.label)
        if action == "deep":
            agent.start(appraisal, "deep_casp", answer_id=row.pk)
        else:
            appraisal.touch_review()
            agent.start(appraisal, "casp", question_ids=[row.question.question_id])
        return _back(request, appraisal, "casp", anchor)
    if action == "reset":
        row.answer, row.explanation, row.reviewer_note = row.ai_answer, row.ai_explanation, ""
        row.provenance, row.reviewed_by, row.reviewed_at = "ai", "", None
        row.save()
        appraisal.log(who, "casp_reset", row.question.label)
    else:
        answer = request.POST.get("answer", row.answer)
        explanation = request.POST.get("explanation", row.explanation).strip()
        if row.question.is_open_question:
            answer = row.answer or "Not Applicable"
        elif answer not in CaspAnswer.ANSWERS:
            messages.error(request, "Choose Yes, No, Can't Tell or Not Applicable.")
            return _back(request, appraisal, "casp", anchor)
        if not explanation:
            messages.error(request, "An explanation is required for every answer.")
            return _back(request, appraisal, "casp", anchor)
        changed = answer != row.ai_answer or explanation != row.ai_explanation
        detail = f"{row.question.label}: {row.answer or '—'} → {answer}" if answer != row.answer else row.question.label
        row.answer, row.explanation = answer, explanation
        row.reviewer_note = request.POST.get("reviewer_note", "").strip()
        row.provenance = "human_edited" if changed else "human_confirmed"
        row.reviewed_by, row.reviewed_at = who, timezone.now()
        if changed:
            row.error = ""
        row.save()
        appraisal.log(who, "casp_edited" if changed else "casp_confirmed", detail)
    appraisal.touch_review()
    appraisal.save()
    return _back(request, appraisal, "casp", anchor)


# ---------------------------------------------------------------------------
# Interactive review: section scores
# ---------------------------------------------------------------------------
@require_POST
def score_update(request, pk, score_id):
    appraisal = get_object_or_404(Appraisal, pk=pk)
    row = get_object_or_404(SectionScore, pk=score_id, appraisal=appraisal)
    anchor = f"s-{row.section_key}"
    if not _editable(request, appraisal):
        return _back(request, appraisal, "scores", anchor)
    action = request.POST.get("action", "save")
    who = _actor(request)
    label = scoring.SECTION_LABELS[row.section_key]
    if action in ("deep", "regenerate"):
        appraisal.log(who, f"score_{action}", label)
        if action == "deep":
            agent.start(appraisal, "deep_section", score_id=row.pk)
        else:
            appraisal.touch_review()
            agent.start(appraisal, "scoring", section_keys=[row.section_key])
        return _back(request, appraisal, "scores", anchor)
    if action == "reset":
        row.score, row.reviewer_note = row.ai_score, ""
        row.applicable = row.applicable if row.ai_score is None else True
        row.provenance, row.reviewed_by, row.reviewed_at = "ai", "", None
        appraisal.log(who, "score_reset", label)
    else:
        note = request.POST.get("reviewer_note", "").strip()
        applicable = request.POST.get("applicable", "1") == "1"
        raw = request.POST.get("score", "").strip()
        new_score = None
        if applicable:
            try:
                new_score = round(float(raw), 1)
            except ValueError:
                messages.error(request, "Enter a score between 0 and 100.")
                return _back(request, appraisal, "scores", anchor)
            if not 0 <= new_score <= 100:
                messages.error(request, "The score must be between 0 and 100.")
                return _back(request, appraisal, "scores", anchor)
        changed = applicable != row.applicable or new_score != row.ai_score
        if changed and not note:
            messages.error(request, "Give a reason in the reviewer note when you change a score or its applicability.")
            return _back(request, appraisal, "scores", anchor)
        appraisal.log(who, "score_edited" if changed else "score_confirmed",
                      f"{label}: {row.score if row.score is not None else '—'} → {new_score if applicable else 'N/A'}")
        row.applicable, row.score, row.reviewer_note = applicable, new_score, note
        if not applicable and not row.not_applicable_reason:
            row.not_applicable_reason = note
        row.provenance = "human_edited" if changed else "human_confirmed"
        row.reviewed_by, row.reviewed_at = who, timezone.now()
    row.save()
    appraisal.touch_review()
    agent.refresh_overall(appraisal, save=False)
    appraisal.save()
    return _back(request, appraisal, "scores", anchor)


# ---------------------------------------------------------------------------
# Regenerate / edit report parts, approval
# ---------------------------------------------------------------------------
@require_POST
def regenerate_part(request, pk, part):
    appraisal = get_object_or_404(Appraisal, pk=pk)
    if part not in ("summary", "casp", "scoring", "synthesis"):
        raise Http404
    tab = {"summary": "summary", "casp": "casp", "scoring": "scores", "synthesis": "report"}[part]
    if not _editable(request, appraisal):
        return _back(request, appraisal, tab)
    appraisal.touch_review()
    appraisal.log(_actor(request), "regenerated", part)
    agent.start(appraisal, part)
    return _back(request, appraisal, tab)


SYNTHESIS_TEXT = {"executive_summary": "Executive summary", "overall_appraisal": "Overall critical appraisal",
                  "clinical_relevance": "Clinical relevance", "score_justification": "Score justification"}


@require_POST
def edit_text(request, pk, part, key):
    """Reviewer edit of a narrative field (summary field or synthesis paragraph)."""
    appraisal = get_object_or_404(Appraisal, pk=pk)
    tab = "summary" if part == "summary" else "report"
    if not _editable(request, appraisal):
        return _back(request, appraisal, tab)
    text = request.POST.get("text", "").strip()
    if not text:
        messages.error(request, "The text cannot be empty.")
        return _back(request, appraisal, tab)
    if part == "summary":
        fields = (appraisal.summary or {}).get("fields", [])
        field = next((f for f in fields if f["key"] == key), None)
        if not field:
            raise Http404
        field["text"], field["note"] = text, f"Edited by {_actor(request)}"
        appraisal.summary = {"fields": fields}
    elif part == "synthesis" and key in SYNTHESIS_TEXT:
        appraisal.synthesis = dict(appraisal.synthesis or {}, **{key: text})
    else:
        raise Http404
    appraisal.part_status = dict(appraisal.part_status or {}, **{part: "human_edited"})
    appraisal.touch_review()
    appraisal.save()
    appraisal.log(_actor(request), "text_edited", f"{part}: {key}")
    return _back(request, appraisal, tab, f"f-{key}")


@require_POST
def approve(request, pk):
    appraisal = get_object_or_404(Appraisal, pk=pk)
    action = request.POST.get("action", "approve")
    if appraisal.is_busy:
        messages.error(request, "Wait for the running analysis to finish.")
        return _back(request, appraisal, "report")
    if action == "reopen":
        appraisal.touch_review()
        appraisal.save()
        appraisal.log(_actor(request), "reopened", "Review reopened")
        return _back(request, appraisal, "report")
    name = request.POST.get("approved_by", "").strip() or reviewer_name(request)
    if not name:
        messages.error(request, "Enter the reviewer's name to approve the report.")
        return _back(request, appraisal, "report")
    if request.POST.get("attest") != "1":
        messages.error(request, "Confirm that you have reviewed the assessment against the publication.")
        return _back(request, appraisal, "report")
    if "synthesis" not in appraisal.completed_stages:
        messages.error(request, "The analysis is incomplete; the report cannot be approved yet.")
        return _back(request, appraisal, "report")
    unanswered = [a.question.label for a in appraisal.casp_answers.select_related("question")
                  if not a.answer and not a.question.is_open_question]
    if unanswered:
        messages.error(request, "Answer these checklist questions before approving: " + ", ".join(unanswered))
        return _back(request, appraisal, "casp")
    appraisal.review_status = Appraisal.Review.APPROVED
    appraisal.approved_by, appraisal.approved_at = name[:120], timezone.now()
    appraisal.approval_note = request.POST.get("approval_note", "").strip()
    appraisal.save()
    account = _actor(request)
    appraisal.log(name, "approved", (f"Signed in as {account}. " if account != name else "") + appraisal.approval_note)
    messages.success(request, "The report is approved.")
    return _back(request, appraisal, "report")


# ---------------------------------------------------------------------------
# Export and evidence viewer
# ---------------------------------------------------------------------------
@require_GET
def export(request, pk, fmt):
    appraisal = get_object_or_404(Appraisal.objects.select_related("publication", "checklist"), pk=pk)
    if not appraisal.checklist_id or appraisal.is_busy:
        messages.error(request, "The report is not ready to export yet.")
        return redirect("appraisal", pk=pk, tab="report")
    rep = report_service.build(appraisal)
    detail = request.GET.get("detail") if request.GET.get("detail") in DETAILS else "summary"
    stem = slugify(appraisal.publication.display_title)[:60] or f"appraisal-{pk}"
    suffix = "approved" if appraisal.is_approved else "draft"
    try:
        if fmt == "pdf":
            body, ctype = exporters.build_pdf(rep, detail), "application/pdf"
        elif fmt == "docx":
            body = exporters.build_docx(rep, detail)
            ctype = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        else:
            raise Http404
    except Http404:
        raise
    except Exception as exc:
        log.exception("Export failed for appraisal %s", pk)
        messages.error(request, f"The {fmt.upper()} export failed: {exc}")
        return redirect("appraisal", pk=pk, tab="report")
    appraisal.log(_actor(request), "exported", f"{fmt.upper()} ({detail} report)")
    response = HttpResponse(body, content_type=ctype)
    response["Content-Disposition"] = f'attachment; filename="critical-appraisal-{stem}-{detail}-{suffix}.{fmt}"'
    return response


@require_GET
def page_text(request, pk, number):
    appraisal = get_object_or_404(Appraisal.objects.select_related("publication"), pk=pk)
    page = next((p for p in appraisal.publication.pages if p["number"] == number), None)
    if not page:
        return JsonResponse({"error": "That page is not in the publication."}, status=404)
    text = page["text"]
    spans = sorted(ev.locate(text, request.GET.get("quote", "")))
    parts, cursor = [], 0
    for start, end in spans:
        if start < cursor:
            continue
        parts += [{"t": text[cursor:start], "hit": False}, {"t": text[start:end], "hit": True}]
        cursor = end
    parts.append({"t": text[cursor:], "hit": False})
    return JsonResponse({"page": number, "pages": appraisal.publication.page_count, "parts": parts,
                         "found": bool(spans)})


@require_GET
def publication_file(request, pk):
    appraisal = get_object_or_404(Appraisal.objects.select_related("publication"), pk=pk)
    try:
        handle = appraisal.publication.file.open("rb")
    except FileNotFoundError:
        raise Http404("The uploaded file is no longer on disk.")
    return FileResponse(handle, content_type="application/pdf", filename=appraisal.publication.original_name)


# ---------------------------------------------------------------------------
# Checklist library (administration)
# ---------------------------------------------------------------------------
def library(request):
    checklists = CaspChecklist.objects.all()
    groups = {}
    for c in checklists:
        groups.setdefault((c.design_label, c.design_key), []).append(c)
    return render(request, "appraisal/library.html", {
        "groups": [{"label": k[0], "key": k[1], "versions": v} for k, v in sorted(groups.items())],
        "nav": "library"})


def library_detail(request, pk):
    checklist = get_object_or_404(CaspChecklist, pk=pk)
    questions = {q.question_id: q for q in checklist.questions.all()}
    return render(request, "appraisal/library_detail.html", {
        "checklist": checklist, "questions": questions, "nav": "library",
        "used_by": Appraisal.objects.filter(checklist=checklist).count()})


@staff_member_required
@require_POST
def library_upload(request):
    """Add a new checklist or a new version from a CASP PDF: extract, validate, store."""
    uploaded = request.FILES.get("pdf")
    if not uploaded or not uploaded.name.lower().endswith(".pdf"):
        messages.error(request, "Choose a CASP checklist PDF.")
        return redirect("library")
    design_key = slugify(request.POST.get("design_key", "")).replace("-", "_")
    version = request.POST.get("version", "").strip()
    if not re.fullmatch(r"[\w .\-]{1,40}", version or ""):
        messages.error(request, "Give a version label, e.g. '2025' or 'March 2026'.")
        return redirect("library")
    target = Path(settings.CASP_PDF_DIR) / Path(uploaded.name).name
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp) / Path(uploaded.name).name
        with open(tmp_path, "wb") as fh:
            for chunk in uploaded.chunks():
                fh.write(chunk)
        try:
            data, _ = casp_store.extract_to_json(tmp_path, design_key=design_key or None,
                                                 design_label=request.POST.get("design_label", "").strip() or None,
                                                 version=version)
            if data["validation"]["status"] != "passed":
                errs = data["validation"]["errors"]
                messages.error(request, "The checklist was NOT imported because the extracted text does not match "
                                        f"the PDF ({len(errs)} problem(s)). First: {errs[0] if errs else 'unknown'}")
                return redirect("library")
            checklist, created = casp_store.import_json(data, activate="never")
        except casp_store.ChecklistError as exc:
            messages.error(request, str(exc))
            return redirect("library")
        except Exception as exc:
            log.exception("Checklist upload failed")
            messages.error(request, f"The PDF could not be processed: {exc}")
            return redirect("library")
        if not target.exists():
            target.write_bytes(tmp_path.read_bytes())
    scoring.ensure_profiles()
    messages.success(request, f"{'Imported' if created else 'Already present:'} {checklist}. "
                              "It is inactive until you activate it.")
    return redirect("library_detail", pk=checklist.pk)


@staff_member_required
@require_POST
def library_action(request, pk):
    checklist = get_object_or_404(CaspChecklist, pk=pk)
    action = request.POST.get("action")
    if action == "activate":
        if checklist.validation_status != "passed":
            messages.error(request, "Only checklists that passed validation can be activated.")
        else:
            checklist.activate()
            messages.success(request, f"{checklist} is now the active checklist for new appraisals.")
    elif action == "deactivate":
        checklist.is_active = False
        checklist.save(update_fields=["is_active"])
        messages.success(request, f"{checklist} deactivated. New appraisals cannot use this design until a "
                                  "version is activated.")
    elif action == "revalidate":
        pdf = Path(settings.CASP_PDF_DIR) / checklist.source_file
        if not pdf.exists():
            messages.error(request, f"The source PDF {checklist.source_file} is not in the checklist folder.")
        else:
            data = {"items": checklist.structure, "source": {"sha256": checklist.source_sha256},
                    "design_key": checklist.design_key, "unparsed": []}
            rep = casp_store.validate_checklist(data, pdf)
            checklist.validation_status, checklist.validation_report = rep["status"], rep
            checklist.save(update_fields=["validation_status", "validation_report"])
            messages.success(request, f"Re-validated against {checklist.source_file}: {rep['status']}.")
    elif action == "notes":
        checklist.admin_notes = request.POST.get("admin_notes", "").strip()
        checklist.save(update_fields=["admin_notes"])
    return redirect("library_detail", pk=pk)


# ---------------------------------------------------------------------------
# Scoring method (transparency + configuration)
# ---------------------------------------------------------------------------
def scoring_method(request):
    scoring.ensure_profiles()
    profiles = []
    for p in ScoringProfile.objects.order_by("label"):
        prof = scoring.get_profile(p.design_key)
        total = sum(prof["weights"].values())
        profiles.append({"obj": p, "family": prof["family"], "total": total, "sections": [
            {"key": k, "label": scoring.SECTION_LABELS[k], "weight": prof["weights"][k],
             "share": round(100 * prof["weights"][k] / total, 1) if total else 0, "criteria": prof["criteria"][k]}
            for k in scoring.SECTION_ORDER]})
    selected = request.GET.get("design") or (profiles[0]["obj"].design_key if profiles else "")
    return render(request, "appraisal/scoring.html", {
        "profiles": profiles, "selected": selected, "nav": "scoring", "ratings": scoring.RATING_VALUES,
        "rating_labels": scoring.RATING_LABELS, "bands": scoring.BANDS})


@staff_member_required
@require_POST
def scoring_update(request, design_key):
    profile = get_object_or_404(ScoringProfile, design_key=design_key)
    if request.POST.get("action") == "reset":
        d = scoring.default_profile(design_key)
        profile.weights, profile.criteria, profile.is_customised = d["weights"], d["criteria"], False
        profile.save()
        messages.success(request, "Weights and criteria reset to the defaults.")
    else:
        try:
            profile.weights = scoring.validate_weights({k: request.POST.get(f"w_{k}", "0") for k in scoring.SECTION_ORDER})
        except ValueError as exc:
            messages.error(request, str(exc))
            return redirect(f"/scoring/?design={design_key}")
        profile.is_customised = True
        profile.save()
        messages.success(request, "Section weights saved. They apply to new calculations; open appraisals are "
                                  "recalculated when a score is next edited or regenerated.")
    return redirect(f"/scoring/?design={design_key}")
