"""Tests for projects.services.progress and the single effort / progress code path built on it."""

import datetime
from http import HTTPStatus

from accounts.models import Country, KippoUser, PublicHoliday
from commons.tests import DEFAULT_FIXTURES, setup_basic_project
from django.conf import settings
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from rest_framework.test import APIClient

from ..definitions import ProjectProgressStatus
from ..models import KippoProject, ProjectMonthlyAssignment, ProjectWeeklyEffort
from ..services.progress import (
    EFFORT_LEVEL_DANGER,
    EFFORT_LEVEL_NEUTRAL,
    EFFORT_LEVEL_SUCCESS,
    EFFORT_LEVEL_WARNING,
    effort_level,
    effort_meter,
    expected_effort_hours,
    project_effort_series,
    public_holidays_by_country,
)
from .helpers import make_participant

START_DATE = datetime.date(2024, 1, 1)  # Monday
TARGET_DATE = datetime.date(2024, 1, 12)  # Friday, 2 weeks later: 10 weekdays
HOLIDAY = datetime.date(2024, 1, 8)  # Monday of the 2nd week


class ProgressServiceTestCaseBase(TestCase):
    fixtures = DEFAULT_FIXTURES

    def setUp(self):
        created = setup_basic_project()
        self.organization = created["KippoOrganization"]
        self.user = created["KippoUser"]
        self.project: KippoProject = created["KippoProject"]
        self.country = Country.objects.create(name="Testland", alpha_2="TT", alpha_3="TST", country_code="999", region="Test")
        PublicHoliday.objects.create(country=self.country, day=HOLIDAY, name="Test Holiday")
        self.organization.default_holiday_country = self.country
        self.organization.save()
        # 9 workdays (10 weekdays - 1 holiday) x 8h == 72h budget: 8h expected per workday
        self.project.start_date = START_DATE
        self.project.target_date = TARGET_DATE
        self.project.allocated_staff_days = 9
        self.project.save()

    def _log_effort(self, hours: int, week_start: datetime.date = START_DATE) -> None:
        ProjectWeeklyEffort.objects.create(
            project=self.project, user=self.user, week_start=week_start, hours=hours, created_by=self.user, updated_by=self.user
        )


class ExpectedEffortHoursTestCase(ProgressServiceTestCaseBase):
    def test_expected_hours_by_date(self):
        before_start = START_DATE - datetime.timedelta(days=1)
        first_friday = datetime.date(2024, 1, 5)
        after_target = TARGET_DATE + datetime.timedelta(days=30)
        expected = expected_effort_hours(self.project, [before_start, START_DATE, first_friday, HOLIDAY, TARGET_DATE, after_target])
        self.assertEqual(
            expected,
            {
                before_start: None,  # before the project period
                START_DATE: 8,
                first_friday: 40,
                HOLIDAY: 40,  # a holiday adds no expected effort
                TARGET_DATE: 72,
                after_target: 72,  # the whole budget once the period is over
            },
        )

    def test_matches_model_method_for_each_date(self):
        dates = [START_DATE + datetime.timedelta(days=offset) for offset in range(-3, 20)]
        expected = expected_effort_hours(self.project, dates)
        for date in dates:
            with self.subTest(date=date):
                self.assertEqual(self.project.get_expected_effort(at_date=date), (None, expected[date]))

    def test_many_dates_cost_one_holiday_query(self):
        dates = [START_DATE + datetime.timedelta(days=offset) for offset in range(12)]
        project = KippoProject.objects.select_related("organization__default_holiday_country").get(pk=self.project.pk)
        with self.assertNumQueries(1):
            expected_effort_hours(project, dates)

    def test_precomputed_holidays_cost_no_query(self):
        project = KippoProject.objects.select_related("organization").get(pk=self.project.pk)
        with self.assertNumQueries(0):
            expected = expected_effort_hours(project, [TARGET_DATE], holidays={HOLIDAY})
        self.assertEqual(expected[TARGET_DATE], 72)

    def test_no_budget_returns_none(self):
        self.project.allocated_staff_days = None
        self.project.save()
        self.assertEqual(expected_effort_hours(self.project, [START_DATE]), {START_DATE: None})

    def test_public_holidays_by_country_ignores_missing_country(self):
        with self.assertNumQueries(0):
            self.assertEqual(public_holidays_by_country([None]), {})
        self.assertEqual(public_holidays_by_country([self.country.id, None]), {self.country.id: {HOLIDAY}})


