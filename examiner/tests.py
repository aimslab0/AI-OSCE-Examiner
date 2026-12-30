from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from django.utils.html import escape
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

    def checkin(self, language="en", salutation="Dr."):
        response = self.client.post("/", {
            "salutation": salutation, "language": language,
            "student_name": "Ali", "student_id": "001", "station": self.station.pk,
        })
        self.exam = ExamSession.objects.get()
        self.room = reverse("exam_room", args=[self.exam.pk])
        self.result = reverse("exam_result", args=[self.exam.pk])
        self.assertRedirects(response, self.room)

    def answer(self, text):
        response = self.client.post(self.room + "voice-turn/", {
            "turn": len(self.exam.assessments), "transcript": text,
        })
        self.exam.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_voice_only_room_and_replay(self):
        self.checkin()
        room = self.client.get(self.room)
        for marker in ('id="countdown"', 'id="avatar"', 'id="speak"', 'id="replay"',
                       'Replay Last Prompt', 'Terms &amp; Conditions', 'exam_voice.js', 'avatar.js'):
            self.assertContains(room, marker)
        self.assertContains(room, self.station.terms_and_conditions)
        self.assertContains(room, escape(self.station.scenario_text))
        self.assertContains(room, 'id="current-prompt"')
        self.assertContains(room, 'id="spoken-record"')
        self.assertIn(self.station.expected_steps.first().description, room.context["current_prompt_text"])
        self.assertIn(room.context["current_prompt_text"], self.exam.messages.get().content)
        self.assertNotContains(room, self.station.viva_questions.first().expected_answer_guide)
        for marker in ('<textarea', 'type="text"', 'id="answer"', 'Send response', 'Start Voice Exam', 'start-overlay'):
            self.assertNotContains(room, marker)
        self.assertEqual(self.client.post(self.room, {"message": "typed"}).status_code, 405)
        reply = self.answer("My name is Ali")
        self.assertEqual(reply["ai_text"], "Thank you. Next question: " + reply["current_prompt_text"])
        self.assertNotIn(self.exam.assessments[0]["note"], reply["ai_text"])
        self.exam.messages.filter(pk=self.exam.messages.last().pk).update(
            content="Legacy private grading note")
        resumed = self.client.get(self.room)
        self.assertEqual(reply["student_transcript"], "My name is Ali")
        self.assertContains(resumed, "My name is Ali", count=1)
        self.assertNotContains(resumed, "Legacy private grading note")
        self.assertContains(resumed, reply["current_prompt_text"])
        self.assertEqual(resumed.context["current_prompt_text"], reply["current_prompt_text"])
        self.assertIn(self.station.expected_steps.all()[1].description, reply["current_prompt_text"])
        replay = self.client.get(self.room + "greeting-audio/?latest=1").json()
        self.assertEqual(replay["ai_text"], reply["ai_text"])
        self.assertEqual(replay["current_prompt_text"], reply["current_prompt_text"])
        self.assertEqual(self.exam.messages.count(), 3)

    def test_checkin_and_access(self):
        self.assertContains(self.client.get("/"), "Breaking Bad News")
        self.checkin()
        greeting = self.exam.messages.get()
        self.assertEqual(greeting.content, (
            f"Assalamu Alaikum, Dr. Ali. Your station title is: {self.station.title}. "
            f"Here is your scenario: {self.station.scenario_text} "
            f"Let's begin with question 1: {self.station.expected_steps.first().description}"
        ))
        self.assertEqual(self.client.get(self.room + "greeting-audio/").json()["ai_text"], greeting.content)
        self.assertIn(self.station.scenario_text, greeting.content)
        self.assertEqual(greeting.phase, "SCENARIO")
        self.assertRedirects(self.client.get(self.result), self.room)
        self.assertEqual(Client().get(self.room).status_code, 404)
        self.assertEqual(Client().get(self.result).status_code, 404)

    def test_urdu_checkin_and_mock_voice(self):
        self.station.time_limit_minutes = 7
        self.station.save()
        self.assertContains(self.client.get("/"), "Complete the station independently")
        self.checkin("ur", "Ms.")
        self.assertEqual((self.exam.salutation, self.exam.language), ("Ms.", "ur"))
        self.assertEqual(self.exam.deadline_at, self.exam.started_at + timedelta(minutes=7))
        self.assertTrue(0 < self.exam.remaining_seconds() <= 420)
        greeting = self.client.get(self.room + "greeting-audio/").json()
        self.assertEqual(greeting["ai_text"], (
            f"السلام علیکم Ms. Ali۔ آپ کے اسٹیشن کا عنوان ہے: {self.station.title}۔ "
            f"آپ کا منظرنامہ یہ ہے: {self.station.scenario_text} "
            f"آئیے پہلے سوال سے شروع کرتے ہیں: {self.station.expected_steps.first().description}"
        ))
        self.assertIn(self.station.scenario_text, greeting["ai_text"])
        self.assertTrue(greeting["use_browser_tts"])
        url = self.room + "voice-turn/"
        self.assertEqual(Client().post(url, {"transcript": "Hello"}).status_code, 404)
        self.assertEqual(self.client.post(url, {}).status_code, 400)
        answer = "میں ڈاکٹر علی ہوں۔ آپ کا نام؟ یہاں رازداری ہے۔ کیا آپ کسی کو ساتھ رکھنا چاہتی ہیں؟"
        reply = self.client.post(url, {"transcript": answer, "turn": 0}).json()
        self.assertIsNone(reply["audio_base64"])
        self.assertTrue(reply["use_browser_tts"])
        self.assertEqual(reply["ai_text"], "شکریہ۔ اگلا سوال: " + self.station.expected_steps.all()[1].description)
        self.assertContains(self.client.get(self.room), 'id="current-prompt" dir="rtl"')
        self.assertEqual(reply["phase"], "SCENARIO")
        self.assertEqual(self.client.post(url, {"transcript": answer, "turn": 0}).status_code, 409)
        self.assertEqual(list(self.exam.messages.values_list("role", "content"))[1:],
                         [("STUDENT", answer), ("AI", reply["ai_text"])])
        self.exam.refresh_from_db()
        self.assertEqual(self.exam.assessments[0]["marks"], 2)

    def test_partial_timeout_and_late_submission(self):
        self.checkin()
        self.assertFalse(self.client.post(self.room + "timeout/").json()["completed"])
        self.answer("This is private. I am Dr Ali. Confirm your name. Would you like support?")
        self.exam.deadline_at = timezone.now() - timedelta(seconds=1)
        self.exam.save(update_fields=["deadline_at"])
        late = self.client.post(self.room + "voice-turn/", {"transcript": "late"}).json()
        self.assertTrue(late["completed"] and late["timed_out"])
        self.assertEqual(late["redirect_url"], self.result)
        self.exam.refresh_from_db()
        self.assertEqual(self.exam.remaining_seconds(), 0)
        self.assertEqual(self.exam.status, "COMPLETED")
        self.assertEqual((self.exam.total_score, self.exam.max_possible_score), (2, 16))
        self.assertIn("Time limit expired", self.exam.overall_feedback)
        self.assertEqual(self.exam.overall_feedback.split("How to improve")[0].count("Unanswered"), 7)
        self.assertEqual(self.client.post(self.room + "timeout/").json(), late)
        self.assertRedirects(self.client.get(self.room), self.result)
        self.assertEqual(self.exam.messages.count(), 3)
        self.client.force_login(self.station.created_by)
        detail = self.client.get(f"/faculty/results/{self.exam.pk}/")
        self.assertContains(detail, "Timed Out")
        self.assertContains(detail, "English")
        self.assertContains(detail, "Confirm your name")

    def test_mock_rejects_negated_diagnosis(self):
        item = ai_examiner.snapshot(self.station)["SCENARIO"][2]
        for language, answer in [
            ("en", "I'm sorry. The biopsy shows cancer. Actually, it is not cancer."),
            ("ur", "افسوس، آپ کو کینسر نہیں ہے۔"),
        ]:
            grade = ai_examiner.mock_assessment(item, answer, language)
            self.assertTrue(grade["wrong"])
            self.assertEqual(grade["marks"], 0)

    def test_strict_mock_and_voice_completion(self):
        self.checkin()
        for index in range(8):
            answer = "Do not offer privacy or support" if index == 0 else "Unrelated response"
            reply = self.client.post(self.room + "voice-turn/", {"transcript": answer}).json()
            if index == 4:
                self.assertEqual(reply["phase"], "VIVA")
                self.assertEqual(reply["progress_label"], "Viva Question 1 of 3")
        self.exam.refresh_from_db()
        self.assertTrue(reply["completed"])
        self.assertFalse(reply["timed_out"])
        self.assertEqual(reply["redirect_url"], self.result)
        self.assertEqual(self.exam.total_score, 0)
        self.assertTrue(all(a["wrong"] for a in self.exam.assessments))
        self.assertEqual(self.exam.messages.count(), 16)
        self.assertEqual(reply["ai_text"], "")
        self.assertIsNone(reply["audio_base64"])
        self.assertEqual(self.exam.messages.last().role, "STUDENT")

    def test_live_voice_sdk_contract(self):
        self.checkin("ur")
        with patch.dict("os.environ", {"OPENAI_API_KEY": "fake"}), patch("openai.OpenAI") as sdk:
            client = sdk.return_value.__enter__.return_value
            client.audio.transcriptions.create.return_value.text = "غلط جواب"
            result = client.chat.completions.create.return_value.choices[0].message
            result.content = '{"marks":2,"wrong":true,"note":"غلط جواب۔"}'
            client.audio.speech.create.return_value.content = b"mp3"
            audio = SimpleUploadedFile("test.webm", b"sample", content_type="audio/webm")
            reply = self.client.post(self.room + "voice-turn/", {"audio": audio}).json()
            self.assertEqual(reply["audio_base64"], "bXAz")
            self.assertFalse(reply["use_browser_tts"])
            self.assertEqual(client.audio.transcriptions.create.call_args.kwargs["language"], "ur")
            self.assertEqual(client.audio.transcriptions.create.call_args.kwargs["model"], "whisper-1")
            self.assertEqual(client.audio.speech.create.call_args.kwargs["model"], "tts-1")
            args = client.chat.completions.create.call_args.kwargs
            self.assertEqual(args["temperature"], 0)
            self.assertTrue(args["response_format"]["json_schema"]["strict"])
            self.exam.refresh_from_db()
            self.assertEqual(self.exam.assessments[0]["marks"], 0)
            self.assertEqual(self.exam.messages.get(role="STUDENT").content, "غلط جواب")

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
        self.assertEqual(self.client.post(self.room + "voice-turn/", {"transcript": "   "}).status_code, 400)
        self.answer("Hello")
        self.assertEqual(self.client.post(self.room + "voice-turn/", {"turn": 0, "transcript": "duplicate"}).status_code, 409)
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
                self.assertNotIn(questions[0], response["ai_text"])
        self.assertEqual(self.exam.status, "IN_VIVA")
        self.assertEqual(self.exam.current_step_index, 0)
        self.assertIn(questions[0], response["current_prompt_text"])
        viva_room = self.client.get(self.room)
        self.assertContains(viva_room, 'data-phase="SCENARIO"')
        self.assertContains(viva_room, 'data-phase="VIVA"')
        self.assertNotContains(viva_room, questions[1])
        for i, answer in enumerate(["It prepares them and gives time to process.", "Unsure.", "Unsure."]):
            self.assertIn(questions[i], response["ai_text"])
            response = self.answer(answer)
        self.assertEqual(mock.call_count, 8)
        self.assertEqual(self.exam.status, "COMPLETED")
        self.assertIsNotNone(self.exam.completed_at)
        self.assertEqual((self.exam.scenario_score, self.exam.viva_score), (10, 2))
        self.assertEqual((self.exam.total_score, self.exam.max_possible_score), (12, 16))
        self.assertIn("How to improve", self.exam.overall_feedback)
        result = self.client.get(response["redirect_url"])
        self.assertContains(result, "Start Another Exam")
        self.assertContains(result, "Student’s spoken answer", count=8)
        self.assertContains(result, "AI Examiner", count=8)
        self.assertContains(result, 'data-phase="SCENARIO"')
        self.assertContains(result, 'data-phase="VIVA"')
        self.assertEqual(response["redirect_url"], self.result)
        self.assertRedirects(self.client.get(self.room), self.result)
        self.assertEqual(list(self.exam.messages.values_list("phase", flat=True)),
                         ["SCENARIO"] * 10 + ["VIVA"] * 6)

    def test_live_adapter_and_invalid_score_fallback(self):
        self.checkin()
        with patch.dict("os.environ", {"OPENAI_API_KEY": "test-key"}), patch("openai.OpenAI") as sdk:
            client = sdk.return_value.__enter__.return_value
            result = client.chat.completions.create.return_value.choices[0].message
            client.audio.speech.create.return_value.content = b"mp3"
            result.content = '{"marks":1,"wrong":false,"note":"Good introduction."}'
            self.answer("Hello")
            self.assertEqual(self.exam.assessments[0]["mode"], "OpenAI")
            result.content = '{"marks":99,"note":"Invalid"}'
            self.assertNotIn("fallback", self.answer("Hello"))
            self.assertEqual(self.exam.assessments[1]["mode"], "Mock fallback")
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
            self.client.post(resume + "voice-turn/", {"turn": 0, "transcript": "Hello"})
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
        self.client.post(f"/exam/{self.active.pk}/voice-turn/", {"turn": 0, "transcript": "Hello"})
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
        for text in ("My viva answer", 'data-phase="SCENARIO"', 'data-phase="VIVA"',
                     "Good introduction", "5 / 10", "Student’s spoken answer</b>"):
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
                    instructions="Begin", is_active="on", time_limit_minutes="8",
                    terms_and_conditions="No notes allowed.")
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
        self.assertEqual(station.time_limit_minutes, 8)
        self.assertEqual(station.terms_and_conditions, "No notes allowed.")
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
