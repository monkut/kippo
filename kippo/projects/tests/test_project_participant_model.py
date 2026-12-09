"""ProjectParticipant model, services and KippoProject admin inline — kiconiaworks/kippo#75.

"Today" is pinned to TODAY (current month = 2026-04); the project period is 2026-03 … 2026-06.
"""

import datetime
import importlib
from unittest.mock import patch

from accounts.models import KippoOrganization, KippoUser, OrganizationMembership
from commons.tests import DEFAULT_FIXTURES, setup_basic_project
from django.apps import apps as django_apps
from django.contrib.admin.sites import AdminSite
from django.contrib.admin.widgets import RelatedFieldWidgetWrapper
from django.contrib.messages.storage.fallback import FallbackStorage
from django.core.exceptions import ValidationError
from django.forms.models import BaseInlineFormSet
from django.http import HttpResponse
from django.test import RequestFactory, TestCase
from django.urls import reverse

from projects.admin import (
    ActiveKippoProjectAdmin,
    KippoProjectAdmin,
    OrganizationScopedAutocompleteSelect,
    ProjectParticipantInline,
    SalesKippoProjectAdmin,
    fill_remaining_participant_months_action,
)
from projects.definitions import ProjectRoles
from projects.models import (
    ActiveKippoProject,
    KippoProject,
    ProjectMonthlyAssignment,
    ProjectParticipant,
    SalesKippoProject,
    participant_period_error,
)
from projects.services.autoassign import auto_create_future_assignments
from projects.services.participants import apply_role_to_remaining_months, create_remaining_assignments, remaining_months
from projects.tests.helpers import make_participant

TODAY = datetime.date(2026, 4, 10)
EDITED_PERCENTAGE = 25


class ParticipantTestBase(TestCase):
    fixtures = DEFAULT_FIXTURES

    def setUp(self):
        created = setup_basic_project()
        self.organization = created["KippoOrganization"]
        self.user = created["KippoUser"]
        self.project = created["KippoProject"]
        self.project.start_date = datetime.date(2026, 3, 15)
        self.project.target_date = datetime.date(2026, 6, 10)
        self.project.save()
        self.github_manager = KippoUser.objects.get(username="github-manager")

        self.member = KippoUser.objects.create(username="participant", email="participant@example.com")
        OrganizationMembership.objects.create(
            user=self.member, organization=self.organization, created_by=self.github_manager, updated_by=self.github_manager
        )
        other_org = KippoOrganization.objects.create(
            name="other-org", github_organization_name="otherorg", created_by=self.github_manager, updated_by=self.github_manager
        )
        self.outsider = KippoUser.objects.create(username="outsider", email="outsider@example.com")
        OrganizationMembership.objects.create(
            user=self.outsider, organization=other_org, created_by=self.github_manager, updated_by=self.github_manager
        )

        today_patcher = patch("django.utils.timezone.localdate", return_value=TODAY)
        today_patcher.start()
        self.addCleanup(today_patcher.stop)

    def _participant(self, user: KippoUser | None = None, percentage: int = 40, role: str = "") -> ProjectParticipant:
        participant = ProjectParticipant(project=self.project, user=user or self.member, percentage=percentage, role=role)
        participant.save()
        return participant

    def _months(self, participant: ProjectParticipant) -> list[datetime.date]:
        return list(participant.monthly_assignments.order_by("month").values_list("month", flat=True))


