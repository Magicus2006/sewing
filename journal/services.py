from collections import defaultdict

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from payroll.models import HomeworkWork
from production.models import ItemOperation, Order, OrderStatus
from production.scope import visible_orders

from .models import AuditLog, EntryStatus, Period, PeriodClosure, WorkEntry
from .scope import can_enter_for, manageable_entries, visible_entries

class OverrunError(ValidationError):
    """Количество больше остатка по операции. Админ и начальник цеха могут сохранить после подтверждения."""

    def __init__(self, remaining, qty):
        super().__init__(f"По операции осталось {remaining} шт., вы вносите {qty}.")
        self.remaining = remaining
        self.qty = qty


def lock_period(day):
    period = Period.for_date(day)
    return Period.objects.select_for_update().get(pk=period.pk)


def ensure_period_open(day, workshop_id=None):
    """Выработку можно вносить и менять, пока расчётный период (месяц) открыт для цеха."""
    period = lock_period(day)
    closed_for_workshop = bool(workshop_id) and PeriodClosure.objects.filter(period=period, workshop_id=workshop_id).exists()
    if not period.is_open or closed_for_workshop:
        raise ValidationError(
            f"Период {day:%m.%Y} закрыт. Внесите исправление в текущем открытом периоде или обратитесь к администратору."
        )
    return period


def audit(user, row, action, old=None, new=None):
    AuditLog.objects.create(
        user=user, table_name=row._meta.db_table, row_id=row.pk, action=action, old_json=old, new_json=new
    )


def _snapshot(entry):
    return {
        "entry_date": entry.entry_date.isoformat(),
        "qty": entry.qty,
        "rate": str(entry.rate_snapshot),
        "amount": str(entry.amount),
        "status": entry.status,
        "brigade": entry.brigade_id,
        "seamstress": entry.seamstress_id,
        "cancel_reason": entry.cancel_reason,
    }


def quantities_by_operation(item_ids):
    """Одна сдача занимает указанное количество на каждой операции договорённости."""
    totals = defaultdict(lambda: defaultdict(int))
    entries = (
        WorkEntry.objects.filter(item_operation__item_id__in=item_ids)
        .exclude(status=EntryStatus.CANCELLED)
        .values("item_operation_id", "status")
        .annotate(total=Sum("qty"))
    )
    for row in entries:
        totals[row["item_operation_id"]][row["status"]] += row["total"]

    operation_key = "contract__operations__item_operation_id"
    homework = (
        HomeworkWork.objects.filter(contract__item_id__in=item_ids)
        .exclude(status=HomeworkWork.Status.CANCELLED)
        .values(operation_key, "status")
        .annotate(total=Sum("quantity"))
    )
    for row in homework:
        status = EntryStatus.CONFIRMED if row["status"] == HomeworkWork.Status.ACCEPTED else EntryStatus.PENDING
        totals[row[operation_key]][status] += row["total"]
    return totals


def _totals(qty, counts):
    confirmed = counts.get(EntryStatus.CONFIRMED, 0)
    pending = counts.get(EntryStatus.PENDING, 0)
    return {"confirmed": confirmed, "pending": pending, "remaining": qty - confirmed - pending}


def operation_totals(item_operation):
    totals = quantities_by_operation([item_operation.item_id])
    return _totals(item_operation.item.qty, totals[item_operation.pk])


def item_progress(item, totals=None):
    if totals is None:
        totals = quantities_by_operation([item.pk])
    result = []
    for op in item.operations.all():
        progress = _totals(item.qty, totals[op.pk])
        progress["op"] = op
        progress["percent"] = min(100, round(progress["confirmed"] * 100 / item.qty)) if item.qty else 0
        result.append(progress)
    return result


def item_work(item, progress=None):
    """(сделано, всего) по изделию в «весе» расценок: длинная операция весит больше короткой.

    Если все расценки нулевые, вес каждой операции единица. Подтверждённое сверх количества не учитывается.
    """
    from decimal import Decimal

    progress = item_progress(item) if progress is None else progress
    if not progress or not item.qty:
        return Decimal(0), Decimal(0)
    qty = Decimal(item.qty)
    weights = [Decimal(p["op"].rate or 0) for p in progress]
    if sum(weights) <= 0:
        weights = [Decimal(1)] * len(progress)
    total = sum(w * qty for w in weights)
    done = sum(w * min(Decimal(p["confirmed"]), qty) for w, p in zip(weights, progress))
    return done, total


def _percent(done, total):
    from decimal import ROUND_HALF_UP, Decimal

    if not total:
        return 0
    return min(100, int((done * 100 / total).quantize(Decimal(1), rounding=ROUND_HALF_UP)))


