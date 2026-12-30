from django import forms
from django.contrib.auth.forms import AuthenticationForm
from django.forms import BaseInlineFormSet, inlineformset_factory

from .models import RubricStep, Station, VivaQuestion


class StudentLookup(forms.Form):
    student_id = forms.CharField(label="Student ID", max_length=64,
                                 widget=forms.TextInput(attrs={"placeholder": "e.g. MED-2026-014"}))


class StaffLoginForm(AuthenticationForm):
    def confirm_login_allowed(self, user):
        super().confirm_login_allowed(user)
        if not user.is_staff:
            raise forms.ValidationError("A staff account is required.")


class StationForm(forms.ModelForm):
    class Meta:
        model = Station
        fields = ("category", "title", "scenario_text", "instructions", "time_limit_minutes",
                  "terms_and_conditions", "is_active")
        labels = {"time_limit_minutes": "Time Limit (minutes)", "terms_and_conditions": "Exam Terms & Conditions"}
        widgets = {
            "scenario_text": forms.Textarea(attrs={"rows": 5}),
            "instructions": forms.Textarea(attrs={"rows": 3}),
            "terms_and_conditions": forms.Textarea(attrs={"rows": 3}),
        }


class OrderedItems(BaseInlineFormSet):
    def clean(self):
        super().clean()
        if any(self.errors):
            return
        originals = [f.instance.pk for f in self.initial_forms]
        if sorted(pk for pk in originals if pk) != sorted(obj.pk for obj in self.get_queryset()):
            raise forms.ValidationError("The station items changed. Reload and try again.")
        positions = [f.cleaned_data.get("ORDER") for f in self.forms
                     if f.cleaned_data and not self._should_delete_form(f)]
        if not positions or any(not p or p < 1 for p in positions) or len(set(positions)) != len(positions):
            raise forms.ValidationError("Use a different positive order number for each item.")

    def save_ordered(self, field):
        # Park existing rows outside the final sequence so swaps never violate uniqueness.
        rows = self.ordered_forms
        for form in self.deleted_forms:
            if form.instance.pk:
                form.instance.delete()
        occupied = {getattr(f.instance, field) for f in rows if f.instance.pk}
        spare = (n for n in range(len(rows) + 1, 32768) if n not in occupied)
        for form in rows:
            if form.instance.pk:
                self.get_queryset().filter(pk=form.instance.pk).update(**{field: next(spare)})
        for position, form in enumerate(rows, 1):
            obj = form.save(commit=False)
            obj.station = self.instance
            setattr(obj, field, position)
            obj.save()


def item_forms(model, *fields):
    return inlineformset_factory(
        Station, model, formset=OrderedItems, fields=(*fields, "max_marks"),
        widgets={name: forms.Textarea(attrs={"rows": 2}) for name in fields},
        can_order=True, can_delete=True, extra=0, min_num=1, validate_min=True,
    )


StepForms = item_forms(RubricStep, "description")
VivaForms = item_forms(VivaQuestion, "question_text", "expected_answer_guide")