class ProjectParticipantModelTestCase(ParticipantTestBase):
    def test_user_outside_project_organization_rejected(self):
        with self.assertRaises(ValidationError) as ctx:
            self._participant(user=self.outsider)
        self.assertIn("user", ctx.exception.error_dict)

    def test_unassigned_placeholder_user_rejected(self):
        with self.assertRaises(ValidationError) as ctx:
            self._participant(user=self.organization.get_unassigned_kippouser())
        self.assertEqual(ctx.exception.error_dict["user"][0].code, "invalid_user_unassigned")

    def test_missing_project_period_rejected_on_add(self):
        self.project.target_date = None
        self.project.save()
        with self.assertRaises(ValidationError) as ctx:
            self._participant()
        self.assertEqual(ctx.exception.error_dict["__all__"][0].code, "project_period_required")

    def test_add_rejected_when_period_ended(self):
        self.project.target_date = datetime.date(2026, 4, 9)  # the day before TODAY
        self.project.save()
        with self.assertRaises(ValidationError) as ctx:
            self._participant()
        error = ctx.exception.error_dict["__all__"][0]
        self.assertEqual(error.code, "project_period_ended")
        self.assertIn("プロジェクト期間が終了しているため参加者を追加できません", error.message)

    def test_add_rejected_when_start_more_than_6_months_ahead(self):
        self.project.start_date = datetime.date(2026, 10, 11)  # TODAY + 6 months + 1 day
        self.project.target_date = datetime.date(2026, 12, 31)
        self.project.save()
        with self.assertRaises(ValidationError) as ctx:
            self._participant()
        self.assertEqual(ctx.exception.error_dict["__all__"][0].code, "project_start_too_far_ahead")

    def test_add_allowed_at_both_boundaries(self):
        self.project.start_date = datetime.date(2026, 10, 10)  # exactly TODAY + 6 months
        self.project.target_date = TODAY
        self.assertIsNone(participant_period_error(self.project))

    def test_existing_participant_editable_after_period_ended(self):
        participant = self._participant()
        self.project.target_date = datetime.date(2026, 4, 9)
        self.project.save()
        participant.percentage = 10
        participant.save()  # E1: the rule applies to adds only

    def test_user_cannot_be_changed(self):
        participant = self._participant()
        participant.user = self.user
        with self.assertRaises(ValidationError) as ctx:
            participant.save()
        self.assertIn("user", ctx.exception.error_dict)

    def test_delete_removes_current_and_future_rows_keeps_past(self):
        participant = self._participant()
        past = ProjectMonthlyAssignment.objects.create(
            project=self.project, user=self.member, month=datetime.date(2026, 3, 1), percentage=40, participant=participant
        )
        create_remaining_assignments(participant, self.github_manager)

        participant.delete()

        rows = ProjectMonthlyAssignment.objects.filter(project=self.project, user=self.member)
        self.assertEqual(list(rows.values_list("month", flat=True)), [datetime.date(2026, 3, 1)])
        past.refresh_from_db()
        self.assertIsNone(past.participant_id)
        # The kept past row stays editable without a participant.
        past.percentage = 10
        past.save()


class MonthlyAssignmentRequiresParticipantTestCase(ParticipantTestBase):
    def test_new_row_without_participant_rejected(self):
        row = ProjectMonthlyAssignment(project=self.project, user=self.member, month=datetime.date(2026, 4, 1), percentage=10)
        with self.assertRaises(ValidationError) as ctx:
            row.save()
        self.assertEqual(ctx.exception.error_dict["__all__"][0].code, "participant_required")

    def test_new_row_links_participant(self):
        participant = make_participant(self.project, self.member)
        row = ProjectMonthlyAssignment.objects.create(project=self.project, user=self.member, month=datetime.date(2026, 4, 1), percentage=10)
        self.assertEqual(row.participant_id, participant.id)

    def test_auto_extend_links_participant_and_skips_non_participants(self):
        participant = make_participant(self.project, self.member)
        ProjectMonthlyAssignment.objects.create(project=self.project, user=self.member, month=datetime.date(2026, 3, 1), percentage=50)
        created, _skip = auto_create_future_assignments(self.project, self.github_manager)
        self.assertTrue(created)
        self.assertTrue(all(row.participant_id == participant.id for row in created))


