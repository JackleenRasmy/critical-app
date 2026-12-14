"""Test fixtures: a synthetic publication PDF and a deterministic stand-in for the model.

The synthetic paper is invented for testing only; it is not a real study.
"""
import io

from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table

from appraisal.services import scoring

PAGES = [
    [("Title", "Effect of Examplomab on Blood Pressure in Adults: A Randomised Controlled Trial"),
     ("Normal", "A. Tester, B. Sample, C. Fixture"),
     ("Normal", "Journal of Synthetic Test Data 2024; 1: 1-3. doi: 10.1234/jstd.2024.0001 PMID: 12345678"),
     ("Heading2", "Abstract"),
     ("Normal", "Background: Hypertension is common. Methods: We randomly assigned 200 adults to examplomab or placebo. "
                "Results: Systolic pressure fell by 8.2 mmHg more with examplomab (95% CI 5.1 to 11.3; p<0.001). "
                "Conclusions: Examplomab lowered blood pressure over 12 weeks."),
     ("Heading2", "Introduction"),
     ("Normal", "Hypertension remains a leading cause of cardiovascular disease. Previous small studies suggested a benefit. "
                "We aimed to determine whether examplomab lowers systolic blood pressure compared with placebo.")],
    [("Heading2", "Methods"),
     ("Normal", "This was a double-blind, parallel-group randomised controlled trial conducted at four centres. "
                "Participants were randomly assigned in a 1:1 ratio using a computer-generated sequence. "
                "Allocation was concealed using sealed opaque envelopes. Participants and investigators were blinded to treatment."),
     ("Normal", "Adults aged 18 to 75 years with systolic blood pressure above 140 mmHg were eligible. "
                "Patients with secondary hypertension were excluded."),
     ("Heading2", "Statistical analysis"),
     ("Normal", "A sample of 200 participants provided 90% power to detect a difference of 5 mmHg. "
                "Analyses followed the intention-to-treat principle using analysis of covariance.")],
    [("Heading2", "Results"),
     ("Normal", "Of 200 participants randomised, 192 completed follow-up. Baseline characteristics were similar between groups. "
                "Adverse events occurred in 12 participants receiving examplomab and 10 receiving placebo."),
     ("TABLE", [["Outcome", "Examplomab", "Placebo"], ["Change in SBP, mmHg", "-14.1", "-5.9"], ["Adverse events", "12", "10"]]),
     ("Heading2", "Discussion"),
     ("Normal", "Examplomab produced a clinically relevant reduction in blood pressure. Our findings agree with earlier work."),
     ("Heading2", "Limitations"),
     ("Normal", "The follow-up period of 12 weeks was short and the trial was not powered for clinical events."),
     ("Heading2", "Conclusion"),
     ("Normal", "Examplomab reduced systolic blood pressure in adults with hypertension over 12 weeks.")],
]


def publication_pdf() -> bytes:
    buf, styles, flow = io.BytesIO(), getSampleStyleSheet(), []
    for i, page in enumerate(PAGES):
        for style, content in page:
            flow.append(Table(content) if style == "TABLE" else Paragraph(content, styles[style]))
            flow.append(Spacer(1, 8))
        if i < len(PAGES) - 1:
            flow.append(PageBreak())
    SimpleDocTemplate(buf, pagesize=A4).build(flow)
    return buf.getvalue()


Q_RANDOM = {"quote": "Participants were randomly assigned in a 1:1 ratio using a computer-generated sequence.", "page": 2, "section": "Methods"}
Q_WRONG_PAGE = {"quote": "Analyses followed the intention-to-treat principle", "page": 1, "section": "Statistical analysis"}
Q_FABRICATED = {"quote": "The trial was monitored by an independent data safety committee throughout.", "page": 2, "section": "Methods"}
Q_RESULT = {"quote": "Of 200 participants randomised, 192 completed follow-up.", "page": 3, "section": "Results"}


