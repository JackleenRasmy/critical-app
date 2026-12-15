"""The critical appraisal agent: a staged, resumable pipeline.

    ingest -> profile -> [design confirmation gate] -> summary -> casp -> scoring -> synthesis

Each stage reads its inputs from the database (the CASP checklist included),
calls the model with a JSON schema, verifies every quoted passage against the
publication text, and stores the result. Long work runs in a background
thread; the UI polls ``Appraisal.status``.
"""
from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor

from django.conf import settings
from django.db import close_old_connections, connection
from django.utils import timezone

from ..models import Appraisal, CaspAnswer, CaspChecklist, SectionScore
from . import casp_store, evidence as ev, pdf_ingest, prompts, scoring
from .llm import LLMError, backend
from .pdf_ingest import PdfError

log = logging.getLogger("appraisal.agent")
STAGES = ["ingest", "profile", "summary", "casp", "scoring", "synthesis"]
STAGE_LABELS = {
    "ingest": "Reading the publication", "profile": "Identifying study design and structure",
    "summary": "Writing the structured summary", "casp": "Completing the CASP checklist",
    "scoring": "Scoring publication sections", "synthesis": "Writing the appraisal synthesis",
    "deep": "Running deeper analysis",
}
PROGRESS = {"ingest": 5, "profile": 15, "summary": 35, "casp": 50, "scoring": 70, "synthesis": 88}
SCORING_GROUPS = [
    ["title_abstract", "introduction", "objectives"], ["design_methodology", "population_sample"],
    ["data_collection", "statistical_analysis"], ["results"], ["discussion", "limitations", "conclusion"],
]


class _Pulse:
    """Refreshes the heartbeat while one model call runs, so a slow call is not mistaken for a dead job."""

    def __init__(self, pk, every=60):
        self.pk, self.every, self._stop = pk, every, threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        try:
            while not self._stop.wait(self.every):
                Appraisal.objects.filter(pk=self.pk).update(heartbeat=timezone.now())
        except Exception:  # noqa: BLE001 - a missed heartbeat must never break the analysis
            log.exception("Heartbeat update failed")
        finally:
            connection.close()

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self._thread.join(timeout=5)
        return False


