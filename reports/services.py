"""Отчёты администратора: рентабельность заказов, остатки операций, зарплата за период."""
from decimal import Decimal

from django.db.models import Sum

from journal.models import EntryStatus, WorkEntry
from journal.services import item_progress, quantities_by_operation
from payroll.models import HomeworkWork
from production.calc import CalcError, estimate
from production.models import Order, OrderItem
from production.services import calculation_for_item

ZERO = Decimal("0")
CENT = Decimal("0.01")


def money(v):
    return Decimal(v).quantize(CENT)


def orders_profitability(status=None, workshop_id=None):
    """По каждому заказу: выручка, налог, раскрой, фонд цеха по плану, начислено по факту, маржа до материалов."""
    orders = Order.objects.select_related("client", "workshop").prefetch_related("items__operations")
    if status:
        orders = orders.filter(status=status)
    if workshop_id:
        orders = orders.filter(workshop_id=workshop_id)
    wages = {
        r["item_operation__item__order_id"]: r["t"] or ZERO
        for r in WorkEntry.objects.filter(status=EntryStatus.CONFIRMED)
        .values("item_operation__item__order_id")
        .annotate(t=Sum("amount"))
    }
    for row in HomeworkWork.objects.filter(status=HomeworkWork.Status.ACCEPTED).values("contract__order_id").annotate(t=Sum("amount")):
        order_id = row["contract__order_id"]
        wages[order_id] = wages.get(order_id, ZERO) + row["t"]
    rows = []
    for order in orders:
        revenue = tax = cutting = fund = ZERO
        problems = []
        units = 0
        for item in order.items.all():
            units += item.qty
            revenue += item.customer_price * item.qty
            cutting += item.cutting_cost * item.qty
            try:
                unit = estimate(item.customer_price, item.tax_pct, item.cutting_cost, item.shop_pct)
                tax += unit.tax * item.qty
                fund += calculation_for_item(item).shop_fund * item.qty
            except CalcError as exc:
                problems.append(f"{item.name}: {exc}")
        paid_work = wages.get(order.pk, ZERO)
        plan_margin = revenue - tax - cutting - fund
        fact_margin = revenue - tax - cutting - paid_work
        rows.append(
            {
                "order": order,
                "units": units,
                "revenue": money(revenue),
                "tax": money(tax),
                "cutting": money(cutting),
                "fund": money(fund),
                "wages": money(paid_work),
                "fund_left": money(fund - paid_work),
                "plan_margin": money(plan_margin),
                "fact_margin": money(fact_margin),
                "problems": problems,
            }
        )
    totals = {
        k: sum((r[k] for r in rows), ZERO)
        for k in ("revenue", "tax", "cutting", "fund", "wages", "fund_left", "plan_margin", "fact_margin")
    }
    return rows, totals


def remaining_operations(order_id=None, workshop_id=None, only_open=True):
    items = OrderItem.objects.select_related("order__client", "order__workshop").prefetch_related("operations")
    if order_id:
        items = items.filter(order_id=order_id)
    if workshop_id:
        items = items.filter(order__workshop_id=workshop_id)
    if only_open:
        items = items.filter(order__status__in=["new", "in_progress"])
    rows = []
    items = list(items.order_by("order__title", "name"))
    totals = quantities_by_operation([item.pk for item in items])
    for item in items:
        for p in item_progress(item, totals):
            if only_open and p["remaining"] <= 0 and p["pending"] <= 0:
                continue
            rows.append(
                {
                    "order": item.order,
                    "item": item,
                    "op": p["op"],
                    "total": item.qty,
                    "confirmed": p["confirmed"],
                    "pending": p["pending"],
                    "remaining": max(p["remaining"], 0),
                    "rate": p["op"].rate,
                    "amount": money(p["op"].rate * max(p["remaining"], 0)),
                }
            )
    total_amount = sum((r["amount"] for r in rows), ZERO)
    return rows, total_amount


def wages_for_period(date_from, date_to, workshop_id=None):
    qs = WorkEntry.objects.exclude(status=EntryStatus.CANCELLED).filter(entry_date__range=(date_from, date_to))
    if workshop_id:
        qs = qs.filter(brigade__workshop_id=workshop_id)
    rows = {}
    for r in qs.values("seamstress_id", "seamstress__full_name", "status").annotate(t=Sum("amount"), q=Sum("qty")):
        row = rows.setdefault(
            r["seamstress_id"], {"name": r["seamstress__full_name"], "confirmed": ZERO, "pending": ZERO, "pieces": 0}
        )
        if r["status"] == EntryStatus.CONFIRMED:
            row["confirmed"] += r["t"] or ZERO
            row["pieces"] += r["q"] or 0
        else:
            row["pending"] += r["t"] or ZERO
    homework = HomeworkWork.objects.filter(work_date__range=(date_from, date_to)).exclude(status=HomeworkWork.Status.CANCELLED)
    if workshop_id:
        homework = homework.filter(contract__order__workshop_id=workshop_id)
    for r in homework.values("contract__seamstress_id", "contract__seamstress__full_name", "status").annotate(
        t=Sum("amount"), q=Sum("quantity")
    ):
        row = rows.setdefault(
            r["contract__seamstress_id"],
            {"name": r["contract__seamstress__full_name"], "confirmed": ZERO, "pending": ZERO, "pieces": 0},
        )
        if r["status"] == HomeworkWork.Status.ACCEPTED:
            row["confirmed"] += r["t"]
            row["pieces"] += r["q"]
        else:
            row["pending"] += r["t"]
    result = sorted(rows.values(), key=lambda r: r["name"])
    totals = {"confirmed": sum((r["confirmed"] for r in result), ZERO), "pending": sum((r["pending"] for r in result), ZERO),
              "pieces": sum(r["pieces"] for r in result)}
    return result, totals
