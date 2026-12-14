from django.db import models
from django.utils import timezone


# ---------------------------------------------------------------------------
# CASP checklist library
# ---------------------------------------------------------------------------
class CaspChecklist(models.Model):
    """One version of one CASP checklist, imported from validated JSON."""

    design_key = models.SlugField(max_length=60, help_text="Study design identifier, e.g. 'rct'.")
    design_label = models.CharField(max_length=120)
    name = models.CharField(max_length=255, help_text="Checklist title exactly as printed in the PDF.")
    version = models.CharField(max_length=40, help_text="Version label, e.g. '2024' or 'October 2026'.")
    citation_year = models.CharField(max_length=8, blank=True)
    citation_example = models.TextField(blank=True)
    licence = models.TextField(blank=True)
    attribution_note = models.TextField(blank=True)
    preamble = models.TextField(blank=True)
    publisher = models.CharField(max_length=120, default="Critical Appraisal Skills Programme (CASP)")
    source_file = models.CharField(max_length=255)
    source_sha256 = models.CharField(max_length=64)
    source_pdf_created = models.CharField(max_length=10, blank=True)
    source_page_count = models.PositiveIntegerField(default=0)
    structure = models.JSONField(default=list, help_text="Document-order sequence of sections, questions and notes.")
    validation_status = models.CharField(max_length=10, default="unknown")
    validation_report = models.JSONField(default=dict, blank=True)
    is_active = models.BooleanField(default=False, help_text="The active version is used for new appraisals.")
    admin_notes = models.TextField(blank=True)
    imported_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["design_label", "-imported_at"]
        constraints = [
            models.UniqueConstraint(fields=["design_key", "version", "source_sha256"], name="uniq_checklist_version"),
            models.UniqueConstraint(fields=["design_key"], condition=models.Q(is_active=True),
                                    name="one_active_checklist_per_design"),
        ]

    def __str__(self):
        return f"{self.design_label} — CASP {self.version}"

    def activate(self):
        CaspChecklist.objects.filter(design_key=self.design_key, is_active=True).exclude(pk=self.pk).update(
            is_active=False)
        self.is_active = True
        self.save(update_fields=["is_active"])

    @classmethod
    def active_for(cls, design_key):
        return cls.objects.filter(design_key=design_key, is_active=True).first()

    def answerable_questions(self):
        return self.questions.filter(is_answerable=True)


class CaspQuestion(models.Model):
    checklist = models.ForeignKey(CaspChecklist, related_name="questions", on_delete=models.CASCADE)
    order = models.PositiveIntegerField()
    question_id = models.CharField(max_length=12, help_text="e.g. '4a', '6.1', 'final'.")
    number = models.PositiveIntegerField(null=True, blank=True)
    sub_id = models.CharField(max_length=4, blank=True)
    parent_id = models.CharField(max_length=12, blank=True)
    section_letter = models.CharField(max_length=2, blank=True)
    section_title = models.CharField(max_length=255, blank=True)
    text = models.TextField(help_text="Original CASP wording. Do not edit.")
    guidance_label = models.CharField(max_length=40, blank=True)
    guidance = models.JSONField(default=list, blank=True)
    supplementary = models.JSONField(default=list, blank=True)
    response_options = models.JSONField(default=list, blank=True)
    is_answerable = models.BooleanField(default=True, help_text="False for parent stems that only introduce sub-questions.")
    source_page = models.PositiveIntegerField(default=0)
    validation = models.CharField(max_length=24, default="unknown")

    class Meta:
        ordering = ["checklist", "order"]
        unique_together = [("checklist", "question_id")]

    def __str__(self):
        return f"{self.checklist.design_key} Q{self.question_id}"

    @property
    def label(self):
        return "Conclusion" if self.question_id == "final" else f"Q{self.question_id}"

    @property
    def is_open_question(self):
        return self.is_answerable and not self.response_options


