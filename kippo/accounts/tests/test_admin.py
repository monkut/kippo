from http import HTTPStatus
from unittest.mock import patch

from commons.tests import IsStaffModelAdminTestCaseBase, MockRequest
from django.contrib.admin.helpers import ACTION_CHECKBOX_NAME
from django.contrib.admin.models import LogEntry
from django.contrib.auth.models import Permission
from django.http import HttpResponse
from django.urls import reverse
from octocat.models import GithubAccessToken

from ..admin import KippoOrganizationAdmin, KippoOrganizationAdminForm, KippoUserAdmin, OrganizationMembershipAdmin, PersonalHolidayAdmin
from ..definitions import DEACTIVATED_USER_MESSAGE
from ..models import KippoOrganization, KippoUser, OrganizationMembership, PersonalHoliday


class KippoUserAdminAutocompleteTestCase(IsStaffModelAdminTestCaseBase):
    """KippoUserAdmin serves the プロジェクトマネージャー autocomplete on the project admin."""

    def setUp(self):
        super().setUp()
        self.modeladmin = KippoUserAdmin(KippoUser, self.site)

    def test_staff_has_view_permission(self):
        # django's autocomplete endpoint checks has_view_permission on THIS admin; without it a
        # non-superuser gets a 403 and an empty プロジェクトマネージャー dropdown.
        self.assertTrue(self.modeladmin.has_view_permission(self.staff_user_request))
        self.assertTrue(self.modeladmin.has_view_permission(self.super_user_request))

    def test_staff_write_permissions_unchanged(self):
        # read access only -- AllowIsStaffReadonlyMixin keeps writes superuser-only.
        self.assertFalse(self.modeladmin.has_add_permission(self.staff_user_request))
        self.assertFalse(self.modeladmin.has_change_permission(self.staff_user_request))
        self.assertFalse(self.modeladmin.has_delete_permission(self.staff_user_request))

    def test_staff_view_permission_does_not_widen_visible_rows(self):
        # the rows a staff user can read stay scoped to their own organizations.
        visible = set(self.modeladmin.get_queryset(self.staff_user_request).values_list("id", flat=True))
        self.assertIn(self.staffuser_with_org.id, visible)
        self.assertNotIn(self.otherstaffuser_with_org.id, visible)

    def _make_inactive_member(self) -> KippoUser:
        inactive = KippoUser.objects.create(username="inactive_member", is_staff=True)
        OrganizationMembership.objects.create(
            user=inactive, organization=self.organization, created_by=self.github_manager, updated_by=self.github_manager
        )
        KippoUser.objects.filter(pk=inactive.pk).update(is_active=False)
        return inactive

    def test_inactive_user_hidden_from_non_admin_staff(self):
        """kippo#103: the user list and the user autocomplete hide inactive users from non-admins."""
        inactive = self._make_inactive_member()
        visible = set(self.modeladmin.get_queryset(self.staff_user_request).values_list("id", flat=True))
        self.assertNotIn(inactive.id, visible)
        self.assertIn(self.staffuser_with_org.id, visible)

    def test_inactive_user_visible_to_organization_admin(self):
        inactive = self._make_inactive_member()
        OrganizationMembership.objects.filter(user=self.staffuser_with_org, organization=self.organization).update(is_admin=True)
        visible = set(self.modeladmin.get_queryset(self.staff_user_request).values_list("id", flat=True))
        self.assertIn(inactive.id, visible)

    def test_inactive_user_visible_to_superuser(self):
        inactive = self._make_inactive_member()
        visible = set(self.modeladmin.get_queryset(self.super_user_request).values_list("id", flat=True))
        self.assertIn(inactive.id, visible)

    def test_search_results_filtered_by_organization_param(self):
        # the ?organization=<id> the widget pins is what narrows the dropdown to that org's members --
        # excluded even for a superuser, whose base queryset spans all orgs.
        request = MockRequest()
        request.user = self.superuser_no_org
        request.GET = {"organization": str(self.organization.id)}
        results, _ = self.modeladmin.get_search_results(request, KippoUser.objects.all(), "")
        result_ids = set(results.values_list("id", flat=True))
        self.assertIn(self.staffuser_with_org.id, result_ids)
        self.assertNotIn(self.otherstaffuser_with_org.id, result_ids)

    def test_search_results_unfiltered_without_organization_param(self):
        request = MockRequest()
        request.user = self.superuser_no_org
        results, _ = self.modeladmin.get_search_results(request, KippoUser.objects.all(), "")
        result_ids = set(results.values_list("id", flat=True))
        self.assertIn(self.staffuser_with_org.id, result_ids)
        self.assertIn(self.otherstaffuser_with_org.id, result_ids)

    def test_search_fields_cover_user_name(self):
        # inherited from django's UserAdmin -- the fields the autocomplete term is matched against.
        self.assertEqual(self.modeladmin.search_fields, ("username", "first_name", "last_name", "email"))


