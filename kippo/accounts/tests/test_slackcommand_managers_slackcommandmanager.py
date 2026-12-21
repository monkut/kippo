from http import HTTPStatus
from unittest import mock

from commons.slackcommand.managers import SlackCommandManager
from commons.tests import IsStaffModelAdminTestCaseBase
from slack_sdk.web import SlackResponse
from slack_sdk.webhook import WebhookResponse

from accounts.models import AttendanceRecord, OrganizationMembership, SlackCommand


def webhook_response_factory(
    status_code: int = HTTPStatus.OK,
) -> WebhookResponse:
    """Create a webhook response."""
    return WebhookResponse(
        url="https://example.com/webhook",
        status_code=status_code,
        body="",
        headers={
            "Content-Type": "application/json",
        },
    )


def mock_slack_response_factory(
    status_code: int = HTTPStatus.OK,
) -> SlackResponse:
    return SlackResponse(
        client=None,
        http_verb="POST",
        api_url="https://example.com/api",
        req_args={},
        data={},
        headers={
            "Content-Type": "application/json",
        },
        status_code=status_code,
    )


class AttendanceSlackManagerTestCase(IsStaffModelAdminTestCaseBase):
    """Test case for ProjectSlackManager."""

    def setUp(self):
        super().setUp()

        # populate slack related settings
        self.organization.slack_api_token = "xoxb-1234567890-1234567890123-1234567890123-abcde"  # noqa: S105
        self.organization.slack_signing_secret = "1234567890123"  # noqa: S105
        self.organization.slack_command_name = "kippo"
        self.organization.slack_attendance_report_channel = "#kippo"
        self.organization.save()

        # update slack user id
        self.staffuser_with_org_slack_id = "U12345678"
        self.staffuser_with_org_slack_username = "testuser"

        membership = OrganizationMembership.objects.get(organization=self.organization, user=self.staffuser_with_org)
        membership.slack_user_id = self.staffuser_with_org_slack_id
        membership.slack_username = self.staffuser_with_org_slack_username
        membership.save()

    def test_attendanceslackmanager_missing_settings(self):
        """Test that the AttendanceSlackManager raises a ValueError if required settings are missing."""
        # Create an organization without required settings
        organization = self.organization
        organization.slack_api_token = ""
        organization.slack_signing_secret = ""
        organization.slack_command_name = ""
        organization.slack_attendance_report_channel = ""
        organization.save()

        for required_field in SlackCommandManager.REQUIRED_ORGANIZATION_FIELDS:
            original_value = getattr(organization, required_field)
            setattr(organization, required_field, "")
            with self.assertRaises(ValueError) as context:
                SlackCommandManager(organization=organization)
                self.assertIn("Organization is missing required field", str(context.exception))
            setattr(organization, required_field, original_value)  # re-set the original value

    @mock.patch("commons.slackcommand.managers.WebhookClient.send", return_value=webhook_response_factory(status_code=HTTPStatus.BAD_REQUEST))
    @mock.patch("accounts.slackcommand.subcommands.clockin.WebhookClient.send", return_value=webhook_response_factory())
    @mock.patch(
        "accounts.slackcommand.subcommands.clockin.WebClient.chat_postMessage", return_value=mock_slack_response_factory(status_code=HTTPStatus.OK)
    )
    def test_invalid_request_command_name(self, *_):
        expected_slackcommand_count = 0
        assert SlackCommand.objects.count() == expected_slackcommand_count
        expected_attendancerecord_count = 0
        assert AttendanceRecord.objects.count() == expected_attendancerecord_count

        request_command_name = "/invalid"
        payload = {
            "command": request_command_name,
            "text": "XXX 出勤しますよ",
            "user_id": self.staffuser_with_org_slack_id,
            "user_name": self.staffuser_with_org_slack_username,
            "response_url": "https://example.com/response_url",
        }

        manager = SlackCommandManager(
            organization=self.organization,
        )
        blocks, web_send_response, webhook_send_response, error_response = manager.process_command(payload)
        self.assertFalse(blocks)
        self.assertIsNone(webhook_send_response)
        self.assertTrue(error_response)
        self.assertEqual(error_response.status_code, HTTPStatus.BAD_REQUEST)
        expected_slackcommand_count = 0
        actual_slackcommand_count = SlackCommand.objects.count()
        self.assertEqual(actual_slackcommand_count, expected_slackcommand_count)

    @mock.patch("commons.slackcommand.managers.WebhookClient.send", return_value=webhook_response_factory(status_code=HTTPStatus.BAD_REQUEST))
    @mock.patch("accounts.slackcommand.subcommands.clockin.WebhookClient.send", return_value=webhook_response_factory())
    @mock.patch(
        "accounts.slackcommand.subcommands.clockin.WebClient.chat_postMessage", return_value=mock_slack_response_factory(status_code=HTTPStatus.OK)
    )
    def test_valid_request_command_name__empty_subcommand(self, *_):
        expected_slackcommand_count = 0
        assert SlackCommand.objects.count() == expected_slackcommand_count
        expected_attendancerecord_count = 0
        assert AttendanceRecord.objects.count() == expected_attendancerecord_count

        valid_command = "/kippo"
        empty_subcommand = ""
        payload = {
            "command": valid_command,
            "text": empty_subcommand,
            "user_id": self.staffuser_with_org_slack_id,
            "user_name": self.staffuser_with_org_slack_username,
            "response_url": "https://example.com/response_url",
        }

        manager = SlackCommandManager(
            organization=self.organization,
        )
        blocks, web_send_response, webhook_send_response, error_response = manager.process_command(payload)
        self.assertFalse(blocks)
        self.assertIsNone(webhook_send_response)
        self.assertTrue(error_response)
        self.assertEqual(error_response.status_code, HTTPStatus.BAD_REQUEST)
        expected_slackcommand_count = 0
        actual_slackcommand_count = SlackCommand.objects.count()
        self.assertEqual(actual_slackcommand_count, expected_slackcommand_count)

    @mock.patch("commons.slackcommand.managers.WebhookClient.send", return_value=webhook_response_factory(status_code=HTTPStatus.BAD_REQUEST))
    @mock.patch("accounts.slackcommand.subcommands.clockin.WebhookClient.send", return_value=webhook_response_factory())
    @mock.patch(
        "accounts.slackcommand.subcommands.clockin.WebClient.chat_postMessage", return_value=mock_slack_response_factory(status_code=HTTPStatus.OK)
    )
    def test_valid_request_command_name__invalid_subcommand_alias(self, *_):
        expected_slackcommand_count = 0
        assert SlackCommand.objects.count() == expected_slackcommand_count
        expected_attendancerecord_count = 0
        assert AttendanceRecord.objects.count() == expected_attendancerecord_count

        valid_command = "/kippo"
        invalid_subcommand_alias = "invalid-subcommand other text"
        payload = {
            "command": valid_command,
            "text": invalid_subcommand_alias,
            "user_id": self.staffuser_with_org_slack_id,
            "user_name": self.staffuser_with_org_slack_username,
            "response_url": "https://example.com/response_url",
        }

        manager = SlackCommandManager(
            organization=self.organization,
        )
        blocks, web_send_response, webhook_send_response, error_response = manager.process_command(payload)
        self.assertFalse(blocks)
        self.assertIsNone(webhook_send_response)
        self.assertTrue(error_response)
        self.assertEqual(error_response.status_code, HTTPStatus.BAD_REQUEST)

        expected_slackcommand_count = 1
        actual_slackcommand_count = SlackCommand.objects.count()
        self.assertEqual(actual_slackcommand_count, expected_slackcommand_count)

    @mock.patch("accounts.slackcommand.subcommands.clockin.WebhookClient.send", return_value=webhook_response_factory())
    def test_kippouser_not_found(self, *_):
        """Test that the AttendanceSlackManager raises a ValueError if the user is not found."""
        expected_slackcommand_count = 0
        assert SlackCommand.objects.count() == expected_slackcommand_count
        expected_attendancerecord_count = 0
        assert AttendanceRecord.objects.count() == expected_attendancerecord_count

        valid_command = "/kippo"
        sub_command = "clockin"
        payload = {
            "command": valid_command,
            "text": sub_command,
            "user_id": "U00000000",  # Non-existing user ID
            "user_name": "nonexistent.user",
            "response_url": "https://example.com/response_url",
        }

        manager = SlackCommandManager(
            organization=self.organization,
        )
        blocks, web_send_response, webhook_send_response, error_response = manager.process_command(payload)
        self.assertFalse(blocks)
        self.assertIsNone(web_send_response)
        self.assertTrue(error_response)

        expected_slackcommand_count = 0
        actual_slackcommand_count = SlackCommand.objects.count()
        self.assertEqual(actual_slackcommand_count, expected_slackcommand_count)

    @mock.patch("commons.slackcommand.managers.WebhookClient.send", return_value=webhook_response_factory())
    @mock.patch("accounts.slackcommand.subcommands.clockin.WebhookClient.send", return_value=webhook_response_factory())
    @mock.patch(
        "accounts.slackcommand.subcommands.clockin.WebClient.chat_postMessage", return_value=mock_slack_response_factory(status_code=HTTPStatus.OK)
    )
    def test_inactive_user_command_rejected(self, *_):
        """A deactivated user keeps their membership, but their slash commands must not run."""
        self.staffuser_with_org.is_active = False
        self.staffuser_with_org.save()
        payload = {
            "command": "/kippo",
            "text": "clockin",
            "user_id": self.staffuser_with_org_slack_id,
            "user_name": self.staffuser_with_org_slack_username,
            "response_url": "https://example.com/response_url",
        }

        manager = SlackCommandManager(organization=self.organization)
        blocks, web_send_response, _, error_response = manager.process_command(payload)
        self.assertFalse(blocks)
        self.assertIsNone(web_send_response)
        self.assertTrue(error_response)
        self.assertEqual(SlackCommand.objects.count(), 0)
        self.assertEqual(AttendanceRecord.objects.count(), 0)