# ---------------------------------------------------------------------------
# Publications and appraisals
# ---------------------------------------------------------------------------
class Publication(models.Model):
    file = models.FileField(upload_to="publications/%Y/%m/")
    original_name = models.CharField(max_length=255)
    sha256 = models.CharField(max_length=64, db_index=True)
    size_bytes = models.PositiveBigIntegerField(default=0)
    page_count = models.PositiveIntegerField(default=0)
    title = models.TextField(blank=True)
    authors = models.JSONField(default=list, blank=True)
    journal = models.CharField(max_length=255, blank=True)
    year = models.CharField(max_length=8, blank=True)
    doi = models.CharField(max_length=160, blank=True)
    pmid = models.CharField(max_length=20, blank=True)
    metadata_provenance = models.JSONField(default=dict, blank=True)
    pages = models.JSONField(default=list, blank=True, help_text="Extracted text per page.")
    tables = models.JSONField(default=list, blank=True)
    figures = models.JSONField(default=list, blank=True)
    sections = models.JSONField(default=list, blank=True)
    extraction_warnings = models.JSONField(default=list, blank=True)
    uploaded_at = models.DateTimeField(default=timezone.now)

    def __str__(self):
        return self.title or self.original_name

    @property
    def display_title(self):
        return self.title or self.original_name

    @property
    def authors_short(self):
        a = self.authors or []
        if not a:
            return ""
        return a[0] + (" et al." if len(a) > 1 else "")


class Appraisal(models.Model):
    class Status(models.TextChoices):
        QUEUED = "queued", "Queued"
        RUNNING = "running", "Analysing"
        NEEDS_DESIGN = "needs_design", "Study design needs confirmation"
        READY = "ready", "Ready for review"
        FAILED = "failed", "Failed"

    class Review(models.TextChoices):
        AI_DRAFT = "ai_draft", "AI-generated draft"
        IN_REVIEW = "in_review", "Under human review"
        APPROVED = "approved", "Human-approved"

    publication = models.ForeignKey(Publication, related_name="appraisals", on_delete=models.CASCADE)
    checklist = models.ForeignKey(CaspChecklist, null=True, blank=True, on_delete=models.PROTECT)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.QUEUED)
    stage = models.CharField(max_length=40, blank=True)
    stage_detail = models.CharField(max_length=255, blank=True)
    progress = models.PositiveSmallIntegerField(default=0)
    error = models.TextField(blank=True)
    heartbeat = models.DateTimeField(null=True, blank=True)
    completed_stages = models.JSONField(default=list, blank=True)
    local_context = models.TextField(blank=True, help_text="Reader's population / setting, used for applicability questions.")

    design_key = models.CharField(max_length=60, blank=True)
    design_description = models.CharField(max_length=255, blank=True)
    design_confidence = models.FloatField(null=True, blank=True)
    design_rationale = models.TextField(blank=True)
    design_evidence = models.JSONField(default=list, blank=True)
    design_alternatives = models.JSONField(default=list, blank=True)
    design_source = models.CharField(max_length=16, blank=True, help_text="'ai' or 'user'.")

    summary = models.JSONField(default=dict, blank=True)
    synthesis = models.JSONField(default=dict, blank=True)
    overall = models.JSONField(default=dict, blank=True)
    part_status = models.JSONField(default=dict, blank=True, help_text="Provenance per report part: ai / human_edited.")
    usage = models.JSONField(default=dict, blank=True)

    review_status = models.CharField(max_length=12, choices=Review.choices, default=Review.AI_DRAFT)
    approved_by = models.CharField(max_length=120, blank=True)
    approved_at = models.DateTimeField(null=True, blank=True)
    approval_note = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"Appraisal #{self.pk} — {self.publication}"

    @property
    def is_busy(self):
        return self.status in (self.Status.QUEUED, self.Status.RUNNING)

    @property
    def is_approved(self):
        return self.review_status == self.Review.APPROVED

    def touch_review(self):
        """Any human change moves the appraisal into (or back into) review."""
        self.review_status = self.Review.IN_REVIEW
        self.approved_by, self.approved_at = "", None

    def log(self, actor, action, detail=""):
        AuditEvent.objects.create(appraisal=self, actor=actor or "system", action=action, detail=detail[:2000])


