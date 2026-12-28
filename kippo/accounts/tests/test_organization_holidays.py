"""OrganizationHoliday (会社休日, kippo#107): the API, and the organization's holidays counted like public holidays."""

import datetime
from http import HTTPStatus
from unittest import mock

from commons.context_processors import global_view_additional_context
from commons.tests import DEFAULT_FIXTURES, setup_basic_project
from django.conf import settings
from django.test import RequestFactory, TestCase
from projects.services.progress import expected_effort_hours, holidays_by_organization
from rest_framework.test import APIClient

from accounts.functions import get_allholiday_weekstarts
from accounts.models import (
    Country,
    KippoOrganization,
    KippoUser,
    OrganizationHoliday,
    OrganizationMembership,
    PersonalHoliday,
    PublicHoliday,
    organization_holiday_dates,
)

WINTER_BREAK_WEEK = datetime.date(2026, 12, 28)  # Monday
WINTER_BREAK_WEEKDAYS = [WINTER_BREAK_WEEK + datetime.timedelta(days=offset) for offset in range(5)]  # 12/28 - 1/1


class OrganizationHolidayTestCaseBase(TestCase):
    fixtures = DEFAULT_FIXTURES

    def setUp(self):
        created = setup_basic_project()
        self.organization = created["KippoOrganization"]
        self.project = created["KippoProject"]
        self.user = created["KippoUser"]
        self.membership = OrganizationMembership.objects.get(user=self.user, organization=self.organization)
        self.other_organization = KippoOrganization.objects.create(
            name="other-org", github_organization_name="other-org", day_workhours=8, created_by=self.user, updated_by=self.user
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def _add_holidays(self, days: list[datetime.date], organization: KippoOrganization | None = None) -> None:
        for day in days:
            OrganizationHoliday.objects.create(
                organization=organization or self.organization, name="冬休み", day=day, created_by=self.user, updated_by=self.user
            )


class OrganizationHolidayApiTestCase(OrganizationHolidayTestCaseBase):
    url = f"{settings.URL_PREFIX}/api/organization-holidays/"

    def _payload(self, day: str = "2026-12-28", organization: KippoOrganization | None = None) -> dict:
        return {"organization": str((organization or self.organization).id), "name": "冬休み", "day": day}

    def test_list__only_the_users_organizations(self):
        self._add_holidays([WINTER_BREAK_WEEK])
        self._add_holidays([WINTER_BREAK_WEEK], organization=self.other_organization)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, HTTPStatus.OK)
        rows = response.json()["results"]
        self.assertEqual([(row["organization_name"], row["day"]) for row in rows], [(self.organization.name, "2026-12-28")])

    def test_list__day_filters(self):
        self._add_holidays(WINTER_BREAK_WEEKDAYS)
        response = self.client.get(self.url, {"day_gte": "2026-12-29", "day_lte": "2026-12-30"})
        self.assertEqual([row["day"] for row in response.json()["results"]], ["2026-12-30", "2026-12-29"])

    def test_create__organization_admin(self):
        self.membership.is_admin = True
        self.membership.save()
        response = self.client.post(self.url, self._payload(), format="json")
        self.assertEqual(response.status_code, HTTPStatus.CREATED, response.content)
        holiday = OrganizationHoliday.objects.get()
        self.assertEqual((holiday.organization, holiday.day, holiday.created_by), (self.organization, WINTER_BREAK_WEEK, self.user))

    def test_create__member_who_is_not_admin_is_refused(self):
        response = self.client.post(self.url, self._payload(), format="json")
        self.assertEqual(response.status_code, HTTPStatus.BAD_REQUEST)
        self.assertIn("organization", response.json())
        self.assertFalse(OrganizationHoliday.objects.exists())

    def test_create__superuser_for_any_organization(self):
        superuser = KippoUser.objects.create(username="holiday-superuser", is_superuser=True, is_staff=True)
        self.client.force_authenticate(user=superuser)
        response = self.client.post(self.url, self._payload(organization=self.other_organization), format="json")
        self.assertEqual(response.status_code, HTTPStatus.CREATED, response.content)

    def test_create__one_holiday_per_organization_and_day(self):
        self.membership.is_admin = True
        self.membership.save()
        self.assertEqual(self.client.post(self.url, self._payload(), format="json").status_code, HTTPStatus.CREATED)
        response = self.client.post(self.url, self._payload(), format="json")
        self.assertEqual(response.status_code, HTTPStatus.BAD_REQUEST)
        self.assertEqual(OrganizationHoliday.objects.count(), 1)