class KippoUserAdminMakeInactiveActionTestCase(IsStaffModelAdminTestCaseBase):
    """kippo#103: the make_inactive action deactivates users instead of deleting them."""

    def _post_action(self, user_ids: list) -> None:
        response = self.client.post(
            reverse("admin:accounts_kippouser_changelist"),
            {"action": "make_inactive", ACTION_CHECKBOX_NAME: [str(user_id) for user_id in user_ids]},
        )
        self.assertEqual(response.status_code, 302)

    def test_superuser_makes_selected_users_inactive(self):
        self.client.force_login(self.superuser_no_org)
        self._post_action([self.staffuser_with_org.id, self.otherstaffuser_with_org.id])
        self.assertFalse(KippoUser.objects.get(pk=self.staffuser_with_org.pk).is_active)
        self.assertFalse(KippoUser.objects.get(pk=self.otherstaffuser_with_org.pk).is_active)
        self.assertTrue(OrganizationMembership.objects.filter(user=self.staffuser_with_org).exists())

    def test_requester_is_not_made_inactive(self):
        self.client.force_login(self.superuser_no_org)
        self._post_action([self.superuser_no_org.id, self.staffuser_with_org.id])
        self.assertTrue(KippoUser.objects.get(pk=self.superuser_no_org.pk).is_active)
        self.assertFalse(KippoUser.objects.get(pk=self.staffuser_with_org.pk).is_active)

    def test_action_unavailable_to_staff(self):
        # KippoUser writes stay superuser-only (AllowIsStaffReadonlyMixin).
        modeladmin = KippoUserAdmin(KippoUser, self.site)
        self.assertNotIn("make_inactive", modeladmin.get_actions(self.staff_user_request))
        self.assertIn("make_inactive", modeladmin.get_actions(self.super_user_request))


class KippoUserAdminMakeActiveActionTestCase(IsStaffModelAdminTestCaseBase):
    """Superusers reactivate any user, organization admins the users of their own organizations."""

    def setUp(self):
        super().setUp()
        self.organization_admin = KippoUser.objects.create(username="organization_admin", is_staff=True)
        self.member = KippoUser.objects.create(username="deactivated_member", is_active=False)
        self.other_member = KippoUser.objects.create(username="deactivated_other_member", is_active=False)
        for user, organization, is_admin in (
            (self.organization_admin, self.organization, True),
            (self.organization_admin, self.other_organization, False),
            (self.member, self.organization, False),
            (self.other_member, self.other_organization, False),
        ):
            OrganizationMembership.objects.create(
                user=user, organization=organization, is_admin=is_admin, created_by=self.github_manager, updated_by=self.github_manager
            )

    def _post_action(self, requester: KippoUser, action: str = "make_active") -> None:
        self.client.force_login(requester)
        data = {"action": action, ACTION_CHECKBOX_NAME: [str(self.member.pk), str(self.other_member.pk)]}
        self.client.post(reverse("admin:accounts_kippouser_changelist"), data)
        self.member.refresh_from_db()
        self.other_member.refresh_from_db()

    def test_superuser_reactivates_any_user(self):
        self._post_action(self.superuser_no_org)
        self.assertTrue(self.member.is_active)
        self.assertTrue(self.other_member.is_active)
        self.assertEqual(LogEntry.objects.filter(user=self.superuser_no_org).count(), 2)

    def test_organization_admin_reactivates_only_users_of_administered_organizations(self):
        self._post_action(self.organization_admin)
        self.assertTrue(self.member.is_active)
        self.assertFalse(self.other_member.is_active)
        self.assertEqual(LogEntry.objects.get(user=self.organization_admin).object_id, str(self.member.pk))

    def test_other_staff_cannot_reactivate(self):
        self._post_action(self.staffuser_with_org)
        self.assertFalse(self.member.is_active)
        self.assertNotIn("make_active", KippoUserAdmin(KippoUser, self.site).get_actions(self.staff_user_request))

    def test_organization_admin_can_only_reactivate(self):
        KippoUser.objects.filter(pk__in=[self.member.pk, self.other_member.pk]).update(is_active=True)
        self._post_action(self.organization_admin, action="make_inactive")
        self.assertTrue(self.member.is_active)
        change_url = reverse("admin:accounts_kippouser_change", args=[self.member.pk])
        self.assertEqual(self.client.post(change_url, {"username": "changed"}).status_code, HTTPStatus.FORBIDDEN)
        self.assertEqual(self.client.get(change_url).status_code, HTTPStatus.OK)

    def test_membership_list_shows_deactivated_users(self):
        self.client.force_login(self.organization_admin)
        response = self.client.get(reverse("admin:accounts_organizationmembership_changelist"))
        self.assertContains(response, "有効")
        self.assertRegex(response.content.decode(), r'field-get_user_is_active"><img src="[^"]*icon-no')


