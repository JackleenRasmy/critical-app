"""Publication Quality Scoring System (application-defined, not CASP).

Transparent by construction:

* Every section has predefined criteria, chosen per study-design family. Each
  criterion is tagged ``methodology`` (how the study was done) or ``reporting``
  (how well it is described), so the two can be reported separately.
* The AI rates each criterion and must quote evidence. The *number* is then
  computed here, deterministically, from those ratings:
      section score = 100 x sum(weight x value) / sum(weight)
  with met = 1, partially met = 0.5, not met = 0, not reported = 0.
  ``not_applicable`` criteria are left out of both sums.
* A positive rating (met / partially met) with no evidence quote that could be
  verified in the publication is not counted at all ("unverified").
* Overall score = weighted mean of section scores using the design-specific
  weights, renormalised over the sections that are applicable and scored.

This is an AI-assisted quality indicator. It is not an official CASP score and
not a validated quality scale.
"""
from __future__ import annotations

from copy import deepcopy

SECTIONS = [
    ("title_abstract", "Title & Abstract"),
    ("introduction", "Introduction & Background"),
    ("objectives", "Research Objectives"),
    ("design_methodology", "Study Design & Methodology"),
    ("population_sample", "Study Population & Sample Size"),
    ("data_collection", "Data Collection"),
    ("statistical_analysis", "Statistical Analysis"),
    ("results", "Results"),
    ("discussion", "Discussion"),
    ("limitations", "Limitations"),
    ("conclusion", "Conclusion"),
]
SECTION_LABELS = dict(SECTIONS)
SECTION_ORDER = [k for k, _ in SECTIONS]

RATINGS = ["met", "partially_met", "not_met", "not_reported", "not_applicable"]
RATING_LABELS = {
    "met": "Met", "partially_met": "Partially met", "not_met": "Not met",
    "not_reported": "Not reported", "not_applicable": "Not applicable", "unverified": "Unverified (not counted)",
}
RATING_VALUES = {"met": 1.0, "partially_met": 0.5, "not_met": 0.0, "not_reported": 0.0}

DISCLAIMER = (
    "This is an AI-generated assessment produced by the AI Critical Appraisal Assistant. The section scores and "
    "the overall publication score are application-defined quality indicators: they are not an official CASP "
    "score, CASP does not issue numerical scores, and this is not a validated quality scale. Scores must be "
    "interpreted by a qualified reviewer alongside the evidence quoted from the publication."
)

BANDS = [(85, "High"), (70, "Good"), (50, "Moderate"), (0, "Low")]

M, R = "methodology", "reporting"


def _c(prefix, rows):
    return [{"id": f"{prefix}{i}", "kind": kind, "text": text, "weight": 1} for i, (kind, text) in enumerate(rows, 1)]


COMMON = {
    "title_abstract": _c("ta", [
        (R, "The title identifies the study design or type of research."),
        (R, "The abstract states the objective, methods, results and conclusion (structured or clearly organised)."),
        (R, "The abstract reports the principal findings, with estimates and precision where applicable."),
        (R, "The abstract's conclusions are consistent with the results reported in the full text."),
    ]),
    "introduction": _c("in", [
        (R, "The scientific background and context are explained with reference to prior evidence."),
        (R, "The knowledge gap or rationale for the study is explicitly stated."),
        (R, "The background evidence cited is relevant and adequately referenced."),
    ]),
    "objectives": _c("ob", [
        (R, "The objectives or research question are explicitly stated."),
        (M, "The question is focused: population, intervention / exposure / test, comparator and outcomes are "
            "identifiable as applicable to the design."),
        (M, "The primary objective or hypothesis was pre-specified (e.g. a protocol or registration is referenced)."),
    ]),
    "results": _c("re", [
        (R, "Participant (or study) flow and the numbers analysed at each stage are reported."),
        (R, "Baseline or descriptive characteristics of the participants (or included studies) are presented."),
        (R, "Results are reported for all outcomes or aims set out in the methods, with no evident selective reporting."),
        (R, "Main results are reported with measures of precision (e.g. confidence intervals) where applicable."),
        (R, "Harms, adverse events or unintended effects are reported where applicable."),
        (R, "Tables and figures are consistent with the text and sufficient to support the findings."),
    ]),
    "discussion": _c("di", [
        (R, "Key findings are summarised with reference to the study objectives."),
        (M, "The interpretation is consistent with the results and does not overstate them."),
        (R, "Findings are compared with existing evidence."),
        (R, "Generalisability or applicability of the findings is discussed."),
    ]),
    "limitations": _c("li", [
        (R, "Limitations of the study are explicitly acknowledged."),
        (M, "The principal sources of bias or confounding relevant to this design are addressed."),
        (R, "The likely direction or magnitude of the impact of the limitations on the findings is discussed."),
    ]),
    "conclusion": _c("co", [
        (M, "The conclusions are supported by the data presented."),
        (M, "The conclusions address the stated objectives without unjustified extrapolation."),
        (R, "Implications for practice or further research are stated with appropriate caution."),
    ]),
}