class Runner:
    def __init__(self, appraisal: Appraisal):
        self.ap = appraisal
        self.pub = appraisal.publication
        self._index = None
        self._blocks = None

    # -- plumbing ---------------------------------------------------------
    @property
    def index(self):
        if self._index is None:
            self._index = ev.PageIndex(self.pub.pages)
        return self._index

    def _stage(self, stage, detail=""):
        self.ap.stage, self.ap.stage_detail = stage, detail or STAGE_LABELS.get(stage, stage)
        self.ap.progress = PROGRESS.get(stage, self.ap.progress)
        self.ap.heartbeat = timezone.now()
        self.ap.save(update_fields=["stage", "stage_detail", "progress", "heartbeat", "updated_at"])

    def _done(self, stage):
        if stage not in self.ap.completed_stages:
            self.ap.completed_stages = self.ap.completed_stages + [stage]
        self.ap.heartbeat = timezone.now()
        self.ap.save()

    def _add_usage(self, usage):
        total = dict(self.ap.usage or {})
        for k, v in usage.items():
            total[k] = total.get(k, 0) + v
        total["model"] = settings.APPRAISAL["MODEL"]
        self.ap.usage = total

    def _call(self, task_name, task_block, schema, effort=None):
        if self._blocks is None:
            self._blocks = prompts.document_blocks(self.pub)
        with _Pulse(self.ap.pk):
            return backend()(task=task_name, system=prompts.SYSTEM, content=self._blocks + [task_block],
                             schema=schema, effort=effort)

    def _parallel(self, jobs):
        """jobs: list of (name, task_block, schema, effort). Returns list of (data|None, usage, error)."""
        def one(job):
            name, block, schema, effort = job
            try:
                data, usage = self._call(name, block, schema, effort)
                return data, usage, ""
            except LLMError as exc:
                return None, {}, str(exc)
        if not jobs:
            return []
        # The first call writes the prompt cache; the rest then read it.
        first = one(jobs[0])
        rest = []
        if len(jobs) > 1:
            with ThreadPoolExecutor(max_workers=max(1, settings.APPRAISAL["PARALLEL_CALLS"])) as pool:
                rest = list(pool.map(one, jobs[1:]))
        results = [first] + rest
        for _, usage, _ in results:
            self._add_usage(usage)
        self.ap.heartbeat = timezone.now()
        self.ap.save(update_fields=["usage", "heartbeat", "updated_at"])
        return results

    @property
    def design_label(self):
        return self.ap.checklist.design_label if self.ap.checklist else self.ap.design_description

    # -- stages -----------------------------------------------------------
    def ingest(self):
        self._stage("ingest")
        if self.pub.pages:
            return
        data = pdf_ingest.ingest(self.pub.file.path)
        self.pub.page_count, self.pub.pages = data["page_count"], data["pages"]
        self.pub.tables, self.pub.figures = data["tables"], data["figures"]
        self.pub.sections, self.pub.extraction_warnings = data["sections"], data["warnings"]
        m = data["metadata"]
        self.pub.title, self.pub.doi, self.pub.pmid = m["title"], m["doi"], m["pmid"]
        self.pub.metadata_provenance = {k: "pdf" for k in ("title", "doi", "pmid") if m[k]}
        self.pub.save()

    def profile(self):
        self._stage("profile")
        designs = casp_store.available_designs()
        if not designs:
            raise PdfError("No CASP checklists are loaded. Run `python manage.py load_casp` first.")
        block, schema = prompts.profile_task(designs)
        data, usage = self._call("publication profile", block, schema)
        self._add_usage(usage)

        # Bibliographic details: keep an AI value only if it is printed in the publication.
        meta, prov, pub = data["metadata"], dict(self.pub.metadata_provenance), self.pub
        for field in ("title", "journal", "year", "doi", "pmid"):
            value = (meta.get(field) or "").strip()
            if not value:
                continue
            if ev.text_occurs(value, self.index):
                setattr(pub, field, value[:250] if field != "title" else value)
                prov[field] = "ai_verified"
            else:
                prov[field] = (prov.get(field, "") + " · AI value not found in the text and discarded").lstrip(" ·")
        authors = [a.strip() for a in meta.get("authors") or [] if a.strip()]
        kept = [a for a in authors if ev.text_occurs(a.split()[-1], self.index)]
        if kept:
            pub.authors, prov["authors"] = kept, "ai_verified"
        pub.metadata_provenance = prov

        # Section map: accept the AI's pages only when they are inside the document.
        heur = {s["key"]: s for s in pub.sections}
        sections = []
        ai = {s["key"]: s for s in data.get("sections", [])}
        for key in prompts.PAPER_SECTIONS:
            s = ai.get(key)
            if s and s["present"] and 1 <= s["start_page"] <= pub.page_count:
                end = min(max(s["end_page"], s["start_page"]), pub.page_count)
                sections.append({"key": key, "label": pdf_ingest.SECTION_LABELS[key], "present": True,
                                 "heading": s["heading"], "start_page": s["start_page"], "end_page": end,
                                 "source": "ai"})
            elif s and not s["present"]:
                sections.append({"key": key, "label": pdf_ingest.SECTION_LABELS[key], "present": False,
                                 "heading": "", "start_page": 0, "end_page": 0, "source": "ai"})
            else:
                sections.append(heur.get(key))
        pub.sections = [s for s in sections if s]
        pub.save()

        d = data["study_design"]
        ap = self.ap
        ap.design_description = d["design_description"][:255]
        ap.design_confidence = max(0.0, min(1.0, float(d["confidence"])))
        ap.design_rationale = d["rationale"]
        ap.design_evidence = ev.verify_list(d["evidence"], self.index)
        ap.design_alternatives = [a for a in d["alternatives"] if a["design_key"] != d["design_key"]]
        if ap.design_source == "user" and ap.design_key:
            # The user chose the design at upload; keep it and record the AI's view alongside.
            if d["design_key"] != ap.design_key:
                ap.design_alternatives.insert(0, {
                    "design_key": d["design_key"],
                    "reason": "The AI classified the publication differently from the design selected at upload."})
        else:
            ap.design_key, ap.design_source = d["design_key"], "ai"
        ap.save()
        self._done("profile")

    def design_is_settled(self) -> bool:
        """True when a checklist is assigned; otherwise decide or ask the user."""
        ap = self.ap
        if ap.checklist_id:
            return True
        checklist = CaspChecklist.active_for(ap.design_key)
        confident = (ap.design_confidence or 0) >= settings.APPRAISAL["DESIGN_CONFIDENCE_THRESHOLD"]
        if checklist and (confident or ap.design_source == "user"):
            ap.checklist = checklist
            ap.save(update_fields=["checklist", "updated_at"])
            return True
        return False

    def _summary_fields(self, recheck=None) -> dict:
        block, schema = prompts.summary_task(self.design_label, recheck)
        data, usage = self._call("structured summary" + (" second search" if recheck else ""), block, schema)
        self._add_usage(usage)
        out = {}
        for key, f in (data.get("fields") or {}).items():
            text = (f.get("text") or "").strip()
            out[key] = {"text": text, "reported": bool(f.get("reported")) and bool(text),
                        "evidence": ev.verify_list(f.get("evidence"), self.index)}
        return out

    def summary(self):
        self._stage("summary")
        got = self._summary_fields()

        def supported(f):
            return bool(f and f["reported"] and any(e["verification"] != "unverified" for e in f["evidence"]))

        # Fields that came back empty, "not reported" or without a real quotation get one targeted second search.
        weak = [k for k, _ in prompts.SUMMARY_FIELDS if not supported(got.get(k))]
        notes = {}
        if weak:
            try:
                second = self._summary_fields(weak)
            except LLMError as exc:  # the first answer is still usable
                log.warning("Second summary search failed for appraisal %s: %s", self.ap.pk, exc)
                second = {}
                notes = {k: "A second search of the publication could not be completed. Check this field yourself."
                         for k in weak}
            for key in weak:
                old, new = got.get(key), second.get(key)
                if new and new["text"] and (supported(new) or not old or not old["text"]):
                    got[key] = new
        fields = []
        for key, label in prompts.SUMMARY_FIELDS:
            f = got.get(key)
            if not f or not f["text"]:
                fields.append({"key": key, "label": label, "text": "", "reported": False, "evidence": [],
                               "note": notes.get(key) or "The AI did not return this field, also when asked again. "
                                                         "Regenerate the summary or fill it in yourself."})
                continue
            fields.append(dict(f, key=key, label=label, note=notes.get(key, "")))
        self.ap.summary = {"fields": fields}
        self._set_part("summary", "ai")
        self._done("summary")

    def casp(self, question_ids=None):
        self._stage("casp")
        checklist = self.ap.checklist
        payload = casp_store.get_checklist_payload(checklist, question_ids)
        by_section = {}
        for q in payload["questions"]:
            by_section.setdefault(q["section"], []).append(q)
        jobs = []
        for section, questions in by_section.items():
            block, schema = prompts.casp_task(dict(payload, questions=questions), self.ap.local_context)
            jobs.append((f"CASP {section[:9]}", block, schema, None))
        results = self._parallel(jobs)
        answers, errors = {}, {}
        for (data, _, err), questions in zip(results, by_section.values()):
            if data is None:
                errors.update({q["question_id"]: err for q in questions})
                continue
            for a in data["answers"]:
                answers.setdefault(a["question_id"], a)
        wanted = {q["question_id"] for q in payload["questions"]}
        for q in checklist.questions.filter(is_answerable=True):
            if q.question_id not in wanted:
                continue
            row, _ = CaspAnswer.objects.get_or_create(appraisal=self.ap, question=q)
            self._store_casp(row, answers.get(q.question_id), errors.get(q.question_id, ""))
        self._done("casp")

    def _store_casp(self, row, a, err=""):
        if not a or a.get("answer") not in CaspAnswer.ANSWERS:
            row.ai_answer = row.answer = ""
            row.ai_explanation = row.explanation = ""
            row.evidence = []
            row.error = err or "The AI did not return a valid answer for this question. Regenerate it or answer manually."
        else:
            evidence = ev.verify_list(a["evidence"], self.index)
            row.ai_answer = row.answer = a["answer"]
            row.ai_explanation = row.explanation = a["explanation"].strip()
            row.ai_missing_information = a["missing_information"].strip()
            row.evidence = evidence
            supported = any(e["verification"] in ev.SUPPORTING for e in evidence)
            row.error = ("" if supported or a["answer"] not in ("Yes", "No") or row.question.is_open_question else
                         f"The answer '{a['answer']}' is not backed by a quotation that could be verified in the "
                         "publication text. Check it against the source before relying on it.")
        row.provenance, row.reviewed_by, row.reviewed_at, row.reviewer_note = "ai", "", None, ""
        row.save()

    def scoring(self, section_keys=None):
        self._stage("scoring")
        profile = scoring.get_profile(self.ap.checklist.design_key)
        groups = [[k for k in g if section_keys is None or k in section_keys] for g in SCORING_GROUPS]
        groups = [g for g in groups if g]
        jobs = []
        for g in groups:
            block, schema = prompts.scoring_task(self.design_label, {k: profile["criteria"][k] for k in g})
            jobs.append((f"scoring {g[0]}", block, schema, None))
        results = self._parallel(jobs)
        for (data, _, err), g in zip(results, groups):
            got = {s["section_key"]: s for s in (data or {}).get("sections", [])}
            for key in g:
                row, _ = SectionScore.objects.get_or_create(
                    appraisal=self.ap, section_key=key, defaults={"order": scoring.SECTION_ORDER.index(key)})
                self._store_score(row, profile["criteria"][key], got.get(key), err)
        self._done("scoring")

    def _store_score(self, row, criteria_def, s, err=""):
        row.order = scoring.SECTION_ORDER.index(row.section_key)
        row.provenance, row.reviewed_by, row.reviewed_at, row.reviewer_note = "ai", "", None, ""
        if not s:
            row.criteria, row.ai_score, row.score = [], None, None
            row.methodology_score = row.reporting_score = None
            row.applicable, row.explanation = True, ""
            row.strengths = row.weaknesses = row.missing_information = row.recommendations = []
            row.flags = []
            row.error = err or "The AI did not return an assessment for this section. Regenerate it."
            row.save()
            return
        rated = {}
        for c in s["criteria"]:
            rated.setdefault(c["criterion_id"], {
                "rating": c["rating"], "justification": c["justification"].strip(),
                "evidence": ev.verify_list(c["evidence"], self.index)})
        result = scoring.score_section(criteria_def, rated)
        row.applicable = bool(s["applicable"]) and not result["all_not_applicable"]
        row.not_applicable_reason = s["not_applicable_reason"].strip() or (
            "All criteria were judged not applicable." if result["all_not_applicable"] else "")
        row.criteria = result["criteria"]
        row.ai_score = row.score = result["score"] if row.applicable else None
        row.methodology_score = result["methodology_score"] if row.applicable else None
        row.reporting_score = result["reporting_score"] if row.applicable else None
        row.explanation = s["explanation"].strip()
        row.methodology_vs_reporting = s["methodology_vs_reporting"].strip()
        row.strengths, row.weaknesses = s["strengths"], s["weaknesses"]
        row.missing_information, row.recommendations = s["missing_information"], s["recommendations"]
        row.flags, row.error = result["flags"], ""
        row.save()

    def synthesis(self):
        self._stage("synthesis")
        state = {
            "casp_answers": [{"question_id": a.question.question_id, "question": a.question.text,
                              "answer": a.answer, "explanation": a.explanation[:900]}
                             for a in self.ap.casp_answers.select_related("question") if a.answer],
            "section_quality": [{"section": scoring.SECTION_LABELS[s.section_key], "applicable": s.applicable,
                                 "score_0_100": s.score, "weaknesses": s.weaknesses, "strengths": s.strengths}
                                for s in self.ap.section_scores.all()],
        }
        block, schema = prompts.synthesis_task(self.design_label, state)
        data, usage = self._call("appraisal synthesis", block, schema)
        self._add_usage(usage)
        for key in ("strengths", "limitations", "biases"):
            for item in data[key]:
                item["evidence"] = ev.verify_list(item["evidence"], self.index)
        self.ap.synthesis = data
        self._set_part("synthesis", "ai")
        self._done("synthesis")

    def _set_part(self, part, value):
        self.ap.part_status = dict(self.ap.part_status or {}, **{part: value})

    # -- deeper analysis ---------------------------------------------------
    def deep_casp(self, answer_id):
        self._stage("deep", "Deeper analysis of a checklist question")
        row = self.ap.casp_answers.select_related("question").get(pk=answer_id)
        payload = casp_store.get_checklist_payload(self.ap.checklist, [row.question.question_id])
        block, schema = prompts.casp_task(payload, self.ap.local_context, deep=True)
        data, usage = self._call("deeper CASP analysis", block, schema, settings.APPRAISAL["DEEP_EFFORT"])
        self._add_usage(usage)
        a = next((x for x in data["answers"] if x["question_id"] == row.question.question_id), None)
        if not a:
            raise LLMError("The deeper analysis returned no result for this question.")
        note = f"Answer indicated by the deeper analysis: {a['answer']}."
        if a["answer"] != row.answer:
            note += f" This differs from the current answer ({row.answer or 'none'}); review before changing it."
        missing = f"\n\nMissing information: {a['missing_information']}" if a["missing_information"].strip() else ""
        row.deep_analysis = f"{note}\n\n{a['explanation'].strip()}{missing}"
        row.deep_evidence = ev.verify_list(a["evidence"], self.index)
        row.save(update_fields=["deep_analysis", "deep_evidence"])

    def deep_section(self, score_id):
        self._stage("deep", "Deeper analysis of a publication section")
        row = self.ap.section_scores.get(pk=score_id)
        profile = scoring.get_profile(self.ap.checklist.design_key)
        cdef = profile["criteria"][row.section_key]
        block, schema = prompts.scoring_task(self.design_label, {row.section_key: cdef}, deep=True)
        data, usage = self._call("deeper section analysis", block, schema, settings.APPRAISAL["DEEP_EFFORT"])
        self._add_usage(usage)
        s = next((x for x in data["sections"] if x["section_key"] == row.section_key), None)
        if not s:
            raise LLMError("The deeper analysis returned no result for this section.")
        rated = {c["criterion_id"]: {"rating": c["rating"], "justification": c["justification"],
                                     "evidence": ev.verify_list(c["evidence"], self.index)} for c in s["criteria"]}
        result = scoring.score_section(cdef, rated)
        lines = [f"Score indicated by the deeper analysis: "
                 f"{'not scored' if result['score'] is None else result['score']} "
                 f"(current: {'not scored' if row.score is None else row.score}). The current score is unchanged; "
                 "regenerate or edit the section to apply a change.", "", s["explanation"].strip(), "",
                 "Methodology versus reporting: " + s["methodology_vs_reporting"].strip(), "", "Criterion detail:"]
        evidence = []
        for c in result["criteria"]:
            lines.append(f"• {c['text']} — {scoring.RATING_LABELS.get(c['effective_rating'], c['effective_rating'])}. "
                         f"{c['justification']}")
            evidence += c["evidence"]
        row.deep_analysis = "\n".join(lines)
        row.deep_evidence = evidence
        row.save(update_fields=["deep_analysis", "deep_evidence"])

    # -- overall ----------------------------------------------------------
    def finalize(self):
        refresh_overall(self.ap)