class FakeLLM:
    """Deterministic replacement for ``llm.call_json`` keyed on the schema shape."""

    def __init__(self, design_key="rct", confidence=0.95, fail_on=None):
        self.design_key, self.confidence, self.fail_on, self.calls = design_key, confidence, fail_on, []

    def __call__(self, *, task, system, content, schema, effort=None, max_tokens=32000):
        self.calls.append(task)
        if self.fail_on and self.fail_on in task:
            from appraisal.services.llm import LLMError
            raise LLMError(f"Simulated failure during {task}.")
        props = schema["properties"]
        usage = {"calls": 1, "input_tokens": 100, "output_tokens": 50, "cache_read_input_tokens": 0,
                 "cache_creation_input_tokens": 0}
        if "metadata" in props:
            data = {
                "metadata": {"title": "Effect of Examplomab on Blood Pressure in Adults: A Randomised Controlled Trial",
                             "authors": ["A. Tester", "B. Sample", "Z. Invented"],
                             "journal": "Journal of Synthetic Test Data", "year": "2024",
                             "doi": "10.9999/not-in-the-paper", "pmid": "12345678"},
                "study_design": {"design_key": self.design_key, "design_description": "double-blind parallel-group RCT",
                                 "confidence": self.confidence, "rationale": "Participants were randomised to two arms.",
                                 "evidence": [Q_RANDOM], "alternatives": [{"design_key": "cohort", "reason": "none"}]},
                "sections": [{"key": k, "present": True, "heading": k.title(), "start_page": p, "end_page": p}
                             for k, p in [("abstract", 1), ("introduction", 1), ("methods", 2),
                                          ("statistical_analysis", 2), ("results", 3), ("discussion", 3),
                                          ("limitations", 3), ("conclusion", 99)]],
            }
        elif "fields" in props:
            keys = props["fields"]["items"]["properties"]["key"]["enum"]
            data = {"fields": [{"key": k, "text": f"Summary of {k}.", "reported": k != "safety",
                                "evidence": [Q_RESULT]} for k in keys]}
        elif "answers" in props:
            ids = props["answers"]["items"]["properties"]["question_id"]["enum"]
            answers = []
            for qid in ids:
                if qid == "2":
                    answers.append({"question_id": qid, "answer": "Yes", "explanation": "Randomisation is described.",
                                    "missing_information": "", "evidence": [Q_RANDOM, Q_WRONG_PAGE]})
                elif qid == "3":  # a Yes backed only by a quotation that is not in the paper
                    answers.append({"question_id": qid, "answer": "Yes", "explanation": "Claimed without real support.",
                                    "missing_information": "", "evidence": [Q_FABRICATED]})
                elif qid == "5":
                    continue  # the model skips a question
                else:
                    answers.append({"question_id": qid, "answer": "Can't Tell", "explanation": "Not reported.",
                                    "missing_information": "Details are absent.", "evidence": []})
            data = {"answers": answers}
        elif "sections" in props:
            keys = props["sections"]["items"]["properties"]["section_key"]["enum"]
            criteria = scoring.default_profile("rct")["criteria"]
            sections = []
            for key in keys:
                rows = []
                for i, c in enumerate(criteria[key]):
                    rating = ["met", "partially_met", "not_reported", "not_met", "not_applicable"][i % 5]
                    ev = [Q_FABRICATED] if (key == "discussion" and rating == "met") else (
                        [Q_RANDOM] if rating in ("met", "partially_met", "not_met") else [])
                    rows.append({"criterion_id": c["id"], "rating": rating, "justification": "Because.", "evidence": ev})
                applicable = key != "limitations"
                sections.append({"section_key": key, "applicable": applicable,
                                 "not_applicable_reason": "" if applicable else "Test: treated as not applicable.",
                                 "criteria": rows, "explanation": f"Explanation for {key}.",
                                 "methodology_vs_reporting": "Mostly reporting gaps.", "strengths": ["Clear"],
                                 "weaknesses": ["Brief"], "missing_information": ["Protocol"],
                                 "recommendations": ["Report the protocol"]})
            data = {"sections": sections}
        else:
            data = {"executive_summary": "A small trial found a blood pressure reduction.",
                    "strengths": [{"point": "Randomised design", "evidence": [Q_RANDOM]}],
                    "limitations": [{"point": "Short follow-up", "evidence": [Q_FABRICATED]}],
                    "biases": [{"bias_type": "Attrition bias", "likely_impact": "unclear",
                                "explanation": "Eight participants were lost.", "evidence": [Q_RESULT]}],
                    "overall_appraisal": "Reasonable internal validity.", "clinical_relevance": "Limited by duration.",
                    "recommendations": ["Interpret cautiously"], "further_investigation": ["Longer trials"],
                    "score_justification": "Methods are the strongest area."}
        return data, usage
