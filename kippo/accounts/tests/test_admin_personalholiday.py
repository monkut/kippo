from commons.tests import IsStaffModelAdminTestCaseBase
from django.contrib.admin.helpers import ACTION_CHECKBOX_NAME
from django.urls import reverse
from django.utils import timezone

from accounts.models import OrganizationMembership, PersonalHoliday


class PersonalHolidayAdminOwnershipTestCase(IsStaffModelAdminTestCaseBase):
    """Non-superuser staff change and delete only their own personal holidays (security audit finding #15)."""

    def setUp(self):
        super().setUp()
        # a colleague in the same organization as staffuser_with_org
        OrganizationMembership.objects.create(
            user=self.otherstaffuser_with_org,
            organization=self.organization,
            created_by=self.github_manager,
            updated_by=self.github_manager,
        )
        self.colleague_holiday = PersonalHoliday.objects.get(user=self.otherstaffuser_with_org)
        self.own_holiday = PersonalHoliday.objects.get(user=self.staffuser_with_org)
        self.client.force_login(self.staffuser_with_org)

    def test_colleague_holiday_is_still_listed(self):
        response = self.client.get(reverse("admin:accounts_personalholiday_changelist"))
        self.assertEqual(response.status_code, 200)
        self.assertIn(self.colleague_holiday, response.context["cl"].queryset)

    def test_cannot_change_colleague_holiday(self):
        url = reverse("admin:accounts_personalholiday_change", args=[self.colleague_holiday.pk])
        new_day = self.colleague_holiday.day + timezone.timedelta(days=1)
        response = self.client.post(url, {"user": str(self.staffuser_with_org.pk), "day": new_day.isoformat(), "duration": 1})
        self.assertEqual(response.status_code, 403)
        self.colleague_holiday.refresh_from_db()
        self.assertEqual(self.colleague_holiday.user, self.otherstaffuser_with_org)

    def test_cannot_delete_colleague_holiday(self):
        url = reverse("admin:accounts_personalholiday_delete", args=[self.colleague_holiday.pk])
        response = self.client.post(url, {"post": "yes"})
        self.assertEqual(response.status_code, 403)
        self.assertTrue(PersonalHoliday.objects.filter(pk=self.colleague_holiday.pk).exists())

    def test_cannot_bulk_delete_colleague_holiday(self):
        response = self.client.post(
            reverse("admin:accounts_personalholiday_changelist"),
            {"action": "delete_selected", ACTION_CHECKBOX_NAME: [str(self.colleague_holiday.pk)], "post": "yes"},
        )
        self.assertEqual(response.status_code, 403)
        self.assertTrue(PersonalHoliday.objects.filter(pk=self.colleague_holiday.pk).exists())

    def test_can_delete_own_holiday(self):
        url = reverse("admin:accounts_personalholiday_delete", args=[self.own_holiday.pk])
        response = self.client.post(url, {"post": "yes"})
        self.assertEqual(response.status_code, 302)
        self.assertFalse(PersonalHoliday.objects.filter(pk=self.own_holiday.pk).exists())

    def test_superuser_can_delete_any_holiday(self):
        self.client.force_login(self.superuser_no_org)
        url = reverse("admin:accounts_personalholiday_delete", args=[self.colleague_holiday.pk])
        response = self.client.post(url, {"post": "yes"})
        self.assertEqual(response.status_code, 302)
        self.assertFalse(PersonalHoliday.objects.filter(pk=self.colleague_holiday.pk).exists())
