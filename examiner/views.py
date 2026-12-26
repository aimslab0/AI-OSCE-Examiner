from django import forms
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from .models import ChatMessage, ExamSession, Station
from .services import ai_examiner as engine


class CheckinForm(forms.ModelForm):
    station = forms.ModelChoiceField(
        queryset=Station.objects.filter(is_active=True), empty_label="Choose a station"
    )

    class Meta:
        model = ExamSession
        fields = ("student_name", "student_id", "station")
        widgets = {
            "student_name": forms.TextInput(attrs={"placeholder": "e.g. Ali Khan", "autocomplete": "name"}),
            "student_id": forms.TextInput(attrs={"placeholder": "e.g. MED-2026-014"}),
        }
        labels = {"student_id": "Student ID", "station": "OSCE station"}

    def clean_station(self):
        station = self.cleaned_data["station"]
        self.bank = engine.snapshot(station)
        if not self.bank["SCENARIO"] or not self.bank["VIVA"]:
            raise forms.ValidationError("This station needs both practical steps and viva questions.")
        return station


@never_cache
@require_http_methods(["GET", "POST"])
def student_checkin(request):
    form = CheckinForm(request.POST if request.method == "POST" else None)
    if form.is_valid():
        with transaction.atomic():
            exam = form.save(commit=False)
            exam.station_snapshot = form.bank
            exam.save()
            exam.messages.create(phase=ChatMessage.Phase.SCENARIO, role=ChatMessage.Role.AI,
                                 content=engine.generate_greeting(exam))
        request.session["student_id"] = exam.student_id
        return redirect("exam_room", session_id=exam.pk)
    return render(request, "examiner/checkin.html", {"form": form, "live": engine.live_enabled()})


def owned_exam(request, session_id):
    return get_object_or_404(ExamSession.objects.select_related("station"), pk=session_id,
                             student_id=request.session.get("student_id"))


def context(exam):
    bank = exam.station_snapshot or engine.snapshot(exam.station)
    return {
        "exam": exam, "bank": bank, "transcript": exam.messages.all(),
        "fallback": any(a["mode"] == "Mock fallback" for a in exam.assessments),
        "modes": " / ".join(sorted({a["mode"] for a in exam.assessments})),
    }


@never_cache
@require_http_methods(["GET", "POST"])
def exam_room(request, session_id):
    exam = owned_exam(request, session_id)
    if exam.status == ExamSession.Status.COMPLETED:
        return redirect("exam_result", session_id=session_id)
    viva = exam.status == ExamSession.Status.IN_VIVA
    if not exam.station_snapshot:
        exam.station_snapshot = engine.snapshot(exam.station)
    bank = exam.station_snapshot
    items = bank["VIVA" if viva else "SCENARIO"]
    answered = exam.current_step_index + (len(bank["SCENARIO"]) if viva else 0)
    if (not bank["SCENARIO"] or not bank["VIVA"] or exam.current_step_index >= len(items)
            or answered != len(exam.assessments)):
        return render(request, "examiner/student/unavailable.html", {"exam": exam})
    error = ""
    if request.method == "POST":
        message = request.POST.get("message", "").strip()
        if request.POST.get("turn") != str(len(exam.assessments)):
            error = "This turn has already changed. Check the latest question before replying."
        elif not message or len(message) > 4000:
            error = "Enter a response of 1 to 4,000 characters."
        else:
            process = engine.process_viva_turn if viva else engine.process_scenario_turn
            try:
                process(exam, message)
            except engine.StaleTurn:
                return redirect("exam_room", session_id=session_id)
            target = "exam_result" if exam.status == ExamSession.Status.COMPLETED else "exam_room"
            return redirect(target, session_id=session_id)
    return render(request, "examiner/exam_room.html", {
        **context(exam), "viva": viva, "error": error, "live": engine.live_enabled(),
        "number": exam.current_step_index + 1,
        "count": len(items),
    })


@never_cache
@require_GET
def exam_result(request, session_id):
    exam = owned_exam(request, session_id)
    if exam.status != ExamSession.Status.COMPLETED:
        return redirect("exam_room", session_id=session_id)
    return render(request, "examiner/exam_result.html", result_context(exam))


def result_context(exam):
    data = context(exam)
    bank = data["bank"]
    return {
        **data,
        "scenario_max": sum(step["max"] for step in bank["SCENARIO"]),
        "viva_max": sum(q["max"] for q in bank["VIVA"]),
    }
