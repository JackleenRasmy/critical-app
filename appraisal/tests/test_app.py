import io
import json
import threading
from pathlib import Path
from unittest import mock

import pymupdf
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings

from appraisal.models import Appraisal, CaspAnswer, CaspChecklist, CaspQuestion, ScoringProfile, SectionScore
from appraisal.services import agent, casp_store, evidence, scoring
from appraisal.services.casp_extractor import extract_checklist, validate_checklist

from .fixtures import FakeLLM, publication_pdf

FAKE = FakeLLM()


def fake_backend(**kwargs):
    return FAKE(**kwargs)


def run_inline(appraisal, kind="pipeline", sync=False, **kwargs):
    return REAL_START(appraisal, kind, sync=True, **kwargs)


REAL_START = agent.start
TEST_APPRAISAL = dict(settings.APPRAISAL, LLM_BACKEND="appraisal.tests.test_app.fake_backend", ATTACH_PDF=True)


class CaspExtractionTests(TestCase):
    """The checklists in the database must be the PDFs' own words."""

    @classmethod
    def setUpTestData(cls):
        call_command("load_casp", "--from-json", verbosity=0, stdout=io.StringIO())

    def test_every_pdf_extracts_and_validates(self):
        pdfs = sorted(Path(settings.CASP_PDF_DIR).glob("*.pdf"))
        self.assertEqual(len(pdfs), 11)
        for pdf in pdfs:
            data = extract_checklist(pdf)
            report = validate_checklist(data, pdf)
            self.assertEqual(report["status"], "passed", f"{pdf.name}: {report['errors'][:3]}")
            self.assertEqual(data["unparsed"], [])

    def test_validator_detects_altered_wording_and_dropped_questions(self):
        pdf = next(Path(settings.CASP_PDF_DIR).glob("*RCT*.pdf"))
        data = extract_checklist(pdf)
        questions = [i for i in data["items"] if i["kind"] == "question"]
        tampered = json.loads(json.dumps(data))
        next(i for i in tampered["items"] if i["kind"] == "question")["text"] = "Did the study ask a good question?"
        self.assertEqual(validate_checklist(tampered, pdf)["status"], "failed")
        dropped = json.loads(json.dumps(data))
        dropped["items"].remove(next(i for i in dropped["items"] if i.get("id") == questions[4]["id"]))
        self.assertEqual(validate_checklist(dropped, pdf)["status"], "failed")

    def test_database_holds_all_designs_with_original_structure(self):
        self.assertEqual(CaspChecklist.objects.filter(is_active=True).count(), 11)
        rct = CaspChecklist.active_for("rct")
        ids = list(rct.questions.values_list("question_id", flat=True))
        self.assertEqual(ids, ["1", "2", "3", "4a", "4b", "4c", "5", "6", "7", "8", "9", "10", "11"])
        q2 = rct.questions.get(question_id="2")
        self.assertEqual(q2.text, "Was the assignment of participants to interventions randomised?")
        self.assertEqual(q2.response_options, ["Yes", "No", "Can’t Tell"])
        ma = CaspChecklist.active_for("systematic_review_meta_analysis_rct")
        self.assertFalse(ma.questions.get(question_id="3").is_answerable)
        self.assertEqual(ma.questions.get(question_id="3a").parent_id, "3")
        self.assertTrue(ma.questions.filter(question_id="final").exists())
        self.assertTrue(CaspChecklist.active_for("diagnostic").questions.get(question_id="12").is_open_question)

    def test_failed_validation_is_not_imported(self):
        data = json.loads(next(Path(settings.CASP_JSON_DIR).glob("rct__*.json")).read_text(encoding="utf-8"))
        data["version"], data["validation"]["status"] = "tampered", "failed"
        with self.assertRaises(casp_store.ChecklistError):
            casp_store.import_json(data)

    def test_new_version_is_inactive_until_activated(self):
        data = json.loads(next(Path(settings.CASP_JSON_DIR).glob("cohort__*.json")).read_text(encoding="utf-8"))
        data["version"] = "2099"
        new, created = casp_store.import_json(data, activate="never")
        self.assertTrue(created)
        self.assertFalse(new.is_active)
        old = CaspChecklist.objects.get(design_key="cohort", is_active=True)
        new.activate()
        old.refresh_from_db()
        self.assertFalse(old.is_active)
        self.assertEqual(CaspChecklist.active_for("cohort"), new)