class ParticipantServicesTestCase(ParticipantTestBase):
    def test_remaining_months_starts_at_current_month(self):
        self.assertEqual(remaining_months(self.project), [datetime.date(2026, m, 1) for m in (4, 5, 6)])

    def test_remaining_months_empty_when_period_ended_or_missing(self):
        self.project.target_date = datetime.date(2026, 3, 31)
        self.assertEqual(remaining_months(self.project), [])
        self.project.target_date = None
        self.assertEqual(remaining_months(self.project), [])

    def test_create_links_unlinked_rows_and_skips_their_months(self):
        participant = make_participant(self.project, self.member, percentage=40)
        orphan = ProjectMonthlyAssignment.objects.create(
            project=self.project, user=self.member, month=datetime.date(2026, 5, 1), percentage=70, participant=participant
        )
        ProjectMonthlyAssignment.objects.filter(pk=orphan.pk).update(participant=None)

        created, skipped = create_remaining_assignments(participant, self.github_manager)

        self.assertEqual([r.month for r in created], [datetime.date(2026, 4, 1), datetime.date(2026, 6, 1)])
        self.assertEqual(skipped, [datetime.date(2026, 5, 1)])
        orphan.refresh_from_db()
        self.assertEqual((orphan.participant_id, orphan.percentage), (participant.id, 70))

    def test_apply_role_updates_current_and_future_rows_only(self):
        """E2 writes the role from the current month on and leaves every row's percentage (kippo#87)."""
        participant = self._participant(percentage=40)
        ProjectMonthlyAssignment.objects.create(project=self.project, user=self.member, month=datetime.date(2026, 3, 1), percentage=40)
        create_remaining_assignments(participant, self.github_manager)
        participant.monthly_assignments.filter(month=datetime.date(2026, 5, 1)).update(percentage=EDITED_PERCENTAGE)
        tester = ProjectRoles.TESTER.value
        participant.role = tester
        participant.save()

        updated = apply_role_to_remaining_months(participant, self.github_manager)

        self.assertEqual(updated, 3)
        rows = {month: (pct, role) for month, pct, role in participant.monthly_assignments.values_list("month", "percentage", "role")}
        self.assertNotEqual(rows[datetime.date(2026, 3, 1)][1], tester)
        self.assertEqual(rows[datetime.date(2026, 4, 1)], (40, tester))
        self.assertEqual(rows[datetime.date(2026, 5, 1)], (EDITED_PERCENTAGE, tester))
        self.assertEqual(rows[datetime.date(2026, 6, 1)], (40, tester))