class DeactivatedUserLoginTestCase(IsStaffModelAdminTestCaseBase):
    """The admin login page tells a deactivated user why the login is refused, once the password is correct."""

    def setUp(self):
        super().setUp()
        self.staffuser_with_org.set_password("correct")
        self.staffuser_with_org.is_active = False
        self.staffuser_with_org.save()

    def _login(self, password: str) -> HttpResponse:
        return self.client.post(reverse("admin:login"), {"username": self.staffuser_username, "password": password})

    def test_correct_password(self):
        self.assertContains(self._login("correct"), DEACTIVATED_USER_MESSAGE)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_wrong_password(self):
        self.assertNotContains(self._login("wrong"), DEACTIVATED_USER_MESSAGE)


class IsStaffOrganizationKippoUserModelAdminTestCase(IsStaffModelAdminTestCaseBase):
    def test_users_list_objects(self):
        modeladmin = KippoUserAdmin(KippoUser, self.site)
        qs = modeladmin.get_queryset(self.super_user_request)

        # should list all users
        all_users_count = KippoUser.objects.count()
        self.assertTrue(all_users_count == len(qs))

        # with staff user only single user with same org should be returned
        qs = modeladmin.get_queryset(self.staff_user_request)
        queryset_users = list(qs)
        expected_user_count = len(
            {m.user.id for m in OrganizationMembership.objects.filter(organization__in=self.staff_user_request.user.organizations)}
        )
        self.assertTrue(
            len(queryset_users) == expected_user_count,
            f"actual({len(queryset_users)}) != expected({expected_user_count}): {', '.join(u.username for u in queryset_users)}",
        )

        staff_user_orgids = {o.id for o in self.staff_user_request.user.organizations}
        for queryset_user in queryset_users:
            queryset_user_orgids = {o.id for o in queryset_user.organizations}
            self.assertTrue(staff_user_orgids.intersection(queryset_user_orgids))

    def test_kippoorganization_list_objects(self):
        modeladmin = KippoOrganizationAdmin(KippoOrganization, self.site)
        qs = list(modeladmin.get_queryset(self.super_user_request))
        # should list all users
        expected = KippoOrganization.objects.count()
        assert expected > 1
        actual = len(qs)
        self.assertTrue(
            actual == expected,
            f"actual({actual})[{', '.join(o.name for o in qs)}] != expected({expected})"
            f"[{', '.join(o.name for o in KippoOrganization.objects.all())}]",
        )

        # with staff user only single user with same org should be returned
        qs = modeladmin.get_queryset(self.staff_user_request)
        queryset_orgs = list(qs)
        expected_org_count = len(
            {m.organization.id for m in OrganizationMembership.objects.filter(organization__in=self.staff_user_request.user.organizations)}
        )
        self.assertTrue(
            len(queryset_orgs) == expected_org_count,
            f"actual({len(queryset_orgs)}) != expected({expected_org_count}): {', '.join(o.name for o in queryset_orgs)}",
        )

        staff_user_orgids = {o.id for o in self.staff_user_request.user.organizations}
        for queryset_org in queryset_orgs:
            self.assertTrue(queryset_org.id in staff_user_orgids)

    def test_organizationmemberships_list_objects(self):
        modeladmin = OrganizationMembershipAdmin(OrganizationMembership, self.site)
        qs = list(modeladmin.get_queryset(self.super_user_request))
        # should list all
        expected = OrganizationMembership.objects.count()
        assert expected > 1
        actual = len(qs)
        msg = f"actual({actual}) != expected({expected})"
        self.assertTrue(actual == expected, msg)

        # plain organization membership no longer lists anything: memberships carry the is_admin
        # role, so they are scoped to ADMINISTERED organizations (kiconiaworks/kippo#57).
        self.assertEqual(list(modeladmin.get_queryset(self.staff_user_request)), [])

        # an organization admin lists their administered organization's memberships, and only those
        orgadmin_user = KippoUser.objects.create(username="membership_listing_orgadmin", is_superuser=False, is_staff=True)
        OrganizationMembership.objects.create(
            user=orgadmin_user,
            organization=self.organization,
            is_admin=True,
            created_by=self.github_manager,
            updated_by=self.github_manager,
        )
        orgadmin_request = MockRequest()
        orgadmin_request.user = orgadmin_user

        queryset = list(modeladmin.get_queryset(orgadmin_request))
        expected_count = OrganizationMembership.objects.filter(organization=self.organization).count()
        self.assertTrue(len(queryset) == expected_count, f"actual({len(queryset)}) != expected({expected_count}): {queryset}")
        for membership in queryset:
            self.assertEqual(membership.organization.id, self.organization.id)

    def test_personalholidays_list_objects(self):
        modeladmin = PersonalHolidayAdmin(PersonalHoliday, self.site)
        qs = list(modeladmin.get_queryset(self.super_user_request))
        # should list all
        expected = PersonalHoliday.objects.count()
        assert expected > 1
        actual = len(qs)
        msg = f"actual({actual}) != expected({expected})"
        self.assertTrue(actual == expected, msg)

        # with staff user only single user with same org should be returned
        qs = modeladmin.get_queryset(self.staff_user_request)
        queryset = list(qs)
        expected_count = (
            PersonalHoliday.objects.filter(user__organizationmembership__organization__in=self.staff_user_request.user.organizations)
            .distinct()
            .count()
        )
        self.assertTrue(len(queryset) == expected_count, f"actual({len(queryset)}) != expected({expected_count}): {queryset}")

        staff_user_orgids = {o.id for o in self.staff_user_request.user.organizations}
        for personalholiday in queryset:
            self.assertTrue(set(o.id for o in personalholiday.user.organizations).intersection(staff_user_orgids))


