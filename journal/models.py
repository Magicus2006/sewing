import calendar

from django.conf import settings
from django.db import models


class EntryStatus(models.TextChoices):
    PENDING = "pending", "На проверке"
    CONFIRMED = "confirmed", "Подтверждено"
    CANCELLED = "cancelled", "Отменено"


class PeriodStatus(models.TextChoices):
    OPEN = "open", "Открыт"
    CLOSED = "closed", "Закрыт"


class Period(models.Model):
    """Расчётный период равен календарному месяцу. Создаётся автоматически по дате записи."""

    start_date = models.DateField("Начало", unique=True)
    end_date = models.DateField("Конец")
    status = models.CharField("Статус", max_length=6, choices=PeriodStatus.choices, default=PeriodStatus.OPEN)
    closed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+", verbose_name="Закрыл"
    )
    closed_at = models.DateTimeField("Закрыт", null=True, blank=True)

    class Meta:
        verbose_name = "Расчётный период"
        verbose_name_plural = "Расчётные периоды"
        ordering = ["-start_date"]

    def __str__(self):
        return f"{self.start_date:%m.%Y} ({self.get_status_display()})"

    @classmethod
    def for_date(cls, day):
        start = day.replace(day=1)
        end = day.replace(day=calendar.monthrange(day.year, day.month)[1])
        period, _ = cls.objects.get_or_create(start_date=start, defaults={"end_date": end})
        return period

    @property
    def is_open(self):
        return self.status == PeriodStatus.OPEN


class PeriodClosure(models.Model):
    """Закрытие расчётного периода для одного цеха: после него записи и выплаты цеха в этом месяце не меняются."""

    period = models.ForeignKey(Period, on_delete=models.CASCADE, related_name="closures")
    workshop = models.ForeignKey("org.Workshop", on_delete=models.PROTECT, related_name="+", verbose_name="Цех")
    closed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", verbose_name="Закрыл")
    closed_at = models.DateTimeField("Закрыт", auto_now_add=True)

    class Meta:
        verbose_name = "Закрытие периода по цеху"
        verbose_name_plural = "Закрытия периодов по цехам"
        constraints = [models.UniqueConstraint(fields=["period", "workshop"], name="uniq_period_workshop_closure")]

    def __str__(self):
        return f"{self.period.start_date:%m.%Y} · {self.workshop}"


class WorkEntry(models.Model):
    """Запись выработки: швея сделала qty штук операции в бригаде.

    Записи не удаляются, только переводятся в статус «отменено».
    rate_snapshot фиксирует расценку на момент записи.
    """

    entry_date = models.DateField("Дата")
    seamstress = models.ForeignKey("org.Seamstress", verbose_name="Швея", on_delete=models.PROTECT, related_name="entries")
    brigade = models.ForeignKey("org.Brigade", verbose_name="Бригада", on_delete=models.PROTECT, related_name="entries")
    item_operation = models.ForeignKey(
        "production.ItemOperation", verbose_name="Операция", on_delete=models.PROTECT, related_name="entries"
    )
    qty = models.PositiveIntegerField("Количество")
    rate_snapshot = models.DecimalField("Расценка, ₽", max_digits=12, decimal_places=2)
    amount = models.DecimalField("Сумма, ₽", max_digits=12, decimal_places=2)
    status = models.CharField("Статус", max_length=10, choices=EntryStatus.choices, default=EntryStatus.PENDING)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", verbose_name="Внёс"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+", verbose_name="Подтвердил"
    )
    confirmed_at = models.DateTimeField(null=True, blank=True)
    cancel_reason = models.CharField("Причина отмены", max_length=300, blank=True)

    class Meta:
        verbose_name = "Запись выработки"
        verbose_name_plural = "Записи выработки"
        ordering = ["-entry_date", "-id"]
        indexes = [
            models.Index(fields=["entry_date"]),
            models.Index(fields=["status"]),
        ]

    def __str__(self):
        return f"{self.entry_date} {self.seamstress} {self.item_operation} × {self.qty}"

    @property
    def order(self):
        return self.item_operation.item.order


class AuditLog(models.Model):
    at = models.DateTimeField(auto_now_add=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    table_name = models.CharField(max_length=50)
    row_id = models.BigIntegerField()
    action = models.CharField(max_length=30)
    old_json = models.JSONField(null=True, blank=True)
    new_json = models.JSONField(null=True, blank=True)

    class Meta:
        verbose_name = "Запись истории"
        verbose_name_plural = "История изменений"
        ordering = ["-at", "-id"]
        indexes = [models.Index(fields=["table_name", "row_id"])]

    def __str__(self):
        return f"{self.at:%Y-%m-%d %H:%M} {self.table_name}#{self.row_id} {self.action}"
