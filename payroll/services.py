"""Начисления, баланс швеи, выплаты и закрытие периодов.

Баланс периода (месяца) по швее:
    остаток = перенос + начислено (подтверждённая выработка) + премии - выплачено (аванс и зарплата)
Перенос из прошлых месяцев берётся только отрицательный: если аванс оказался больше
начисленного, долг швеи вычитается из следующего периода.
"""
import calendar
from collections import defaultdict
from uuid import UUID
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q, Sum
from django.db.models.functions import TruncMonth
from django.utils import timezone

from journal.models import EntryStatus, Period, PeriodClosure, WorkEntry
from journal.services import audit, ensure_period_open, lock_period
from org.models import Seamstress, SeamstressBrigade, Workshop

from .models import HomeworkPayment, HomeworkWork, Payout, PayoutKind, PayoutMethod

ZERO = Decimal("0")
CENT = Decimal("0.01")
MAX_AMOUNT = Decimal("10000000")


# ---------------------------------------------------------------- месяцы

def month_start(d):
    return d.replace(day=1)


def month_end(d):
    return d.replace(day=calendar.monthrange(d.year, d.month)[1])


def prev_month(d):
    return month_start(month_start(d) - timedelta(days=1))


def parse_month(value, default):
    try:
        year, month = (value or "").split("-")
        return date(int(year), int(month), 1)
    except (ValueError, TypeError):
        return default


def recent_months(today, count=12):
    months, cur = [], month_start(today)
    for _ in range(count):
        months.append(cur)
        cur = prev_month(cur)
    return months


# ---------------------------------------------------------------- область видимости

def payroll_seamstresses(user, workshop_id=None):
    """Швеи, по которым пользователь видит начисления и вносит выплаты."""
    if user.role == "admin":
        scope_workshop = workshop_id
    elif user.role == "chief" and user.workshop_id:
        scope_workshop = user.workshop_id
    else:
        return Seamstress.objects.none()
    if scope_workshop is None:
        return Seamstress.objects.all()
    return Seamstress.objects.filter(
        Q(memberships__brigade__workshop_id=scope_workshop) | Q(entries__brigade__workshop_id=scope_workshop)
        | Q(homework_contracts__order__workshop_id=scope_workshop) | Q(payouts__workshop_id=scope_workshop)
    ).distinct()


def scope_workshop_id(user, requested=None):
    """Цех, по которому считаются суммы: у начальника цеха всегда свой, у администратора по выбору."""
    return user.workshop_id if user.role == "chief" else requested


# ---------------------------------------------------------------- расчёт баланса

def _blank():
    return {"accrued": ZERO, "bonus": ZERO, "advance": ZERO, "salary": ZERO}


def ledger(seamstress_ids, workshop_id=None, up_to=None):
    """Суммы по швеям и месяцам: {seamstress_id: {начало месяца: {accrued, bonus, advance, salary}}}."""
    ids = list(seamstress_ids)
    data = defaultdict(lambda: defaultdict(_blank))
    entries = WorkEntry.objects.filter(seamstress_id__in=ids, status=EntryStatus.CONFIRMED)
    if workshop_id:
        entries = entries.filter(brigade__workshop_id=workshop_id)
    if up_to:
        entries = entries.filter(entry_date__lte=month_end(up_to))
    for r in entries.annotate(m=TruncMonth("entry_date")).values("seamstress_id", "m").annotate(t=Sum("amount")):
        month = r["m"].date() if hasattr(r["m"], "date") else r["m"]
        data[r["seamstress_id"]][month]["accrued"] += r["t"] or ZERO
    payouts = Payout.objects.filter(seamstress_id__in=ids, is_cancelled=False)
    if workshop_id:
        payouts = payouts.filter(workshop_id=workshop_id)
    if up_to:
        payouts = payouts.filter(period__start_date__lte=up_to)
    for r in payouts.values("seamstress_id", "period__start_date", "kind").annotate(t=Sum("amount")):
        key = "bonus" if r["kind"] == PayoutKind.BONUS else r["kind"]
        data[r["seamstress_id"]][r["period__start_date"]][key] += r["t"] or ZERO
    return data