class KippoOrganizationAdminFormTestCase(IsStaffModelAdminTestCaseBase):
    """Test the KippoOrganizationAdminForm dynamic template choices."""

    def test_form_shows_templates_when_token_exists(self):
        """Form should show GitHub project templates when organization has a token."""
        GithubAccessToken.objects.create(
            organization=self.organization,
            token="test-token",  # noqa: S106
            created_by=self.github_manager,
            updated_by=self.github_manager,
        )
        mock_projects = [
            {"id": "PVT_kwDOtest1", "title": "Template 1", "url": "https://github.com/orgs/test/projects/1", "number": 1, "template": True},
            {"id": "PVT_kwDOtest2", "title": "Template 2", "url": "https://github.com/orgs/test/projects/2", "number": 2, "template": True},
        ]

        with patch("accounts.admin.get_organization_projects_v2", return_value=mock_projects):
            form = KippoOrganizationAdminForm(instance=self.organization)

        choices = form.fields["default_github_project_template"].choices
        self.assertEqual(len(choices), 3)  # empty + 2 templates
        self.assertEqual(choices[0][0], "")  # First is empty option
        self.assertEqual(choices[1][0], "PVT_kwDOtest1")
        self.assertEqual(choices[1][1], "Template 1 (PVT_kwDOtest1)")
        self.assertEqual(choices[2][0], "PVT_kwDOtest2")
        self.assertEqual(choices[2][1], "Template 2 (PVT_kwDOtest2)")

    def test_form_shows_only_empty_choice_without_token(self):
        """Form should show only the empty choice when organization has no token."""
        form = KippoOrganizationAdminForm(instance=self.organization)

        choices = form.fields["default_github_project_template"].choices
        self.assertEqual(len(choices), 1)
        self.assertEqual(choices[0][0], "")

    def test_form_shows_only_empty_choice_for_new_organization(self):
        """Form should show only the empty choice for a new (unsaved) organization."""
        form = KippoOrganizationAdminForm()

        choices = form.fields["default_github_project_template"].choices
        self.assertEqual(len(choices), 1)
        self.assertEqual(choices[0][0], "")

    def test_form_handles_api_error_gracefully(self):
        """Form should show only empty choice when GitHub API fails."""
        GithubAccessToken.objects.create(
            organization=self.organization,
            token="test-token",  # noqa: S106
            created_by=self.github_manager,
            updated_by=self.github_manager,
        )

        with patch("accounts.admin.get_organization_projects_v2", side_effect=Exception("API Error")):
            form = KippoOrganizationAdminForm(instance=self.organization)

        choices = form.fields["default_github_project_template"].choices
        self.assertEqual(len(choices), 1)
        self.assertEqual(choices[0][0], "")

    def test_form_saves_selected_template_id(self):
        """Form should save the selected template node ID."""
        GithubAccessToken.objects.create(
            organization=self.organization,
            token="test-token",  # noqa: S106
            created_by=self.github_manager,
            updated_by=self.github_manager,
        )
        mock_projects = [
            {"id": "PVT_kwDOtest1", "title": "Template 1", "url": "https://github.com/orgs/test/projects/1", "number": 1, "template": True},
        ]

        with patch("accounts.admin.get_organization_projects_v2", return_value=mock_projects):
            form = KippoOrganizationAdminForm(
                instance=self.organization,
                data={
                    "name": self.organization.name,
                    "github_organization_name": self.organization.github_organization_name,
                    "day_workhours": self.organization.day_workhours,
                    "default_task_display_state": self.organization.default_task_display_state,
                    "weekly_project_time_deadline": self.organization.weekly_project_time_deadline,
                    "weekly_effort_close_offset_days": self.organization.weekly_effort_close_offset_days,
                    "slack_command_name": self.organization.slack_command_name,
                    "fiscalyear_start_month": self.organization.fiscalyear_start_month,
                    "timezone_name": self.organization.timezone_name,
                    "project_assignment_member_soft_ceiling": self.organization.project_assignment_member_soft_ceiling,
                    "default_github_project_template": "PVT_kwDOtest1",
                },
            )
            self.assertTrue(form.is_valid(), form.errors)
            org = form.save()

        self.assertEqual(org.default_github_project_template, "PVT_kwDOtest1")