def item_percent(item, progress=None):
    """Процент выполнения изделия: доля подтверждённой работы по всем операциям (см. item_work)."""
    return _percent(*item_work(item, progress))


def order_percent(pairs):
    """Общий процент выполнения заказа по всем изделиям. pairs: список (изделие, его progress).

    Изделия складываются в одном весе (расценка × количество), поэтому дорогое изделие влияет сильнее дешёвого.
    """
    done = total = 0
    for item, progress in pairs:
        d, t = item_work(item, progress)
        done += d
        total += t
    return _percent(done, total)


def item_bottleneck(progress):
    """Операция изделия с наибольшим остатком (остаток больше нуля) или None. При равенстве берётся более ранняя."""
    best = None
    for p in progress:
        if p["remaining"] > 0 and (best is None or p["remaining"] > best["remaining"]):
            best = p
    return best


def bottlenecks(pairs, limit=5):
    """Узкие места заказа: операции с наибольшим остатком, сложенным по всем изделиям.

    Операции с одинаковым названием (без учёта регистра и пробелов по краям) объединяются.
    Возвращает до limit групп: name, remaining, items_count и items (изделие, операция, остаток) от большего остатка к меньшему.
    """
    groups = {}
    for item, progress in pairs:
        for p in progress:
            if p["remaining"] <= 0:
                continue
            name = p["op"].name.strip()
            g = groups.setdefault(name.casefold(), {"name": name, "remaining": 0, "items": []})
            g["remaining"] += p["remaining"]
            g["items"].append({"item": item, "op": p["op"], "remaining": p["remaining"]})
    result = sorted(groups.values(), key=lambda g: (-g["remaining"], g["name"].casefold()))
    for g in result:
        g["items"].sort(key=lambda r: (-r["remaining"], r["item"].pk))
        g["items_count"] = len(g["items"])
    return result[:limit]


def refresh_order_status(order):
    """Статус заказа: in_progress с первой записи, done когда подтверждено всё. shipped не меняется."""
    order.status = Order.objects.select_for_update().values_list("status", flat=True).get(pk=order.pk)
    if order.status == OrderStatus.SHIPPED:
        return
    items = list(order.items.prefetch_related("operations"))
    totals = quantities_by_operation([item.pk for item in items])
    complete = bool(items)
    started = False
    for item in items:
        progress = item_progress(item, totals)
        if not progress or any(p["confirmed"] < item.qty or p["pending"] for p in progress):
            complete = False
        if any(p["confirmed"] or p["pending"] for p in progress):
            started = True
    new_status = OrderStatus.DONE if complete else (OrderStatus.IN_PROGRESS if started else OrderStatus.NEW)
    if new_status != order.status:
        order.status = new_status
        order.save(update_fields=["status"])


def _validate_qty(qty):
    try:
        qty = int(qty)
    except (TypeError, ValueError):
        raise ValidationError("Введите количество целым числом.")
    if qty <= 0:
        raise ValidationError("Количество должно быть больше нуля.")
    if qty > 100000:
        raise ValidationError("Слишком большое количество, проверьте ввод.")
    return qty


@transaction.atomic
def create_entry(user, seamstress, brigade, item_operation, qty, entry_date=None, force=False):
    """Вносит выработку. Записи швеи идут на проверку, остальных ролей подтверждаются сразу."""
    qty = _validate_qty(qty)
    if not user.is_active:
        raise PermissionDenied
    if not can_enter_for(user, seamstress, brigade):
        raise PermissionDenied("Нельзя внести выработку за эту швею в этой бригаде.")

    order = item_operation.item.order
    today = timezone.localdate()
    entry_date = entry_date or today
    if entry_date > today:
        raise ValidationError("Дата не может быть в будущем.")
    ensure_period_open(entry_date, brigade.workshop_id)

    # Сдачи надомниц, правки техкарты и журнал используют одну блокировку заказа.
    order = Order.objects.select_for_update().get(pk=order.pk)
    if order.workshop_id != brigade.workshop_id:
        raise ValidationError("Заказ относится к другому цеху, чем эта бригада.")
    if order.status == OrderStatus.SHIPPED:
        raise ValidationError("Заказ уже отгружен.")
    item_operation = ItemOperation.objects.select_related("item").filter(pk=item_operation.pk, item__order=order).first()
    if not item_operation:
        raise ValidationError("Техкарта изменилась. Выберите операцию заново.")
    remaining = operation_totals(item_operation)["remaining"]
    if qty > remaining:
        if not (force and user.role in ("admin", "chief")):
            raise OverrunError(remaining, qty)

    confirmed_now = user.role != "seamstress"
    entry = WorkEntry.objects.create(
        entry_date=entry_date,
        seamstress=seamstress,
        brigade=brigade,
        item_operation=item_operation,
        qty=qty,
        rate_snapshot=item_operation.rate,
        amount=item_operation.rate * qty,
        status=EntryStatus.CONFIRMED if confirmed_now else EntryStatus.PENDING,
        created_by=user,
        confirmed_by=user if confirmed_now else None,
        confirmed_at=timezone.now() if confirmed_now else None,
    )
    audit(user, entry, "create", new=_snapshot(entry) | ({"forced_overrun": True} if qty > remaining else {}))
    refresh_order_status(order)
    return entry


