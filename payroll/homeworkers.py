from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from uuid import uuid4

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from journal.services import audit, ensure_period_open, item_progress, refresh_order_status
from journal.views import role_required
from org.models import Seamstress
from production.models import OrderItem, OrderStatus
from production.scope import visible_orders

from .models import (
    HomeworkContract, HomeworkContractOperation, HomeworkPayment, HomeworkRateChange,
    HomeworkRateMode, HomeworkWork, PayoutMethod,
)
from .services import check_submission, parse_amount

homework_required = role_required("admin", "chief")


def _money(raw, label="Цена"):
    try:
        value = Decimal(str(raw).replace(" ", "").replace(",", ".")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError):
        raise ValidationError(f"{label}: укажите корректную сумму.")
    if not value.is_finite() or value < 0 or value > Decimal("10000000"):
        raise ValidationError(f"{label}: сумма вне допустимого диапазона.")
    return value


def _date(raw):
    today = timezone.localdate()
    try:
        day = date.fromisoformat(raw) if raw else today
    except ValueError:
        raise ValidationError("Проверьте дату.")
    if day > today:
        raise ValidationError("Дата не может быть в будущем.")
    return day


def _create_contract(order, user, data, seamstresses):
    item = get_object_or_404(OrderItem, pk=data.get("item"), order=order)
    seamstress = get_object_or_404(seamstresses, pk=data.get("seamstress"))
    mode = data.get("mode")
    if mode not in HomeworkRateMode.values:
        raise ValidationError("Выберите способ расчёта.")
    selected = set(data.getlist("operations"))
    ops = [op for op in item.operations.all() if str(op.pk) in selected]
    if not ops or len(ops) != len(selected):
        raise ValidationError("Выберите операции текущего изделия.")
    package = mode == HomeworkRateMode.PACKAGE
    name = data.get("package_name", "").strip()[:200] if package else ""
    if package and not name:
        raise ValidationError("Укажите название комплекса операций.")
    contract = HomeworkContract.objects.create(
        order=order, item=item, seamstress=seamstress, mode=mode,
        agreed_at=_date(data.get("agreed_at")), package_name=name,
        package_rate=_money(data.get("package_rate")) if package else None,
        note=data.get("note", "").strip(), created_by=user,
    )
    rows = []
    for op in ops:
        rate = op.rate
        raw = data.get(f"rate_{op.pk}", "").strip()
        if mode == HomeworkRateMode.CUSTOM and raw:
            rate = _money(raw, f"Расценка «{op.name}»")
        rows.append(HomeworkContractOperation(
            contract=contract, item_operation=op, operation_name=op.name, rate=rate,
        ))
    HomeworkContractOperation.objects.bulk_create(rows)
    return "Договорённость сохранена. Расценки зафиксированы."


def _change_rates(contract, user, data):
    if contract.mode == HomeworkRateMode.PACKAGE:
        rate = _money(data.get("package_rate"), "Цена комплекса")
        if rate != contract.package_rate:
            HomeworkRateChange.objects.create(
                contract=contract, operation_name=contract.package_name, old_rate=contract.package_rate or 0,
                new_rate=rate, changed_by=user,
            )
            contract.package_rate = rate
            contract.save(update_fields=["package_rate"])
    else:
        for operation in contract.operations.all():
            raw = data.get(f"rate_{operation.pk}")
            if raw is None:
                continue
            rate = _money(raw, f"Расценка «{operation.operation_name}»")
            if rate != operation.rate:
                HomeworkRateChange.objects.create(
                    contract=contract, operation=operation, operation_name=operation.operation_name,
                    old_rate=operation.rate, new_rate=rate, changed_by=user,
                )
                operation.rate = rate
                operation.save(update_fields=["rate"])
    return "Расценки обновлены. Ранее начисленные суммы не изменились."


def _submit_work(contract, user, data, day):
    key = check_submission(HomeworkWork, data.get("request_id"))
    qty = int(data.get("quantity", "0"))
    operations = list(contract.operations.all())
    ids = {op.item_operation_id for op in operations}
    progress = [p for p in item_progress(contract.item) if p["op"].pk in ids]
    if not progress or len(progress) != len(operations):
        raise ValidationError("Проверьте состав операций в договорённости.")
    remaining = min(p["remaining"] for p in progress)
    if qty <= 0 or qty > remaining:
        raise ValidationError(f"По выбранным операциям можно сдать от 1 до {remaining} шт." if remaining > 0
                              else "По выбранным операциям свободного остатка нет.")
    rate = contract.package_rate if contract.mode == HomeworkRateMode.PACKAGE else sum(op.rate for op in operations)
    amount = rate * qty
    if amount >= Decimal("10000000000"):
        raise ValidationError("Сумма сдачи слишком велика. Проверьте количество и расценки.")
    HomeworkWork.objects.create(
        contract=contract, quantity=qty, amount=amount, work_date=day, request_id=key,
        note=data.get("note", "")[:300], created_by=user,
    )
    refresh_order_status(contract.order)
    return f"Сдача добавлена на {amount} ₽. Ожидает приёмки."


