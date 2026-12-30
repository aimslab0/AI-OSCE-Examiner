from django import forms
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from .models import ChatMessage, ExamSession, Station
from .services import ai_examiner as engine
from .services import voice


class CheckinForm(forms.ModelForm):
    station = forms.ModelChoiceField(
        queryset=Station.objects.filter(is_active=True), empty_label="Choose a station"
    )

    class Meta:
        model = ExamSession
        fields = ("salutation", "student_name", "student_id", "language", "station")
        widgets = {
            "student_name": forms.TextInput(attrs={"placeholder": "e.g. Ali Khan", "autocomplete": "name"}),
            "student_id": forms.TextInput(attrs={"placeholder": "e.g. MED-2026-014"}),
        }
        labels = {"student_id": "Student ID", "station": "OSCE station",
                  "salutation": "Title / Salutation", "language": "Preferred Language"}

    def clean_station(self):
        station = self.cleaned_data["station"]
        self.bank = engine.snapshot(station)
        if not self.bank["SCENARIO"] or not self.bank["VIVA"]:
            raise forms.ValidationError("This station needs both practical steps and viva questions.")
        return station


@never_cache
@require_http_methods(["GET", "POST"])
def student_checkin(request):
    data = None
    if request.method == "POST":
        data = request.POST.copy()
        data.setdefault("salutation", "Mr.")
        data.setdefault("language", "en")
    form = CheckinForm(data)
    if form.is_valid():
        with transaction.atomic():
            exam = form.save(commit=False)
            exam.station_snapshot = form.bank
            exam.save()
            exam.messages.create(phase=ChatMessage.Phase.SCENARIO, role=ChatMessage.Role.AI,
                                 content=engine.generate_greeting(exam))
        request.session["student_id"] = exam.student_id
        return redirect("exam_room", session_id=exam.pk)
    details = {s.pk: {"minutes": s.time_limit_minutes, "terms": s.terms_and_conditions}
               for s in form.fields["station"].queryset}
    return render(request, "examiner/checkin.html", {
        "form": form, "live": engine.live_enabled(), "station_details": details,
    })


def owned_exam(request, session_id):
    exam = get_object_or_404(ExamSession.objects.select_related("station"), pk=session_id,
                             student_id=request.session.get("student_id"))
    engine.finalize_if_expired(exam)
    return exam


def context(exam):
    bank = exam.station_snapshot or engine.snapshot(exam.station)
    return {
        "exam": exam, "bank": bank, "transcript": exam.messages.all(),
        "fallback": any(a["mode"] == "Mock fallback" for a in exam.assessments),
        "modes": " / ".join(sorted({a["mode"] for a in exam.assessments})),
    }


@never_cache
@require_GET
def exam_room(request, session_id):
    exam = owned_exam(request, session_id)
    if exam.status == ExamSession.Status.COMPLETED:
        return redirect("exam_result", session_id=session_id)
    items = current_items(exam)
    if not items:
        return render(request, "examiner/student/unavailable.html", {"exam": exam})
    return render(request, "examiner/exam_room.html", {
        "bank": exam.station_snapshot, "exam": exam, "live": engine.live_enabled(),
        "scenario_text": exam.station_snapshot["scenario"],
        "current_prompt_text": engine.current_prompt(exam),
        "transcript": live_record(exam),
        "viva": exam.status == ExamSession.Status.IN_VIVA, "voice_state": state(exam),
    })


def live_record(exam):
    # Older AI messages may contain grading notes. Only expose the actual prompts.
    answers = exam.messages.filter(role=ChatMessage.Role.STUDENT).values_list("content", flat=True)
    for assessment, answer in zip(exam.assessments, answers):
        phase = assessment["phase"]
        question = engine.question_text(exam.station_snapshot, phase, assessment["index"])
        yield {"phase": phase, "role": "AI", "content": question}
        yield {"phase": phase, "role": "STUDENT", "content": answer}
    phase = "VIVA" if exam.status == ExamSession.Status.IN_VIVA else "SCENARIO"
    yield {"phase": phase, "role": "AI", "content": engine.current_prompt(exam)}


