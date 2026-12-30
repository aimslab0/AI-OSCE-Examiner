from functools import wraps

from django.contrib.auth import logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import LoginView
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Avg, Count, F, FloatField, Q
from django.db.models.functions import Cast
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse_lazy
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from .models import ExamSession, Station
from .portal_forms import StaffLoginForm, StationForm, StepForms, StudentLookup, VivaForms
from .views import result_context
from .services.ai_examiner import expire_due, finalize_if_expired


def summary(exams):
    done = Q(status=ExamSession.Status.COMPLETED)
    stats = exams.aggregate(
        total=Count("pk"), completed=Count("pk", filter=done),
        average=Avg(100 * Cast("total_score", FloatField()) / Cast("max_possible_score", FloatField()),
                    filter=done & Q(max_possible_score__gt=0)),
    )
    stats["pending"] = stats["total"] - stats["completed"]
    return stats


def page(request, exams):
    return Paginator(exams.select_related("station"), 20).get_page(request.GET.get("page"))


@never_cache
@require_http_methods(["GET", "POST"])
def student_dashboard(request):
    if request.method == "POST" and "clear" in request.POST:
        request.session.pop("student_id", None)
        return redirect("student_dashboard")
    student_id = request.session.get("student_id")
    form = StudentLookup(request.POST if request.method == "POST" else None,
                         initial={"student_id": student_id})
    if form.is_valid():
        request.session["student_id"] = form.cleaned_data["student_id"]
        return redirect("student_dashboard")
    data = {"form": form, "student_id": student_id}
    if student_id:
        exams = ExamSession.objects.filter(student_id=student_id)
        expire_due(exams)
        data.update(stats=summary(exams), sessions=page(request, exams))
    return render(request, "examiner/student/dashboard.html", data)


class FacultyLogin(LoginView):
    authentication_form = StaffLoginForm
    template_name = "examiner/faculty/login.html"
    next_page = reverse_lazy("faculty_dashboard")


def staff_only(view):
    @never_cache
    @login_required(login_url="faculty_login")
    @wraps(view)
    def checked(request, *args, **kwargs):
        if not request.user.is_staff:
            raise PermissionDenied
        return view(request, *args, **kwargs)
    return checked


@staff_only
@require_POST
def faculty_logout(request):
    logout(request)
    return redirect("faculty_login")


@staff_only
@require_GET
def faculty_dashboard(request):
    exams = ExamSession.objects.all()
    expire_due(exams)
    return render(request, "examiner/faculty/dashboard.html", {
        "stats": summary(exams), "sessions": exams.select_related("station")[:10],
        "stations": Station.objects.aggregate(total=Count("pk"), active=Count("pk", filter=Q(is_active=True))),
    })


@staff_only
@require_GET
def stations(request):
    bank = Station.objects.prefetch_related("expected_steps", "viva_questions")
    for station in bank:
        station.marks = sum(item.max_marks for items in (station.expected_steps, station.viva_questions)
                            for item in items.all())
    return render(request, "examiner/faculty/stations.html", {"stations": bank})


@staff_only
@require_POST
def toggle_station(request, pk):
    station = get_object_or_404(Station, pk=pk)
    Station.objects.filter(pk=station.pk).update(is_active=~F("is_active"))
    return redirect("faculty_stations")


@staff_only
@require_http_methods(["GET", "POST"])
@transaction.atomic
def station_form(request, pk=None):
    station = get_object_or_404(Station.objects.select_for_update(), pk=pk) if pk else Station()
    data = request.POST if request.method == "POST" else None
    form = StationForm(data, instance=station)
    steps = StepForms(data, instance=station, prefix="steps")
    viva = VivaForms(data, instance=station, prefix="viva")
    if data is not None and all([form.is_valid(), steps.is_valid(), viva.is_valid()]):
        if not pk:
            station.created_by = request.user
        form.save()
        steps.save_ordered("step_number")
        viva.save_ordered("order")
        return redirect("faculty_stations")
    return render(request, "examiner/faculty/station_form.html", {
        "form": form, "steps": steps, "viva": viva,
    })


@staff_only
@require_GET
def results(request):
    exams = ExamSession.objects.all()
    expire_due(exams)
    query = request.GET.get("q", "").strip()
    station = request.GET.get("station", "")
    status = request.GET.get("status", "")
    if query:
        exams = exams.filter(Q(student_id__icontains=query) | Q(student_name__icontains=query))
    if station.isdecimal() and len(station) < 19:
        exams = exams.filter(station_id=int(station))
    if status in ExamSession.Status.values:
        exams = exams.filter(status=status)
    return render(request, "examiner/faculty/results.html", {
        "sessions": page(request, exams), "stations": Station.objects.all(),
        "statuses": ExamSession.Status.choices,
    })


@staff_only
@require_GET
def result_detail(request, session_id):
    exam = get_object_or_404(ExamSession.objects.select_related("station"), pk=session_id)
    finalize_if_expired(exam)
    return render(request, "examiner/exam_result.html", {**result_context(exam), "faculty": True})

