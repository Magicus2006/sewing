from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("payroll", "0002_homework")]

    operations = [
        migrations.AlterModelOptions(
            name="homeworkcontract",
            options={"ordering": ["-created_at"], "verbose_name": "Договорённость с надомницей", "verbose_name_plural": "Договорённости с надомницами"},
        ),
        migrations.AlterModelOptions(
            name="homeworkcontractoperation",
            options={"ordering": ["id"]},
        ),
        migrations.AlterModelOptions(
            name="homeworkpayment",
            options={"ordering": ["-pay_date", "-id"], "verbose_name": "Выплата надомнице по заказу", "verbose_name_plural": "Выплаты надомницам по заказам"},
        ),
        migrations.AlterModelOptions(
            name="homeworkwork",
            options={"ordering": ["-work_date", "-id"], "verbose_name": "Сдача работы надомницей", "verbose_name_plural": "Сдачи работ надомницами"},
        ),
    ]
