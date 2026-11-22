from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db import transaction

from accounts.models import Role, User
from org.models import Brigade, Seamstress, SeamstressBrigade, Workshop
from production.models import Client, Order, ProductTemplate, TemplateOperation
from production.services import add_item_from_template

PASSWORD = "demo1234"

# Техкарта блузки 70937 из рабочей таблицы: (операция, время замера в секундах, штук в замере).
# Время на изделие 3173 сек (0:52:53).
DEMO_OPS = [
    ("Проклеить в/к, в/в и н/в", 270, 10),
    ("Проклеить подборта", 270, 10),
    ("Заготов. в/к (1 вед.)", 2210, 13),
    ("Обметать боковые швы полочки и спинки и средний шов полочки", 2462, 13),
    ("Стачать боковые швы, стачать средний шов + закрепить складки по рукаву", 4200, 12),
    ("Обметать низ полочки и спинки", 925, 12),
    ("Стачать плечевые", 660, 12),
    ("Стачать шов рукава", 900, 12),
    ("Втачать рукава", 2100, 12),
    ("Притачать резинки", 2400, 12),
    ("Кардане листа", 217, 12),
    ("Сборка по лесту", 229, 12),
    ("Нарезать тесьму + настрочить на лист", 1975, 13),
    ("Нарезать резинку", 160, 12),
    ("Стачать резинку", 340, 12),
    ("Осноровиить в/к, закрепить тамб + размер, втачать в/к и закрепить подборт", 7380, 12),
    ("Отделочная строчка по разрезам и низу изделия", 3780, 12),
    ("Подшить низ рукава + состав", 1353, 12),
    ("Петли на листке", 1404, 12),
    ("Пуговицы пришить", 150, 1),
    ("Утюг", 2266, 10),
    ("Упаковка", 730, 12),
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
