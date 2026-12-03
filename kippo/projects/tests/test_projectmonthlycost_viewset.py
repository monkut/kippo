"""Tests for GET /api/monthly-costs/ ordering.

One project month has one row per service. The list is paged, so rows with the same project and month
need a fixed order, otherwise a row can repeat on, or be missing from, the next page.
"""

import datetime
from http import HTTPStatus

from accounts.models import KippoOrganization, KippoUser
from commons.tests import DEFAULT_FIXTURES, setup_basic_project
from django.conf import settings
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from projects.definitions import ValidCurrencies, ValidServices
from projects.models import KippoProject, ProjectMonthlyCost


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


class ProjectMonthlyCostSummaryTestCase(TestCase):
    """GET /api/monthly-costs/summary/: one row per project, month and currency (kippo#91)."""

    fixtures = DEFAULT_FIXTURES

    def setUp(self):
        created = setup_basic_project()
        self.project = created["KippoProject"]
        github_manager = KippoUser.objects.get(username="github-manager")
        other_org = KippoOrganization.objects.create(
            name="cost-other-org",
            github_organization_name="costotherorg",
            created_by=github_manager,
            updated_by=github_manager,
        )
        self.other_project = KippoProject.objects.create(
            name="cost-other-project",
            organization=other_org,
            columnset=self.project.columnset,
            created_by=github_manager,
            updated_by=github_manager,
        )
        self.client = APIClient()
        self.client.force_authenticate(user=created["KippoUser"])
        self.url = f"{settings.URL_PREFIX}/api/monthly-costs/summary/"

        november = datetime.date(2026, 11, 1)
        december = datetime.date(2026, 12, 1)
        create = ProjectMonthlyCost.objects.create
        create(project=self.project, month=november, service=ValidServices.AWS.value, cost=10.5, itemized_cost={"ec2": 10.5})
        create(project=self.project, month=november, service=ValidServices.GCP.value, cost=4.5)
        create(project=self.project, month=november, service=ValidServices.OTHER.value, cost=1000, currency=ValidCurrencies.JPY.value)
        create(project=self.project, month=december, service=ValidServices.AWS.value, cost=7.0)
        create(project=self.project, month=None, service=ValidServices.AZURE.value, cost=99.0)
        create(project=self.other_project, month=november, service=ValidServices.AWS.value, cost=1.0)

    def test_sums_services_per_project_month_and_currency(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, HTTPStatus.OK)
        project_id = str(self.project.id)
        self.assertEqual(
            response.json(),
            [
                {"project": project_id, "month": "2026-11-01", "currency": "JPY", "total": 1000.0},
                {"project": project_id, "month": "2026-11-01", "currency": "USD", "total": 15.0},
                {"project": project_id, "month": "2026-12-01", "currency": "USD", "total": 7.0},
            ],
        )

    def test_month_filters_apply(self):
        response = self.client.get(self.url, {"month_gte": "2026-12-01"})
        self.assertEqual([row["month"] for row in response.json()], ["2026-12-01"])

    def test_other_organization_rows_are_left_out_for_a_member(self):
        projects = {row["project"] for row in self.client.get(self.url).json()}
        self.assertEqual(projects, {str(self.project.id)})

    def test_superuser_sees_every_organization(self):
        superuser = KippoUser.objects.create(username="cost-super", is_superuser=True, is_staff=True)
        client = APIClient()
        client.force_authenticate(user=superuser)
        projects = {row["project"] for row in client.get(self.url).json()}
        self.assertEqual(projects, {str(self.project.id), str(self.other_project.id)})

    def test_requires_authentication(self):
        self.assertEqual(APIClient().get(self.url).status_code, HTTPStatus.UNAUTHORIZED)
