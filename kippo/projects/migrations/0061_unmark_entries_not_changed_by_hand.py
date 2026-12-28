from datetime import timedelta

from django.db import migrations
from django.db.models import F


def unmark_unchanged_entries(apps, schema_editor):
    """0060 also marked entries nobody changed: their contract was changed after they were generated.

    Entries are generated with updated_datetime set to the time of creation. Saving one later changes it.
    """
    entry_model = apps.get_model("projects", "KippoProjectBillingEntry")
    entry_model.objects.filter(is_adjusted=True, updated_datetime__lt=F("created_datetime") + timedelta(seconds=1)).update(is_adjusted=False)


class Migration(migrations.Migration):

    dependencies = [
        ('projects', '0060_billingentry_is_adjusted'),
    ]

    operations = [
        migrations.RunPython(unmark_unchanged_entries, migrations.RunPython.noop),
    ]
