import datetime

from accounts.models import KippoOrganization, KippoUser
from commons.tests import DEFAULT_COLUMNSET_PK, DEFAULT_FIXTURES, IsStaffModelAdminTestCaseBase
from django.contrib.auth.models import Permission
from django.urls import reverse

from projects.models import KippoProject, ProjectColumnSet, ProjectMonthlyAssignment
from projects.tests.helpers import make_participant

MONTH = datetime.date(2026, 5, 1)


class ProjectMonthlyAssignmentAdminOrganizationScopeTestCase(IsStaffModelAdminTestCaseBase):
    """A permission holder sees only their own organizations' assignments (security audit findings #19 and #34)."""

    fixtures = DEFAULT_FIXTURES

    def setUp(self):
        super().setUp()
        permissions = Permission.objects.filter(
            content_type__app_label="projects",
            codename__in=("view_projectmonthlyassignment", "add_projectmonthlyassignment", "change_projectmonthlyassignment"),
        )
        self.staffuser_with_org.user_permissions.add(*permissions)

        self.own_project = self._project(self.organization, "own-org-project")
        self.other_project = self._project(self.other_organization, "other-org-secret-project")
        self.own_assignment = self._assign(self.own_project, self.staffuser_with_org)
        self.other_assignment = self._assign(self.other_project, self.otherstaffuser_with_org)
        self.other_participant = make_participant(self.other_project, self.otherstaffuser_with_org)
        self.url = reverse("admin:projects_projectmonthlyassignment_changelist")
        self.client.force_login(self.staffuser_with_org)

    def _project(self, organization: KippoOrganization, name: str) -> KippoProject:
        return KippoProject.objects.create(
            organization=organization,
            name=name,
            columnset=ProjectColumnSet.objects.get(pk=DEFAULT_COLUMNSET_PK),
            start_date=datetime.date(2026, 4, 1),
            target_date=datetime.date(2026, 12, 31),
            created_by=self.github_manager,
            updated_by=self.github_manager,
        )

    def _assign(self, project: KippoProject, user: KippoUser) -> ProjectMonthlyAssignment:
        make_participant(project, user, percentage=50)
        return ProjectMonthlyAssignment.objects.create(
            project=project, user=user, month=MONTH, percentage=50, created_by=self.github_manager, updated_by=self.github_manager
        )

    def test_changelist_lists_only_own_organization_assignments(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        listed = {row.pk for row in response.context["cl"].result_list}
        self.assertEqual(listed, {self.own_assignment.pk})

    def test_add_form_offers_only_own_organization_projects_and_members(self):
        response = self.client.get(reverse("admin:projects_projectmonthlyassignment_add"))
        self.assertEqual(response.status_code, 200)
        fields = response.context["adminform"].form.fields
        self.assertEqual(set(fields["project"].queryset), {self.own_project})
        user_choices = set(fields["user"].queryset)
        self.assertIn(self.staffuser_with_org, user_choices)
        self.assertNotIn(self.otherstaffuser_with_org, user_choices)

    def test_participant_filter_does_not_load_other_organization_project(self):
        for params in ({"participant": str(self.other_participant.pk)}, {"project__id__exact": str(self.other_project.pk)}):
            with self.subTest(params=params):
                response = self.client.get(self.url, params)
                self.assertEqual(response.status_code, 200)
                content = response.content.decode()
                self.assertNotIn(self.other_project.name, content)
                self.assertNotIn(self.otherstaffuser_with_org.username, content)

    def test_superuser_sees_every_organization(self):
        self.client.force_login(self.superuser_no_org)
        response = self.client.get(self.url)
        listed = {row.pk for row in response.context["cl"].result_list}
        self.assertEqual(listed, {self.own_assignment.pk, self.other_assignment.pk})