class EffortLevelTestCase(ProgressServiceTestCaseBase):
    def _status(self, current_effort_hours: int | None, expected_hours: int | None = 100) -> ProjectProgressStatus:
        return ProjectProgressStatus(
            project=self.project,
            date=START_DATE,
            current_effort_hours=current_effort_hours,
            expected_effort_hours=expected_hours,
            expected_effort_days=None,
            allocated_effort_hours=200,
        )

    def test_levels(self):
        threshold = settings.PROJECT_STATUS_REPORT_EXCEEDING_THRESHOLD
        cases = (
            (None, EFFORT_LEVEL_NEUTRAL),  # no effort logged: nothing to compare
            (90, EFFORT_LEVEL_SUCCESS),
            (100, EFFORT_LEVEL_SUCCESS),  # exactly as expected
            (101, EFFORT_LEVEL_WARNING),
            (100 + threshold, EFFORT_LEVEL_WARNING),  # the threshold itself is not exceeded
            (100 + threshold + 1, EFFORT_LEVEL_DANGER),
        )
        for current_effort_hours, expected_level in cases:
            with self.subTest(current_effort_hours=current_effort_hours):
                self.assertEqual(effort_level(self._status(current_effort_hours)), expected_level)

    def test_meter_is_none_without_expected_effort(self):
        self.assertIsNone(effort_meter(self._status(50, expected_hours=None)))

    def test_meter_fill_is_capped_by_current_effort_when_over_budget(self):
        self.assertEqual(effort_meter(self._status(50))["fill_percentage"], 25.0)  # 50 / 200
        self.assertEqual(effort_meter(self._status(400))["fill_percentage"], 100.0)  # 400 / max(200, 400)
        self.assertEqual(effort_meter(self._status(None))["fill_percentage"], 0)


class ProjectApiProgressTestCase(ProgressServiceTestCaseBase):
    """The list and detail endpoints derive the effort fields from the same code path."""

    EFFORT_FIELDS = ("projectstatus_display", "weekly_effort_users", "survey_users")

    def setUp(self):
        super().setUp()
        self._log_effort(100)  # far over the 72h budget
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def _detail(self) -> dict:
        response = self.client.get(f"{settings.URL_PREFIX}/api/projects/{self.project.id}/")
        self.assertEqual(response.status_code, HTTPStatus.OK)
        return response.json()

    def test_projectstatus_display_has_level(self):
        projectstatus_display = self._detail()["projectstatus_display"]
        self.assertEqual(projectstatus_display["level"], EFFORT_LEVEL_DANGER)
        self.assertEqual(projectstatus_display["current_effort_hours"], 100)
        self.assertEqual(projectstatus_display["expected_effort_hours"], 72)

    def test_list_and_detail_return_the_same_effort_fields(self):
        detail = self._detail()
        response = self.client.get(f"{settings.URL_PREFIX}/api/projects/")
        self.assertEqual(response.status_code, HTTPStatus.OK)
        listed = next(project for project in response.json()["results"] if project["id"] == str(self.project.id))
        for field in self.EFFORT_FIELDS:
            with self.subTest(field=field):
                self.assertEqual(listed[field], detail[field])
        self.assertEqual(detail["weekly_effort_users"][0]["hours"], 100)
        self.assertEqual(detail["weekly_effort_users"][0]["percentage"], 100.0)


class ProjectStatusDetailsViewQueryTestCase(ProgressServiceTestCaseBase):
    """The project status page walks the project period once, however many weeks it draws."""

    def _holiday_query_count(self) -> int:
        self.user.is_staff = True
        self.user.save()
        self.client.force_login(self.user)
        session = self.client.session
        session["organization_id"] = str(self.organization.id)
        session.save()
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(reverse("project_status_details", kwargs={"project_id": self.project.id}))
        self.assertEqual(response.status_code, HTTPStatus.OK)
        return sum(1 for query in queries if "accounts_publicholiday" in query["sql"])

    def test_holiday_queries_do_not_grow_with_project_length(self):
        short_period_queries = self._holiday_query_count()
        self.project.target_date = START_DATE + datetime.timedelta(weeks=40)
        self.project.save()
        self.assertEqual(self._holiday_query_count(), short_period_queries)


