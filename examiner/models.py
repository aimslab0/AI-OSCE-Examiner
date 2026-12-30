from datetime import timedelta

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.utils import timezone


class Station(models.Model):
    time_limit_minutes = models.PositiveIntegerField(
        default=5, validators=[MinValueValidator(1)], help_text="Exam duration in minutes"
    )
    terms_and_conditions = models.TextField(
        blank=True, default="", help_text="Shown to students before and during the exam"
    )
    category = models.CharField(max_length=120)
    title = models.CharField(max_length=200)
    scenario_text = models.TextField()
    instructions = models.TextField()
    is_active = models.BooleanField(default=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["category", "title"]
        constraints = [
            models.UniqueConstraint(fields=["category", "title"], name="unique_station_title")
        ]

    def __str__(self):
        return f"{self.category} — {self.title}"


class RubricStep(models.Model):
    station = models.ForeignKey(Station, on_delete=models.CASCADE, related_name="expected_steps")
    step_number = models.PositiveSmallIntegerField(validators=[MinValueValidator(1)])
    description = models.TextField()
    max_marks = models.PositiveSmallIntegerField(validators=[MinValueValidator(1)])

    class Meta:
        ordering = ["step_number"]
        constraints = [
            models.UniqueConstraint(fields=["station", "step_number"], name="unique_station_step")
        ]

    def __str__(self):
        return f"Step {self.step_number} — {self.description[:60]}"


class VivaQuestion(models.Model):
    station = models.ForeignKey(Station, on_delete=models.CASCADE, related_name="viva_questions")
    question_text = models.TextField()
    expected_answer_guide = models.TextField()
    max_marks = models.PositiveSmallIntegerField(validators=[MinValueValidator(1)])
    order = models.PositiveSmallIntegerField(validators=[MinValueValidator(1)])

    class Meta:
        ordering = ["order"]
        constraints = [
            models.UniqueConstraint(fields=["station", "order"], name="unique_station_viva_order")
        ]

    def __str__(self):
        return f"Q{self.order} — {self.question_text[:60]}"


class ExamSession(models.Model):
    salutation = models.CharField(max_length=10, choices=[(s, s) for s in ("Mr.", "Ms.", "Dr.")], default="Mr.")
    language = models.CharField(max_length=10, choices=[("en", "English"), ("ur", "Urdu")], default="en")
    deadline_at = models.DateTimeField(null=True, blank=True)
    timed_out = models.BooleanField(default=False)

    def save(self, *args, **kwargs):
        if self._state.adding and self.deadline_at is None:
            self.deadline_at = self.started_at + timedelta(minutes=self.station.time_limit_minutes)
        super().save(*args, **kwargs)

    def remaining_seconds(self):
        if self.deadline_at is None:
            return 0
        return max(0, int((self.deadline_at - timezone.now()).total_seconds()))

    class Status(models.TextChoices):
        IN_SCENARIO = "IN_SCENARIO", "In scenario"
        IN_VIVA = "IN_VIVA", "In viva"
        COMPLETED = "COMPLETED", "Completed"

    student_name = models.CharField(max_length=150)
    student_id = models.CharField(max_length=64, db_index=True)
    station = models.ForeignKey(Station, on_delete=models.PROTECT, related_name="sessions")
    status = models.CharField(max_length=12, choices=Status, default=Status.IN_SCENARIO)
    current_step_index = models.PositiveIntegerField(default=0)
    started_at = models.DateTimeField(default=timezone.now, editable=False)
    completed_at = models.DateTimeField(null=True, blank=True)
    total_score = models.DecimalField(max_digits=9, decimal_places=2, default=0)
    max_possible_score = models.DecimalField(max_digits=9, decimal_places=2, default=0)
    scenario_score = models.DecimalField(max_digits=9, decimal_places=2, default=0)
    viva_score = models.DecimalField(max_digits=9, decimal_places=2, default=0)
    overall_feedback = models.TextField(blank=True)
    station_snapshot = models.JSONField(default=dict, blank=True, editable=False)
    assessments = models.JSONField(default=list, blank=True, editable=False)

    class Meta:
        ordering = ["-started_at"]

    def __str__(self):
        return f"{self.student_name} ({self.student_id}) — {self.station.title}"


class ChatMessage(models.Model):
    class Phase(models.TextChoices):
        SCENARIO = "SCENARIO", "Scenario"
        VIVA = "VIVA", "Viva"

    class Role(models.TextChoices):
        AI = "AI", "AI"
        STUDENT = "STUDENT", "Student"

    session = models.ForeignKey(ExamSession, on_delete=models.CASCADE, related_name="messages")
    phase = models.CharField(max_length=8, choices=Phase)
    role = models.CharField(max_length=7, choices=Role)
    content = models.TextField()
    timestamp = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["timestamp", "pk"]

    def __str__(self):
        return f"{self.phase} — {self.role}: {self.content[:60]}"
