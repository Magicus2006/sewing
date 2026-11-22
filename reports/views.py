from datetime import date

from django.shortcuts import render
from django.utils import timezone

from journal.views import role_required
from org.models import Workshop
from production.models import Order, OrderStatus

from . import services
from .xlsx import workbook_response

admin_only = role_required("admin")


def _int(value):
    return int(value) if str(value or "").isdigit() else None


def _date(value, default):
    try:
        return date.fromisoformat(value) if value else default
    except ValueError:
        return default


@admin_only
def index(request):
    return render(request, "reports/index.html")


@admin_only
def orders_report(request):
    status = request.GET.get("status") if request.GET.get("status") in OrderStatus.values else ""
    workshop_id = _int(request.GET.get("workshop"))
    rows, totals = services.orders_profitability(status or None, workshop_id)
    if request.GET.get("export") == "xlsx":
        headers = ["Заказ", "Клиент", "Цех", "Статус", "Изделий, шт", "Выручка", "Налог", "Раскрой", "Фонд цеха (план)",
                   "Начислено (факт)", "Остаток фонда", "Маржа по плану", "Маржа по факту"]
        data = [[r["order"].title, r["order"].client.name, r["order"].workshop.name, r["order"].get_status_display(), r["units"],
                 r["revenue"], r["tax"], r["cutting"], r["fund"], r["wages"], r["fund_left"], r["plan_margin"], r["fact_margin"]]
                for r in rows]
        t = totals
        return workbook_response(
            "rentabelnost-zakazov", "Рентабельность заказов", headers, data,
            ["Итого", "", "", "", "", t["revenue"], t["tax"], t["cutting"], t["fund"], t["wages"], t["fund_left"], t["plan_margin"], t["fact_margin"]],
            money_columns=range(5, 13), subtitle="Маржа считается до материалов и накладных расходов",
        )
    return render(request, "reports/orders.html", {
        "rows": rows, "totals": totals, "status": status, "statuses": OrderStatus.choices,
        "workshops": Workshop.objects.all(), "workshop_id": workshop_id,
    })


@admin_only
def remaining_report(request):
    order_id = _int(request.GET.get("order"))
    workshop_id = _int(request.GET.get("workshop"))
    rows, total = services.remaining_operations(order_id, workshop_id)
    if request.GET.get("export") == "xlsx":
        headers = ["Заказ", "Изделие", "№", "Операция", "В заказе", "Подтверждено", "На проверке", "Осталось", "Расценка", "Сумма к начислению"]
        data = [[r["order"].title, r["item"].name, r["op"].seq, r["op"].name, r["total"], r["confirmed"], r["pending"],
                 r["remaining"], r["rate"], r["amount"]] for r in rows]
        return workbook_response("ostatki-operaciy", "Остатки операций", headers, data,
                                 ["Итого", "", "", "", "", "", "", "", "", total], money_columns=(8, 9))
    return render(request, "reports/remaining.html", {
        "rows": rows, "total": total, "order_id": order_id, "workshop_id": workshop_id,
        "orders": Order.objects.filter(status__in=["new", "in_progress"]), "workshops": Workshop.objects.all(),
    })


@admin_only
def wages_report(request):
    today = timezone.localdate()
    date_from = _date(request.GET.get("from"), today.replace(day=1))
    date_to = _date(request.GET.get("to"), today)
    workshop_id = _int(request.GET.get("workshop"))
    rows, totals = services.wages_for_period(date_from, date_to, workshop_id)
    if request.GET.get("export") == "xlsx":
        data = [[r["name"], r["pieces"], r["confirmed"], r["pending"]] for r in rows]
        return workbook_response(
            "zarplata-za-period", "Зарплата за период", ["Швея", "Штук (подтверждено)", "Начислено", "Ждёт подтверждения"], data,
            ["Итого", totals["pieces"], totals["confirmed"], totals["pending"]], money_columns=(2, 3),
            subtitle=f"{date_from:%d.%m.%Y} — {date_to:%d.%m.%Y}",
        )
    return render(request, "reports/wages.html", {
        "rows": rows, "totals": totals, "date_from": date_from, "date_to": date_to,
        "workshops": Workshop.objects.all(), "workshop_id": workshop_id,
    })