def balance(months, month):
    """Баланс за месяц по данным одной швеи (словарь month -> суммы)."""
    carry = ZERO
    for m in sorted(k for k in months if k < month):
        d = months[m]
        carry = min(ZERO, carry + d["accrued"] + d["bonus"] - d["advance"] - d["salary"])
    d = months.get(month) or _blank()
    paid = d["advance"] + d["salary"]
    return {
        "carry": carry,
        "accrued": d["accrued"],
        "bonus": d["bonus"],
        "advance": d["advance"],
        "salary": d["salary"],
        "paid": paid,
        "remaining": carry + d["accrued"] + d["bonus"] - paid,
    }


def pending_amounts(seamstress_ids, month, workshop_id=None):
    qs = WorkEntry.objects.filter(
        seamstress_id__in=list(seamstress_ids), status=EntryStatus.PENDING,
        entry_date__range=(month, month_end(month)),
    )
    if workshop_id:
        qs = qs.filter(brigade__workshop_id=workshop_id)
    return {r["seamstress_id"]: r["t"] or ZERO for r in qs.values("seamstress_id").annotate(t=Sum("amount"))}


def homework_months(ids, workshop_id=None, month=None):
    """Сдачи по дате работы и платежи по дате выплаты. Расчёт ведётся по договорённости."""
    work = HomeworkWork.objects.filter(contract__seamstress_id__in=ids).exclude(status=HomeworkWork.Status.CANCELLED)
    paid = HomeworkPayment.objects.filter(contract__seamstress_id__in=ids)
    if workshop_id:
        work = work.filter(contract__order__workshop_id=workshop_id)
        paid = paid.filter(contract__order__workshop_id=workshop_id)
    if month:
        work = work.filter(work_date__range=(month, month_end(month)))
        paid = paid.filter(pay_date__range=(month, month_end(month)))
    data = defaultdict(lambda: {"home_accrued": ZERO, "home_paid": ZERO, "home_pending": ZERO})
    for row in work.annotate(m=TruncMonth("work_date")).values("contract__seamstress_id", "m", "status").annotate(t=Sum("amount")):
        key = "home_accrued" if row["status"] == HomeworkWork.Status.ACCEPTED else "home_pending"
        data[row["contract__seamstress_id"], row["m"]][key] += row["t"]
    for row in paid.annotate(m=TruncMonth("pay_date")).values("contract__seamstress_id", "m").annotate(t=Sum("amount")):
        data[row["contract__seamstress_id"], row["m"]]["home_paid"] += row["t"]
    return data


def statement_rows(user, month, requested_workshop=None):
    """Строки ведомости за месяц в пределах области видимости пользователя."""
    workshop_id = scope_workshop_id(user, requested_workshop)
    seamstresses = list(payroll_seamstresses(user, workshop_id))
    ids = [s.pk for s in seamstresses]
    data = ledger(ids, workshop_id, up_to=month)
    pending = pending_amounts(ids, month, workshop_id)
    homework = homework_months(ids, workshop_id, month)
    rows = []
    for s in seamstresses:
        b = balance(data.get(s.pk, {}), month)
        b["pending"] = pending.get(s.pk, ZERO)
        b.update(homework[s.pk, month])
        if not s.is_active and not any(b[k] for k in ("accrued", "bonus", "paid", "carry", "pending", "home_accrued", "home_pending", "home_paid")):
            continue  # уволенная швея без движений за месяц в ведомость не попадает
        b["seamstress"] = s
        rows.append(b)
    rows.sort(key=lambda r: r["seamstress"].full_name)
    totals = {k: sum((r[k] for r in rows), ZERO) for k in ("carry", "accrued", "bonus", "advance", "salary", "paid", "remaining", "pending", "home_accrued", "home_pending", "home_paid")}
    return rows, totals, workshop_id


def remaining_for(seamstress_id, month, workshop_id=None):
    data = ledger([seamstress_id], workshop_id, up_to=month)
    return balance(data.get(seamstress_id, {}), month)


# ---------------------------------------------------------------- выплаты

class OverpayError(ValidationError):
    def __init__(self, remaining, amount):
        super().__init__(f"К выплате осталось {remaining} ₽, вы вносите {amount} ₽.")
        self.remaining = remaining
        self.amount = amount


def parse_amount(raw):
    try:
        value = Decimal(str(raw).replace(" ", "").replace(",", ".")).quantize(CENT, rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError):
        raise ValidationError("Введите сумму числом.")
    if not value.is_finite() or value <= 0:
        raise ValidationError("Сумма должна быть больше нуля.")
    if value > MAX_AMOUNT:
        raise ValidationError("Слишком большая сумма, проверьте ввод.")
    return value


