from decimal import Decimal, InvalidOperation
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from journal.views import role_required
from org.models import Seamstress
from production.models import Order, OrderItem
from production.scope import visible_orders
from .models import HomeworkContract, HomeworkContractOperation, HomeworkPayment, HomeworkRateChange, HomeworkRateMode, HomeworkWork, PayoutMethod

homework_required = role_required("admin", "chief")


def _money(raw, label="Цена"):
    try:
        value = Decimal(str(raw).replace(" ", "").replace(",", ".")).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        raise ValidationError(f"{label}: укажите корректную сумму.")
    if value < 0 or value > Decimal("10000000"):
        raise ValidationError(f"{label}: сумма вне допустимого диапазона.")
    return value


@homework_required
@require_http_methods(["GET", "POST"])
def order_homeworkers(request, order_pk):
    order = get_object_or_404(visible_orders(request.user), pk=order_pk)
    items = list(order.items.prefetch_related("operations"))
    if request.user.role == "chief":
        seamstresses = Seamstress.objects.filter(memberships__brigade__workshop=request.user.workshop, is_active=True).distinct()
    else:
        seamstresses = Seamstress.objects.filter(is_active=True)
    contracts = list(order.homework_contracts.select_related("item", "seamstress").prefetch_related("operations", "work", "payments", "rate_changes"))
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "contract":
                item = get_object_or_404(OrderItem, pk=request.POST.get("item"), order=order)
                seamstress = get_object_or_404(seamstresses, pk=request.POST.get("seamstress"))
                mode = request.POST.get("mode")
                if mode not in HomeworkRateMode.values:
                    raise ValidationError("Выберите способ расчёта.")
                contract = HomeworkContract.objects.create(
                    order=order, item=item, seamstress=seamstress, mode=mode,
                    agreed_at=request.POST.get("agreed_at") or timezone.localdate(),
                    package_name=request.POST.get("package_name", "").strip()[:200],
                    package_rate=_money(request.POST.get("package_rate", "0")) if mode == HomeworkRateMode.PACKAGE else None,
                    note=request.POST.get("note", "").strip(), created_by=request.user,
                )
                selected = set(request.POST.getlist("operations"))
                ops = list(item.operations.all())
                if not ops:
                    contract.delete()
                    raise ValidationError("У изделия нет операций в техкарте.")
                if mode == HomeworkRateMode.PACKAGE and not contract.package_name:
                    contract.delete()
                    raise ValidationError("Укажите название комплекса операций.")
                if mode == HomeworkRateMode.PACKAGE and not selected:
                    contract.delete()
                    raise ValidationError("Выберите операции комплекса.")
                for op in ops:
                    if mode == HomeworkRateMode.PACKAGE and str(op.pk) not in selected:
                        continue
                    raw_rate = request.POST.get(f"rate_{op.pk}", "").strip() or str(op.rate)
                    rate = _money(raw_rate, "Расценка")
                    HomeworkContractOperation.objects.create(contract=contract, item_operation=op, operation_name=op.name, rate=rate)
                messages.success(request, "Договорённость сохранена. Расценки зафиксированы.")
            elif action == "rate_update":
                contract = get_object_or_404(HomeworkContract.objects.prefetch_related("operations"), pk=request.POST.get("contract"), order=order, is_active=True)
                with transaction.atomic():
                    if contract.mode == HomeworkRateMode.PACKAGE:
                        new_rate = _money(request.POST.get("package_rate"), "Цена комплекса")
                        old_rate = contract.package_rate or Decimal("0")
                        if new_rate != old_rate:
                            HomeworkRateChange.objects.create(contract=contract, operation_name=contract.package_name or "Комплекс операций",
                                old_rate=old_rate, new_rate=new_rate, changed_by=request.user)
                            contract.package_rate = new_rate
                            contract.save(update_fields=["package_rate"])
                    else:
                        for operation in contract.operations.all():
                            raw = request.POST.get(f"rate_{operation.pk}")
                            if raw is None:
                                continue
                            new_rate = _money(raw, f"Расценка «{operation.operation_name}»")
                            if new_rate != operation.rate:
                                HomeworkRateChange.objects.create(contract=contract, operation=operation,
                                    operation_name=operation.operation_name, old_rate=operation.rate,
                                    new_rate=new_rate, changed_by=request.user)
                                operation.rate = new_rate
                                operation.save(update_fields=["rate"])
                messages.success(request, "Расценки обновлены. Ранее начисленные суммы не изменились.")
            elif action == "work":
                contract = get_object_or_404(HomeworkContract, pk=request.POST.get("contract"), order=order, is_active=True)
                qty = int(request.POST.get("quantity", "0"))
                already = contract.work.exclude(status=HomeworkWork.Status.CANCELLED).aggregate(v=Sum("quantity"))["v"] or 0
                if qty <= 0 or already + qty > contract.item.qty:
                    raise ValidationError(f"Можно сдать не больше {contract.item.qty - already} изделий по этой договорённости.")
                unit_rate = contract.package_rate if contract.mode == HomeworkRateMode.PACKAGE else sum((r.rate for r in contract.operations.all()), Decimal("0"))
                amount = (unit_rate * qty).quantize(Decimal("0.01"))
                HomeworkWork.objects.create(contract=contract, quantity=qty, amount=amount,
                    work_date=request.POST.get("work_date") or timezone.localdate(), note=request.POST.get("note", "")[:300], created_by=request.user)
                messages.success(request, f"Сдача добавлена на {amount} ₽. Ожидает приёмки.")
            elif action == "accept":
                work = get_object_or_404(HomeworkWork, pk=request.POST.get("work"), contract__order=order, status=HomeworkWork.Status.PENDING)
                work.status = HomeworkWork.Status.ACCEPTED
                work.confirmed_by = request.user
                work.confirmed_at = timezone.now()
                work.save(update_fields=["status", "confirmed_by", "confirmed_at"])
                messages.success(request, "Работа принята, сумма включена в начисления.")
            elif action == "pay":
                contract = get_object_or_404(HomeworkContract, pk=request.POST.get("contract"), order=order)
                amount = _money(request.POST.get("amount"), "Сумма выплаты")
                accepted = contract.work.filter(status=HomeworkWork.Status.ACCEPTED).aggregate(v=Sum("amount"))["v"] or Decimal("0")
                paid = contract.payments.aggregate(v=Sum("amount"))["v"] or Decimal("0")
                if amount <= 0 or amount > accepted - paid:
                    raise ValidationError(f"Можно выплатить не больше {accepted - paid} ₽.")
                HomeworkPayment.objects.create(contract=contract, amount=amount,
                    pay_date=request.POST.get("pay_date") or timezone.localdate(),
                    method=request.POST.get("method") if request.POST.get("method") in PayoutMethod.values else PayoutMethod.CASH,
                    comment=request.POST.get("comment", "")[:300], created_by=request.user)
                messages.success(request, f"Выплата {amount} ₽ записана по этому заказу.")
            else:
                raise ValidationError("Неизвестное действие.")
        except (ValueError, ValidationError) as exc:
            messages.error(request, "; ".join(exc.messages) if isinstance(exc, ValidationError) else "Проверьте количество.")
        return redirect("order_homeworkers", order_pk=order.pk)

    summary = []
    for c in contracts:
        accepted = sum((w.amount for w in c.work.all() if w.status == HomeworkWork.Status.ACCEPTED), Decimal("0"))
        pending = sum((w.amount for w in c.work.all() if w.status == HomeworkWork.Status.PENDING), Decimal("0"))
        paid = sum((p.amount for p in c.payments.all()), Decimal("0"))
        summary.append({"contract": c, "accepted": accepted, "pending": pending, "paid": paid, "balance": accepted - paid})
    return render(request, "payroll/homeworkers.html", {
        "order": order, "items": items, "seamstresses": seamstresses, "contracts": summary,
        "modes": HomeworkRateMode.choices, "methods": PayoutMethod.choices, "today": timezone.localdate(),
    })
