from django.conf import settings
from django.db import models


class PayoutKind(models.TextChoices):
    ADVANCE = "advance", "Аванс"
    SALARY = "salary", "Зарплата"
    BONUS = "bonus", "Премия"


class PayoutMethod(models.TextChoices):
    CASH = "cash", "Наличные"
    CARD = "card", "Карта"


class Payout(models.Model):
    """Выплата швее. Не удаляется: отмена фиксируется флагом и причиной."""
    seamstress = models.ForeignKey("org.Seamstress", verbose_name="Швея", on_delete=models.PROTECT, related_name="payouts")
    workshop = models.ForeignKey("org.Workshop", verbose_name="Цех, который платит", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    pay_date = models.DateField("Дата выплаты")
    amount = models.DecimalField("Сумма, ₽", max_digits=12, decimal_places=2)
    kind = models.CharField("Вид", max_length=8, choices=PayoutKind.choices)
    method = models.CharField("Способ", max_length=5, choices=PayoutMethod.choices, default=PayoutMethod.CASH)
    period = models.ForeignKey("journal.Period", verbose_name="Период", on_delete=models.PROTECT, related_name="payouts")
    comment = models.CharField("Комментарий", max_length=300, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", verbose_name="Внёс")
    created_at = models.DateTimeField(auto_now_add=True)
    request_id = models.UUIDField(null=True, unique=True, editable=False)
    is_cancelled = models.BooleanField("Отменена", default=False)
    cancel_reason = models.CharField("Причина отмены", max_length=300, blank=True)

    class Meta:
        verbose_name = "Выплата"
        verbose_name_plural = "Выплаты"
        ordering = ["-pay_date", "-id"]
        indexes = [models.Index(fields=["pay_date"]), models.Index(fields=["seamstress", "period"])]


class HomeworkRateMode(models.TextChoices):
    TECHCARD = "techcard", "По техкарте"
    CUSTOM = "custom", "Свои расценки по операциям"
    PACKAGE = "package", "Комплекс операций"


class HomeworkContract(models.Model):
    """Зафиксированная договорённость с надомницей по изделию конкретного заказа."""
    order = models.ForeignKey("production.Order", on_delete=models.CASCADE, related_name="homework_contracts", verbose_name="Заказ")
    item = models.ForeignKey("production.OrderItem", on_delete=models.PROTECT, related_name="homework_contracts", verbose_name="Изделие")
    seamstress = models.ForeignKey("org.Seamstress", on_delete=models.PROTECT, related_name="homework_contracts", verbose_name="Надомница")
    mode = models.CharField("Способ расчёта", max_length=10, choices=HomeworkRateMode.choices)
    package_name = models.CharField("Название комплекса", max_length=200, blank=True)
    package_rate = models.DecimalField("Цена комплекса за изделие, ₽", max_digits=12, decimal_places=2, null=True, blank=True)
    agreed_at = models.DateField("Дата договорённости")
    note = models.TextField("Условия договорённости", blank=True)
    is_active = models.BooleanField("Действует", default=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", verbose_name="Согласовал")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Договорённость с надомницей"
        verbose_name_plural = "Договорённости с надомницами"
        ordering = ["-created_at"]


class HomeworkContractOperation(models.Model):
    contract = models.ForeignKey(HomeworkContract, on_delete=models.CASCADE, related_name="operations")
    item_operation = models.ForeignKey("production.ItemOperation", on_delete=models.PROTECT, related_name="homework_contract_rows", null=True, blank=True)
    operation_name = models.CharField("Операция", max_length=200)
    rate = models.DecimalField("Цена за изделие, ₽", max_digits=12, decimal_places=2, default=0)

    class Meta:
        ordering = ["id"]


class HomeworkRateChange(models.Model):
    """История изменения расценок; начисления по уже сданным работам не пересчитываются."""
    contract = models.ForeignKey(HomeworkContract, on_delete=models.CASCADE, related_name="rate_changes")
    operation = models.ForeignKey(HomeworkContractOperation, on_delete=models.SET_NULL, null=True, blank=True, related_name="rate_changes")
    operation_name = models.CharField("Операция / комплекс", max_length=200)
    old_rate = models.DecimalField("Старая цена, ₽", max_digits=12, decimal_places=2)
    new_rate = models.DecimalField("Новая цена, ₽", max_digits=12, decimal_places=2)
    changed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    changed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Изменение расценки надомницы"
        verbose_name_plural = "История расценок надомниц"
        ordering = ["-changed_at", "-id"]


class HomeworkWork(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "На проверке"
        ACCEPTED = "accepted", "Принято"
        CANCELLED = "cancelled", "Отменено"

    contract = models.ForeignKey(HomeworkContract, on_delete=models.PROTECT, related_name="work")
    request_id = models.UUIDField(null=True, unique=True, editable=False)
    quantity = models.PositiveIntegerField("Количество изделий")
    amount = models.DecimalField("Начислено, ₽", max_digits=12, decimal_places=2)
    work_date = models.DateField("Дата сдачи")
    status = models.CharField("Статус", max_length=10, choices=Status.choices, default=Status.PENDING)
    note = models.CharField("Примечание", max_length=300, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    confirmed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Сдача работы надомницей"
        verbose_name_plural = "Сдачи работ надомницами"
        ordering = ["-work_date", "-id"]


class HomeworkPayment(models.Model):
    contract = models.ForeignKey(HomeworkContract, on_delete=models.PROTECT, related_name="payments")
    request_id = models.UUIDField(null=True, unique=True, editable=False)
    work = models.ForeignKey(HomeworkWork, on_delete=models.PROTECT, related_name="payments", null=True, blank=True)
    pay_date = models.DateField("Дата выплаты")
    amount = models.DecimalField("Сумма, ₽", max_digits=12, decimal_places=2)
    method = models.CharField("Способ", max_length=5, choices=PayoutMethod.choices, default=PayoutMethod.CASH)
    comment = models.CharField("Комментарий", max_length=300, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Выплата надомнице по заказу"
        verbose_name_plural = "Выплаты надомницам по заказам"
        ordering = ["-pay_date", "-id"]