class ProjectEffortSeriesTestCase(ProgressServiceTestCaseBase):
    """services.progress.project_effort_series and GET /api/projects/effort-series/ (kippo#106)."""

    def setUp(self):
        super().setUp()
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.url = f"{settings.URL_PREFIX}/api/projects/effort-series/"

    def _series(self, month_start: datetime.date, weekly_hours: dict, today: datetime.date = datetime.date(2024, 1, 10)) -> dict:
        return project_effort_series(self.project, weekly_hours, month_start, today)

    def test_series_for_the_project_month(self):
        before_month = datetime.date(2023, 12, 25)
        series = self._series(datetime.date(2024, 1, 1), {before_month: 4, START_DATE: 10, HOLIDAY: 6})
        self.assertEqual(series["project"], self.project.id)
        self.assertEqual(series["day_workhours"], self.organization.day_workhours)
        self.assertEqual(series["allocated_effort_hours"], 72)
        self.assertEqual(series["actual_hours_before_month"], 4)
        self.assertEqual(series["expected_hours_at_month_end"], 72)  # the month ends after target_date
        self.assertEqual(
            series["months"],
            [
                {"month": datetime.date(2023, 12, 1), "actual_hours": 4, "expected_hours": None},  # logged before the period
                {"month": datetime.date(2024, 1, 1), "actual_hours": 20, "expected_hours": 72},
            ],
        )

    def test_expected_hours_per_month_end_and_future_months(self):
        # Jan 1 - Feb 9: 30 weekdays - 1 holiday == 29 workdays x 8h == 232h budget
        self.project.target_date = datetime.date(2024, 2, 9)
        self.project.allocated_staff_days = 29
        series = self._series(datetime.date(2024, 3, 1), {START_DATE: 10})
        self.assertEqual(series["expected_hours_at_month_end"], 232)  # after target_date: the whole budget
        self.assertEqual(
            series["months"],
            [
                {"month": datetime.date(2024, 1, 1), "actual_hours": 10, "expected_hours": 176},  # 22 workdays in January
                {"month": datetime.date(2024, 2, 1), "actual_hours": None, "expected_hours": 232},  # after today
                {"month": datetime.date(2024, 3, 1), "actual_hours": None, "expected_hours": None},  # outside the period
            ],
        )

    def test_month_before_the_project_start_has_no_expected_hours(self):
        series = self._series(datetime.date(2023, 11, 1), {START_DATE: 10})
        self.assertIsNone(series["expected_hours_at_month_end"])
        self.assertEqual(series["actual_hours_before_month"], 0)
        self.assertEqual(
            series["months"],
            [
                {"month": datetime.date(2023, 11, 1), "actual_hours": 0, "expected_hours": None},
                {"month": datetime.date(2023, 12, 1), "actual_hours": 0, "expected_hours": None},  # gap month is listed
                {"month": datetime.date(2024, 1, 1), "actual_hours": 10, "expected_hours": 72},
            ],
        )

    def test_project_without_a_period_lists_effort_and_displayed_months(self):
        self.project.start_date = None
        self.project.target_date = None
        series = self._series(datetime.date(2024, 3, 1), {START_DATE: 10})
        self.assertIsNone(series["expected_hours_at_month_end"])
        self.assertEqual(series["actual_hours_before_month"], 10)
        self.assertEqual(
            [month["month"] for month in series["months"]], [datetime.date(2024, 1, 1), datetime.date(2024, 2, 1), datetime.date(2024, 3, 1)]
        )

    def test_months_with_an_assignment_are_listed(self):
        # Assigned before the start date and after the target date; a mid-month value snaps to its month.
        assignment_months = [datetime.date(2023, 11, 14), datetime.date(2024, 3, 1)]
        series = project_effort_series(self.project, {}, datetime.date(2024, 1, 1), datetime.date(2024, 1, 10), assignment_months=assignment_months)
        self.assertEqual(
            series["months"],
            [
                {"month": datetime.date(2023, 11, 1), "actual_hours": 0, "expected_hours": None},
                {"month": datetime.date(2023, 12, 1), "actual_hours": 0, "expected_hours": None},
                {"month": datetime.date(2024, 1, 1), "actual_hours": 0, "expected_hours": 72},
                {"month": datetime.date(2024, 2, 1), "actual_hours": None, "expected_hours": None},
                {"month": datetime.date(2024, 3, 1), "actual_hours": None, "expected_hours": None},
            ],
        )

    def test_project_with_one_period_date_lists_from_or_to_its_month(self):
        self.project.target_date = None  # open-ended: from the start month
        series = self._series(datetime.date(2024, 3, 1), {})
        self.assertEqual(
            [month["month"] for month in series["months"]], [datetime.date(2024, 1, 1), datetime.date(2024, 2, 1), datetime.date(2024, 3, 1)]
        )
        self.assertTrue(all(month["expected_hours"] is None for month in series["months"]))

        self.project.start_date, self.project.target_date = None, datetime.date(2024, 2, 9)  # no start: up to the target month
        series = self._series(datetime.date(2024, 1, 1), {})
        self.assertEqual([month["month"] for month in series["months"]], [datetime.date(2024, 1, 1), datetime.date(2024, 2, 1)])

    def test_api_lists_the_months_of_the_projects_assignments(self):
        make_participant(self.project, self.user)
        ProjectMonthlyAssignment.objects.create(
            project=self.project, user=self.user, month=datetime.date(2024, 4, 1), percentage=50, created_by=self.user, updated_by=self.user
        )
        response = self.client.get(self.url, {"month": "2024-01-01"})
        self.assertEqual(response.status_code, HTTPStatus.OK, response.content)
        row = next(row for row in response.json() if row["project"] == str(self.project.id))
        self.assertEqual([month["month"] for month in row["months"]], ["2024-01-01", "2024-02-01", "2024-03-01", "2024-04-01"])

    def test_api_returns_the_series_of_each_visible_project(self):
        self._log_effort(10)
        response = self.client.get(self.url, {"month": "2024-01-15"})  # any day of the month
        self.assertEqual(response.status_code, HTTPStatus.OK, response.content)
        rows = {row["project"]: row for row in response.json()}
        row = rows[str(self.project.id)]
        self.assertEqual(row["actual_hours_before_month"], 0)
        self.assertEqual(row["expected_hours_at_month_end"], 72)
        self.assertEqual(row["allocated_effort_hours"], 72)
        self.assertEqual(row["months"], [{"month": "2024-01-01", "actual_hours": 10, "expected_hours": 72}])

    def test_api_is_organization_scoped_and_honours_the_list_filters(self):
        other_user = KippoUser.objects.create(username="effort-series-outsider")
        self.client.force_authenticate(user=other_user)
        response = self.client.get(self.url, {"month": "2024-01-01"})
        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertEqual(response.json(), [])

        self.client.force_authenticate(user=self.user)
        response = self.client.get(self.url, {"month": "2024-01-01", "search": "no-such-project"})
        self.assertEqual(response.json(), [])

    def test_api_requires_a_valid_month(self):
        for params in ({}, {"month": "2024-01"}, {"month": "2024-02-30"}):
            with self.subTest(params=params):
                response = self.client.get(self.url, params)
                self.assertEqual(response.status_code, HTTPStatus.BAD_REQUEST)
                self.assertIn("month", response.json())

    def test_api_query_count_does_not_grow_with_projects(self):
        def count_queries() -> int:
            with CaptureQueriesContext(connection) as ctx:
                self.assertEqual(self.client.get(self.url, {"month": "2024-01-01"}).status_code, HTTPStatus.OK)
            return len(ctx.captured_queries)

        baseline = count_queries()
        for index in range(3):
            project = KippoProject.objects.create(
                name=f"effort-series-extra-{index}",
                organization=self.organization,
                columnset=self.project.columnset,
                start_date=START_DATE,
                target_date=TARGET_DATE,
                allocated_staff_days=9,
                created_by=self.user,
                updated_by=self.user,
            )
            ProjectWeeklyEffort.objects.create(
                project=project, user=self.user, week_start=START_DATE, hours=5, created_by=self.user, updated_by=self.user
            )
            make_participant(project, self.user)
            ProjectMonthlyAssignment.objects.create(
                project=project, user=self.user, month=datetime.date(2024, 1, 1), percentage=50, created_by=self.user, updated_by=self.user
            )
        self.assertEqual(count_queries(), baseline)
