"""Mark the system accounts kippo-ui hid by username as not assignable (kippo#102).

kippo-ui's hardcoded `EXCLUDED_USERNAMES` list is replaced by `OrganizationMembership.is_assignable`.
"""

from django.db import migrations

SYSTEM_USERNAMES = ("admin", "kiconia-api", "luca.pacioli")


def mark_unassignable(apps, schema_editor):
    OrganizationMembership = apps.get_model("accounts", "OrganizationMembership")
    OrganizationMembership.objects.filter(user__username__in=SYSTEM_USERNAMES).update(is_assignable=False)


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0026_organizationmembership_is_assignable"),
    ]

    operations = [
        migrations.RunPython(mark_unassignable, migrations.RunPython.noop),
    ]