FAMILY_CRITERIA = {
    "rct": {
        "design_methodology": [
            (M, "The method used to generate the random allocation sequence is described and appropriate."),
            (M, "Allocation concealment is described and adequate."),
            (M, "Blinding of participants, care providers and outcome assessors is described, or its absence is justified."),
            (R, "The trial design (e.g. parallel, crossover; allocation ratio) and setting are clearly described."),
            (R, "Trial registration and protocol availability are reported."),
        ],
        "population_sample": [
            (R, "Eligibility (inclusion and exclusion) criteria are clearly defined."),
            (M, "The sample size was determined by an a priori power calculation with stated assumptions."),
            (R, "Recruitment settings, sources and dates are reported."),
            (M, "The study groups were comparable at baseline."),
        ],
        "data_collection": [
            (R, "Interventions and comparators are described in sufficient detail to allow replication."),
            (M, "Primary and secondary outcomes are pre-specified and clearly defined, including timing of assessment."),
            (M, "Outcome measurement methods are valid and were applied identically across study groups."),
            (M, "Follow-up is sufficiently complete, with losses and exclusions accounted for by group."),
        ],
        "statistical_analysis": [
            (M, "The statistical methods are appropriate for the outcome types and the trial design."),
            (M, "The analysis follows the intention-to-treat principle, or deviations are justified."),
            (M, "The handling of missing data is described and appropriate."),
            (M, "Multiplicity, subgroup and interim analyses are pre-specified and handled appropriately."),
            (R, "The analysis is described in enough detail to be reproduced."),
        ],
    },
    "observational": {
        "design_methodology": [
            (R, "The study design is clearly identified and appropriate to the research question."),
            (M, "Exposures and outcomes are clearly defined, with a temporal relationship appropriate to the design."),
            (M, "Potential confounding factors were identified in advance."),
            (M, "Measures taken to reduce selection bias and information bias are described."),
            (R, "The setting, locations and relevant dates are reported."),
        ],
        "population_sample": [
            (R, "Eligibility criteria and the sources and methods of participant selection are defined "
                "(including selection of cases and controls or comparison groups where relevant)."),
            (M, "The study sample is representative of the target population."),
            (M, "The sample size is justified (power or precision)."),
            (R, "Non-participation, non-response and loss to follow-up are reported."),
        ],
        "data_collection": [
            (M, "Exposure was measured with valid and reliable methods."),
            (M, "Outcome was measured with valid and reliable methods."),
            (M, "Measurement was comparable across groups, with assessors blinded where feasible."),
            (M, "The follow-up or observation period was adequate and sufficiently complete for the design."),
        ],
        "statistical_analysis": [
            (M, "The statistical methods are appropriate for the design and the data."),
            (M, "Confounding is controlled in the analysis (e.g. adjustment, stratification, matching)."),
            (M, "The handling of missing data is described and appropriate."),
            (M, "Sensitivity analyses or assessment of effect modification are reported."),
            (R, "The analysis is described in enough detail to be reproduced."),
        ],
    },
    "systematic_review": {
        "design_methodology": [
            (M, "A review protocol was pre-specified or registered (e.g. PROSPERO)."),
            (M, "The search was comprehensive (multiple sources, including unpublished literature) and the strategy is reported."),
            (M, "Study selection was performed independently by at least two reviewers."),
            (M, "Risk of bias or methodological quality of the included studies was assessed with an appropriate tool."),
            (R, "Reporting follows a recognised guideline (e.g. PRISMA), including a flow diagram."),
        ],
        "population_sample": [
            (R, "Eligibility criteria for studies are clearly defined (e.g. PICO / PECO)."),
            (R, "The numbers of records identified, screened, excluded (with reasons) and included are reported."),
            (R, "The characteristics of the included studies are presented."),
            (M, "The included study designs are appropriate to the review question."),
        ],
        "data_collection": [
            (M, "Data extraction was performed in duplicate or independently verified, using a standardised form."),
            (R, "The data items and outcomes sought are defined."),
            (M, "Methods for handling missing data or contacting study authors are described."),
        ],
        "statistical_analysis": [
            (M, "The synthesis method is appropriate (meta-analysis model, or narrative synthesis, justified)."),
            (M, "Statistical heterogeneity was assessed and explored."),
            (M, "Publication bias or small-study effects were assessed."),
            (M, "Sensitivity and subgroup analyses were pre-specified and appropriate."),
            (M, "Certainty of the body of evidence was assessed (e.g. GRADE)."),
        ],
    },
    "qualitative": {
        "design_methodology": [
            (M, "A qualitative approach is appropriate to the aim and the specific methodology is justified."),
            (R, "The research design and any theoretical framework are described."),
            (M, "The researchers' role and relationship with participants (reflexivity) are considered."),
            (M, "Ethical approval and informed consent are described."),
        ],
        "population_sample": [
            (M, "The sampling strategy is appropriate to the aims and is justified."),
            (R, "Participant characteristics and the setting are described."),
            (M, "Sample adequacy or data saturation is addressed."),
            (R, "Recruitment and non-participation are described."),
        ],
        "data_collection": [
            (R, "Data collection methods are clearly described (e.g. interviews, focus groups, topic guides)."),
            (M, "The data collection methods are appropriate to the research question and justified."),
            (R, "Recording, transcription and the form of the data are described."),
        ],
        "statistical_analysis": [
            (R, "The analytic method is described in depth (qualitative data analysis)."),
            (M, "The derivation of themes or categories from the data is transparent."),
            (M, "Credibility techniques were used (e.g. triangulation, respondent validation, more than one analyst)."),
            (M, "Contradictory or deviant data are taken into account."),
        ],
    },
    "diagnostic": {
        "design_methodology": [
            (M, "An appropriate reference standard was used."),
            (M, "The index test and the reference standard were each interpreted blind to the other."),
            (M, "All participants received both the index test and the same reference standard."),
            (R, "The index test and reference standard are described in replicable detail, including thresholds."),
        ],
        "population_sample": [
            (R, "Eligibility criteria and the recruitment method (e.g. consecutive or random) are described."),
            (M, "The spectrum of patients is representative of the intended-use population."),
            (M, "The sample size is justified."),
            (R, "Disease severity, comorbidity and prior testing are described."),
        ],
        "data_collection": [
            (M, "The tests were performed according to a defined protocol."),
            (M, "The interval between the index test and the reference standard was appropriate."),
            (R, "The handling of indeterminate or missing test results is reported."),
        ],
        "statistical_analysis": [
            (M, "Measures of diagnostic accuracy (e.g. sensitivity, specificity, likelihood ratios) are calculated appropriately."),
            (M, "Precision (confidence intervals) is reported for the accuracy estimates."),
            (M, "Test positivity thresholds were pre-specified."),
            (R, "The 2x2 data are reported or can be reconstructed."),
        ],
    },
    "economic_evaluation": {
        "design_methodology": [
            (R, "The type of economic evaluation is stated and justified."),
            (R, "The perspective of the analysis is stated."),
            (M, "The time horizon is appropriate to capture relevant costs and consequences."),
            (M, "The comparators are relevant and fully described."),
            (M, "The model structure (or trial-based design) is described and justified."),
        ],
        "population_sample": [
            (R, "The target population and any subgroups are described."),
            (M, "The sources of effectiveness data are appropriate and of adequate quality."),
            (R, "The setting and location are described."),
        ],
        "data_collection": [
            (M, "All relevant resources and costs for each alternative are identified."),
            (M, "Costs are measured and valued credibly (sources, price year, currency)."),
            (M, "Health outcomes are measured and valued appropriately (e.g. source of utilities for QALYs)."),
        ],
        "statistical_analysis": [
            (M, "Discounting of costs and consequences is applied appropriately."),
            (M, "An incremental analysis of costs and consequences is performed."),
            (M, "Uncertainty is examined with adequate sensitivity analysis."),
            (R, "Analytical methods and assumptions are reported transparently."),
        ],
    },
    "clinical_prediction_rule": {
        "design_methodology": [
            (R, "The rule, its predictor variables and the outcome are clearly defined."),
            (M, "The study design is appropriate for deriving and/or validating the rule."),
            (M, "The rule was validated in a sample different from the derivation sample."),
            (M, "Predictors and outcome were assessed blind to each other."),
        ],
        "population_sample": [
            (R, "Eligibility criteria and participant selection are described."),
            (M, "The spectrum of patients is appropriate to the intended use of the rule."),
            (M, "The sample size is adequate relative to the number of predictors and outcome events."),
            (R, "Exclusions and dropouts are described."),
        ],
        "data_collection": [
            (M, "Predictors were measured in a standardised, reproducible way."),
            (M, "The outcome was measured in the same way in all participants."),
            (R, "Missing data are reported."),
        ],
        "statistical_analysis": [
            (M, "The methods used to construct the rule are appropriate and clearly described."),
            (M, "Performance (discrimination and calibration, or sensitivity / specificity) is reported."),
            (M, "Precision (confidence intervals) is reported for the performance estimates."),
            (M, "Overfitting is addressed (e.g. internal validation, shrinkage)."),
        ],
    },
}
_PREFIX = {"design_methodology": "dm", "population_sample": "ps", "data_collection": "dc", "statistical_analysis": "sa"}