class ScoringTests(TestCase):
    def test_section_score_arithmetic_and_evidence_rule(self):
        cdef = [{"id": f"c{i}", "kind": k, "text": f"criterion {i}", "weight": 1}
                for i, k in enumerate(["methodology", "methodology", "reporting", "reporting", "reporting"])]
        ok = [{"verification": "verified"}]
        rated = {"c0": {"rating": "met", "evidence": ok}, "c1": {"rating": "partially_met", "evidence": ok},
                 "c2": {"rating": "not_reported", "evidence": []}, "c3": {"rating": "not_applicable", "evidence": []},
                 "c4": {"rating": "met", "evidence": [{"verification": "unverified"}]}}
        r = scoring.score_section(cdef, rated)
        self.assertEqual(r["score"], 50.0)             # (1 + 0.5 + 0) / 3; N/A and unverified excluded
        self.assertEqual(r["methodology_score"], 75.0)
        self.assertEqual(r["reporting_score"], 0.0)
        self.assertEqual([c["effective_rating"] for c in r["criteria"]][4], "unverified")
        self.assertEqual(r["criteria"][2]["deficit"], "reporting")

    def test_overall_excludes_not_applicable_and_renormalises(self):
        rows = [SectionScore(section_key="results", score=80, applicable=True),
                SectionScore(section_key="discussion", score=40, applicable=True),
                SectionScore(section_key="limitations", score=None, applicable=False),
                SectionScore(section_key="conclusion", score=None, applicable=True)]
        o = scoring.compute_overall(rows, {"results": 30, "discussion": 10, "limitations": 40, "conclusion": 20})
        self.assertEqual(o["score"], 70.0)             # (80*30 + 40*10) / 40
        by = {r["key"]: r for r in o["rows"]}
        self.assertEqual(by["results"]["normalised_weight"], 75.0)
        self.assertEqual(by["results"]["contribution"], 60.0)
        self.assertIn("Not applicable", by["limitations"]["excluded_reason"])
        self.assertIn("Not scored", by["conclusion"]["excluded_reason"])
        self.assertEqual(o["strongest"][0], "results")

    def test_every_design_profile_is_complete(self):
        for key in scoring.DESIGN_FAMILY:
            p = scoring.default_profile(key)
            self.assertEqual(sum(p["weights"].values()), 100, key)
            self.assertEqual(list(p["criteria"]), scoring.SECTION_ORDER)
            ids = [c["id"] for s in p["criteria"].values() for c in s]
            self.assertEqual(len(ids), len(set(ids)), key)


class EvidenceTests(TestCase):
    def test_verification_statuses(self):
        idx = evidence.PageIndex([{"number": 1, "text": "Alpha beta.\nParticipants were ran-\ndomised to two groups of equal size."},
                                  {"number": 2, "text": "Follow-up lasted twelve weeks in all participants enrolled."}])
        v = lambda q, p: evidence.verify_one({"quote": q, "page": p, "section": "x"}, idx)  # noqa: E731
        self.assertEqual(v("Participants were randomised to two groups", 1)["verification"], "verified")
        moved = v("Follow-up lasted twelve weeks", 1)
        self.assertEqual((moved["verification"], moved["page"]), ("verified_other_page", 2))
        self.assertEqual(v("Outcome assessors were unaware of allocation", 1)["verification"], "unverified")
        self.assertEqual(v("Participants were randomised ... groups of equal size", 1)["verification"], "verified")
        self.assertEqual(v("short", 1)["verification"], "unverified")


