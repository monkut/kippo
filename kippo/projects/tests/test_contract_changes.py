import datetime
import importlib
from decimal import Decimal
from http import HTTPStatus

from commons.tests import DEFAULT_FIXTURES, setup_basic_project
from django.apps import apps
from django.conf import settings
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from projects.definitions import BILLING_TYPE_MONTHLY, PRICING_BASIS_EFFORT
from projects.models import KippoProjectBillingEntry, KippoProjectContract, ProjectWeeklyEffort

EXCEEDED = "800000"


class ContractExceededAmountApiTestCase(TestCase):
    """Effort over 契約金額 in the contract and 請求一覧 APIs (kippo#121)."""

    fixtures = DEFAULT_FIXTURES

    def setUp(self):
        created = setup_basic_project()
        self.project, self.user = created["KippoProject"], created["KippoUser"]
        self.contract = KippoProjectContract.objects.create(
            project=self.project,
            billing_type=BILLING_TYPE_MONTHLY,
            pricing_basis=PRICING_BASIS_EFFORT,
            total_amount=Decimal("100000"),
            estimated_monthly_amount=Decimal("50000"),
            start_date=datetime.date(2026, 1, 1),
            end_date=datetime.date(2026, 3, 31),
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.contract_url = f"{settings.URL_PREFIX}/api/projects/{self.project.id}/contract/"
        self.billing_url = f"{settings.URL_PREFIX}/api/billing/"

    def _log_effort(self) -> None:
        # 5 days at the default rate: 900,000
        ProjectWeeklyEffort.objects.create(
            project=self.project, user=self.user, week_start=datetime.date(2026, 1, 5), hours=40, created_by=self.user, updated_by=self.user
        )

    def test_contract(self):
        row = self.client.get(self.contract_url).json()["results"][0]
        self.assertEqual((row["effort_total_amount"], row["exceeded_amount"]), ("0", None))
        self._log_effort()
        row = self.client.get(self.contract_url).json()["results"][0]
        self.assertEqual((row["effort_total_amount"], row["exceeded_amount"]), ("900000", EXCEEDED))

    def test_values_are_read_only(self):
        response = self.client.patch(f"{self.contract_url}{self.contract.id}/", {"exceeded_amount": "1", "note": "x"}, format="json")
        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertIsNone(response.json()["exceeded_amount"])

    def test_billing_list_calculates_once_per_contract(self):
        self._log_effort()
        with CaptureQueriesContext(connection) as three_rows:
            rows = self.client.get(self.billing_url).json()["results"]
        self.assertEqual([row["contract_exceeded_amount"] for row in rows], [EXCEEDED] * 3)
        self.contract.billing_entries.filter(billing_date__month__gt=1).delete()
        with CaptureQueriesContext(connection) as one_row:
            self.client.get(self.billing_url)
        self.assertEqual(len(three_rows), len(one_row))


class MarkAdjustedEntriesMigrationTestCase(TestCase):
    fixtures = DEFAULT_FIXTURES

    def test_only_entries_that_differ_from_the_generated_ones_are_marked(self):
        contract = KippoProjectContract.objects.create(
            project=setup_basic_project()["KippoProject"],
            billing_type=BILLING_TYPE_MONTHLY,
            total_amount=Decimal("1000000"),
            start_date=datetime.date(2026, 11, 15),
            end_date=datetime.date(2027, 1, 15),
        )
        KippoProjectBillingEntry.objects.create(contract=contract, billing_date=datetime.date(2026, 12, 5), amount=1, is_manual=True)
        contract.billing_entries.filter(billing_date=datetime.date(2026, 12, 31)).update(amount=Decimal("5"))
        importlib.import_module("projects.migrations.0060_billingentry_is_adjusted").mark_adjusted_entries(apps, None)
        self.assertEqual(
            [(entry.billing_date, entry.is_adjusted) for entry in contract.billing_entries.filter(is_manual=False)],
            [(datetime.date(2026, 11, 30), False), (datetime.date(2026, 12, 31), True), (datetime.date(2027, 1, 31), False)],
        )
        self.assertFalse(contract.billing_entries.get(is_manual=True).is_adjusted)

    def test_entries_nobody_changed_are_unmarked(self):
        """0060 marks the entries of a contract changed after they were generated; 0061 keeps only changes by hand."""
        contract = KippoProjectContract.objects.create(
            project=setup_basic_project()["KippoProject"],
            billing_type=BILLING_TYPE_MONTHLY,
            total_amount=Decimal("900000"),
            start_date=datetime.date(2026, 1, 1),
            end_date=datetime.date(2026, 3, 31),
        )
        # changed before kippo#119: the entries did not follow
        KippoProjectContract.objects.filter(pk=contract.pk).update(total_amount=Decimal("600000"))
        entry = contract.billing_entries.get(billing_date=datetime.date(2026, 2, 28))
        KippoProjectBillingEntry.objects.filter(pk=entry.pk).update(
            amount=Decimal("100000"), updated_datetime=entry.created_datetime + datetime.timedelta(minutes=1)
        )
        importlib.import_module("projects.migrations.0060_billingentry_is_adjusted").mark_adjusted_entries(apps, None)
        self.assertEqual(contract.billing_entries.filter(is_adjusted=True).count(), 3)

        importlib.import_module("projects.migrations.0061_unmark_entries_not_changed_by_hand").unmark_unchanged_entries(apps, None)
        self.assertEqual([e.pk for e in contract.billing_entries.filter(is_adjusted=True)], [entry.pk])
