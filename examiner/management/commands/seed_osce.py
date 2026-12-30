import os
import secrets

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from examiner.models import Station
from examiner.sample_station import STEPS, VIVA


class Command(BaseCommand):
    help = "Create a local faculty superuser and a sample station without overwriting edits."

    def handle(self, *args, **options):
        configured = os.getenv("OSCE_FACULTY_PASSWORD")
        with transaction.atomic():
            users = get_user_model().objects
            faculty = users.filter(username="faculty").first()
            if faculty is None:
                password = configured or secrets.token_urlsafe(18)
                faculty = users.create_superuser(username="faculty", password=password)
                account = "Created faculty superuser. " + (
                    "Password from OSCE_FACULTY_PASSWORD." if configured else f"Password: {password}"
                )
            elif not (faculty.is_active and faculty.is_staff and faculty.is_superuser):
                raise CommandError("Username faculty is already in use by another account.")
            else:
                account = "Existing faculty superuser. Password unchanged."

            station, created = Station.objects.get_or_create(
                category="Communication Skills",
                title="Breaking Bad News",
                defaults={
                    "created_by": faculty,
                    "time_limit_minutes": 5,
                    "terms_and_conditions": (
                        "Complete the station independently without outside help. Use fictional "
                        "patient details only. Your responses are recorded for faculty review. "
                        "When time expires, unanswered items receive zero marks."
                    ),
                    "scenario_text": (
                        "You are seeing Ms Sara Khan, 48, in a breast clinic. She had a core "
                        "biopsy of a breast lump last week. The report confirms invasive "
                        "breast cancer. Staging is pending. A breast specialist appointment "
                        "is booked for tomorrow. She arrives alone and asks, 'Was it just a cyst?'"
                    ),
                    "instructions": (
                        "Speak directly to Ms Khan. Share the result sensitively, respond to "
                        "her concerns and agree on next steps. Do not assume a prognosis."
                    ),
                },
            )
            if created:
                for number, description in enumerate(STEPS, 1):
                    station.expected_steps.create(step_number=number, description=description, max_marks=2)
                for order, (question, guide) in enumerate(VIVA, 1):
                    station.viva_questions.create(
                        order=order, question_text=question, expected_answer_guide=guide, max_marks=2
                    )

        self.stdout.write(account)
        self.stdout.write(
            f"{'Created' if created else 'Preserved'} {station.title}: "
            f"{station.expected_steps.count()} rubric steps, "
            f"{station.viva_questions.count()} viva questions."
        )

