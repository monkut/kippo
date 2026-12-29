"""kiconiaworks/kippo#153: one organization's failure does not stop the others, and reports follow the organization's timezone."""

import datetime
from http import HTTPStatus
from unittest import mock

from accounts.handlers.functions import post_personalholidays
from accounts.models import KippoOrganization, PersonalHoliday
from feedback.handlers.functions import run_weeklyfeedbacksummary
from freezegun import freeze_time
from octocat.functions import GithubWebhookProcessor
from octocat.models import GithubWebhookEvent
from projects.handlers.functions import run_project_cost_reports, run_weeklyeffort_close_reminder, run_weeklyprojectstatus
from projects.models import KippoProject, ProjectColumnSet

from commons.scheduling import MONDAY_ONLY, WORKDAYS, due_organizations
from commons.tests import IsStaffModelAdminTestCaseBase
from commons.tests.utils import mock_slack_response_factory


def scheduled_event(time: str) -> dict:
    return {"detail-type": "Scheduled Event", "time": time}


class DueOrganizationsTestCase(IsStaffModelAdminTestCaseBase):
    def setUp(self):
        super().setUp()
        KippoOrganization.objects.filter(pk=self.other_organization.pk).update(timezone_name="America/New_York")

    def _due(self, event: dict | None, weekdays: tuple[int, ...] = WORKDAYS) -> set[str]:
        organizations = KippoOrganization.objects.filter(pk__in=(self.organization.pk, self.other_organization.pk))
        return {organization.name for organization in due_organizations(organizations, event, weekdays=weekdays)}

    def test_nine_in_the_morning_of_each_organization(self):
        self.assertEqual(self._due(scheduled_event("2026-12-28T00:01:00Z")), {self.organization.name})  # Monday 9:01 in Japan
        self.assertEqual(self._due(scheduled_event("2026-12-28T14:01:00Z")), {self.other_organization.name})  # Monday 9:01 in New York
        self.assertEqual(self._due(scheduled_event("2026-12-28T05:01:00Z")), set())

    def test_weekday_is_the_one_of_the_organization(self):
        self.assertEqual(self._due(scheduled_event("2026-12-27T00:01:00Z")), set())  # Sunday in Japan
        self.assertEqual(self._due(scheduled_event("2026-12-29T00:01:00Z"), MONDAY_ONLY), set())  # Tuesday in Japan

    def test_run_by_hand_includes_all(self):
        both = {self.organization.name, self.other_organization.name}
        self.assertEqual(self._due(None), both)
        self.assertEqual(self._due({}), both)