def refresh_overall(appraisal: Appraisal, save=True):
    if not appraisal.checklist_id:
        return
    profile = scoring.get_profile(appraisal.checklist.design_key)
    appraisal.overall = scoring.compute_overall(list(appraisal.section_scores.all()), profile["weights"])
    appraisal.overall["weights_customised"] = bool(profile.get("is_customised"))
    if save:
        appraisal.save(update_fields=["overall", "updated_at"])


# ---------------------------------------------------------------------------
# Job control
# ---------------------------------------------------------------------------
def run_pipeline(appraisal_id: int):
    """Run (or resume) the full pipeline, stopping at the design gate if needed."""
    ap = Appraisal.objects.select_related("publication", "checklist").get(pk=appraisal_id)
    r = Runner(ap)
    done = lambda s: s in ap.completed_stages  # noqa: E731
    r.ingest()
    if not done("ingest"):
        r._done("ingest")
    if not done("profile"):
        r.profile()
    if not r.design_is_settled():
        ap.status, ap.stage = Appraisal.Status.NEEDS_DESIGN, "design"
        ap.stage_detail = "Waiting for the study design to be confirmed"
        ap.save()
        return
    for stage in ("summary", "casp", "scoring", "synthesis"):
        if not done(stage):
            getattr(r, stage)()
    r.finalize()