class ProjectParticipantInlineTestCase(ParticipantTestBase):
    """The KippoProject admin participants inline: org-scoped user picker, and save_formset runs R1 / E2 / X1."""

    def setUp(self):
        super().setUp()
        self.github_manager.is_superuser = True
        self.github_manager.is_staff = True
        self.github_manager.save()
        self.request = RequestFactory().post("/")
        self.request.user = self.github_manager
        self.site = AdminSite()
        self.modeladmin = KippoProjectAdmin(KippoProject, self.site)
        self.inline = ProjectParticipantInline(KippoProject, self.site)

    def _formset(self, rows: list[dict], initial_count: int = 0) -> BaseInlineFormSet:
        formset_class = self.inline.get_formset(self.request, self.project)
        prefix = formset_class.get_default_prefix()
        data = {
            f"{prefix}-TOTAL_FORMS": str(len(rows)),
            f"{prefix}-INITIAL_FORMS": str(initial_count),
            f"{prefix}-MIN_NUM_FORMS": "0",
            f"{prefix}-MAX_NUM_FORMS": "1000",
        }
        for index, row in enumerate(rows):
            for key, value in row.items():
                data[f"{prefix}-{index}-{key}"] = value
        formset = formset_class(data=data, instance=self.project, prefix=prefix)
        self.assertTrue(formset.is_valid(), formset.errors)
        return formset

    def test_add_shows_period_error_on_the_inline_row(self):
        self.project.target_date = datetime.date(2026, 4, 9)
        self.project.save()
        formset_class = self.inline.get_formset(self.request, self.project)
        prefix = formset_class.get_default_prefix()
        data = {
            f"{prefix}-TOTAL_FORMS": "1",
            f"{prefix}-INITIAL_FORMS": "0",
            f"{prefix}-MIN_NUM_FORMS": "0",
            f"{prefix}-MAX_NUM_FORMS": "1000",
            f"{prefix}-0-user": str(self.member.id),
            f"{prefix}-0-percentage": "30",
            f"{prefix}-0-role": "",
        }
        formset = formset_class(data=data, instance=self.project, prefix=prefix)
        self.assertFalse(formset.is_valid())
        self.assertIn("プロジェクト期間が終了しているため参加者を追加できません", " ".join(formset.forms[0].non_field_errors()))
        self.assertFalse(ProjectParticipant.objects.filter(project=self.project).exists())

    def test_add_creates_remaining_months_in_every_project_admin(self):
        admins = ((KippoProjectAdmin, KippoProject), (ActiveKippoProjectAdmin, ActiveKippoProject), (SalesKippoProjectAdmin, SalesKippoProject))
        for admin_class, model in admins:
            with self.subTest(admin=admin_class.__name__):
                ProjectParticipant.objects.filter(project=self.project).delete()
                modeladmin = admin_class(model, self.site)
                formset = self._formset([{"user": str(self.member.id), "percentage": "30", "role": ""}])
                modeladmin.save_formset(self.request, None, formset, change=True)
                participant = ProjectParticipant.objects.get(project=self.project, user=self.member)
                self.assertEqual(self._months(participant), [datetime.date(2026, m, 1) for m in (4, 5, 6)])

    def test_user_field_is_org_scoped_search_without_related_links(self):
        formset_class = self.inline.get_formset(self.request, self.project)
        wrapper = formset_class.form.base_fields["user"].widget
        self.assertIsInstance(wrapper, RelatedFieldWidgetWrapper)
        # existing organization users only: no ＋ add / ✎ change / × delete / 👁 view links
        self.assertFalse(wrapper.can_add_related)
        self.assertFalse(wrapper.can_change_related)
        self.assertFalse(wrapper.can_delete_related)
        self.assertFalse(wrapper.can_view_related)
        self.assertIsInstance(wrapper.widget, OrganizationScopedAutocompleteSelect)
        self.assertIn(f"organization={self.organization.id}", wrapper.widget.get_url())
        rendered = wrapper.render("participants-0-user", None)
        self.assertIn("admin-autocomplete", rendered)
        self.assertNotIn("add_id_participants-0-user", rendered)
        self.assertNotIn("change_id_participants-0-user", rendered)

    def test_user_search_returns_only_project_organization_members(self):
        self.client.force_login(self.github_manager)
        response = self.client.get(
            reverse("admin:autocomplete"),
            {
                "app_label": "projects",
                "model_name": "projectparticipant",
                "field_name": "user",
                "organization": str(self.organization.id),
                "term": "",
            },
        )
        self.assertEqual(response.status_code, 200, response.content)
        result_ids = {row["id"] for row in response.json()["results"]}
        self.assertIn(str(self.member.id), result_ids)
        self.assertNotIn(str(self.outsider.id), result_ids)

    def test_user_choices_limited_to_project_organization(self):
        formset_class = self.inline.get_formset(self.request, self.project)
        user_ids = set(formset_class.form.base_fields["user"].queryset.values_list("id", flat=True))
        self.assertIn(self.member.id, user_ids)
        self.assertNotIn(self.outsider.id, user_ids)

    def _user_choice_ids(self, request_user: KippoUser) -> set:
        self.request.user = request_user
        formset_class = self.inline.get_formset(self.request, self.project)
        return set(formset_class.form.base_fields["user"].queryset.values_list("id", flat=True))

    def test_inactive_member_not_selectable_for_non_admin(self):
        """kippo#103: a non-admin editor cannot pick an inactive organization member."""
        KippoUser.objects.filter(pk=self.member.pk).update(is_active=False)
        self.assertNotIn(self.member.id, self._user_choice_ids(self.user))

    def test_inactive_member_selectable_for_organization_admin(self):
        KippoUser.objects.filter(pk=self.member.pk).update(is_active=False)
        OrganizationMembership.objects.filter(user=self.user, organization=self.organization).update(is_admin=True)
        self.assertIn(self.member.id, self._user_choice_ids(self.user))

    def test_inactive_existing_participant_stays_valid_for_non_admin(self):
        """kippo#103: a saved participant who was deactivated does not break an unrelated save."""
        participant = self._participant(percentage=40)
        KippoUser.objects.filter(pk=self.member.pk).update(is_active=False)
        self.request.user = self.user
        formset = self._formset(
            [{"id": str(participant.id), "project": str(self.project.id), "user": str(self.member.id), "percentage": "40", "role": ""}],
            initial_count=1,
        )
        self.assertTrue(formset.is_valid(), formset.errors)

    def test_add_creates_remaining_months(self):
        formset = self._formset([{"user": str(self.member.id), "percentage": "30", "role": ""}])
        self.modeladmin.save_formset(self.request, None, formset, change=True)
        participant = ProjectParticipant.objects.get(project=self.project, user=self.member)
        self.assertEqual(self._months(participant), [datetime.date(2026, m, 1) for m in (4, 5, 6)])
        self.assertEqual(participant.created_by, self.github_manager)

    def test_edit_role_updates_remaining_months(self):
        participant = self._participant(percentage=40)
        create_remaining_assignments(participant, self.github_manager)
        tester = ProjectRoles.TESTER.value
        formset = self._formset(
            [{"id": str(participant.id), "project": str(self.project.id), "user": str(self.member.id), "percentage": "40", "role": tester}],
            initial_count=1,
        )
        participant.monthly_assignments.filter(month=datetime.date(2026, 5, 1)).update(percentage=EDITED_PERCENTAGE)
        self.modeladmin.save_formset(self.request, None, formset, change=True)
        self.assertEqual(set(participant.monthly_assignments.values_list("role", flat=True)), {tester})
        # A month edited on its own row keeps its % through a role edit (kippo#87).
        self.assertEqual(participant.monthly_assignments.get(month=datetime.date(2026, 5, 1)).percentage, EDITED_PERCENTAGE)

    def test_saved_participant_user_and_percentage_are_read_only(self):
        """kippo#87: submitted user / percentage changes on a saved participant are ignored."""
        participant = self._participant(percentage=40)
        create_remaining_assignments(participant, self.github_manager)
        formset = self._formset(
            [{"id": str(participant.id), "project": str(self.project.id), "user": str(self.user.id), "percentage": "20", "role": ""}],
            initial_count=1,
        )
        self.assertTrue(formset.forms[0].fields["user"].disabled)
        self.assertTrue(formset.forms[0].fields["percentage"].disabled)
        self.modeladmin.save_formset(self.request, None, formset, change=True)
        participant.refresh_from_db()
        self.assertEqual((participant.user_id, participant.percentage), (self.member.id, 40))
        self.assertEqual(set(participant.monthly_assignments.values_list("percentage", flat=True)), {40})

    def test_new_participant_user_and_percentage_are_editable(self):
        formset_class = self.inline.get_formset(self.request, self.project)
        form = formset_class(instance=self.project).empty_form
        self.assertFalse(form.fields["user"].disabled)
        self.assertFalse(form.fields["percentage"].disabled)
        self.assertEqual(form.fields["percentage"].label, "Initial percentage")

    def test_inline_is_collapsed(self):
        self.assertIn("collapse", self.inline.classes)

    def test_current_month_percentage(self):
        participant = self._participant(percentage=40)
        self.assertEqual(self.inline.current_month_percentage(participant), "-")
        create_remaining_assignments(participant, self.github_manager)
        participant.monthly_assignments.filter(month=datetime.date(2026, 4, 1)).update(percentage=35)
        self.assertEqual(self.inline.current_month_percentage(participant), "35%")  # TODAY is 2026-04
        self.assertEqual(self.inline.current_month_percentage(ProjectParticipant(project=self.project)), "-")

    def test_delete_removes_remaining_months(self):
        participant = self._participant(percentage=40)
        create_remaining_assignments(participant, self.github_manager)
        formset = self._formset(
            [
                {
                    "id": str(participant.id),
                    "project": str(self.project.id),
                    "user": str(self.member.id),
                    "percentage": "40",
                    "role": "",
                    "DELETE": "on",
                }
            ],
            initial_count=1,
        )
        self.modeladmin.save_formset(self.request, None, formset, change=True)
        self.assertFalse(ProjectParticipant.objects.filter(pk=participant.pk).exists())
        self.assertFalse(ProjectMonthlyAssignment.objects.filter(project=self.project, user=self.member).exists())

    def test_monthly_assignments_link_filters_by_participant(self):
        participant = self._participant()
        create_remaining_assignments(participant, self.github_manager)
        link = self.inline.monthly_assignments_link(participant)
        self.assertIn(f"/projectmonthlyassignment/?project__id__exact={self.project.id}&amp;participant={participant.pk}", link)
        self.assertNotIn("件", link)

    def test_monthly_assignments_link_without_months_shows_dash_link(self):
        participant = self._participant()
        participant.monthly_assignments.all().delete()
        link = self.inline.monthly_assignments_link(participant)
        self.assertRegex(link, rf'^<a href="[^"]+participant={participant.pk}">-</a>$')

    def test_monthly_assignments_link_lists_months_with_percentage_tooltips(self):
        participant = self._participant(percentage=40)
        create_remaining_assignments(participant, self.github_manager)
        link = self.inline.monthly_assignments_link(participant)
        # remaining months from TODAY (2026-04), in date order, with year + percentage tooltips
        self.assertIn(
            '<span title="2026年4月: 40%">4月</span>、<span title="2026年5月: 40%">5月</span>、<span title="2026年6月: 40%">6月</span>',
            link,
        )