def _is_open(entry):
    try:
        ensure_period_open(entry.entry_date, entry.brigade.workshop_id)
    except ValidationError:
        return False
    return True


@transaction.atomic
def confirm_entries(user, entry_ids):
    """Подтверждает записи в области видимости. Возвращает число подтверждённых."""
    entries = list(
        manageable_entries(user).select_for_update(of=("self",))
        .filter(pk__in=entry_ids, status=EntryStatus.PENDING).order_by("entry_date", "pk")
    )
    orders = set()
    entries = [e for e in entries if _is_open(e)]
    for entry in entries:
        old = _snapshot(entry)
        entry.status = EntryStatus.CONFIRMED
        entry.confirmed_by = user
        entry.confirmed_at = timezone.now()
        entry.save(update_fields=["status", "confirmed_by", "confirmed_at"])
        audit(user, entry, "confirm", old, _snapshot(entry))
        orders.add(entry.item_operation.item.order)
    for order in sorted(orders, key=lambda o: o.pk):
        refresh_order_status(order)
    return len(entries)


def _editable_entry(user, entry_id):
    """Запись, которую пользователь вправе менять: свою pending (швея) или любую в области (остальные)."""
    if user.role == "seamstress":
        entry = visible_entries(user).select_for_update(of=("self",)).filter(pk=entry_id, status=EntryStatus.PENDING, created_by=user).first()
    else:
        entry = manageable_entries(user).select_for_update(of=("self",)).filter(pk=entry_id).exclude(status=EntryStatus.CANCELLED).first()
    if entry is None:
        raise PermissionDenied("Эту запись нельзя изменить.")
    ensure_period_open(entry.entry_date, entry.brigade.workshop_id)
    Order.objects.select_for_update().get(pk=entry.item_operation.item.order_id)
    entry.item_operation.item.refresh_from_db(fields=["qty"])
    return entry


@transaction.atomic
def update_entry_qty(user, entry_id, qty, force=False):
    entry = _editable_entry(user, entry_id)
    qty = _validate_qty(qty)
    old = _snapshot(entry)
    other = operation_totals(entry.item_operation)["remaining"] + entry.qty  # свободно с учётом этой записи
    if qty > other and not (force and user.role in ("admin", "chief")):
        raise OverrunError(other, qty)
    entry.qty = qty
    entry.amount = entry.rate_snapshot * qty
    entry.save(update_fields=["qty", "amount"])
    audit(user, entry, "update_qty", old, _snapshot(entry))
    refresh_order_status(entry.item_operation.item.order)
    return entry


@transaction.atomic
def cancel_entry(user, entry_id, reason=""):
    entry = _editable_entry(user, entry_id)
    reason = (reason or "").strip()
    if user.role != "seamstress" and not reason:
        raise ValidationError("Укажите причину отмены.")
    old = _snapshot(entry)
    entry.status = EntryStatus.CANCELLED
    entry.cancel_reason = reason[:300]
    entry.save(update_fields=["status", "cancel_reason"])
    audit(user, entry, "cancel", old, _snapshot(entry))
    refresh_order_status(entry.item_operation.item.order)
    return entry


def pending_homework(user):
    if user.role not in ("admin", "chief"):
        return HomeworkWork.objects.none()
    return HomeworkWork.objects.filter(
        status=HomeworkWork.Status.PENDING, contract__order__in=visible_orders(user)
    )


def pending_count(user, order=None):
    entries = manageable_entries(user).filter(status=EntryStatus.PENDING)
    homework = pending_homework(user)
    if order is not None:
        entries = entries.filter(item_operation__item__order=order)
        homework = homework.filter(contract__order=order)
    return entries.count() + homework.count()


def entry_history(entry):
    return AuditLog.objects.filter(table_name=entry._meta.db_table, row_id=entry.pk).select_related("user").order_by("at", "id")