def check_submission(model, raw):
    """Идентификатор одной отправки формы. Проверяется под блокировкой периода или заказа."""
    if not raw:
        return None
    try:
        key = UUID(str(raw))
    except ValueError:
        raise ValidationError("Обновите форму и повторите ввод.")
    if model.objects.filter(request_id=key).exists():
        raise ValidationError("Эта запись уже сохранена. Обновите страницу.")
    return key


def _period_closed(period, seamstress, workshop_id):
    if not period.is_open:
        return True
    if workshop_id:
        return period.closures.filter(workshop_id=workshop_id).exists()
    # Общая зарплата требует закрытия всех цехов с движениями сотрудницы.
    workshops = set(WorkEntry.objects.filter(
        seamstress=seamstress, entry_date__range=(period.start_date, period.end_date)
    ).exclude(status=EntryStatus.CANCELLED).values_list("brigade__workshop_id", flat=True))
    workshops.update(Payout.objects.filter(
        seamstress=seamstress, period=period, is_cancelled=False, workshop__isnull=False
    ).values_list("workshop_id", flat=True))
    if not workshops:
        workshops.update(SeamstressBrigade.objects.filter(
            seamstress=seamstress, is_active=True
        ).values_list("brigade__workshop_id", flat=True))
    return bool(workshops) and workshops.issubset(period.closures.values_list("workshop_id", flat=True))


@transaction.atomic
def create_payout(user, seamstress, kind, amount, method, pay_date, period_month, workshop_id=None,
                  comment="", force=False, request_id=None):
    if user.role not in ("admin", "chief") or not user.is_active:
        raise PermissionDenied
    if kind not in PayoutKind.values:
        raise ValidationError("Выберите вид выплаты.")
    if method not in PayoutMethod.values:
        raise ValidationError("Выберите способ выплаты.")
    amount = parse_amount(amount)
    if user.role == "chief":
        if not payroll_seamstresses(user).filter(pk=seamstress.pk).exists():
            raise PermissionDenied("Эта швея не относится к вашему цеху.")
        workshop_id = user.workshop_id
    elif workshop_id and not Workshop.objects.filter(pk=workshop_id).exists():
        raise ValidationError("Цех не найден.")

    today = timezone.localdate()
    if pay_date > today:
        raise ValidationError("Дата выплаты не может быть в будущем.")
    period_month = month_start(period_month)
    if period_month > month_start(today):
        raise ValidationError("Период ещё не начался.")
    # Порядок блокировок одинаков для общей выплаты и выплаты цеха.
    if period_month < month_start(pay_date):
        period = lock_period(period_month)
        ensure_period_open(pay_date, workshop_id)
    else:
        pay_period = ensure_period_open(pay_date, workshop_id)
        period = pay_period if period_month == pay_period.start_date else lock_period(period_month)
    Seamstress.objects.select_for_update().get(pk=seamstress.pk)
    request_id = check_submission(Payout, request_id)
    closed = _period_closed(period, seamstress, workshop_id)
    if kind == PayoutKind.SALARY and not closed:
        raise ValidationError("Зарплата выплачивается за закрытый период. Сначала закройте период в ведомости.")
    if kind in (PayoutKind.ADVANCE, PayoutKind.BONUS) and closed:
        raise ValidationError("Период закрыт. Аванс и премия вносятся в открытый период.")

    overpaid = False
    if kind != PayoutKind.BONUS:
        remaining = remaining_for(seamstress.pk, period_month, workshop_id)["remaining"]
        if workshop_id:
            overall = remaining_for(seamstress.pk, period_month)["remaining"]
            if overall < remaining and amount > max(overall, ZERO) and user.role == "chief":
                raise ValidationError("Выплата превышает доступный остаток. Обратитесь к администратору для сверки.")
            remaining = min(remaining, overall)
        if amount > max(remaining, ZERO):
            if not force:
                raise OverpayError(max(remaining, ZERO), amount)
            overpaid = True

    payout = Payout.objects.create(
        seamstress=seamstress, workshop_id=workshop_id, pay_date=pay_date, amount=amount, kind=kind, method=method,
        period=period, request_id=request_id, comment=(comment or "")[:300], created_by=user,
    )
    audit(user, payout, "create", new={"amount": str(amount), "kind": kind, "period": period_month.isoformat(), "overpaid": overpaid})
    return payout


