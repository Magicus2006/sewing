from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.db import models

from .calc import MODE_FIXED, MODE_TIME


PREFIX_VALIDATOR = RegexValidator(
    r"^([A-Z]{2}|[А-ЯЁ]{2})$", "Префикс: две заглавные буквы, только русские или только латинские."
)
NUMBER_VALIDATOR = RegexValidator(
    r"^([A-Z]{2}|[А-ЯЁ]{2})\d{2,}$", "Номер: две буквы и не меньше двух цифр, например ВК01. Буквы только русские или только латинские."
)


class Client(models.Model):
    name = models.CharField("Клиент", max_length=200)
    phone = models.CharField("Телефон", max_length=40, blank=True)
    note = models.TextField("Примечание", blank=True)
    prefix = models.CharField(
        "Префикс номеров", max_length=2, blank=True, validators=[PREFIX_VALIDATOR],
        help_text="Две буквы, с них начинаются номера изделий клиента (например ВК01, ВК02). Если пусто, префикс подберётся по названию при первом изделии.",
    )

    class Meta:
        verbose_name = "Клиент"
        verbose_name_plural = "Клиенты"
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(fields=["prefix"], condition=~models.Q(prefix=""), name="uniq_client_prefix"),
        ]

    def save(self, *args, **kwargs):
        self.prefix = (self.prefix or "").strip().upper()
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name


class ProductTemplate(models.Model):
    code = models.CharField("Код", max_length=50, unique=True)
    name = models.CharField("Название", max_length=200)

    class Meta:
        verbose_name = "Техкарта"
        verbose_name_plural = "Техкарты"
        ordering = ["code"]

    def __str__(self):
        return f"{self.code} {self.name}"


class TemplateOperation(models.Model):
    template = models.ForeignKey(ProductTemplate, on_delete=models.CASCADE, related_name="operations")
    seq = models.PositiveSmallIntegerField("№")
    name = models.CharField("Операция", max_length=200)
    sample_time_sec = models.PositiveIntegerField("Время замера", default=0)
    sample_qty = models.PositiveIntegerField("Штук в замере", default=1)
    mode = models.CharField(
        "Расчёт", max_length=5, choices=[(MODE_TIME, "По времени"), (MODE_FIXED, "Фикс. сумма")], default=MODE_TIME
    )
    fixed_rate = models.DecimalField("Фикс. сумма за штуку, ₽", max_digits=12, decimal_places=2, null=True, blank=True)

    class Meta:
        verbose_name = "Операция техкарты"
        verbose_name_plural = "Операции техкарты"
        ordering = ["template", "seq"]
        constraints = [models.UniqueConstraint(fields=["template", "seq"], name="uniq_template_op_seq")]

    def __str__(self):
        return f"{self.seq}. {self.name}"


class OrderStatus(models.TextChoices):
    NEW = "new", "Новый"
    IN_PROGRESS = "in_progress", "В работе"
    DONE = "done", "Готов"
    SHIPPED = "shipped", "Отгружен"


class Order(models.Model):
    client = models.ForeignKey(Client, verbose_name="Клиент", on_delete=models.PROTECT, related_name="orders")
    workshop = models.ForeignKey(
        "org.Workshop", verbose_name="Цех", on_delete=models.PROTECT, related_name="orders"
    )
    title = models.CharField("Название заказа", max_length=200)
    due_date = models.DateField("Срок сдачи", null=True, blank=True)
    status = models.CharField("Статус", max_length=12, choices=OrderStatus.choices, default=OrderStatus.NEW)
    comment = models.TextField("Комментарий", blank=True)
    created_at = models.DateTimeField("Создан", auto_now_add=True)

    class Meta:
        verbose_name = "Заказ"
        verbose_name_plural = "Заказы"
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.title} — {self.client}"


class OrderItem(models.Model):
    order = models.ForeignKey(Order, verbose_name="Заказ", on_delete=models.CASCADE, related_name="items")
    template = models.ForeignKey(
        ProductTemplate, verbose_name="Техкарта", null=True, blank=True, on_delete=models.SET_NULL
    )
    number = models.CharField(
        "Номер", max_length=12, unique=True, null=True, blank=True, validators=[NUMBER_VALIDATOR],
        help_text="Уникальный: префикс из двух букв и номер, например ВК01.",
    )
    name = models.CharField("Изделие", max_length=200)
    qty = models.PositiveIntegerField("Количество")
    customer_price = models.DecimalField("Цена заказчика, ₽", max_digits=12, decimal_places=2)
    tax_pct = models.DecimalField("Налог, %", max_digits=5, decimal_places=2, default=0)
    cutting_cost = models.DecimalField("Раскрой, ₽", max_digits=12, decimal_places=2, default=0)
    shop_pct = models.DecimalField("Процент цеха, %", max_digits=5, decimal_places=2, default=65)

    class Meta:
        verbose_name = "Изделие в заказе"
        verbose_name_plural = "Изделия в заказе"

    def __str__(self):
        return f"{self.number} {self.name} × {self.qty}" if self.number else f"{self.name} × {self.qty}"

    def save(self, *args, **kwargs):
        self.number = (self.number or "").strip().upper() or None   # пустой номер хранится как NULL, иначе уникальность сломается
        super().save(*args, **kwargs)

    def clean(self):
        if self.qty is not None and self.qty <= 0:
            raise ValidationError({"qty": "Количество должно быть больше нуля."})


class ItemOperation(models.Model):
    item = models.ForeignKey(OrderItem, on_delete=models.CASCADE, related_name="operations")
    seq = models.PositiveSmallIntegerField("№")
    name = models.CharField("Операция", max_length=200)
    sample_time_sec = models.PositiveIntegerField("Время замера", default=0)
    sample_qty = models.PositiveIntegerField("Штук в замере", default=1)
    mode = models.CharField(
        "Расчёт", max_length=5, choices=[(MODE_TIME, "По времени"), (MODE_FIXED, "Фикс. сумма")], default=MODE_TIME
    )
    fixed_rate = models.DecimalField("Фикс. сумма за штуку, ₽", max_digits=12, decimal_places=2, null=True, blank=True)
    rate = models.DecimalField("Расценка, ₽", max_digits=12, decimal_places=2, default=0, editable=False)

    class Meta:
        verbose_name = "Операция изделия"
        verbose_name_plural = "Операции изделия (техкарта заказа)"
        ordering = ["item", "seq"]
        constraints = [models.UniqueConstraint(fields=["item", "seq"], name="uniq_item_op_seq")]

    def __str__(self):
        return f"{self.seq}. {self.name}"


class TechCardRevision(models.Model):
    """Версия техкарты изделия: полный снимок операций и расценок на момент правки. Версии не изменяются и не удаляются."""

    item = models.ForeignKey(OrderItem, on_delete=models.CASCADE, related_name="revisions")
    number = models.PositiveIntegerField("Версия")
    created_at = models.DateTimeField("Когда", auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", verbose_name="Кто"
    )
    note = models.CharField("Что изменили", max_length=300, blank=True)
    snapshot = models.JSONField("Снимок техкарты")

    class Meta:
        verbose_name = "Версия техкарты изделия"
        verbose_name_plural = "История техкарт изделий"
        ordering = ["item", "-number"]
        constraints = [models.UniqueConstraint(fields=["item", "number"], name="uniq_item_revision_number")]

    def __str__(self):
        return f"{self.item} v{self.number}"