DESIGN_FAMILY = {
    "rct": "rct", "cohort": "observational", "case_control": "observational", "cross_sectional": "observational",
    "systematic_review": "systematic_review", "systematic_review_meta_analysis_rct": "systematic_review",
    "systematic_review_observational": "systematic_review", "qualitative": "qualitative",
    "diagnostic": "diagnostic", "economic_evaluation": "economic_evaluation",
    "clinical_prediction_rule": "clinical_prediction_rule",
}

_BASE_W = dict(title_abstract=5, introduction=5, objectives=8, design_methodology=20, population_sample=12,
               data_collection=10, statistical_analysis=12, results=13, discussion=7, limitations=4, conclusion=4)
FAMILY_WEIGHTS = {
    "systematic_review": dict(_BASE_W, design_methodology=24, population_sample=10, data_collection=8,
                              statistical_analysis=14, results=12, discussion=6),
    "qualitative": dict(_BASE_W, introduction=6, design_methodology=18, data_collection=13,
                        statistical_analysis=13, results=11, discussion=6),
    "economic_evaluation": dict(_BASE_W, design_methodology=18, population_sample=8, data_collection=15,
                                statistical_analysis=15, results=12, discussion=6),
}


def default_profile(design_key: str) -> dict:
    family = DESIGN_FAMILY.get(design_key, "observational")
    criteria = deepcopy(COMMON)
    for section, rows in FAMILY_CRITERIA[family].items():
        criteria[section] = _c(_PREFIX[section], rows)
    return {
        "design_key": design_key, "family": family,
        "weights": dict(FAMILY_WEIGHTS.get(family, _BASE_W)),
        "criteria": {k: criteria[k] for k in SECTION_ORDER},
    }