class OrganizationHolidayAppliedTestCase(OrganizationHolidayTestCaseBase):
    def test_organization_holiday_dates__per_organization_and_window(self):
        self._add_holidays(WINTER_BREAK_WEEKDAYS)
        self._add_holidays([WINTER_BREAK_WEEK], organization=self.other_organization)
        dates = organization_holiday_dates([self.organization.id], day_gte=datetime.date(2026, 12, 30))
        self.assertEqual(dates[self.organization.id], set(WINTER_BREAK_WEEKDAYS[2:]))
        self.assertEqual(dates[self.other_organization.id], set())

    def test_close_reminder__week_of_organization_holidays_is_not_missing(self):
        self._add_holidays(WINTER_BREAK_WEEKDAYS)
        next_week = WINTER_BREAK_WEEK + datetime.timedelta(days=7)
        result = get_allholiday_weekstarts([self.membership], [WINTER_BREAK_WEEK, next_week])
        self.assertEqual(result[self.user.id], {WINTER_BREAK_WEEK})

    def test_close_reminder__other_organizations_holidays_do_not_apply(self):
        self._add_holidays(WINTER_BREAK_WEEKDAYS, organization=self.other_organization)
        self.assertEqual(get_allholiday_weekstarts([self.membership], [WINTER_BREAK_WEEK]), {})

    def test_members_available_work_days(self):
        self._add_holidays(WINTER_BREAK_WEEKDAYS[:4])  # 12/28 - 12/31
        url = f"{settings.URL_PREFIX}/api/organizations/{self.organization.id}/members/?month=2026-12-01"
        member = next(m for m in self.client.get(url).json()["members"] if m["username"] == self.user.username)
        self.assertEqual(member["available_work_days"], 23 - 4)  # December 2026: 23 weekdays

    def test_weekly_effort_expected_hours(self):
        self._add_holidays(WINTER_BREAK_WEEKDAYS[:2])
        response = self.client.get("/api/weekly-effort/expected-hours/", {"week_start": WINTER_BREAK_WEEK.isoformat()})
        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertEqual(response.json()["expected_hours"], self.membership.committed_days * 8 - 2 * 8)

    def _set_workdays(self, *workdays: str) -> None:
        for weekday in ("monday", "tuesday", "wednesday", "thursday", "friday"):
            setattr(self.membership, weekday, weekday in workdays)
        self.membership.save()

    def _expected_hours(self) -> list[float]:
        """Expected hours of the winter break week: from the API and from the admin header."""
        response = self.client.get("/api/weekly-effort/expected-hours/", {"week_start": WINTER_BREAK_WEEK.isoformat()})
        request = RequestFactory().get("/")
        request.user = self.user
        with mock.patch("projects.functions.previous_week_startdate", return_value=WINTER_BREAK_WEEK):
            context = global_view_additional_context(request)
        return [response.json()["expected_hours"], context["USER_WEEKLYEFFORT_HOURS_EXPECTED"]]

    def test_expected_hours__holidays_count_only_on_workdays(self):
        self._set_workdays("tuesday", "wednesday", "thursday")
        country = Country.objects.create(name="Testland", alpha_2="TL", alpha_3="TLD", country_code="999", region="test")
        self.user.holiday_country = country
        self.user.save()
        self._add_holidays(WINTER_BREAK_WEEKDAYS[:2])  # Monday (no workday) and Tuesday
        self.assertEqual(self._expected_hours(), [2 * 8, 2 * 8])
        PublicHoliday.objects.create(country=country, name="Friday", day=WINTER_BREAK_WEEKDAYS[4])  # no workday
        self.assertEqual(self._expected_hours(), [2 * 8, 2 * 8])
        PublicHoliday.objects.create(country=country, name="Wednesday", day=WINTER_BREAK_WEEKDAYS[2])
        self.assertEqual(self._expected_hours(), [8, 8])

    def test_expected_hours__leave_on_a_holiday_outside_the_workdays_is_not_deducted(self):
        self._set_workdays("tuesday", "wednesday", "thursday")
        self._add_holidays(WINTER_BREAK_WEEKDAYS[:1])  # Monday
        PersonalHoliday.objects.create(user=self.user, day=WINTER_BREAK_WEEKDAYS[0], duration=2)  # Monday and Tuesday
        self.assertEqual(self._expected_hours(), [2 * 8, 2 * 8])

    def test_project_expected_effort(self):
        # 2026-12-21 (Mon) - 2027-01-01 (Fri): 10 weekdays, 5 of them holidays -> 5 workdays
        self.project.start_date = datetime.date(2026, 12, 21)
        self.project.target_date = datetime.date(2027, 1, 1)
        self.project.allocated_staff_days = 10
        self.project.save()
        self._add_holidays(WINTER_BREAK_WEEKDAYS)
        at_date = datetime.date(2026, 12, 25)
        holidays = holidays_by_organization([self.project.organization])[self.organization.id]
        self.assertEqual(holidays, set(WINTER_BREAK_WEEKDAYS))
        # every workday is in the first week: the whole budget is expected by its Friday (half without the holidays)
        budget = self.project.allocated_effort_hours
        self.assertEqual(expected_effort_hours(self.project, [at_date])[at_date], budget)
        self.assertEqual(expected_effort_hours(self.project, [at_date], holidays)[at_date], budget)
        OrganizationHoliday.objects.all().delete()
        self.assertEqual(expected_effort_hours(self.project, [at_date])[at_date], budget / 2)