class FailingOrganizationTestCase(IsStaffModelAdminTestCaseBase):
    """`organization` fails and is handled before `other_organization`."""

    def setUp(self):
        super().setUp()
        KippoOrganization.objects.update(
            enable_slack_channel_reporting=True,
            slack_api_token="xoxb",  # noqa: S106
            slack_attendance_report_channel="#kippo",
        )
        self.failing, self.working = self.organization, self.other_organization
        ordered = KippoOrganization.objects.filter(pk__in=(self.failing.pk, self.working.pk)).order_by("created_datetime")
        self.assertEqual(ordered.first(), self.failing)

    def _patch_manager(self, path: str, method: str, result: object) -> mock.MagicMock:
        """Replace the manager class at `path`: building it for the failing organization raises."""

        def build(organization: KippoOrganization) -> mock.Mock:
            if organization == self.failing:
                raise ConnectionError("no connection")
            return mock.Mock(**{f"{method}.return_value": result})

        patcher = mock.patch(path, side_effect=build)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def test_weekly_project_status(self):
        self._patch_manager("projects.slackcommand.managers.ProjectSlackManager", "post_weekly_project_status", (["blocks"], []))
        with self.assertLogs("commons.scheduling", "ERROR") as logs:
            self.assertEqual(run_weeklyprojectstatus(None, None), ["blocks"])
        self.assertIn(self.failing.name, logs.output[0])

    def test_weekly_feedback_summary(self):
        self._patch_manager("feedback.slackcommand.managers.FeedbackSlackManager", "post_weekly_feedback_summary", (["blocks"], []))
        with self.assertLogs("commons.scheduling", "ERROR"):
            self.assertEqual(run_weeklyfeedbacksummary(None, None), ["blocks"])

    def test_weekly_effort_close_reminder(self):
        self._patch_manager("projects.services.weekly_effort_reminder.WeeklyEffortCloseReminderManager", "post", ["blocks"])
        with self.assertLogs("commons.scheduling", "ERROR"):
            self.assertEqual(run_weeklyeffort_close_reminder(None, None), [{"organization": self.working.name, "blocks": ["blocks"]}])

    @freeze_time("2026-12-28T00:01:00Z")
    @mock.patch("commons.slackcommand.base.SubCommandBase._get_user_image_url", new=mock.Mock(return_value=None))
    @mock.patch("accounts.handlers.functions.WebClient")
    def test_personal_holidays(self, web_client: mock.Mock):
        KippoOrganization.objects.filter(pk=self.failing.pk).update(slack_attendance_report_channel="#gone")
        PersonalHoliday.objects.all().delete()
        for user in (self.staffuser_with_org, self.otherstaffuser_with_org):
            PersonalHoliday.objects.create(user=user, day=datetime.date(2026, 12, 28))
        posted = []

        def post(channel: str, blocks: list) -> object:
            if channel == "#gone":
                raise ConnectionError("no connection")
            posted.append(blocks)
            return mock_slack_response_factory(status_code=HTTPStatus.OK)

        web_client.return_value.chat_postMessage.side_effect = post
        with self.assertLogs("commons.scheduling", "ERROR"):
            holidays, _blocks = post_personalholidays(scheduled_event("2026-12-28T00:01:00Z"))
        self.assertEqual([holiday["user"] for holiday in holidays], [self.otherstaffuser_username])
        self.assertEqual(len(posted), 1)
        self.assertIn("2026-12-28", posted[0][0]["text"]["text"])

    @mock.patch("projects.reports.functions.send_project_cost_report")
    def test_project_cost_reports(self, send: mock.Mock):
        for organization in (self.failing, self.working):
            KippoProject.objects.create(
                name=organization.name,
                organization=organization,
                columnset=ProjectColumnSet.objects.first(),
                enable_cost_report=True,
                slack_channel_name="#kippo",
                created_by=self.github_manager,
            )
        failing_id = str(KippoProject.objects.get(name=self.failing.name).pk)

        def dispatch(project_id: str, **_: object) -> None:
            if project_id == failing_id:
                raise ConnectionError("no connection")

        send.side_effect = dispatch
        with self.assertLogs("commons.scheduling", "ERROR"):
            self.assertEqual([p["project_name"] for p in run_project_cost_reports(None, None)], [self.working.name])
        # 9:01 on a Sunday: no organization is due
        self.assertEqual(run_project_cost_reports(scheduled_event("2026-12-27T00:01:00Z"), None), [])

    def test_github_webhooks(self):
        events = [
            GithubWebhookEvent.objects.create(organization=organization, event_type="issue_comment", event={"action": "created"})
            for organization in (self.failing, self.working)
        ]

        def process(_: object, event: GithubWebhookEvent) -> str:
            if event.organization == self.failing:
                raise ConnectionError("no connection")
            return "processed"

        with (
            mock.patch.object(GithubWebhookProcessor, "_process_issuecomment_event", autospec=True, side_effect=process),
            self.assertLogs("octocat.functions", "ERROR"),
        ):
            GithubWebhookProcessor().process_webhook_events()
        states = [GithubWebhookEvent.objects.get(pk=event.pk).state for event in events]
        self.assertEqual(states, ["unprocessed", "processed"])
