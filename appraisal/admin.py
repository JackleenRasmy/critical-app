from django.contrib import admin

from .models import Appraisal, AuditEvent, CaspAnswer, CaspChecklist, CaspQuestion, Publication, ScoringProfile, SectionScore


class CaspQuestionInline(admin.TabularInline):
    """Original CASP wording is shown read-only: it is never edited by hand."""
    model = CaspQuestion
    extra = 0
    can_delete = False
    fields = ("question_id", "section_letter", "text", "is_answerable", "validation")
    readonly_fields = fields

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(CaspChecklist)
class CaspChecklistAdmin(admin.ModelAdmin):
    list_display = ("design_label", "name", "version", "is_active", "validation_status", "source_file", "imported_at")
    list_filter = ("is_active", "validation_status", "design_key")
    search_fields = ("name", "design_label", "source_file")
    readonly_fields = ("name", "source_file", "source_sha256", "source_pdf_created", "source_page_count",
                       "structure", "validation_status", "validation_report", "imported_at", "preamble",
                       "citation_example", "licence", "attribution_note")
    inlines = [CaspQuestionInline]
    actions = ["make_active"]

    @admin.action(description="Activate the selected version for new appraisals")
    def make_active(self, request, queryset):
        done = 0
        for checklist in queryset:
            if checklist.validation_status == "passed":
                checklist.activate()
                done += 1
        self.message_user(request, f"{done} checklist version(s) activated (only validated versions can be activated).")

    def save_model(self, request, obj, form, change):
        if obj.is_active:
            CaspChecklist.objects.filter(design_key=obj.design_key, is_active=True).exclude(pk=obj.pk).update(is_active=False)
        super().save_model(request, obj, form, change)


@admin.register(ScoringProfile)
class ScoringProfileAdmin(admin.ModelAdmin):
    list_display = ("label", "design_key", "is_customised", "updated_at")

    def save_model(self, request, obj, form, change):
        obj.is_customised = True
        super().save_model(request, obj, form, change)


class CaspAnswerInline(admin.TabularInline):
    model = CaspAnswer
    extra = 0
    fields = ("question", "ai_answer", "answer", "provenance", "reviewed_by")
    readonly_fields = ("question", "ai_answer")


class SectionScoreInline(admin.TabularInline):
    model = SectionScore
    extra = 0
    fields = ("section_key", "applicable", "ai_score", "score", "provenance", "reviewed_by")
    readonly_fields = ("section_key", "ai_score")


@admin.register(Appraisal)
class AppraisalAdmin(admin.ModelAdmin):
    list_display = ("id", "publication", "checklist", "status", "review_status", "approved_by", "created_at")
    list_filter = ("status", "review_status", "design_key")
    inlines = [CaspAnswerInline, SectionScoreInline]


@admin.register(Publication)
class PublicationAdmin(admin.ModelAdmin):
    list_display = ("display_title", "journal", "year", "doi", "page_count", "uploaded_at")
    search_fields = ("title", "doi", "pmid", "original_name")
    exclude = ("pages",)


@admin.register(AuditEvent)
class AuditEventAdmin(admin.ModelAdmin):
    list_display = ("at", "appraisal", "actor", "action", "detail")
    list_filter = ("action",)

    def has_change_permission(self, request, obj=None):
        return False
