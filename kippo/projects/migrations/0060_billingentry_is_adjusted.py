import calendar

from django.db import migrations, models


def mark_adjusted_entries(apps, schema_editor):
    """Entries of monthly fixed contracts whose date or amount is not the generated one were changed by hand."""
    contract_model = apps.get_model("projects", "KippoProjectContract")
    for contract in contract_model.objects.filter(billing_type="monthly", pricing_basis="fixed").exclude(start_date=None).exclude(end_date=None):
        year, month, month_ends = contract.start_date.year, contract.start_date.month, []
        while (year, month) <= (contract.end_date.year, contract.end_date.month):
            month_ends.append(contract.start_date.replace(year=year, month=month, day=calendar.monthrange(year, month)[1]))
            year, month = (year + 1, 1) if month == 12 else (year, month + 1)
        if not month_ends or contract.total_amount is None:
            continue
        base = contract.total_amount // len(month_ends)
        generated = dict.fromkeys(month_ends, base)
        generated[month_ends[-1]] = contract.total_amount - base * (len(month_ends) - 1)
        for entry in contract.billing_entries.filter(is_manual=False):
            if generated.get(entry.billing_date) != entry.amount:
                entry.is_adjusted = True
                entry.save(update_fields=["is_adjusted"])


class Migration(migrations.Migration):

    dependencies = [
        ('projects', '0059_protect_user_history_on_user_delete'),
    ]

    operations = [
        migrations.AddField(
            model_name='kippoprojectbillingentry',
            name='is_adjusted',
            field=models.BooleanField(default=False, help_text='生成後に金額または請求日を手で変更したエントリ。契約期間の変更時に金額は変わらない。', verbose_name='調整済'),
        ),
        migrations.RunPython(mark_adjusted_entries, migrations.RunPython.noop),
    ]