@override_settings(APPRAISAL=TEST_APPRAISAL, MEDIA_ROOT=Path(settings.BASE_DIR) / "media" / "_test")
class EndToEndTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("load_casp", "--from-json", verbosity=0, stdout=io.StringIO())

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        import shutil
        shutil.rmtree(Path(settings.BASE_DIR) / "media" / "_test", ignore_errors=True)

    def setUp(self):
        global FAKE
        FAKE = FakeLLM()
        patcher = mock.patch("appraisal.services.agent.start", side_effect=run_inline)
        patcher.start()
        self.addCleanup(patcher.stop)
        get_user_model().objects.create_user("reviewer", password="pw", first_name="Dr", last_name="Reviewer")
        self.client.login(username="reviewer", password="pw")

    def test_sign_in_is_required(self):
        self.client.logout()
        ap_url = "/appraisals/1/overview/"
        for url in ("/", "/library/", "/scoring/", ap_url, "/appraisals/1/status/", "/appraisals/1/export/pdf/"):
            r = self.client.get(url)
            self.assertEqual(r.status_code, 302, url)
            self.assertTrue(r["Location"].startswith("/login/?next="), url)
        self.assertEqual(self.client.post("/", {}).status_code, 302)
        self.assertEqual(Appraisal.objects.count(), 0)
        self.assertContains(self.client.get("/login/"), "Sign in")
        r = self.client.post("/login/", {"username": "reviewer", "password": "wrong"})
        self.assertContains(r, "not correct")
        r = self.client.post("/login/", {"username": "reviewer", "password": "pw", "next": "/library/"})
        self.assertRedirects(r, "/library/")
        self.assertContains(self.client.get("/"), "Dr Reviewer")
        self.assertEqual(self.client.get("/logout/").status_code, 405)
        self.assertRedirects(self.client.post("/logout/"), "/login/")
        self.assertEqual(self.client.get("/").status_code, 302)

    def upload(self, **extra):
        f = SimpleUploadedFile("trial.pdf", publication_pdf(), content_type="application/pdf")
        r = self.client.post("/", dict({"publication": f, "local_context": "Adults in primary care"}, **extra))
        self.assertEqual(r.status_code, 302, r.content[:300])
        return Appraisal.objects.latest("id")

    def test_full_pipeline_review_approval_and_export(self):
        ap = self.upload()
        self.assertEqual(ap.status, "ready", ap.error)
        pub = ap.publication
        self.assertEqual(ap.checklist.design_key, "rct")
        self.assertEqual(pub.page_count, 3)
        # Bibliographic values: kept only when printed in the paper.
        self.assertEqual(pub.pmid, "12345678")
        self.assertEqual(pub.doi, "10.1234/jstd.2024.0001")          # the AI's invented DOI was discarded
        self.assertEqual(pub.authors, ["A. Tester", "B. Sample"])     # the invented author was discarded
        self.assertIn("discarded", pub.metadata_provenance["doi"])
        self.assertTrue(all(s["start_page"] <= 3 for s in pub.sections if s["present"]))
        self.assertTrue(pub.tables)

        # CASP: every answerable question has a row, answered independently.
        answers = {a.question.question_id: a for a in ap.casp_answers.select_related("question")}
        self.assertEqual(len(answers), 13)
        self.assertEqual(answers["2"].answer, "Yes")
        self.assertEqual([e["verification"] for e in answers["2"].evidence], ["verified", "verified_other_page"])
        self.assertEqual(answers["2"].evidence[1]["page"], 2)
        self.assertIn("not backed by a quotation", answers["3"].error)   # fabricated quote flagged
        self.assertEqual(answers["3"].evidence[0]["verification"], "unverified")
        self.assertEqual(answers["5"].answer, "")                         # skipped question is not invented
        self.assertIn("did not return", answers["5"].error)

        # Scores
        scores = {s.section_key: s for s in ap.section_scores.all()}
        self.assertEqual(len(scores), 11)
        self.assertFalse(scores["limitations"].applicable)
        self.assertIsNone(scores["limitations"].score)
        self.assertTrue(any(c["effective_rating"] == "unverified" for c in scores["discussion"].criteria))
        ap.refresh_from_db()
        included = [r for r in ap.overall["rows"] if r["contribution"] is not None]
        self.assertAlmostEqual(sum(r["normalised_weight"] for r in included), 100, places=1)
        self.assertAlmostEqual(sum(r["contribution"] for r in included), ap.overall["score"], delta=0.2)
        self.assertNotIn("limitations", [r["key"] for r in included])
        self.assertEqual(ap.synthesis["limitations"][0]["evidence"][0]["verification"], "unverified")

        # All tabs render
        for tab in ("overview", "summary", "casp", "scores", "report"):
            r = self.client.get(f"/appraisals/{ap.pk}/{tab}/")
            self.assertEqual(r.status_code, 200, tab)
        self.assertContains(self.client.get(f"/appraisals/{ap.pk}/casp/"), "Was the assignment of participants to interventions randomised?")
        self.assertContains(self.client.get(f"/appraisals/{ap.pk}/report/"), "AI-generated draft")

        # Evidence viewer highlights the passage on its page
        r = self.client.get(f"/appraisals/{ap.pk}/page/2/", {"quote": answers["2"].evidence[0]["quote"]})
        self.assertTrue(r.json()["found"])
        self.assertIn("computer-generated", "".join(p["t"] for p in r.json()["parts"] if p["hit"]))

        # Approval is blocked while a question is unanswered
        r = self.client.post(f"/appraisals/{ap.pk}/approve/", {"approved_by": "Dr Reviewer", "attest": "1"})
        ap.refresh_from_db()
        self.assertEqual(ap.review_status, "ai_draft")

        # Human edits
        a5 = answers["5"]
        self.client.post(f"/appraisals/{ap.pk}/casp/{a5.pk}/", {"answer": "Yes", "explanation": "Table 1 shows balance.", "reviewer_note": "Checked"})
        a5.refresh_from_db()
        self.assertEqual((a5.answer, a5.provenance), ("Yes", "human_edited"))
        a2 = answers["2"]
        self.client.post(f"/appraisals/{ap.pk}/casp/{a2.pk}/", {"answer": a2.answer, "explanation": a2.explanation})
        a2.refresh_from_db()
        self.assertEqual(a2.provenance, "human_confirmed")
        s = scores["results"]
        before = ap.overall["score"]
        r = self.client.post(f"/appraisals/{ap.pk}/score/{s.pk}/", {"score": "5", "applicable": "1", "reviewer_note": ""})
        s.refresh_from_db()
        self.assertEqual(s.provenance, "ai")                               # change without a reason is refused
        self.client.post(f"/appraisals/{ap.pk}/score/{s.pk}/", {"score": "5", "applicable": "1", "reviewer_note": "Selective reporting"})
        s.refresh_from_db(); ap.refresh_from_db()
        self.assertEqual((s.score, s.provenance), (5.0, "human_edited"))
        self.assertLess(ap.overall["score"], before)
        self.assertTrue(ap.overall["human_adjusted"])
        self.assertEqual(ap.review_status, "in_review")

        # Deeper analysis and single-item regeneration
        self.client.post(f"/appraisals/{ap.pk}/casp/{a2.pk}/", {"action": "deep"})
        a2.refresh_from_db()
        self.assertIn("deeper analysis", a2.deep_analysis)
        self.assertEqual(a2.provenance, "human_confirmed")                 # deep analysis does not overwrite the answer
        self.client.post(f"/appraisals/{ap.pk}/score/{s.pk}/", {"action": "deep"})
        s.refresh_from_db()
        self.assertIn("Score indicated", s.deep_analysis)
        self.assertEqual(s.score, 5.0)
        self.client.post(f"/appraisals/{ap.pk}/score/{s.pk}/", {"action": "regenerate"})
        s.refresh_from_db()
        self.assertEqual(s.provenance, "ai")
        self.client.post(f"/appraisals/{ap.pk}/regenerate/synthesis/")
        self.client.post(f"/appraisals/{ap.pk}/edit/synthesis/executive_summary/", {"text": "Reviewer summary."})
        ap.refresh_from_db()
        self.assertEqual(ap.part_status["synthesis"], "human_edited")

        # Approve, lock, export
        r = self.client.post(f"/appraisals/{ap.pk}/approve/", {"approved_by": "Dr Reviewer", "attest": "1"})
        ap.refresh_from_db()
        self.assertEqual((ap.review_status, ap.approved_by), ("approved", "Dr Reviewer"))
        self.client.post(f"/appraisals/{ap.pk}/casp/{a2.pk}/", {"answer": "No", "explanation": "x"})
        a2.refresh_from_db()
        self.assertEqual(a2.answer, "Yes")                                 # locked after approval
        pdf = self.client.get(f"/appraisals/{ap.pk}/export/pdf/?detail=full")
        self.assertEqual(pdf["Content-Type"], "application/pdf")
        text = "\n".join(p.get_text() for p in pymupdf.open(stream=pdf.content, filetype="pdf"))
        for needle in ["Publication Overview", "Executive Summary", "Study Design Classification", "Structured Study Summary",
                       "CASP Checklist Assessment", "Section-by-Section Quality Scores", "Overall Publication Score",
                       "Study Strengths and Limitations", "Potential Sources of Bias", "Clinical Relevance",
                       "Further Investigation", "Human-approved by Dr Reviewer", "Human-edited",
                       "AI-generated", "p. 2, Methods", "Not found in source text"]:
            self.assertIn(needle, text, needle)
        docx = self.client.get(f"/appraisals/{ap.pk}/export/docx/?detail=full")
        from docx import Document
        d = Document(io.BytesIO(docx.content))
        body = "\n".join(p.text for p in d.paragraphs) + "\n".join(c.text for t in d.tables for r_ in t.rows for c in r_.cells)
        self.assertIn("Overall Publication Score", body)
        self.assertIn("Was the assignment of participants to interventions randomised?", body)
        self.assertGreaterEqual(len(d.inline_shapes), 3)
        self.client.post(f"/appraisals/{ap.pk}/approve/", {"action": "reopen"})
        ap.refresh_from_db()
        self.assertEqual(ap.review_status, "in_review")

        # The summary report is the default: same conclusions, much shorter, no per-item quotations.
        short = self.client.get(f"/appraisals/{ap.pk}/export/pdf/")
        self.assertIn("-summary-", short["Content-Disposition"])
        short_doc = pymupdf.open(stream=short.content, filetype="pdf")
        short_text = "\n".join(p.get_text() for p in short_doc)
        for needle in ["Executive Summary", "Study at a Glance", "CASP Checklist", "Key reason", "Quality Scores",
                       "Potential sources of bias", "Recommendations", "Was the assignment of participants"]:
            self.assertIn(needle, short_text, needle)
        self.assertNotIn("p. 2, Methods", short_text)
        self.assertLess(short_doc.page_count, pymupdf.open(stream=pdf.content, filetype="pdf").page_count / 2)
        self.assertEqual(self.client.get(f"/appraisals/{ap.pk}/export/docx/").status_code, 200)
        page = self.client.get(f"/appraisals/{ap.pk}/report/")
        self.assertContains(page, "Study at a Glance")
        self.assertContains(page, "export/pdf/?detail=summary")
        self.assertContains(self.client.get(f"/appraisals/{ap.pk}/report/?detail=full"), "Structured Study Summary")

    def test_uncertain_design_requires_user_confirmation(self):
        global FAKE
        FAKE = FakeLLM(confidence=0.4)
        ap = self.upload()
        self.assertEqual(ap.status, "needs_design")
        self.assertIsNone(ap.checklist)
        self.assertFalse(ap.casp_answers.exists())
        self.assertContains(self.client.get(f"/appraisals/{ap.pk}/overview/"), "Which study design")
        self.client.post(f"/appraisals/{ap.pk}/design/", {"design_key": "cohort"})
        ap.refresh_from_db()
        self.assertEqual((ap.status, ap.design_source, ap.checklist.design_key), ("ready", "user", "cohort"))
        self.assertEqual(ap.casp_answers.count(), 14)

    def test_unsupported_design_is_not_forced_onto_a_checklist(self):
        global FAKE
        FAKE = FakeLLM(design_key="other", confidence=0.99)
        ap = self.upload()
        self.assertEqual(ap.status, "needs_design")

    def test_failure_is_reported_and_resumable(self):
        global FAKE
        FAKE = FakeLLM(fail_on="structured summary")
        ap = self.upload()
        self.assertEqual(ap.status, "failed")
        self.assertIn("Simulated failure", ap.error)
        self.assertEqual(ap.summary, {})
        FAKE = FakeLLM()
        self.client.post(f"/appraisals/{ap.pk}/retry/")
        ap.refresh_from_db()
        self.assertEqual(ap.status, "ready")
        self.assertNotIn("publication profile", FAKE.calls)                # completed stages are not repeated

    def test_invalid_uploads_are_rejected(self):
        n = Appraisal.objects.count()
        self.client.post("/", {"publication": SimpleUploadedFile("notes.txt", b"hello")})
        self.client.post("/", {"publication": SimpleUploadedFile("fake.pdf", b"this is not a pdf")})
        blank = pymupdf.open(); blank.new_page()
        self.client.post("/", {"publication": SimpleUploadedFile("scan.pdf", blank.tobytes())})
        self.assertEqual(Appraisal.objects.count(), n)

    def test_checklist_administration_requires_staff(self):
        c = CaspChecklist.active_for("rct")
        self.assertEqual(self.client.post(f"/library/{c.pk}/action/", {"action": "deactivate"}).status_code, 302)
        c.refresh_from_db()
        self.assertTrue(c.is_active)
        get_user_model().objects.create_user("admin", password="pw", is_staff=True)
        self.client.login(username="admin", password="pw")
        self.client.post(f"/library/{c.pk}/action/", {"action": "revalidate"})
        c.refresh_from_db()
        self.assertEqual(c.validation_status, "passed")
        self.client.post("/scoring/rct/", {f"w_{k}": "10" for k in scoring.SECTION_ORDER})
        self.assertTrue(ScoringProfile.objects.get(design_key="rct").is_customised)
        self.assertEqual(scoring.get_profile("rct")["weights"]["results"], 10.0)
        for url in ("/library/", f"/library/{c.pk}/", "/scoring/?design=rct", "/"):
            self.assertEqual(self.client.get(url).status_code, 200, url)