def _job(appraisal_id, kind, kwargs):
    ap = Appraisal.objects.select_related("publication", "checklist").get(pk=appraisal_id)
    r = Runner(ap)
    if kind == "summary":
        r.summary()
    elif kind == "casp":
        r.casp(kwargs.get("question_ids"))
    elif kind == "scoring":
        r.scoring(kwargs.get("section_keys"))
    elif kind == "synthesis":
        r.synthesis()
    elif kind == "deep_casp":
        r.deep_casp(kwargs["answer_id"])
    elif kind == "deep_section":
        r.deep_section(kwargs["score_id"])
    else:
        raise ValueError(f"Unknown job '{kind}'")
    r.finalize()


def _worker(appraisal_id, kind, kwargs):
    close_old_connections()
    try:
        try:
            if kind == "pipeline":
                run_pipeline(appraisal_id)
            else:
                _job(appraisal_id, kind, kwargs)
            ap = Appraisal.objects.get(pk=appraisal_id)
            if ap.status != Appraisal.Status.NEEDS_DESIGN:
                ap.status, ap.progress, ap.error = Appraisal.Status.READY, 100, ""
                ap.stage, ap.stage_detail = "", ""
                ap.save()
        except (LLMError, PdfError) as exc:
            _fail(appraisal_id, kind, str(exc))
        except Exception as exc:  # unexpected: keep the app usable and the cause visible
            log.exception("Appraisal %s job %s crashed", appraisal_id, kind)
            _fail(appraisal_id, kind, f"Unexpected error: {exc.__class__.__name__}: {exc}")
    finally:
        close_old_connections()