def ensure_profiles() -> int:
    """Create a ScoringProfile for every design that has a checklist. Returns number created."""
    from ..models import CaspChecklist, ScoringProfile
    created = 0
    for key, label in CaspChecklist.objects.values_list("design_key", "design_label").distinct():
        d = default_profile(key)
        _, was_created = ScoringProfile.objects.get_or_create(
            design_key=key, defaults={"label": label, "weights": d["weights"], "criteria": d["criteria"]})
        created += was_created
    return created


def get_profile(design_key: str) -> dict:
    """Active criteria and weights for a design (database first, defaults otherwise)."""
    from ..models import ScoringProfile
    d = default_profile(design_key)
    p = ScoringProfile.objects.filter(design_key=design_key).first()
    if p:
        d["weights"] = {k: float(p.weights.get(k, d["weights"][k])) for k in SECTION_ORDER}
        d["criteria"] = {k: p.criteria.get(k) or d["criteria"][k] for k in SECTION_ORDER}
        d["is_customised"] = p.is_customised
    return d


def validate_weights(weights: dict) -> dict:
    out = {}
    for k in SECTION_ORDER:
        try:
            v = float(weights.get(k, 0))
        except (TypeError, ValueError):
            raise ValueError(f"Weight for '{SECTION_LABELS[k]}' is not a number.")
        if v < 0 or v > 100:
            raise ValueError(f"Weight for '{SECTION_LABELS[k]}' must be between 0 and 100.")
        out[k] = v
    if sum(out.values()) <= 0:
        raise ValueError("At least one section weight must be greater than zero.")
    return out


def _has_support(evidence: list) -> bool:
    return any(e.get("verification") in ("verified", "verified_other_page", "approximate") for e in evidence or [])