class _FakeStream:
    def __init__(self, chunks):
        self.lines = [json.dumps(c).encode() + b"\n" for c in chunks]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def __iter__(self):
        return iter(self.lines)

    def read(self):
        return b"".join(self.lines)


OLLAMA = dict(settings.APPRAISAL, PROVIDER="ollama", MODEL="test-model", OLLAMA_URL="http://ollama.test",
              OLLAMA_NUM_CTX=4000, OLLAMA_NUM_PREDICT=500, OLLAMA_TIMEOUT=5, OLLAMA_KEEP_ALIVE="1m")


@override_settings(APPRAISAL=OLLAMA)
class OllamaBackendTests(TestCase):
    SCHEMA = {"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"]}
    CONTENT = [{"type": "document", "source": {"data": "PDFBYTES"}}, {"type": "text", "text": "[Page 1] Paper text."},
               {"type": "text", "text": "TASK: do it."}]

    def call(self, chunks, content=None):
        from appraisal.services import llm_ollama
        with mock.patch("urllib.request.urlopen", return_value=_FakeStream(chunks)) as m:
            out = llm_ollama.call_json(task="t", system="SYS", content=content or self.CONTENT, schema=self.SCHEMA)
        return out, json.loads(m.call_args[0][0].data)

    def test_request_and_streamed_answer(self):
        (data, usage), body = self.call([
            {"message": {"content": '{"a": '}}, {"message": {"content": '"ok"}'}},
            {"done": True, "done_reason": "stop", "prompt_eval_count": 120, "eval_count": 7, "message": {"content": ""}}])
        self.assertEqual(data, {"a": "ok"})
        self.assertEqual((usage["input_tokens"], usage["output_tokens"], usage["calls"]), (120, 7, 1))
        self.assertEqual((body["model"], body["format"], body["options"]["num_ctx"]), ("test-model", self.SCHEMA, 4000))
        self.assertEqual(body["options"]["temperature"], 0)
        user = body["messages"][1]["content"]
        self.assertIn("[Page 1] Paper text.", user)
        self.assertIn("TASK: do it.", user)
        self.assertNotIn("PDFBYTES", json.dumps(body))

    def test_never_analyses_a_truncated_paper(self):
        from appraisal.services import llm_ollama
        from appraisal.services.llm import LLMError
        long = [{"type": "text", "text": "word " * 4000}]
        with mock.patch("urllib.request.urlopen") as m, self.assertRaisesRegex(LLMError, "too long"):
            llm_ollama.call_json(task="t", system="SYS", content=long, schema=self.SCHEMA)
        m.assert_not_called()
        done = {"done": True, "done_reason": "stop", "eval_count": 3, "message": {"content": '{"a": "x"}'}}
        with self.assertRaisesRegex(LLMError, "did not fit"):
            self.call([dict(done, prompt_eval_count=4000)])
        with self.assertRaisesRegex(LLMError, "cut off"):
            self.call([dict(done, prompt_eval_count=50, done_reason="length")])
        with self.assertRaisesRegex(LLMError, "malformed"):
            self.call([dict(done, prompt_eval_count=50, message={"content": '{"a": '})])
        with self.assertRaisesRegex(LLMError, "error during"):
            self.call([{"error": "out of memory"}])

    def test_setup_banner(self):
        from appraisal.services import llm, llm_ollama
        for tags, expect in (({"models": [{"name": "test-model:latest"}]}, ""),
                             ({"models": [{"name": "other:latest"}]}, "not installed")):
            llm_ollama._status_cache["key"] = None
            with mock.patch("urllib.request.urlopen", return_value=_FakeStream([tags])),                     mock.patch("json.load", return_value=tags):
                problem = llm.setup_problem()
            self.assertTrue(problem == "" if not expect else expect in problem, problem)
        llm_ollama._status_cache["key"] = None
        with mock.patch("urllib.request.urlopen", side_effect=OSError("refused")):
            self.assertIn("not reachable", llm.setup_problem())
        llm_ollama._status_cache["key"] = None


