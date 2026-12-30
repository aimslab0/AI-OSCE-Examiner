from django.urls import path

from . import portals, views

urlpatterns = [
    path("", views.student_checkin, name="student_checkin"),
    path("student/", portals.student_dashboard, name="student_dashboard"),
    path("faculty/login/", portals.FacultyLogin.as_view(), name="faculty_login"),
    path("faculty/logout/", portals.faculty_logout, name="faculty_logout"),
    path("faculty/", portals.faculty_dashboard, name="faculty_dashboard"),
    path("faculty/stations/", portals.stations, name="faculty_stations"),
    path("faculty/stations/new/", portals.station_form, name="station_create"),
    path("faculty/stations/<int:pk>/edit/", portals.station_form, name="station_edit"),
    path("faculty/stations/<int:pk>/toggle/", portals.toggle_station, name="station_toggle"),
    path("faculty/results/", portals.results, name="faculty_results"),
    path("faculty/results/<int:session_id>/", portals.result_detail, name="faculty_result"),
    path("exam/<int:session_id>/", views.exam_room, name="exam_room"),
    path("exam/<int:session_id>/voice-turn/", views.voice_turn, name="voice_turn"),
    path("exam/<int:session_id>/timeout/", views.timeout, name="exam_timeout"),
    path("exam/<int:session_id>/greeting-audio/", views.greeting_audio, name="greeting_audio"),
    path("exam/<int:session_id>/result/", views.exam_result, name="exam_result"),
]