class MonthlyAssignmentChangelistParticipantFilterTestCase(ParticipantTestBase):
    """月別割当 changelist opened from N件: the 参加者 filter can be cleared to list the whole project."""

    def setUp(self):
        super().setUp()
        self.github_manager.is_superuser = True
        self.github_manager.is_staff = True
        self.github_manager.save()
        self.client.force_login(self.github_manager)
        self.member_participant = self._participant(percentage=40)
        create_remaining_assignments(self.member_participant, self.github_manager)
        self.user_participant = self._participant(user=self.user, percentage=20)
        create_remaining_assignments(self.user_participant, self.github_manager)
        self.url = reverse("admin:projects_projectmonthlyassignment_changelist")

    def _listed_ids(self, params: dict) -> tuple[set[int], HttpResponse]:
        response = self.client.get(self.url, params)
        self.assertEqual(response.status_code, 200)
        return {row.pk for row in response.context["cl"].result_list}, response

    def test_participant_filter_lists_only_that_participant(self):
        ids, response = self._listed_ids({"project__id__exact": str(self.project.id), "participant": str(self.member_participant.pk)})
        self.assertEqual(ids, set(self.member_participant.monthly_assignments.values_list("pk", flat=True)))
        self.assertContains(response, f"参加者 ({self.project.name})")

    def test_all_option_keeps_project_and_drops_participant(self):
        _ids, response = self._listed_ids({"project__id__exact": str(self.project.id), "participant": str(self.member_participant.pk)})
        participant_filter = next(f for f in response.context["cl"].filter_specs if f.parameter_name == "participant")
        all_choice = next(iter(participant_filter.choices(response.context["cl"])))
        self.assertIn(f"project__id__exact={self.project.id}", all_choice["query_string"])
        self.assertNotIn("participant=", all_choice["query_string"])

        ids, _response = self._listed_ids({"project__id__exact": str(self.project.id)})
        expected = set(ProjectMonthlyAssignment.objects.filter(project=self.project).values_list("pk", flat=True))
        self.assertEqual(ids, expected)
        self.assertGreater(len(expected), self.member_participant.monthly_assignments.count())

    def test_choices_are_the_project_participants(self):
        _ids, response = self._listed_ids({"project__id__exact": str(self.project.id)})
        participant_filter = next(f for f in response.context["cl"].filter_specs if f.parameter_name == "participant")
        self.assertEqual(
            {value for value, _label in participant_filter.lookup_choices}, {str(self.member_participant.pk), str(self.user_participant.pk)}
        )

    def _join(self, organization: KippoOrganization) -> None:
        OrganizationMembership.objects.create(
            user=self.github_manager, organization=organization, created_by=self.github_manager, updated_by=self.github_manager
        )

    def _organization_column_and_filter(self) -> tuple[bool, bool]:
        _ids, response = self._listed_ids({"project__id__exact": str(self.project.id)})
        cl = response.context["cl"]
        filter_paths = [getattr(f, "field_path", None) for f in cl.filter_specs]
        return "get_project_organization" in cl.list_display, "project__organization" in filter_paths

    def test_organization_column_and_filter_hidden_for_single_organization_user(self):
        self._join(self.organization)
        self.assertEqual(self._organization_column_and_filter(), (False, False))

    def test_organization_column_and_filter_shown_for_multi_organization_user(self):
        self._join(self.organization)
        self._join(
            KippoOrganization.objects.create(
                name="second-org", github_organization_name="secondorg", created_by=self.github_manager, updated_by=self.github_manager
            )
        )
        self.assertEqual(self._organization_column_and_filter(), (True, True))

    def test_legacy_participant_only_link_still_filters(self):
        ids, _response = self._listed_ids({"participant": str(self.member_participant.pk)})
        self.assertEqual(ids, set(self.member_participant.monthly_assignments.values_list("pk", flat=True)))

    def _assign(self, project: KippoProject, month: datetime.date, percentage: int) -> None:
        make_participant(project, self.member, percentage=percentage)
        ProjectMonthlyAssignment.objects.create(
            project=project, user=self.member, month=month, percentage=percentage, created_by=self.github_manager, updated_by=self.github_manager
        )

    def _project(self, organization: KippoOrganization, name: str) -> KippoProject:
        return KippoProject.objects.create(
            organization=organization,
            name=name,
            columnset=self.project.columnset,
            start_date=self.project.start_date,
            target_date=self.project.target_date,
            created_by=self.github_manager,
            updated_by=self.github_manager,
        )

    def test_user_assignment_percentage_total_sums_user_month_in_organization(self):
        month = datetime.date(2026, 5, 1)
        # member: 40% (this project) + 30% (same-org project) → 70%; the other-org 50% is excluded
        self._assign(self._project(self.organization, "same-org-project"), month, 30)
        other_org = KippoOrganization.objects.get(name="other-org")
        OrganizationMembership.objects.create(
            user=self.member, organization=other_org, created_by=self.github_manager, updated_by=self.github_manager
        )
        self._assign(self._project(other_org, "other-org-project"), month, 50)

        _ids, response = self._listed_ids({"project__id__exact": str(self.project.id)})
        cl = response.context["cl"]
        self.assertIn("user_assignment_percentage_total", cl.list_display)
        totals = {(row.user_id, row.month): row.user_assignment_percentage_total for row in cl.result_list}
        self.assertEqual(totals[(self.member.pk, month)], 70)
        self.assertEqual(totals[(self.user.pk, month)], 20)