OPENAI = dict(settings.APPRAISAL, PROVIDER="openai", MODEL="gpt-test", OPENAI_BASE_URL="", OPENAI_TIMEOUT=30,
              EFFORT="high")


def _openai_response(text="", status="completed", reason=None, refusal=False):
    from types import SimpleNamespace as NS
    part = NS(type="refusal", refusal="no") if refusal else NS(type="output_text", text=text)
    return NS(output=[NS(type="message", content=[part])], output_text="" if refusal else text, status=status,
              incomplete_details=NS(reason=reason) if reason else None, error=None,
              usage=NS(input_tokens=1000, output_tokens=50, input_tokens_details=NS(cached_tokens=800)))


@override_settings(APPRAISAL=OPENAI)
class OpenAIBackendTests(TestCase):
    SCHEMA = {"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"], "additionalProperties": False}
    CONTENT = [{"type": "document", "source": {"data": "UERG"}}, {"type": "text", "text": "[Page 1] Paper."},
               {"type": "text", "text": "TASK: do it."}]

    def run_call(self, *responses):
        from appraisal.services import llm_openai
        client = mock.Mock()
        client.responses.create.side_effect = list(responses)
        with mock.patch.object(llm_openai, "_get_client", return_value=client):
            out = llm_openai.call_json(task="t", system="SYS", content=self.CONTENT, schema=self.SCHEMA)
        return out, client.responses.create.call_args_list

    def test_request_shape_and_usage(self):
        (data, usage), calls = self.run_call(_openai_response('{"a": "ok"}'))
        self.assertEqual(data, {"a": "ok"})
        self.assertEqual((usage["input_tokens"], usage["cache_read_input_tokens"], usage["output_tokens"]), (200, 800, 50))
        kw = calls[0].kwargs
        self.assertEqual((kw["model"], kw["instructions"], kw["store"]), ("gpt-test", "SYS", False))
        self.assertEqual(kw["text"]["format"]["schema"], self.SCHEMA)
        self.assertTrue(kw["text"]["format"]["strict"])
        self.assertEqual(kw["reasoning"], {"effort": "high"})
        parts = kw["input"][0]["content"]
        self.assertEqual([p["type"] for p in parts], ["input_file", "input_text", "input_text"])
        self.assertEqual(parts[0]["file_data"], "data:application/pdf;base64,UERG")

    def test_failures_are_reported_not_hidden(self):
        from appraisal.services.llm import LLMError
        for resp, msg in ((_openai_response(status="incomplete", reason="max_output_tokens"), "cut off"),
                          (_openai_response(refusal=True), "declined"),
                          (_openai_response('{"a": '), "malformed")):
            with self.assertRaisesRegex(LLMError, msg):
                self.run_call(resp)

    def test_setup_banner(self):
        from appraisal.services import llm
        with mock.patch.dict("os.environ", {"OPENAI_API_KEY": ""}):
            self.assertIn("No OpenAI API key", llm.setup_problem())
        with mock.patch.dict("os.environ", {"OPENAI_API_KEY": "sk-test"}):
            self.assertEqual(llm.setup_problem(), "")


