"""Tests for /api/public-holidays/: reading a country's holidays and creating them (superusers)."""

import datetime
from http import HTTPStatus

from commons.tests import DEFAULT_FIXTURES, setup_basic_project
from django.conf import settings
from django.test import TestCase
from rest_framework.response import Response
from rest_framework.test import APIClient

from accounts.models import Country, KippoUser, PublicHoliday

NEW_YEARS_DAY = {"country": "JPN", "name": "New Year's Day", "day": "2027-01-01"}


class PublicHolidayApiTestCase(TestCase):
    fixtures = DEFAULT_FIXTURES

    def setUp(self):
        self.user = setup_basic_project()["KippoUser"]
        self.japan, _ = Country.objects.get_or_create(
            alpha_3="JPN", defaults={"name": "Japan", "alpha_2": "JP", "country_code": "392", "region": "Asia"}
        )
        self.vietnam, _ = Country.objects.get_or_create(
            alpha_3="VNM", defaults={"name": "Vietnam", "alpha_2": "VN", "country_code": "704", "region": "Asia"}
        )
        PublicHoliday.objects.all().delete()
        self.superuser = KippoUser.objects.create(username="holiday-superuser", is_superuser=True, is_staff=True)
        self.client = APIClient()
        self.url = f"{settings.URL_PREFIX}/api/public-holidays/"

    def _days(self, response: Response) -> list[str]:
        return [row["day"] for row in response.json()["results"]]

    def test_superuser_creates_a_holiday(self):
        self.client.force_authenticate(user=self.superuser)
        response = self.client.post(self.url, NEW_YEARS_DAY, format="json")
        self.assertEqual(response.status_code, HTTPStatus.CREATED, response.content)
        self.assertEqual(response.json()["country_name"], self.japan.name)
        holiday = PublicHoliday.objects.get()
        self.assertEqual((holiday.country, holiday.name, holiday.day), (self.japan, "New Year's Day", datetime.date(2027, 1, 1)))

    def test_one_holiday_per_country_and_day(self):
        self.client.force_authenticate(user=self.superuser)
        self.assertEqual(self.client.post(self.url, NEW_YEARS_DAY, format="json").status_code, HTTPStatus.CREATED)
        response = self.client.post(self.url, {**NEW_YEARS_DAY, "name": "entered twice"}, format="json")
        self.assertEqual(response.status_code, HTTPStatus.BAD_REQUEST)
        self.assertIn("day", response.json())
        # the same day in another country is a different holiday
        self.assertEqual(self.client.post(self.url, {**NEW_YEARS_DAY, "country": "vnm"}, format="json").status_code, HTTPStatus.CREATED)
        self.assertEqual(PublicHoliday.objects.count(), 2)

    def test_create_validates_the_country_and_day(self):
        self.client.force_authenticate(user=self.superuser)
        for payload, field in (({**NEW_YEARS_DAY, "country": "XXX"}, "country"), ({**NEW_YEARS_DAY, "day": "2027-02-30"}, "day")):
            with self.subTest(payload=payload):
                response = self.client.post(self.url, payload, format="json")
                self.assertEqual(response.status_code, HTTPStatus.BAD_REQUEST)
                self.assertIn(field, response.json())
        self.assertFalse(PublicHoliday.objects.exists())

    def test_user_without_a_country_gets_the_organizations_default(self):
        """kippo#126"""
        PublicHoliday.objects.create(country=self.japan, name="New Year's Day", day=datetime.date(2027, 1, 1))
        PublicHoliday.objects.create(country=self.vietnam, name="Tet", day=datetime.date(2027, 2, 6))
        self.user.holiday_country = None
        self.user.save()
        organization = self.user.organizations[0]
        self.client.force_authenticate(user=self.user)
        organization.default_holiday_country = None
        organization.save()
        self.assertEqual(self._days(self.client.get(self.url)), [])
        organization.default_holiday_country = self.japan
        organization.save()
        self.assertEqual(self._days(self.client.get(self.url)), ["2027-01-01"])
        self.user.holiday_country = self.vietnam
        self.user.save()
        self.assertEqual(self._days(self.client.get(self.url)), ["2027-02-06"])

    def test_only_superusers_create(self):
        self.assertEqual(self.client.post(self.url, NEW_YEARS_DAY, format="json").status_code, HTTPStatus.UNAUTHORIZED)
        staff = KippoUser.objects.create(username="holiday-staff", is_staff=True)
        for user in (self.user, staff):
            with self.subTest(user=user.username):
                self.client.force_authenticate(user=user)
                self.assertEqual(self.client.post(self.url, NEW_YEARS_DAY, format="json").status_code, HTTPStatus.FORBIDDEN)
        self.assertFalse(PublicHoliday.objects.exists())

    def test_holidays_are_not_changed_or_deleted_through_the_api(self):
        holiday = PublicHoliday.objects.create(country=self.japan, name="New Year's Day", day=datetime.date(2027, 1, 1))
        self.client.force_authenticate(user=self.superuser)
        for method in (self.client.put, self.client.patch, self.client.delete):
            self.assertEqual(method(f"{self.url}{holiday.id}/", NEW_YEARS_DAY, format="json").status_code, HTTPStatus.METHOD_NOT_ALLOWED)

    def test_list_is_the_users_holiday_country_unless_a_superuser_names_one(self):
        PublicHoliday.objects.create(country=self.japan, name="New Year's Day", day=datetime.date(2027, 1, 1))
        PublicHoliday.objects.create(country=self.vietnam, name="National Day", day=datetime.date(2027, 9, 2))

        self.user.holiday_country = self.japan
        self.user.save()
        self.client.force_authenticate(user=self.user)
        self.assertEqual(self._days(self.client.get(self.url)), ["2027-01-01"])
        self.assertEqual(self._days(self.client.get(self.url, {"country": "VNM"})), ["2027-01-01"])  # ignored for a non-superuser

        self.client.force_authenticate(user=self.superuser)  # no holiday_country
        self.assertEqual(self._days(self.client.get(self.url)), [])
        self.assertEqual(self._days(self.client.get(self.url, {"country": "VNM"})), ["2027-09-02"])
        self.assertEqual(self._days(self.client.get(self.url, {"country": "jpn", "day_gte": "2027-01-01", "day_lte": "2027-12-31"})), ["2027-01-01"])
