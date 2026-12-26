from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import Client, TestCase
from django.urls import reverse

from .models import ExamSession, Station
from .services import ai_examiner


class SeedTests(TestCase):
    @patch.dict("os.environ", {"OSCE_FACULTY_PASSWORD": "local-test-only"})
    def test_seed_and_faculty_admin(self):
        call_command("seed_osce", stdout=StringIO())
        station = Station.objects.get()
        original_hash = station.created_by.password
        station.instructions = "Edited by faculty"
        station.save()
        call_command("seed_osce", stdout=StringIO())
        station = Station.objects.get()
        self.assertEqual(station.instructions, "Edited by faculty")
        self.assertEqual(station.created_by.password, original_hash)
        self.assertEqual(station.expected_steps.count(), 5)
        self.assertEqual(station.viva_questions.count(), 3)
        self.assertTrue(self.client.login(username="faculty", password="local-test-only"))
        response = self.client.get(reverse("admin:examiner_station_change", args=[station.pk]))
        self.assertContains(response, "expected_steps-4-description")
        self.assertContains(response, "viva_questions-2-question_text")


@patch.dict("os.environ", {"OPENAI_API_KEY": ""})
class ExamTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_osce", stdout=StringIO())
        cls.station = Station.objects.get()

    def checkin(self):
        response = self.client.post("/", {
            "student_name": "Ali", "student_id": "001", "station": self.station.pk,
        })
        self.exam = ExamSession.objects.get()
        self.room = reverse("exam_room", args=[self.exam.pk])
        self.result = reverse("exam_result", args=[self.exam.pk])
        self.assertRedirects(response, self.room)

    def answer(self, text):
        response = self.client.post(self.room, {
            "turn": len(self.exam.assessments), "message": text,
        }, follow=True)
        self.exam.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        return response

    def test_checkin_and_access(self):
        self.assertContains(self.client.get("/"), "Breaking Bad News")
        self.checkin()
        greeting = self.exam.messages.get()
        self.assertIn("Dr. Ali", greeting.content)
        self.assertIn(self.station.scenario_text, greeting.content)
        self.assertEqual(greeting.phase, "SCENARIO")
        self.assertRedirects(self.client.get(self.result), self.room)
        self.assertEqual(Client().get(self.room).status_code, 404)
        self.assertEqual(Client().get(self.result).status_code, 404)

    def test_inactive_and_incomplete_stations(self):
        for active in (False, True):
            station = Station.objects.create(category="Other", title=str(active), is_active=active)
            response = self.client.post("/", {
                "student_name": "Ali", "student_id": "001", "station": station.pk,
            })
            self.assertIn("station", response.context["form"].errors)
        self.assertFalse(ExamSession.objects.exists())

    def test_empty_and_duplicate_answers(self):
        self.checkin()
        self.answer("   ")
        self.answer("Hello")
        self.client.post(self.room, {"turn": 0, "message": "duplicate"})
        self.assertEqual(self.exam.messages.count(), 3)

    @patch("examiner.services.ai_examiner.mock_assessment", wraps=ai_examiner.mock_assessment)
    def test_full_mock_exam(self, mock):
        self.checkin()
        questions = list(self.station.viva_questions.values_list("question_text", flat=True))
        self.station.expected_steps.update(max_marks=20)
        for index, message in enumerate([
            "I am Dr Ali. Can you confirm your name? This is private. Would you like someone here?",
            "What do you understand? How much detail would you like?",
            "I'm sorry. [pause] The biopsy shows cancer.",
            "Take your time. This is hard. What concerns you?",
            "Any questions? The specialist will see you tomorrow.",
        ]):
            response = self.answer(message)
            if index < 4:
                self.assertEqual(self.exam.status, "IN_SCENARIO")
                self.assertEqual(self.exam.current_step_index, index + 1)
                self.assertNotContains(response, questions[0])
        self.assertEqual(self.exam.status, "IN_VIVA")
        self.assertEqual(self.exam.current_step_index, 0)
        for i, answer in enumerate(["It prepares them and gives time to process.", "Unsure.", "Unsure."]):
            self.assertContains(response, questions[i])
            response = self.answer(answer)
        self.assertEqual(mock.call_count, 8)
        self.assertEqual(self.exam.status, "COMPLETED")
        self.assertIsNotNone(self.exam.completed_at)
        self.assertEqual((self.exam.scenario_score, self.exam.viva_score), (10, 2))
        self.assertEqual((self.exam.total_score, self.exam.max_possible_score), (12, 16))
        self.assertIn("How to improve", self.exam.overall_feedback)
        self.assertContains(response, "Start Another Exam")
        self.assertEqual(response.request["PATH_INFO"], self.result)
        self.assertRedirects(self.client.get(self.room), self.result)
        self.assertEqual(list(self.exam.messages.values_list("phase", flat=True)),
                         ["SCENARIO"] * 10 + ["VIVA"] * 7)

    def test_live_adapter_and_invalid_score_fallback(self):
        self.checkin()
        with patch.dict("os.environ", {"OPENAI_API_KEY": "test-key"}), patch("openai.OpenAI") as sdk:
            client = sdk.return_value.__enter__.return_value
            result = client.chat.completions.create.return_value.choices[0].message
            result.content = '{"marks":1,"note":"Good introduction."}'
            self.answer("Hello")
            self.assertEqual(self.exam.assessments[0]["mode"], "OpenAI")
            result.content = '{"marks":99,"note":"Invalid"}'
            self.assertContains(self.answer("Hello"), "Mock scoring")
            self.assertEqual(self.exam.assessments[1]["marks"], 0)


class PortalTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = get_user_model().objects.create_user("faculty", password="staff-test", is_staff=True)
        cls.station = Station.objects.create(category="Communication", title="Interview",
                                             scenario_text="Meet the patient.", instructions="Begin.")
        cls.station.expected_steps.create(step_number=1, description="Introduce yourself", max_marks=6)
        cls.station.viva_questions.create(order=1, question_text="Why?", expected_answer_guide="Trust",
                                          max_marks=4)
        cls.other = Station.objects.create(category="Other", title="Examination", is_active=False)
        shared = dict(student_name="Ali", student_id="001", station=cls.station,
                      station_snapshot=ai_examiner.snapshot(cls.station))
        cls.done = ExamSession.objects.create(**shared, status="COMPLETED", scenario_score=3,
                                              viva_score=2, total_score=5, max_possible_score=10,
                                              overall_feedback="Good introduction")
        cls.done.messages.create(phase="SCENARIO", role="AI", content="Start now")
        cls.done.messages.create(phase="VIVA", role="STUDENT", content="My viva answer")
        cls.active = ExamSession.objects.create(**shared)
        cls.second = ExamSession.objects.create(**shared, status="COMPLETED", total_score=15,
                                                max_possible_score=20)
        cls.private = ExamSession.objects.create(student_name="Sara", student_id="0012",
                                                 station=cls.other, status="IN_VIVA")

    def test_lookup_metrics_resume_and_switch(self):
        self.assertContains(self.client.get("/student/"), "Student ID")
        response = self.client.post("/student/", {"student_id": "001"}, follow=True)
        self.assertEqual(response.context["stats"], dict(total=3, completed=2, pending=1, average=62.5))
        self.assertContains(response, "62.5%")
        self.assertNotContains(response, "Examination")
        self.assertContains(response, "Resume Exam")
        self.assertContains(response, "View Result", count=2)
        self.assertContains(self.client.get(f"/exam/{self.done.pk}/result/"), "My viva answer")
        self.assertEqual(self.client.get(f"/exam/{self.private.pk}/").status_code, 404)
        resume = f"/exam/{self.active.pk}/"
        self.assertContains(self.client.get(resume), "Step 1 of 1")
        with patch.dict("os.environ", {"OPENAI_API_KEY": ""}):
            self.client.post(resume, {"turn": 0, "message": "Hello"})
        self.assertContains(self.client.get(resume), "Viva Question 1 of 1")
        self.client.post("/student/", {"student_id": "0012"})
        self.assertEqual(self.client.get(resume).status_code, 404)
        self.client.post("/student/", {"clear": "1"})
        self.assertNotContains(self.client.get("/student/"), "Resume Exam")
        self.assertEqual(self.client.get(f"/exam/{self.private.pk}/").status_code, 404)

    @patch.dict("os.environ", {"OPENAI_API_KEY": ""})
    def test_legacy_lookup_handles_missing_station_snapshot(self):
        self.client.post("/student/", {"student_id": "0012"})
        self.assertContains(self.client.get(f"/exam/{self.private.pk}/"), "Unable to resume")
        self.active.station_snapshot = {}
        self.active.save()
        self.client.post("/student/", {"student_id": "001"})
        self.client.post(f"/exam/{self.active.pk}/", {"turn": 0, "message": "Hello"})
        self.active.refresh_from_db()
        self.assertEqual(self.active.station_snapshot["title"], "Interview")
        self.assertEqual(self.active.status, "IN_VIVA")

    def test_staff_gate_and_logout(self):
        paths = ["/faculty/", "/faculty/results/", f"/faculty/results/{self.done.pk}/",
                 "/faculty/stations/", "/faculty/stations/new/",
                 f"/faculty/stations/{self.station.pk}/edit/",
                 f"/faculty/stations/{self.station.pk}/toggle/", "/faculty/logout/"]
        for url in paths:
            self.assertRedirects(self.client.get(url), f"/faculty/login/?next={url}")
        self.client.force_login(get_user_model().objects.create_user("visitor"))
        for url in paths:
            self.assertEqual(self.client.get(url).status_code, 403)
        self.client.logout()
        self.assertRedirects(self.client.post("/faculty/login/", {
            "username": "faculty", "password": "staff-test",
        }), "/faculty/")
        self.assertEqual(self.client.get("/faculty/logout/").status_code, 405)
        self.assertRedirects(self.client.post("/faculty/logout/"), "/faculty/login/")
        self.assertEqual(self.client.get("/faculty/").status_code, 302)

    def test_overview_filters_and_transcript(self):
        self.client.force_login(self.staff)
        response = self.client.get("/faculty/")
        self.assertEqual(response.context["stats"], dict(total=4, completed=2, pending=2, average=62.5))
        self.assertEqual(response.context["stations"], {"total": 2, "active": 1})
        response = self.client.get("/faculty/results/", {
            "station": self.station.pk, "status": "COMPLETED", "q": "alI",
        })
        self.assertEqual(len(response.context["sessions"]), 2)
        self.assertNotContains(response, "Sara")
        response = self.client.get("/faculty/results/", {"q": "0012"})
        self.assertContains(response, "Sara")
        self.assertNotContains(response, "Ali")
        detail = self.client.get(f"/faculty/results/{self.done.pk}/")
        for text in ("My viva answer", "Scenario / Practical", "Follow-up Viva",
                     "Good introduction", "5 / 10", "Student</b>"):
            self.assertContains(detail, text)
        self.assertContains(self.client.get(f"/faculty/results/{self.active.pk}/"), "Exam in progress")
        ExamSession.objects.bulk_create([
            ExamSession(student_name="Test", student_id=str(i), station=self.station) for i in range(18)
        ])
        self.assertEqual(len(self.client.get("/faculty/").context["sessions"]), 10)
        self.assertContains(self.client.get("/faculty/results/"), "?page=2")

    def test_create_reorder_and_toggle(self):
        self.client.force_login(self.staff)
        url = "/faculty/stations/new/"
        self.assertContains(self.client.get(url), "Add viva question")
        data = dict(category="History", title="New case", scenario_text="Scenario",
                    instructions="Begin", is_active="on")
        for prefix in ("steps", "viva"):
            data[f"{prefix}-TOTAL_FORMS"] = "2"
            data[f"{prefix}-INITIAL_FORMS"] = "0"
            for i in range(2):
                data[f"{prefix}-{i}-ORDER"] = str(i + 1)
                data[f"{prefix}-{i}-max_marks"] = "2"
                if prefix == "steps":
                    data[f"steps-{i}-description"] = f"Step {i}"
                else:
                    data[f"viva-{i}-question_text"] = f"Question {i}"
                    data[f"viva-{i}-expected_answer_guide"] = "Guide"
        self.assertRedirects(self.client.post(url, data), "/faculty/stations/")
        station = Station.objects.get(title="New case")
        self.assertEqual(station.created_by, self.staff)
        url = f"/faculty/stations/{station.pk}/edit/"
        self.assertContains(self.client.get(url), "Question 1")
        for prefix, items in (("steps", station.expected_steps), ("viva", station.viva_questions)):
            data[f"{prefix}-INITIAL_FORMS"] = "2"
            for i, row in enumerate(items.all()):
                data[f"{prefix}-{i}-id"] = row.pk
                data[f"{prefix}-{i}-ORDER"] = str(2 - i)
        data["title"] = "Edited"
        data["steps-1-description"] = "Revised"
        self.assertContains(self.client.post(url, {**data, "steps-0-ORDER": "1"}), "different positive")
        station.refresh_from_db()
        self.assertEqual(station.title, "New case")
        self.assertRedirects(self.client.post(url, data), "/faculty/stations/")
        self.assertEqual(station.expected_steps.first().description, "Revised")
        self.assertEqual(station.viva_questions.first().question_text, "Question 1")
        self.assertContains(self.client.get("/faculty/stations/"), "Edited")
        data["steps-0-DELETE"] = "on"
        data["viva-0-DELETE"] = "on"
        self.assertRedirects(self.client.post(url, data), "/faculty/stations/")
        self.assertEqual(station.expected_steps.count(), 1)
        self.assertEqual(station.viva_questions.count(), 1)
        toggle = f"/faculty/stations/{station.pk}/toggle/"
        self.assertEqual(self.client.get(toggle).status_code, 405)
        for active in (False, True):
            self.assertRedirects(self.client.post(toggle), "/faculty/stations/")
            station.refresh_from_db()
            self.assertEqual(station.is_active, active)