class FillRemainingMonthsActionTestCase(ParticipantTestBase):
    """G3: the 残り期間の月別割当を補完 project admin action fills only missing remaining-period months."""

    def setUp(self):
        super().setUp()
        self.request = RequestFactory().post("/")
        self.request.user = self.github_manager
        self.request.session = {}
        self.request._messages = FallbackStorage(self.request)  # noqa: SLF001
        self.modeladmin = KippoProjectAdmin(KippoProject, AdminSite())

    def _run(self) -> list[str]:
        fill_remaining_participant_months_action(self.modeladmin, self.request, KippoProject.objects.filter(pk=self.project.pk))
        return [str(m) for m in self.request._messages]  # noqa: SLF001

    def test_fills_missing_months_and_keeps_existing(self):
        participant = make_participant(self.project, self.member, percentage=40, role=ProjectRoles.DEVELOPER.value)
        existing = ProjectMonthlyAssignment.objects.create(
            project=self.project, user=self.member, participant=participant, month=datetime.date(2026, 5, 1), percentage=70
        )

        messages_text = self._run()

        rows = {r.month: r for r in participant.monthly_assignments.all()}
        self.assertEqual(sorted(rows), [datetime.date(2026, 4, 1), datetime.date(2026, 5, 1), datetime.date(2026, 6, 1)])
        self.assertEqual((rows[datetime.date(2026, 4, 1)].percentage, rows[datetime.date(2026, 4, 1)].role), (40, ProjectRoles.DEVELOPER.value))
        self.assertEqual(rows[datetime.date(2026, 5, 1)].pk, existing.pk)
        self.assertEqual(rows[datetime.date(2026, 5, 1)].percentage, 70)  # never overwritten
        self.assertIn("created 2 row(s) for 2026-04 〜 2026-06", " ".join(messages_text))

        self._run()  # idempotent
        self.assertEqual(participant.monthly_assignments.count(), 3)

    def test_skips_closed_and_ended_projects(self):
        participant = make_participant(self.project, self.member, percentage=40)
        self.project.target_date = datetime.date(2026, 3, 31)  # ended before TODAY's month
        self.project.save()
        self.assertIn("プロジェクト期間が終了しているため参加者を追加できません", " ".join(self._run()))

        KippoProject.objects.filter(pk=self.project.pk).update(is_closed=True, target_date=datetime.date(2026, 6, 10))
        self.assertIn("Skipped 1 closed project(s).", " ".join(self._run()))
        self.assertEqual(participant.monthly_assignments.count(), 0)

    def test_skips_project_starting_more_than_6_months_ahead(self):
        participant = make_participant(self.project, self.member, percentage=40)
        self.project.start_date = datetime.date(2026, 10, 11)
        self.project.target_date = datetime.date(2026, 12, 31)
        self.project.save()
        self.assertIn("6か月以上先", " ".join(self._run()))
        self.assertEqual(participant.monthly_assignments.count(), 0)

    def test_reports_participant_outside_organization(self):
        make_participant(self.project, self.outsider, percentage=40)  # bulk_create bypasses clean()
        self.assertIn("outsider not filled", " ".join(self._run()))
        self.assertFalse(ProjectMonthlyAssignment.objects.filter(project=self.project, user=self.outsider).exists())


