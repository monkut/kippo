"""Deleting a KippoUser who has project history is refused, never a 500 (kiconiaworks/kippo#103).

ProjectWeeklyEffort / ProjectParticipant / ProjectMonthlyAssignment.user use on_delete=PROTECT: users are
deactivated (is_active=False), not deleted, so their effort and assignment history is kept.
"""

import datetime
from http import HTTPStatus

from accounts.models import KippoUser, OrganizationMembership
from commons.tests import DEFAULT_FIXTURES, setup_basic_project
from django.contrib.admin.helpers import ACTION_CHECKBOX_NAME
from django.db.models import ProtectedError
from django.test import TestCase
from django.urls import reverse

from projects.models import ProjectMonthlyAssignment, ProjectWeeklyEffort
from projects.tests.helpers import make_participant

MONDAY = datetime.date(2026, 4, 6)


class KippoUserDeleteProtectedTestCase(TestCase):
    fixtures = DEFAULT_FIXTURES

    def setUp(self):
        created = setup_basic_project()
        self.organization = created["KippoOrganization"]
        self.project = created["KippoProject"]
        self.github_manager = KippoUser.objects.get(username="github-manager")
        self.member = KippoUser.objects.create(username="leaver")
        OrganizationMembership.objects.create(
            user=self.member, organization=self.organization, created_by=self.github_manager, updated_by=self.github_manager
        )

    def _add_weekly_effort(self) -> None:
        ProjectWeeklyEffort.objects.create(week_start=MONDAY, project=self.project, user=self.member, hours=5)

    def _add_participant(self) -> None:
        make_participant(self.project, self.member)

    def _add_monthly_assignment(self) -> None:
        # bulk_create skips full_clean(): the row alone is enough to reference the user
        ProjectMonthlyAssignment.objects.bulk_create(
            [ProjectMonthlyAssignment(project=self.project, user=self.member, month=MONDAY.replace(day=1), percentage=10)]
        )

    def test_delete_refused_for_user_with_project_history(self):
        for add_history in (self._add_weekly_effort, self._add_participant, self._add_monthly_assignment):
            with self.subTest(history=add_history.__name__):
                ProjectWeeklyEffort.objects.filter(user=self.member).delete()
                ProjectMonthlyAssignment.objects.filter(user=self.member).delete()
                self.project.participants.filter(user=self.member).delete()
                add_history()
                with self.assertRaises(ProtectedError):
                    self.member.delete()
                self.assertTrue(KippoUser.objects.filter(pk=self.member.pk).exists())

    def test_delete_allowed_for_user_without_project_history(self):
        self.member.delete()
        self.assertFalse(KippoUser.objects.filter(pk=self.member.pk).exists())
        self.assertFalse(OrganizationMembership.objects.filter(user_id=self.member.pk).exists())

    def test_admin_delete_selected_shows_protected_page(self):
        """The admin action renders Django's "cannot delete" page instead of raising an IntegrityError (500)."""
        self._add_monthly_assignment()
        superuser = KippoUser.objects.create(username="root", is_staff=True, is_superuser=True)
        self.client.force_login(superuser)
        response = self.client.post(
            reverse("admin:accounts_kippouser_changelist"),
            {"action": "delete_selected", "post": "yes", ACTION_CHECKBOX_NAME: [str(self.member.pk)]},
        )
        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertTrue(response.context["protected"])
        self.assertTrue(KippoUser.objects.filter(pk=self.member.pk).exists())
