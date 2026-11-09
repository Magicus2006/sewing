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
    workshop = models.ForeignKey(
        "org.Workshop", verbose_name="Цех, который платит", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    pay_date = models.DateField("Дата выплаты")
    amount = models.DecimalField("Сумма, ₽", max_digits=12, decimal_places=2)
    kind = models.CharField("Вид", max_length=8, choices=PayoutKind.choices)
    method = models.CharField("Способ", max_length=5, choices=PayoutMethod.choices, default=PayoutMethod.CASH)
    period = models.ForeignKey("journal.Period", verbose_name="Период", on_delete=models.PROTECT, related_name="payouts")
    comment = models.CharField("Комментарий", max_length=300, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", verbose_name="Внёс")
    created_at = models.DateTimeField(auto_now_add=True)
    is_cancelled = models.BooleanField("Отменена", default=False)
    cancel_reason = models.CharField("Причина отмены", max_length=300, blank=True)

    class Meta:
        verbose_name = "Выплата"
        verbose_name_plural = "Выплаты"
        ordering = ["-pay_date", "-id"]
        indexes = [models.Index(fields=["pay_date"]), models.Index(fields=["seamstress", "period"])]

    def __str__(self):
        return f"{self.pay_date} {self.seamstress} {self.get_kind_display()} {self.amount} ₽"