def current_items(exam):
    viva = exam.status == ExamSession.Status.IN_VIVA
    if not exam.station_snapshot:
        exam.station_snapshot = engine.snapshot(exam.station)
    bank = exam.station_snapshot
    items = bank["VIVA" if viva else "SCENARIO"]
    answered = exam.current_step_index + (len(bank["SCENARIO"]) if viva else 0)
    if (not bank["SCENARIO"] or not bank["VIVA"] or exam.current_step_index >= len(items)
            or answered != len(exam.assessments)):
        return []
    return items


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


def state(exam):
    complete = exam.status == ExamSession.Status.COMPLETED
    phase = "VIVA" if exam.status == ExamSession.Status.IN_VIVA else "SCENARIO"
    if complete and (not exam.timed_out or len(exam.assessments) >= len(exam.station_snapshot.get("SCENARIO", []))):
        phase = "VIVA"
    ur = exam.language == "ur"
    if complete:
        label = "مکمل" if ur else "Completed"
    else:
        number = exam.current_step_index + 1
        count = len((exam.station_snapshot or engine.snapshot(exam.station))[phase])
        if ur:
            label = ("مرحلہ" if phase == "SCENARIO" else "زبانی سوال") + f" {number} / {count}"
        else:
            label = ("Step" if phase == "SCENARIO" else "Viva Question") + f" {number} of {count}"
    return {
        "completed": complete, "timed_out": exam.timed_out, "phase": phase,
        "turn": len(exam.assessments),
        "remaining_ms": max(0, int((exam.deadline_at - timezone.now()).total_seconds() * 1000))
        if exam.deadline_at and not complete else 0,
        "progress_label": label, "remaining_seconds": 0 if complete else exam.remaining_seconds(),
        "redirect_url": reverse("exam_result", args=[exam.pk]) if complete else None,
    }


@never_cache
@require_POST
def timeout(request, session_id):
    return JsonResponse(state(owned_exam(request, session_id)))


@never_cache
@require_GET
def greeting_audio(request, session_id):
    exam = owned_exam(request, session_id)
    if exam.status == ExamSession.Status.COMPLETED:
        return JsonResponse(state(exam))
    if not current_items(exam):
        return JsonResponse({"error": "Station unavailable."}, status=409)
    text = engine.next_question(exam) if exam.assessments else engine.generate_greeting(exam)
    prompt = engine.current_prompt(exam)
    audio = voice.speech(text)
    if engine.finalize_if_expired(exam):
        return JsonResponse(state(exam))
    return JsonResponse({**audio, **state(exam), "current_prompt_text": prompt})


@never_cache
@require_POST
def voice_turn(request, session_id):
    exam = owned_exam(request, session_id)
    if exam.status == ExamSession.Status.COMPLETED:
        return JsonResponse(state(exam))
    if not current_items(exam):
        return JsonResponse({"error": "Station unavailable."}, status=409)
    turn = request.POST.get("turn")
    if turn is not None and turn != str(len(exam.assessments)):
        return JsonResponse({"error": "Turn already changed."}, status=409)
    message = request.POST.get("transcript", "").strip()
    if engine.live_enabled() and "audio" in request.FILES:
        try:
            message = voice.transcribe(request.FILES["audio"], exam.language)
        except voice.SpeechError as exc:
            if not message:
                return JsonResponse({"error": str(exc)}, status=400)
    if not message or len(message) > 4000:
        return JsonResponse({"error": "A transcript of 1 to 4,000 characters is required."}, status=400)
    process = engine.process_viva_turn if exam.status == ExamSession.Status.IN_VIVA else engine.process_scenario_turn
    try:
        reply = process(exam, message)
    except engine.StaleTurn:
        exam.refresh_from_db()
        if exam.status == ExamSession.Status.COMPLETED:
            return JsonResponse(state(exam))
        return JsonResponse({"error": "Turn already changed."}, status=409)
    if exam.status == ExamSession.Status.COMPLETED:
        return JsonResponse({**state(exam), "student_transcript": message,
                             "current_prompt_text": "", "ai_text": "", "audio_base64": None,
                             "use_browser_tts": False})
    audio = voice.speech(reply)
    engine.finalize_if_expired(exam)
    return JsonResponse({
        **state(exam), **audio, "student_transcript": message,
        "current_prompt_text": engine.current_prompt(exam),
    })
