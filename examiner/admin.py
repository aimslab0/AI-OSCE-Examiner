from django.contrib import admin

from .models import ChatMessage, ExamSession, RubricStep, Station, VivaQuestion


class RubricStepInline(admin.StackedInline):
    model = RubricStep
    extra = 0


class VivaQuestionInline(admin.StackedInline):
    model = VivaQuestion
    extra = 0


@admin.register(Station)
class StationAdmin(admin.ModelAdmin):
    list_display = ("title", "category", "is_active", "created_by", "created_at")
    list_filter = ("category", "is_active")
    search_fields = ("title", "category", "scenario_text")
    readonly_fields = ("created_by", "created_at")
    inlines = (RubricStepInline, VivaQuestionInline)

    def save_model(self, request, obj, form, change):
        if not change:
            obj.created_by = request.user
        super().save_model(request, obj, form, change)


@admin.register(RubricStep)
class RubricStepAdmin(admin.ModelAdmin):
    list_display = ("station", "step_number", "description", "max_marks")
    search_fields = ("station__title", "description")
    list_filter = ("station",)


@admin.register(VivaQuestion)
class VivaQuestionAdmin(admin.ModelAdmin):
    list_display = ("station", "order", "question_text", "max_marks")
    search_fields = ("station__title", "question_text")
    list_filter = ("station",)


class TranscriptInline(admin.TabularInline):
    model = ChatMessage
    readonly_fields = ("timestamp", "phase", "role", "content")
    can_delete = False
    extra = 0

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(ExamSession)
class ExamSessionAdmin(admin.ModelAdmin):
    list_display = ("student_name", "student_id", "station", "status", "total_score",
                    "max_possible_score", "started_at")
    list_filter = ("status", "station", "started_at")
    search_fields = ("student_name", "student_id", "station__title")
    readonly_fields = ("started_at",)
    inlines = (TranscriptInline,)


@admin.register(ChatMessage)
class ChatMessageAdmin(admin.ModelAdmin):
    list_display = ("session", "phase", "role", "timestamp")
    list_filter = ("phase", "role")
    search_fields = ("session__student_id", "session__student_name", "content")
    readonly_fields = ("timestamp",)
    list_select_related = ("session__station",)
