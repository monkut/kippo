"""Back-fill KippoUser.*_name_latin from first_name / last_name when those are written in Latin script (kippo#101).

first_name / last_name are left as they are: re-entering them in kanji and adding the *_kana readings is manual.
"""

import re
import unicodedata

from django.db import migrations

LETTER_RUN_PATTERN = re.compile(r"[^\W\d_]+")
NAME_FIELD_PAIRS = (("first_name", "first_name_latin"), ("last_name", "last_name_latin"))


def is_latin(value: str) -> bool:
    """True when `value` has letters and every letter is Latin (e.g. 'Kazuyoshi', 'Zoë', "O'Brien")."""
    letters = [c for c in value if c.isalpha()]
    return bool(letters) and all(unicodedata.name(c, "").startswith("LATIN") for c in letters)


def normalize_capitalization(value: str) -> str:
    """Capitalize all-lowercase / all-uppercase words ('kaiho' -> 'Kaiho'); mixed case ('McDonald') is kept."""
    return LETTER_RUN_PATTERN.sub(lambda m: m[0].capitalize() if m[0].islower() or m[0].isupper() else m[0], value.strip())


def backfill_name_latin(apps, schema_editor):
    KippoUser = apps.get_model("accounts", "KippoUser")
    for user in KippoUser.objects.all():
        updated_fields = []
        for source_field, latin_field in NAME_FIELD_PAIRS:
            source_value = getattr(user, source_field)
            if getattr(user, latin_field) or not is_latin(source_value):
                continue
            setattr(user, latin_field, normalize_capitalization(source_value))
            updated_fields.append(latin_field)
        if updated_fields:
            user.save(update_fields=updated_fields)


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0024_kippouser_name_kana_latin"),
    ]

    operations = [
        migrations.RunPython(backfill_name_latin, migrations.RunPython.noop),
    ]
