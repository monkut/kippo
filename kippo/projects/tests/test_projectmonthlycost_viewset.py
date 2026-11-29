"""Tests for GET /api/monthly-costs/ ordering.

One project month has one row per service. The list is paged, so rows with the same project and month
need a fixed order, otherwise a row can repeat on, or be missing from, the next page.
"""

import datetime
from http import HTTPStatus

from commons.tests import DEFAULT_FIXTURES, setup_basic_project
from django.conf import settings
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from projects.definitions import ValidServices
from projects.models import ProjectMonthlyCost


class ProjectMonthlyCostOrderingTestCase(TestCase):
    fixtures = DEFAULT_FIXTURES

    def setUp(self):
        created = setup_basic_project()
        self.project = created["KippoProject"]
        self.client = APIClient()
        self.client.force_authenticate(user=created["KippoUser"])
        self.url = f"{settings.URL_PREFIX}/api/monthly-costs/"

        # same project and month; created in the reverse of the primary-key order
        month = datetime.date(2026, 11, 1)
        newest = timezone.now()
        self.expected_ids = []
        for age_days, service in enumerate(ValidServices.values()):
            cost = ProjectMonthlyCost.objects.create(project=self.project, month=month, service=service, cost=1.0)
            ProjectMonthlyCost.objects.filter(id=cost.id).update(created_datetime=newest - datetime.timedelta(days=age_days))
            self.expected_ids.insert(0, cost.id)

    def test_rows_of_one_project_month_are_ordered_by_created_datetime(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertEqual([row["id"] for row in response.json()["results"]], self.expected_ids)

    def test_every_row_appears_once_across_pages(self):
        paged_ids = []
        for page in range(1, len(self.expected_ids) + 1):
            response = self.client.get(self.url, {"page_size": 1, "page": page})
            self.assertEqual(response.status_code, HTTPStatus.OK)
            paged_ids.extend(row["id"] for row in response.json()["results"])
        self.assertEqual(paged_ids, self.expected_ids)

    def test_newer_month_comes_first(self):
        december = ProjectMonthlyCost.objects.create(
            project=self.project, month=datetime.date(2026, 12, 1), service=ValidServices.AWS.value, cost=1.0
        )
        response = self.client.get(self.url)
        self.assertEqual([row["id"] for row in response.json()["results"]], [december.id, *self.expected_ids])