class ProjectAdminsParticipantFeaturesTestCase(ParticipantTestBase):
    """The participants inline and 残り期間の月別割当を補完 live on KippoProjectBaseAdmin, so every KippoProject admin has them."""

    MODEL_NAMES = ("kippoproject", "activekippoproject", "saleskippoproject")

    def setUp(self):
        super().setUp()
        self.github_manager.is_superuser = True
        self.github_manager.is_staff = True
        self.github_manager.save()
        # A sales-phase, open, active project is listed by all three admins (proxy managers filter on these).
        self.project.phase = "proposing-high"
        self.project.save()
        self.client.force_login(self.github_manager)

    def test_change_page_renders_participants_inline(self):
        for model_name in self.MODEL_NAMES:
            with self.subTest(admin=model_name):
                response = self.client.get(reverse(f"admin:projects_{model_name}_change", args=[self.project.id]))
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, 'name="participants-TOTAL_FORMS"')

    def test_changelist_offers_fill_action(self):
        for model_name in self.MODEL_NAMES:
            with self.subTest(admin=model_name):
                response = self.client.get(reverse(f"admin:projects_{model_name}_changelist"))
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, 'value="fill_remaining_participant_months_action"')


class BackfillParticipantsMigrationTestCase(ParticipantTestBase):
    """0057 backfill: one participant per existing (project, user) with the latest month's defaults; rows linked."""

    def test_backfill_creates_participants_from_latest_month(self):
        backfill = importlib.import_module("projects.migrations.0057_project_participant").backfill_participants
        ProjectMonthlyAssignment.objects.bulk_create(  # bulk_create: pre-migration rows have no participant
            [
                ProjectMonthlyAssignment(project=self.project, user=self.member, month=datetime.date(2026, 3, 1), percentage=20),
                ProjectMonthlyAssignment(
                    project=self.project, user=self.member, month=datetime.date(2026, 5, 1), percentage=60, role=ProjectRoles.TESTER.value
                ),
                ProjectMonthlyAssignment(project=self.project, user=self.user, month=datetime.date(2026, 4, 1), percentage=30),
            ]
        )

        backfill(django_apps, None)

        participants = {p.user_id: p for p in ProjectParticipant.objects.filter(project=self.project)}
        self.assertEqual(set(participants), {self.member.id, self.user.id})
        member_participant = participants[self.member.id]
        self.assertEqual((member_participant.percentage, member_participant.role), (60, ProjectRoles.TESTER.value))
        self.assertFalse(ProjectMonthlyAssignment.objects.filter(project=self.project, participant__isnull=True).exists())
