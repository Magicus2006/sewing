import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("payroll", "0003_alter_homeworkcontract_options_and_more"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="HomeworkRateChange",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("operation_name", models.CharField(max_length=200, verbose_name="Операция / комплекс")),
                ("old_rate", models.DecimalField(decimal_places=2, max_digits=12, verbose_name="Старая цена, ₽")),
                ("new_rate", models.DecimalField(decimal_places=2, max_digits=12, verbose_name="Новая цена, ₽")),
                ("changed_at", models.DateTimeField(auto_now_add=True)),
                ("changed_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="+", to=settings.AUTH_USER_MODEL)),
                ("contract", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="rate_changes", to="payroll.homeworkcontract")),
                ("operation", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="rate_changes", to="payroll.homeworkcontractoperation")),
            ],
            options={"ordering": ["-changed_at", "-id"], "verbose_name": "Изменение расценки надомницы", "verbose_name_plural": "История расценок надомниц"},
        ),
    ]
