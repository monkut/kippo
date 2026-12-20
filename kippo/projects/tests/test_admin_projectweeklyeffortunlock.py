import datetime

from accounts.models import KippoUser
from commons.tests import IsStaffModelAdminTestCaseBase
from django.contrib.admin.helpers import ACTION_CHECKBOX_NAME
from django.contrib.auth.models import Permission
from django.urls import reverse

from projects.models import ProjectWeeklyEffortUnlock

WEEK_START = datetime.date(2024, 4, 1)


class ProjectWeeklyEffortUnlockAdminOrganizationScopeTestCase(IsStaffModelAdminTestCaseBase):
    """A permission holder sees and acts on unlocks of their own organizations only (security audit finding #21)."""

    def setUp(self):
        super().setUp()
        permissions = Permission.objects.filter(
            content_type__app_label="projects",
            codename__in=("view_projectweeklyeffortunlock", "add_projectweeklyeffortunlock", "change_projectweeklyeffortunlock"),
        )
        self.staffuser_with_org.user_permissions.add(*permissions)
        self.staffuser_with_org = KippoUser.objects.get(pk=self.staffuser_with_org.pk)  # drop the cached permissions

        self.own_unlock = self._create_unlock(self.organization, self.staffuser_with_org)
        self.other_unlock = self._create_unlock(self.other_organization, self.otherstaffuser_with_org)
        self.client.force_login(self.staffuser_with_org)

    def _create_unlock(self, organization, user) -> ProjectWeeklyEffortUnlock:  # noqa: ANN001
        return ProjectWeeklyEffortUnlock.objects.create(
            organization=organization,
            user=user,
            week_start=WEEK_START,
            reason="reason",
            created_by=user,
            updated_by=user,
        )

    def test_changelist_lists_only_own_organization_unlocks(self):
        response = self.client.get(reverse("admin:projects_projectweeklyeffortunlock_changelist"))
        self.assertEqual(response.status_code, 200)
        listed = set(response.context["cl"].queryset.values_list("id", flat=True))
        self.assertEqual(listed, {self.own_unlock.id})
        # the organization list filter names only organizations present in the scoped rows
        organization_filter = next(f for f in response.context["cl"].filter_specs if getattr(f, "field_path", None) == "organization")
        self.assertEqual({str(pk) for pk, _name in organization_filter.lookup_choices}, {str(self.organization.pk)})

    def test_approve_selected_ignores_other_organization_unlock(self):
        self.client.post(
            reverse("admin:projects_projectweeklyeffortunlock_changelist"),
            {"action": "approve_selected", ACTION_CHECKBOX_NAME: [str(self.other_unlock.pk)]},
        )
        self.other_unlock.refresh_from_db()
        self.assertFalse(self.other_unlock.is_approved)

    def test_add_form_offers_only_own_organizations_and_members(self):
        response = self.client.get(reverse("admin:projects_projectweeklyeffortunlock_add"))
        self.assertEqual(response.status_code, 200)
        fields = response.context["adminform"].form.fields
        self.assertEqual(set(fields["organization"].queryset), {self.organization})
        user_choices = set(fields["user"].queryset)
        self.assertIn(self.staffuser_with_org, user_choices)
        self.assertNotIn(self.otherstaffuser_with_org, user_choices)

    def test_superuser_sees_every_organization(self):
        self.client.force_login(self.superuser_no_org)
        response = self.client.get(reverse("admin:projects_projectweeklyeffortunlock_changelist"))
        listed = set(response.context["cl"].queryset.values_list("id", flat=True))
        self.assertEqual(listed, {self.own_unlock.id, self.other_unlock.id})
