"""Add Japan's public holidays for 2027 and 2028 (kippo#106: 予定工数 and 稼働可能日数 count workdays).

2027 follows the Cabinet Office list (https://www8.cao.go.jp/chosei/shukujitsu/syukujitsu.csv).
2028 is not published yet: its dates follow the Public Holiday Law, with the equinoxes
(03-20, 09-22) from the astronomical forecast. Check them when the 2028 list is published
(February 2027). A day that already has a Japan holiday is left as it is.
"""

import datetime

from django.db import migrations

JAPAN_ALPHA_3 = "JPN"
JAPAN_PUBLIC_HOLIDAYS = (
    ("2027-01-01", "New Year's Day"),
    ("2027-01-11", "Coming of Age Day"),
    ("2027-02-11", "National Foundation Day"),
    ("2027-02-23", "Emperor's Birthday"),
    ("2027-03-21", "Vernal Equinox Day"),
    ("2027-03-22", "Vernal Equinox Day (observed)"),
    ("2027-04-29", "Shōwa Day"),
    ("2027-05-03", "Constitution Memorial Day"),
    ("2027-05-04", "Greenery Day"),
    ("2027-05-05", "Children's Day"),
    ("2027-07-19", "Marine Day"),
    ("2027-08-11", "Mountain Day"),
    ("2027-09-20", "Respect for the Aged Day"),
    ("2027-09-23", "Autumnal Equinox Day"),
    ("2027-10-11", "Sports Day"),
    ("2027-11-03", "Culture Day"),
    ("2027-11-23", "Labor Thanksgiving Day"),
    ("2028-01-01", "New Year's Day"),
    ("2028-01-10", "Coming of Age Day"),
    ("2028-02-11", "National Foundation Day"),
    ("2028-02-23", "Emperor's Birthday"),
    ("2028-03-20", "Vernal Equinox Day"),
    ("2028-04-29", "Shōwa Day"),
    ("2028-05-03", "Constitution Memorial Day"),
    ("2028-05-04", "Greenery Day"),
    ("2028-05-05", "Children's Day"),
    ("2028-07-17", "Marine Day"),
    ("2028-08-11", "Mountain Day"),
    ("2028-09-18", "Respect for the Aged Day"),
    ("2028-09-22", "Autumnal Equinox Day"),
    ("2028-10-09", "Sports Day"),
    ("2028-11-03", "Culture Day"),
    ("2028-11-23", "Labor Thanksgiving Day"),
)


def add_japan_public_holidays(apps, schema_editor):
    Country = apps.get_model("accounts", "Country")
    PublicHoliday = apps.get_model("accounts", "PublicHoliday")
    japan = Country.objects.filter(alpha_3=JAPAN_ALPHA_3).first()
    if japan is None:  # countries not loaded (loadcountries): nothing to attach the holidays to
        return
    holidays = {datetime.date.fromisoformat(day): name for day, name in JAPAN_PUBLIC_HOLIDAYS}
    existing_days = set(PublicHoliday.objects.filter(country=japan, day__in=holidays).values_list("day", flat=True))
    PublicHoliday.objects.bulk_create(PublicHoliday(country=japan, name=name, day=day) for day, name in holidays.items() if day not in existing_days)


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0026_organizationmembership_is_assignable"),
    ]

    operations = [
        migrations.RunPython(add_japan_public_holidays, migrations.RunPython.noop),
    ]