def _pay(contract, user, data, day):
    key = check_submission(HomeworkPayment, data.get("request_id"))
    amount = parse_amount(data.get("amount"))
    accepted = contract.work.filter(status=HomeworkWork.Status.ACCEPTED).aggregate(v=Sum("amount"))["v"] or 0
    paid = contract.payments.aggregate(v=Sum("amount"))["v"] or 0
    if amount > accepted - paid:
        raise ValidationError(f"Можно выплатить не больше {accepted - paid} ₽.")
    method = data.get("method", PayoutMethod.CASH)
    if method not in PayoutMethod.values:
        raise ValidationError("Выберите способ выплаты.")
    HomeworkPayment.objects.create(
        contract=contract, amount=amount, pay_date=day, request_id=key,
        method=method, comment=data.get("comment", "")[:300], created_by=user,
    )
    return f"Выплата {amount} ₽ записана по этому заказу."


@transaction.atomic
def _save(order, user, data, seamstresses):
    action = data.get("action")
    if action in ("accept", "cancel"):
        work = get_object_or_404(HomeworkWork.objects.select_for_update(of=("self",)), pk=data.get("work"), contract__order=order)
        if work.status != HomeworkWork.Status.PENDING:
            raise ValidationError("Сдача уже обработана.")
        ensure_period_open(work.work_date, order.workshop_id)
    elif action in ("work", "pay"):
        day = _date(data.get(f"{action}_date"))
        ensure_period_open(day, order.workshop_id)

    order = get_object_or_404(visible_orders(user).select_for_update(), pk=order.pk)
    if action in ("contract", "work") and order.status == OrderStatus.SHIPPED:
        raise ValidationError("Заказ уже отгружен.")
    if action == "contract":
        return _create_contract(order, user, data, seamstresses)
    if action == "cancel":
        reason = data.get("reason", "").strip()
        if not reason:
            raise ValidationError("Укажите причину отмены сдачи.")
        work.status = HomeworkWork.Status.CANCELLED
        work.save(update_fields=["status"])
        audit(user, work, "cancel", old={"status": HomeworkWork.Status.PENDING},
              new={"status": work.status, "reason": reason[:300]})
        refresh_order_status(order)
        return "Сдача отменена. Количество снова доступно."
    if action == "accept":
        work.status = HomeworkWork.Status.ACCEPTED
        work.confirmed_by = user
        work.confirmed_at = timezone.now()
        work.save(update_fields=["status", "confirmed_by", "confirmed_at"])
        refresh_order_status(order)
        return "Работа принята, сумма включена в начисления."
    contracts = order.homework_contracts.all()
    if action != "pay":
        contracts = contracts.filter(is_active=True)
    contract = get_object_or_404(contracts, pk=data.get("contract"))
    if action == "rate_update":
        return _change_rates(contract, user, data)
    if action == "work":
        return _submit_work(contract, user, data, day)
    if action == "pay":
        return _pay(contract, user, data, day)
    raise ValidationError("Неизвестное действие.")


@homework_required
@require_http_methods(["GET", "POST"])
def order_homeworkers(request, order_pk):
    order = get_object_or_404(visible_orders(request.user), pk=order_pk)
    seamstresses = Seamstress.objects.filter(is_active=True)
    if request.user.is_chief:
        seamstresses = seamstresses.filter(
            memberships__brigade__workshop=request.user.workshop, memberships__is_active=True
        ).distinct()
    if request.method == "POST":
        try:
            result = _save(order, request.user, request.POST, seamstresses)
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        except (TypeError, ValueError):
            messages.error(request, "Проверьте количество и выбранные значения.")
        else:
            messages.success(request, result)
        return redirect("order_homeworkers", order_pk=order.pk)

    contracts = order.homework_contracts.select_related("item", "seamstress").prefetch_related(
        "operations", "work", "payments", "rate_changes"
    )
    summary = []
    for contract in contracts:
        accepted = sum((w.amount for w in contract.work.all() if w.status == HomeworkWork.Status.ACCEPTED), Decimal(0))
        pending = sum((w.amount for w in contract.work.all() if w.status == HomeworkWork.Status.PENDING), Decimal(0))
        paid = sum((p.amount for p in contract.payments.all()), Decimal(0))
        summary.append({
            "contract": contract, "accepted": accepted, "pending": pending, "paid": paid, "balance": accepted - paid,
            "work_id": uuid4(), "payment_id": uuid4(),
        })
    return render(request, "payroll/homeworkers.html", {
        "order": order, "items": order.items.prefetch_related("operations"), "seamstresses": seamstresses,
        "contracts": summary, "methods": PayoutMethod.choices, "today": timezone.localdate(),
    })