class OpenAIReasoningFallbackTests(OpenAIBackendTests):
    def test_model_without_reasoning_support(self):
        import openai
        from appraisal.services import llm_openai
        llm_openai._no_reasoning.clear()
        msg = "Error code: 400 - Unsupported parameter: 'reasoning.effort' is not supported with this model."
        err = openai.BadRequestError.__new__(openai.BadRequestError)
        Exception.__init__(err, msg)
        err.message = msg
        (data, _), calls = self.run_call(err, _openai_response('{"a": "ok"}'))
        self.assertEqual(data, {"a": "ok"})
        self.assertIn("reasoning", calls[0].kwargs)
        self.assertNotIn("reasoning", calls[1].kwargs)
        (data, _), calls = self.run_call(_openai_response('{"a": "again"}'))
        self.assertNotIn("reasoning", calls[0].kwargs)   # remembered: no second failed request
        llm_openai._no_reasoning.clear()


class SummarySecondSearchTests(TestCase):
    def run_summary(self, first, second):
        from types import SimpleNamespace as NS
        from appraisal.services import prompts
        from appraisal.services.llm import LLMError
        from appraisal.tests.fixtures import Q_RESULT, publication_pdf
        from appraisal.services import pdf_ingest
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "p.pdf"
            path.write_bytes(publication_pdf())
            pages = pdf_ingest.ingest(path)["pages"]
        good = {"text": "Found.", "reported": True, "evidence": [Q_RESULT]}
        calls = []

        def call(name, block, schema, effort=None):
            keys = list(schema["properties"]["fields"]["properties"])
            self.assertEqual(schema["properties"]["fields"]["required"], keys)
            calls.append(keys)
            special = first if len(calls) == 1 else second
            if special is None:
                raise LLMError("down")
            return {"fields": {k: special.get(k, good) for k in keys if special.get(k, good)}}, {}

        ap = NS(pk=1, summary={})
        runner = NS(ap=ap, design_label="RCT", index=evidence.PageIndex(pages), _call=call, _stage=lambda *a: None,
                    _add_usage=lambda u: None, _set_part=lambda *a: None, _done=lambda *a: None)
        runner._summary_fields = lambda recheck=None: agent.Runner._summary_fields(runner, recheck)
        agent.Runner.summary(runner)
        self.assertEqual(calls[0], [k for k, _ in prompts.SUMMARY_FIELDS])
        return {f["key"]: f for f in ap.summary["fields"]}, calls

    def test_weak_fields_are_searched_again(self):
        from appraisal.tests.fixtures import Q_FABRICATED
        absent = {"text": "No safety data.", "reported": False, "evidence": []}
        first = {"statistical_methods": {"text": "", "reported": True, "evidence": []}, "safety": absent,
                 "outcomes": {"text": "Original.", "reported": True, "evidence": [Q_FABRICATED]}}
        fields, calls = self.run_summary(first, {})
        self.assertEqual(calls[1], ["outcomes", "statistical_methods", "safety"])
        for key in calls[1]:
            self.assertEqual((fields[key]["text"], fields[key]["reported"]), ("Found.", True), key)

    def test_absent_information_stays_absent(self):
        from appraisal.tests.fixtures import Q_FABRICATED
        absent = {"text": "No safety data.", "reported": False, "evidence": []}
        invented = {"text": "Invented.", "reported": True, "evidence": [Q_FABRICATED]}
        fields, _ = self.run_summary({"safety": absent}, {"safety": invented})
        self.assertEqual((fields["safety"]["text"], fields["safety"]["reported"]), ("No safety data.", False))

    def test_failed_second_search_keeps_the_first_answer(self):
        absent = {"text": "No safety data.", "reported": False, "evidence": []}
        fields, _ = self.run_summary({"safety": absent}, None)
        self.assertEqual(fields["safety"]["text"], "No safety data.")
        self.assertIn("could not be completed", fields["safety"]["note"])


