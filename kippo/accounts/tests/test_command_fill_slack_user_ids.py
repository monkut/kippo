from io import StringIO
from unittest import mock

from commons.tests import IsStaffModelAdminTestCaseBase
from django.core.management import call_command
from django.core.management.base import CommandError
from slack_sdk.errors import SlackApiError

from accounts.models import KippoUser, OrganizationMembership

WEBCLIENT_PATH = "accounts.management.commands.fill_slack_user_ids.WebClient"
SLACK_USERS_BY_EMAIL = {
    "staff@testorg.com": {"id": "U0STAFF", "name": "staff.user"},
}


def lookup_by_email_side_effect(email: str) -> dict:
    if email not in SLACK_USERS_BY_EMAIL:
        raise SlackApiError(message="users_not_found", response={"ok": False, "error": "users_not_found"})
    return {"ok": True, "user": SLACK_USERS_BY_EMAIL[email]}


class FillSlackUserIdsCommandTestCase(IsStaffModelAdminTestCaseBase):
    def setUp(self):
        super().setUp()
        self.organization.slack_api_token = "xoxb-test-token"  # noqa: S105
        self.organization.save()

        self.membership = OrganizationMembership.objects.get(organization=self.organization, user=self.staffuser_with_org)
        self.membership.email = "staff@testorg.com"
        self.membership.slack_username = "@Staff User"
        self.membership.save()

        self.notfound_user = KippoUser.objects.create(username="notfound_user", is_staff=True, email="missing@testorg.com")
        self.notfound_membership = OrganizationMembership.objects.create(
            user=self.notfound_user, organization=self.organization, created_by=self.github_manager, updated_by=self.github_manager
        )

        self.filled_user = KippoUser.objects.create(username="filled_user", is_staff=True, email="staff@testorg.com")
        self.filled_membership = OrganizationMembership.objects.create(
            user=self.filled_user,
            organization=self.organization,
            slack_user_id="U0EXISTING",
            slack_username="existing",
            created_by=self.github_manager,
            updated_by=self.github_manager,
        )

    def _call(self, *args: str) -> str:
        out = StringIO()
        call_command("fill_slack_user_ids", "--github-organization-name", self.organization.github_organization_name, *args, stdout=out)
        return out.getvalue()

    @mock.patch(WEBCLIENT_PATH)
    def test_fills_blank_slack_user_ids(self, mock_webclient: mock.MagicMock):
        mock_webclient.return_value.users_lookupByEmail.side_effect = lookup_by_email_side_effect

        output = self._call()

        self.membership.refresh_from_db()
        self.assertEqual(self.membership.slack_user_id, "U0STAFF")
        self.assertEqual(self.membership.slack_username, "staff.user")
        self.notfound_membership.refresh_from_db()
        self.assertEqual(self.notfound_membership.slack_user_id, "")
        self.filled_membership.refresh_from_db()
        self.assertEqual(self.filled_membership.slack_user_id, "U0EXISTING")
        self.assertEqual(self.filled_membership.slack_username, "existing")
        self.assertIn("NOTFOUND notfound_user", output)
        self.assertIn("updated 1 membership(s)", output)
        looked_up = {c.kwargs["email"] for c in mock_webclient.return_value.users_lookupByEmail.call_args_list}
        self.assertEqual(looked_up, {"staff@testorg.com", "missing@testorg.com"})

    @mock.patch(WEBCLIENT_PATH)
    def test_dry_run_saves_nothing(self, mock_webclient: mock.MagicMock):
        mock_webclient.return_value.users_lookupByEmail.side_effect = lookup_by_email_side_effect

        output = self._call("--dry-run")

        self.membership.refresh_from_db()
        self.assertEqual(self.membership.slack_user_id, "")
        self.assertEqual(self.membership.slack_username, "@Staff User")
        self.assertIn("would update 1 membership(s)", output)

    @mock.patch(WEBCLIENT_PATH)
    def test_token_error_raises(self, mock_webclient: mock.MagicMock):
        error = SlackApiError(message="missing_scope", response={"ok": False, "error": "missing_scope"})
        mock_webclient.return_value.users_lookupByEmail.side_effect = error

        with self.assertRaises(CommandError):
            self._call()

    def test_unknown_organization_raises(self):
        with self.assertRaises(CommandError):
            call_command("fill_slack_user_ids", "--github-organization-name", "does-not-exist", stdout=StringIO())

    def test_missing_slack_token_raises(self):
        self.organization.slack_api_token = ""
        self.organization.save()

        with self.assertRaises(CommandError):
            self._call()