@transaction.atomic
def cancel_payout(user, payout_id, reason):
    qs = Payout.objects.select_for_update().filter(pk=payout_id, is_cancelled=False)
    if user.role == "chief":
        qs = qs.filter(workshop_id=user.workshop_id)
    elif user.role != "admin":
        raise PermissionDenied
    payout = qs.first()
    if payout is None:
        raise PermissionDenied("Эту выплату нельзя отменить.")
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError("Укажите причину отмены.")
    ensure_period_open(payout.pay_date, payout.workshop_id)
    payout.is_cancelled = True
    payout.cancel_reason = reason[:300]
    payout.save(update_fields=["is_cancelled", "cancel_reason"])
    audit(user, payout, "cancel", old={"amount": str(payout.amount)}, new={"reason": payout.cancel_reason})
    return payout


# ---------------------------------------------------------------- закрытие периода

def closure_status(month, workshop_ids):
    """{workshop_id: закрыт ли месяц для цеха}."""
    period = Period.objects.filter(start_date=month_start(month)).first()
    closed = set()
    if period:
        closed = set(period.closures.values_list("workshop_id", flat=True))
        if not period.is_open:
            return {w: True for w in workshop_ids}
    return {w: w in closed for w in workshop_ids}


def pending_in_workshop(month, workshop_id):
    journal = WorkEntry.objects.filter(
        status=EntryStatus.PENDING, brigade__workshop_id=workshop_id, entry_date__range=(month, month_end(month))
    ).count()
    homework = HomeworkWork.objects.filter(
        status=HomeworkWork.Status.PENDING, contract__order__workshop_id=workshop_id,
        work_date__range=(month, month_end(month)),
    ).count()
    return journal + homework


@transaction.atomic
def close_period(user, month, workshop_id):
    if user.role == "chief":
        if workshop_id != user.workshop_id:
            raise PermissionDenied
    elif user.role != "admin":
        raise PermissionDenied
    month = month_start(month)
    if month_end(month) >= timezone.localdate():
        raise ValidationError("Период ещё не закончился. Закрыть можно после последнего дня месяца.")
    period = lock_period(month)
    left = pending_in_workshop(month, workshop_id)
    if left:
        raise ValidationError(f"Есть неподтверждённые записи выработки: {left}. Подтвердите или отмените их.")
    closure, created = PeriodClosure.objects.get_or_create(period=period, workshop_id=workshop_id, defaults={"closed_by": user})
    if not created:
        raise ValidationError("Период уже закрыт.")
    audit(user, closure, "close", new={"period": month.isoformat(), "workshop": workshop_id})
    return closure


@transaction.atomic
def reopen_period(user, month, workshop_id):
    if user.role != "admin":
        raise PermissionDenied("Открыть период заново может только администратор.")
    period = lock_period(month)
    closure = PeriodClosure.objects.filter(period=period, workshop_id=workshop_id).first()
    if closure is None:
        raise ValidationError("Период и так открыт.")
    audit(user, closure, "reopen", old={"period": month.isoformat(), "workshop": workshop_id})
    closure.delete()


# ---------------------------------------------------------------- напоминания

def reminders(user, today=None):
    """Подсказки на главной администратора и начальника цеха: аванс 25-го, закрытие периода, зарплата 10-го."""
    if user.role not in ("admin", "chief"):
        return []
    today = today or timezone.localdate()
    out = []
    if today.day in (24, 25):
        out.append({"text": "Пора выплатить аванс", "url": f"/payroll/pay/?kind=advance&month={month_start(today):%Y-%m}"})
    prev = prev_month(today)
    if today.day <= 10:
        workshops = [user.workshop_id] if user.role == "chief" else list(Workshop.objects.filter(is_active=True).values_list("pk", flat=True))
        had_work = set(
            WorkEntry.objects.filter(entry_date__range=(prev, month_end(prev)), brigade__workshop_id__in=workshops)
            .values_list("brigade__workshop_id", flat=True)
        )
        status = closure_status(prev, workshops)
        if any(w in had_work and not status[w] for w in workshops):
            out.append({"text": f"Закройте период за {prev:%m.%Y}", "url": f"/payroll/?month={prev:%Y-%m}"})
    if today.day in (9, 10):
        rows, _, _ = statement_rows(user, prev)
        if any(r["remaining"] > 0 for r in rows):
            out.append({"text": "Пора выплатить зарплату", "url": f"/payroll/?month={prev:%Y-%m}"})
    return out