def score_section(criteria_def: list, rated: dict) -> dict:
    """Combine criterion definitions with AI ratings and compute the section score.

    ``rated`` maps criterion id -> {rating, justification, evidence}.
    """
    rows, flags = [], []
    num = {"all": 0.0, M: 0.0, R: 0.0}
    den = {"all": 0.0, M: 0.0, R: 0.0}
    for c in criteria_def:
        r = rated.get(c["id"]) or {}
        rating = r.get("rating") if r.get("rating") in RATINGS else "missing"
        evidence = r.get("evidence") or []
        effective = rating
        if rating in ("met", "partially_met") and not _has_support(evidence):
            effective = "unverified"
            flags.append(f"'{c['text']}' was rated {RATING_LABELS[rating].lower()} but no quote could be verified "
                         "in the publication; it is excluded from the score.")
        elif rating == "not_met" and not _has_support(evidence):
            flags.append(f"'{c['text']}' is rated not met without a verified quote; treat with caution.")
        if rating == "missing":
            flags.append(f"'{c['text']}' was not rated by the AI; it is excluded from the score.")
        if effective in RATING_VALUES:
            w = float(c.get("weight", 1))
            for key in ("all", c["kind"]):
                num[key] += w * RATING_VALUES[effective]
                den[key] += w
        if rating == "not_reported":
            deficit = "reporting"
        elif effective in ("not_met", "partially_met"):
            deficit = c["kind"]
        else:
            deficit = ""
        rows.append({
            "id": c["id"], "text": c["text"], "kind": c["kind"], "weight": c.get("weight", 1),
            "rating": rating, "effective_rating": effective, "deficit": deficit,
            "justification": r.get("justification", ""), "evidence": evidence,
        })

    def pct(k):
        return round(100 * num[k] / den[k], 1) if den[k] else None

    all_na = bool(rows) and all(r["rating"] == "not_applicable" for r in rows)
    if pct("all") is None and not all_na:
        flags.append("No criterion could be scored on verifiable evidence; this section is left unscored.")
    return {"criteria": rows, "score": pct("all"), "methodology_score": pct(M), "reporting_score": pct(R),
            "all_not_applicable": all_na, "flags": flags}


def band(score):
    if score is None:
        return ""
    return next(label for cut, label in BANDS if score >= cut)


def compute_overall(section_scores, weights: dict) -> dict:
    """Weighted overall score with non-applicable / unscored sections excluded and weights renormalised."""
    rows, included = [], []
    for s in section_scores:
        w = float(weights.get(s.section_key, 0))
        row = {"key": s.section_key, "label": SECTION_LABELS.get(s.section_key, s.section_key), "weight": w,
               "applicable": s.applicable, "score": s.score, "ai_score": s.ai_score,
               "provenance": s.provenance, "normalised_weight": None, "contribution": None, "excluded_reason": ""}
        if not s.applicable:
            row["excluded_reason"] = "Not applicable to this publication"
        elif s.score is None:
            row["excluded_reason"] = "Not scored — insufficient verifiable evidence"
        elif w <= 0:
            row["excluded_reason"] = "Weight is zero"
        else:
            included.append(row)
        rows.append(row)
    total_w = sum(r["weight"] for r in included)
    total = None
    if total_w > 0:
        for r in included:
            r["normalised_weight"] = round(100 * r["weight"] / total_w, 2)
            r["contribution"] = round(r["score"] * r["weight"] / total_w, 2)
        total = round(sum(r["score"] * r["weight"] for r in included) / total_w, 1)
    ranked = sorted(included, key=lambda r: r["score"])
    excluded = [r for r in rows if r["excluded_reason"]]
    formula = ("Overall score = Σ (section score × section weight) ÷ Σ (weights of included sections). "
               f"{len(included)} of {len(rows)} sections are included; their weights sum to {total_w:g} and are "
               "rescaled to 100%.")
    if excluded:
        formula += " Excluded and not penalised: " + "; ".join(
            f"{r['label']} ({r['excluded_reason'].lower()})" for r in excluded) + "."
    return {
        "score": total, "band": band(total), "rows": rows, "formula": formula,
        "strongest": [r["key"] for r in ranked[::-1][:2]] if included else [],
        "weakest": [r["key"] for r in ranked[:2]] if included else [],
        "included_weight": total_w, "human_adjusted": any(r["provenance"] == "human_edited" for r in included),
    }