class UploadSizeTests(TestCase):
    def test_zero_means_no_size_limit(self):
        from appraisal.services import pdf_ingest
        big = SimpleUploadedFile("big.pdf", b"%PDF-1.7 test")
        big.size = 500 * 1024 * 1024
        pdf_ingest.validate_upload(big, 0)
        with self.assertRaisesRegex(pdf_ingest.PdfError, "larger than the 30 MB"):
            pdf_ingest.validate_upload(big, 30)

    def test_form_accepts_a_file_over_the_old_limit(self):
        from appraisal.tests.fixtures import publication_pdf
        call_command("load_casp", "--from-json", verbosity=0, stdout=io.StringIO())
        self.client.force_login(get_user_model().objects.create_user("big", password="pw"))
        # 32 MB: a valid PDF padded with trailing comment bytes.
        body = publication_pdf() + b"\n%" + b"0" * (32 * 1024 * 1024)
        import tempfile
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp, \
                override_settings(MEDIA_ROOT=tmp, MAX_UPLOAD_MB=0), mock.patch("appraisal.services.agent.start"):
            self.assertNotContains(self.client.get("/"), "up to")
            self.client.post("/", {"publication": SimpleUploadedFile("big.pdf", body)})
        self.assertEqual(Appraisal.objects.count(), 1)
        self.assertGreater(Appraisal.objects.get().publication.size_bytes, 32 * 1024 * 1024)