PROVENANCE = [("ai", "AI-generated"), ("human_confirmed", "Human-confirmed"), ("human_edited", "Human-edited")]


class CaspAnswer(models.Model):
    ANSWERS = ["Yes", "No", "Can't Tell", "Not Applicable"]

    appraisal = models.ForeignKey(Appraisal, related_name="casp_answers", on_delete=models.CASCADE)
    question = models.ForeignKey(CaspQuestion, on_delete=models.PROTECT)
    ai_answer = models.CharField(max_length=16, blank=True)
    ai_explanation = models.TextField(blank=True)
    ai_missing_information = models.TextField(blank=True)
    evidence = models.JSONField(default=list, blank=True)
    answer = models.CharField(max_length=16, blank=True, help_text="Current answer (AI or reviewer).")
    explanation = models.TextField(blank=True)
    reviewer_note = models.TextField(blank=True)
    deep_analysis = models.TextField(blank=True)
    deep_evidence = models.JSONField(default=list, blank=True)
    provenance = models.CharField(max_length=16, choices=PROVENANCE, default="ai")
    reviewed_by = models.CharField(max_length=120, blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    error = models.TextField(blank=True)

    class Meta:
        ordering = ["question__order"]
        unique_together = [("appraisal", "question")]

    @property
    def is_modified(self):
        return self.answer != self.ai_answer or self.explanation != self.ai_explanation


class SectionScore(models.Model):
    appraisal = models.ForeignKey(Appraisal, related_name="section_scores", on_delete=models.CASCADE)
    section_key = models.CharField(max_length=32)
    order = models.PositiveIntegerField(default=0)
    applicable = models.BooleanField(default=True)
    not_applicable_reason = models.TextField(blank=True)
    criteria = models.JSONField(default=list, blank=True, help_text="Criterion ratings with evidence.")
    ai_score = models.FloatField(null=True, blank=True)
    methodology_score = models.FloatField(null=True, blank=True)
    reporting_score = models.FloatField(null=True, blank=True)
    score = models.FloatField(null=True, blank=True, help_text="Current score (AI-derived or reviewer).")
    explanation = models.TextField(blank=True)
    methodology_vs_reporting = models.TextField(blank=True)
    strengths = models.JSONField(default=list, blank=True)
    weaknesses = models.JSONField(default=list, blank=True)
    missing_information = models.JSONField(default=list, blank=True)
    recommendations = models.JSONField(default=list, blank=True)
    flags = models.JSONField(default=list, blank=True)
    reviewer_note = models.TextField(blank=True)
    deep_analysis = models.TextField(blank=True)
    deep_evidence = models.JSONField(default=list, blank=True)
    provenance = models.CharField(max_length=16, choices=PROVENANCE, default="ai")
    reviewed_by = models.CharField(max_length=120, blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    error = models.TextField(blank=True)

    class Meta:
        ordering = ["order"]
        unique_together = [("appraisal", "section_key")]

    @property
    def evidence_count(self):
        return sum(len(c.get("evidence", [])) for c in self.criteria)


class ScoringProfile(models.Model):
    """Configurable, study-design-specific criteria and section weights."""

    design_key = models.SlugField(max_length=60, unique=True)
    label = models.CharField(max_length=120)
    weights = models.JSONField(default=dict, help_text="Section key -> weight. Normalised at calculation time.")
    criteria = models.JSONField(default=dict, help_text="Section key -> list of {id, text, kind, weight}.")
    is_customised = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Scoring profile — {self.label}"


class AuditEvent(models.Model):
    appraisal = models.ForeignKey(Appraisal, related_name="events", on_delete=models.CASCADE)
    at = models.DateTimeField(default=timezone.now)
    actor = models.CharField(max_length=120)
    action = models.CharField(max_length=60)
    detail = models.TextField(blank=True)

    class Meta:
        ordering = ["-at", "-id"]
