from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db import transaction

from accounts.models import Role, User
from org.models import Brigade, Seamstress, SeamstressBrigade, Workshop
from production.models import Client, Order, ProductTemplate, TemplateOperation
from production.services import add_item_from_template

PASSWORD = "demo1234"

# Демонстрационная техкарта. Названия условные: настоящие операции блузки 70937 подгружаются
# при импорте таблицы на последнем этапе. Время изделия: 3173 сек (52:53), как в контрольном примере.
DEMO_OPS = [
    ("Операция 1", 270, 10),
    ("Операция 2", 2210, 13),
    ("Операция 3", 600, 5),
    ("Операция 4", 1800, 6),
    ("Операция 5", 2556, 1),
]


class Command(BaseCommand):
    help = "Создаёт демонстрационные данные: цеха, бригады, пользователей, техкарту и заказ."

    @transaction.atomic
    def handle(self, *args, **options):
        w1, _ = Workshop.objects.get_or_create(name="Цех 1")
        w2, _ = Workshop.objects.get_or_create(name="Цех 2")
        b1, _ = Brigade.objects.get_or_create(workshop=w1, name="Бригада А")
        b2, _ = Brigade.objects.get_or_create(workshop=w1, name="Бригада Б")
        b3, _ = Brigade.objects.get_or_create(workshop=w2, name="Бригада В")

        anna, _ = Seamstress.objects.get_or_create(full_name="Анна Иванова")
        olga, _ = Seamstress.objects.get_or_create(full_name="Ольга Петрова")
        for s, b in [(anna, b1), (anna, b3), (olga, b2)]:
            SeamstressBrigade.objects.get_or_create(seamstress=s, brigade=b)

        def user(phone, name, role, **extra):
            u = User.objects.filter(phone=phone).first()
            if not u:
                u = User.objects.create_user(phone, PASSWORD, full_name=name, role=role, **extra)
            return u

        user("70000000001", "Администратор", Role.ADMIN)
        user("70000000002", "Начальник цеха 1", Role.CHIEF, workshop=w1)
        user("70000000003", "Мастер бригады А", Role.MASTER, brigade=b1)
        user("70000000004", "Анна Иванова", Role.SEAMSTRESS, seamstress=anna)

        template, created = ProductTemplate.objects.get_or_create(code="70937", defaults={"name": "Блузка"})
        if created:
            for i, (name, sec, qty) in enumerate(DEMO_OPS, start=1):
                TemplateOperation.objects.create(
                    template=template, seq=i, name=name, sample_time_sec=sec, sample_qty=qty
                )

        client, _ = Client.objects.get_or_create(name="ООО Заказчик")
        if not Order.objects.filter(title="Блузки (демо)").exists():
            order = Order.objects.create(client=client, workshop=w1, title="Блузки (демо)")
            add_item_from_template(
                order, template, qty=100, customer_price=Decimal("370"), tax_pct=Decimal("8"), cutting_cost=Decimal("15")
            )

        self.stdout.write(self.style.SUCCESS(f"Готово. Телефоны 70000000001–70000000004, пароль {PASSWORD}."))
