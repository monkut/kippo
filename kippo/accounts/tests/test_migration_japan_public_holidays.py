import datetime
import importlib

from django.apps import apps
from django.test import TestCase

from accounts.models import Country, PublicHoliday

holidays_migration = importlib.import_module("accounts.migrations.0027_japan_public_holidays_2027_2028")
HOLIDAY_COUNT = 33  # 17 in 2027 (with the observed Vernal Equinox Day), 16 in 2028


class JapanPublicHolidays20272028MigrationTestCase(TestCase):
    def setUp(self):
        PublicHoliday.objects.all().delete()
        self.japan, _ = Country.objects.get_or_create(
            alpha_3="JPN", defaults={"name": "Japan", "alpha_2": "JP", "country_code": "392", "region": "Asia"}
        )

    def _japan_days(self) -> set[datetime.date]:
        return set(PublicHoliday.objects.filter(country=self.japan).values_list("day", flat=True))

    def test_adds_the_holidays_once(self):
        holidays_migration.add_japan_public_holidays(apps, None)
        days = self._japan_days()
        self.assertEqual(len(days), HOLIDAY_COUNT)
        self.assertEqual({day.year for day in days}, {2027, 2028})
        self.assertIn(datetime.date(2027, 3, 22), days)  # 2027-03-21 is a Sunday: observed on Monday
        self.assertIn(datetime.date(2028, 9, 22), days)

        holidays_migration.add_japan_public_holidays(apps, None)  # running again adds nothing
        self.assertEqual(PublicHoliday.objects.filter(country=self.japan).count(), HOLIDAY_COUNT)

    def test_keeps_a_holiday_already_entered_for_the_day(self):
        PublicHoliday.objects.create(country=self.japan, name="entered by hand", day=datetime.date(2027, 1, 1))
        holidays_migration.add_japan_public_holidays(apps, None)
        self.assertEqual(PublicHoliday.objects.get(country=self.japan, day=datetime.date(2027, 1, 1)).name, "entered by hand")
        self.assertEqual(PublicHoliday.objects.filter(country=self.japan).count(), HOLIDAY_COUNT)

    def test_does_nothing_without_the_country(self):
        Country.objects.filter(alpha_3="JPN").delete()
        holidays_migration.add_japan_public_holidays(apps, None)
        self.assertFalse(PublicHoliday.objects.exists())
