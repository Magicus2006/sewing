import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("payroll", "0001_initial"), ("production", "0001_initial"), ("org", "0001_initial"), migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations = [
        migrations.CreateModel(name="HomeworkContract", fields=[
            ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
            ("mode", models.CharField(choices=[("techcard", "По техкарте"), ("custom", "Свои расценки по операциям"), ("package", "Комплекс операций")], max_length=10, verbose_name="Способ расчёта")),
            ("package_name", models.CharField(blank=True, max_length=200, verbose_name="Название комплекса")),
            ("package_rate", models.DecimalField(blank=True, decimal_places=2, max_digits=12, null=True, verbose_name="Цена комплекса за изделие, ₽")),
            ("agreed_at", models.DateField(verbose_name="Дата договорённости")), ("note", models.TextField(blank=True, verbose_name="Условия договорённости")),
            ("is_active", models.BooleanField(default=True, verbose_name="Действует")), ("created_at", models.DateTimeField(auto_now_add=True)),
            ("created_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="+", to=settings.AUTH_USER_MODEL, verbose_name="Согласовал")),
            ("item", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="homework_contracts", to="production.orderitem", verbose_name="Изделие")),
            ("order", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="homework_contracts", to="production.order", verbose_name="Заказ")),
            ("seamstress", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="homework_contracts", to="org.seamstress", verbose_name="Надомница"))]),
        migrations.CreateModel(name="HomeworkContractOperation", fields=[
            ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")), ("operation_name", models.CharField(max_length=200, verbose_name="Операция")),
            ("rate", models.DecimalField(decimal_places=2, default=0, max_digits=12, verbose_name="Цена за изделие, ₽")),
            ("contract", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="operations", to="payroll.homeworkcontract")),
            ("item_operation", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="homework_contract_rows", to="production.itemoperation"))]),
        migrations.CreateModel(name="HomeworkWork", fields=[
            ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")), ("quantity", models.PositiveIntegerField(verbose_name="Количество изделий")),
            ("amount", models.DecimalField(decimal_places=2, max_digits=12, verbose_name="Начислено, ₽")), ("work_date", models.DateField(verbose_name="Дата сдачи")),
            ("status", models.CharField(choices=[("pending","На проверке"),("accepted","Принято"),("cancelled","Отменено")], default="pending", max_length=10, verbose_name="Статус")),
            ("note", models.CharField(blank=True, max_length=300, verbose_name="Примечание")), ("confirmed_at", models.DateTimeField(blank=True, null=True)), ("created_at", models.DateTimeField(auto_now_add=True)),
            ("confirmed_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="+", to=settings.AUTH_USER_MODEL)),
            ("contract", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="work", to="payroll.homeworkcontract")),
            ("created_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="+", to=settings.AUTH_USER_MODEL))]),
        migrations.CreateModel(name="HomeworkPayment", fields=[
            ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")), ("pay_date", models.DateField(verbose_name="Дата выплаты")),
            ("amount", models.DecimalField(decimal_places=2, max_digits=12, verbose_name="Сумма, ₽")), ("method", models.CharField(choices=[("cash","Наличные"),("card","Карта")], default="cash", max_length=5, verbose_name="Способ")),
            ("comment", models.CharField(blank=True, max_length=300, verbose_name="Комментарий")), ("created_at", models.DateTimeField(auto_now_add=True)),
            ("contract", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="payments", to="payroll.homeworkcontract")),
            ("created_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="+", to=settings.AUTH_USER_MODEL)),
            ("work", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="payments", to="payroll.homeworkwork"))])
    ]