class KippoOrganizationAdminSecretFieldsTestCase(IsStaffModelAdminTestCaseBase):
    """Organization credentials (webhook secret, Slack token and signing secret) are shown to superusers only."""

    def setUp(self):
        super().setUp()
        self.organization.slack_api_token = "xoxb-test-slack-api-token"  # noqa: S105
        self.organization.slack_signing_secret = "test-slack-signing-secret"  # noqa: S105
        self.organization.save()
        self.secrets = (self.organization.github_webhook_secret, self.organization.slack_api_token, self.organization.slack_signing_secret)
        self.changelist_url = reverse("admin:accounts_kippoorganization_changelist")
        self.change_url = reverse("admin:accounts_kippoorganization_change", args=[self.organization.pk])
        # staff read the organization admin through the model's view permission (granted by group in prod)
        self.staff_user_request.user.user_permissions.add(Permission.objects.get(codename="view_kippoorganization"))

    def _pages_for(self, user: KippoUser) -> list[str]:
        self.client.force_login(user)
        pages = []
        for url in (self.changelist_url, self.change_url):
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200, url)
            pages.append(response.content.decode())
        return pages

    def test_staff_does_not_see_organization_secrets(self):
        for page in self._pages_for(self.staff_user_request.user):
            for secret in self.secrets:
                self.assertNotIn(secret, page)

    def test_superuser_sees_organization_secrets(self):
        changelist_page, change_page = self._pages_for(self.superuser_no_org)
        self.assertIn(self.organization.github_webhook_secret, changelist_page)
        self.assertIn(self.organization.slack_api_token, change_page)
        self.assertIn(self.organization.slack_signing_secret, change_page)