def _fail(appraisal_id, kind, message):
    ap = Appraisal.objects.get(pk=appraisal_id)
    full = kind == "pipeline" and "synthesis" not in ap.completed_stages
    ap.status = Appraisal.Status.FAILED if full else Appraisal.Status.READY
    ap.error = message if full else f"The last operation ({kind.replace('_', ' ')}) did not complete: {message}"
    ap.save()
    ap.log("system", "error", ap.error)


def start(appraisal: Appraisal, kind: str = "pipeline", sync: bool = False, **kwargs):
    """Mark the appraisal busy and launch the job in a background thread."""
    appraisal.status = Appraisal.Status.RUNNING
    appraisal.error = ""
    appraisal.heartbeat = timezone.now()
    appraisal.stage_detail = STAGE_LABELS.get(kind, "Starting")
    appraisal.save()
    if sync:
        _worker(appraisal.pk, kind, kwargs)
        return
    threading.Thread(target=_worker, args=(appraisal.pk, kind, kwargs), daemon=True,
                     name=f"appraisal-{appraisal.pk}-{kind}").start()


def recover_if_stale(appraisal: Appraisal, minutes: int = 25) -> bool:
    """A job whose thread died (e.g. server restart) would otherwise look busy forever."""
    if not appraisal.is_busy or not appraisal.heartbeat:
        return False
    if (timezone.now() - appraisal.heartbeat).total_seconds() < minutes * 60:
        return False
    appraisal.status = (Appraisal.Status.READY if "synthesis" in appraisal.completed_stages
                        else Appraisal.Status.FAILED)
    appraisal.error = "The analysis was interrupted (the server may have restarted). Use Retry to resume."
    appraisal.save()
    return True
