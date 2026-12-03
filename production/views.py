from datetime import date

from django.contrib import messages
from decimal import Decimal, InvalidOperation

from django.core.exceptions import PermissionDenied
from django.db.models import DecimalField, ExpressionWrapper, F, Sum
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, render, redirect
from django.urls import reverse
from django.utils.text import slugify
from django.views.decorators.http import require_http_methods

from journal.services import item_progress
from journal.views import role_required, staff_required

from . import importer, ratesheet
from .calc import SHOP_PCTS, CalcError, estimate
from .models import OrderItem, OrderStatus, ProductTemplate
from .services import template_totals
from .utils import format_hms
from .scope import visible_orders


ORDER_TABS = ("params", "items")


def order_total_expr():
    """Сумма заказа: цена заказчика × количество по всем изделиям."""
    return Sum(
        ExpressionWrapper(F("items__customer_price") * F("items__qty"), output_field=DecimalField(max_digits=16, decimal_places=2))
    )


@staff_required
def order_list(request):
    status = request.GET.get("status", "")
    orders = visible_orders(request.user).select_related("client", "workshop").annotate(total=order_total_expr())
    if status in OrderStatus.values:
        orders = orders.filter(status=status)
    orders = list(orders)
    show_prices = request.user.role == "admin"  # цены заказчика видит только администратор
    grand_total = sum((o.total for o in orders if o.total is not None), Decimal("0")) if show_prices else None
    return render(request, "production/order_list.html", {
        "orders": orders, "status": status, "statuses": OrderStatus.choices,
        "show_prices": show_prices, "grand_total": grand_total,
    })


@staff_required
@require_http_methods(["GET", "POST"])
def order_detail(request, pk):
    user = request.user
    order = get_object_or_404(visible_orders(user).select_related("client", "workshop"), pk=pk)
    can_edit = user.role in ("admin", "chief")
    tab = request.GET.get("tab") if request.method == "GET" else request.POST.get("tab")
    tab = tab if tab in ORDER_TABS else "params"
    here = f"{reverse('order_detail', args=[order.pk])}?tab={tab}"
    if request.method == "POST":
        if not can_edit:
            raise PermissionDenied
        # сохраняются только присланные поля: форма вкладки не должна стирать данные другой вкладки
        fields = []
        if "due_date" in request.POST:
            raw_date = request.POST["due_date"]
            try:
                order.due_date = date.fromisoformat(raw_date) if raw_date else None
            except ValueError:
                messages.error(request, "Неверная дата.")
                return redirect(here)
            fields.append("due_date")
        status = request.POST.get("status", "")
        if status in OrderStatus.values:
            order.status = status
            fields.append("status")
        if "comment" in request.POST:
            order.comment = request.POST["comment"].strip()
            fields.append("comment")
        if fields:
            order.save(update_fields=fields)
        for item in order.items.all():
            raw = request.POST.get(f"qty_{item.pk}", "")
            if raw.isdigit() and int(raw) > 0 and int(raw) != item.qty:
                item.qty = int(raw)
                item.save(update_fields=["qty"])
        messages.success(request, "Заказ сохранён.")
        return redirect(here)
    show_prices = user.role == "admin"
    item_list = list(order.items.all())
    context = {
        "order": order, "tab": tab, "can_edit": can_edit, "show_prices": show_prices,
        "statuses": OrderStatus.choices, "items_count": len(item_list),
    }
    if show_prices:
        context["total"] = sum((i.customer_price * i.qty for i in item_list), Decimal("0"))
    if tab == "items":
        rows = [{"item": i, "sum": i.customer_price * i.qty, "progress": item_progress(i)} for i in item_list]
        context.update(items=rows, qty_total=sum(i.qty for i in item_list))
    return render(request, "production/order_detail.html", context)


# ---------------------------------------------------------------- таблица расценок

admin_required = role_required("admin")


def _xlsx_response(sheet, code):
    response = HttpResponse(ratesheet.to_xlsx(sheet), content_type=ratesheet.XLSX_TYPE)
    response["Content-Disposition"] = f'attachment; filename="rascenki-{slugify(code) or "tehkarta"}.xlsx"'
    return response


@staff_required
def item_ratesheet(request, order_pk, item_pk):
    """Таблица расценок изделия заказа: печать или Excel. Цен заказчика в ней нет, её видят все, кто видит заказ."""
    order = get_object_or_404(visible_orders(request.user), pk=order_pk)
    item = get_object_or_404(OrderItem.objects.select_related("template"), pk=item_pk, order=order)
    sheet = ratesheet.sheet_for_item(item)
    if request.GET.get("export") == "xlsx":
        return _xlsx_response(sheet, item.template.code if item.template_id else str(item.pk))
    return render(request, "production/ratesheet.html", {
        "sheet": sheet, "back_url": reverse("order_detail", args=[order.pk]), "form": None,
    })


@admin_required
def techcard_list(request):
    items = []
    for t in ProductTemplate.objects.all():
        totals = template_totals(t)
        items.append({"template": t, "totals": {**totals, "time": format_hms(totals["seconds"])}})
    return render(request, "production/techcard_list.html", {"items": items})


def _decimal(raw, label):
    try:
        return Decimal(str(raw).strip().replace(",", ".").replace(" ", "").replace("%", ""))
    except InvalidOperation:
        raise CalcError(f"«{label}»: введите число.")


@admin_required
def techcard_ratesheet(request, pk):
    """Таблица расценок техкарты: расценки считаются по введённой цене заказчика, налогу, раскрою и проценту цеха."""
    template = get_object_or_404(ProductTemplate, pk=pk)
    values = {
        "customer_price": request.GET.get("customer_price", "").strip(),
        "tax_pct": request.GET.get("tax_pct", "0").strip() or "0",
        "cutting_cost": request.GET.get("cutting_cost", "0").strip() or "0",
        "shop_pct": request.GET.get("shop_pct", "65").strip() or "65",
    }
    totals = template_totals(template)
    sheet, error = None, None
    if not template.operations.exists():
        error = "В техкарте нет операций: добавьте их в разделе «Техкарты»."
    else:
        if values["customer_price"]:
            try:
                sheet = ratesheet.sheet_for_template(
                    template,
                    _decimal(values["customer_price"], "Цена заказчика"),
                    _decimal(values["tax_pct"], "Налог"),
                    _decimal(values["cutting_cost"], "Раскрой"),
                    _decimal(values["shop_pct"], "Процент цеха"),
                )
            except CalcError as exc:
                error = str(exc)
        if sheet is None:  # расценки не посчитаны: таблица с пустыми ячейками для ручного ввода
            sheet = ratesheet.blank_sheet_for_template(template)
    if sheet and request.GET.get("export") == "xlsx":
        return _xlsx_response(sheet, template.code)
    return render(request, "production/ratesheet.html", {
        "sheet": sheet, "error": error, "back_url": reverse("techcard_list"),
        "form": {"values": values, "template": template},
        "totals": {**totals, "time": format_hms(totals["seconds"])},
    })


# ---------------------------------------------------------------- калькулятор: сколько денег пойдёт в цех

@admin_required
def shop_calculator(request):
    custom = request.GET.get("custom_pct", "").strip()  # процент, введённый вручную; перекрывает кнопки
    picked = request.GET.get("shop_pct", "").strip()
    picked = int(picked) if picked.isdigit() and int(picked) in SHOP_PCTS else 60
    values = {
        "customer_price": request.GET.get("customer_price", "").strip(),
        "tax_pct": request.GET.get("tax_pct", "8").strip() or "8",
        "cutting_cost": request.GET.get("cutting_cost", "15").strip() or "15",
        "shop_pct": None if custom else picked,
        "custom_pct": custom,
    }
    result, rows, error = None, [], None
    if values["customer_price"]:
        try:
            price = _decimal(values["customer_price"], "Цена единицы")
            tax = _decimal(values["tax_pct"], "Налог")
            cutting = _decimal(values["cutting_cost"], "Раскрой")
            pct = _decimal(custom, "Свой процент") if custom else picked
            result = estimate(price, tax, cutting, pct)
            pcts = sorted(set(SHOP_PCTS) | {Decimal(pct)})
            rows = [estimate(price, tax, cutting, p) for p in pcts]
        except CalcError as exc:
            error = str(exc)
    return render(request, "production/calculator.html", {
        "values": values, "result": result, "rows": rows, "error": error, "pcts": SHOP_PCTS,
        "changed": values["tax_pct"] != "8" or values["cutting_cost"] != "15",
    })


# ---------------------------------------------------------------- импорт техкарты из Excel

import_required = role_required("admin")
MAX_IMPORT_BYTES = 5 * 1024 * 1024
SESSION_KEY = "import_preview"


@import_required
@require_http_methods(["GET", "POST"])
def import_upload(request):
    error = None
    if request.method == "POST":
        upload = request.FILES.get("file")
        if upload is None:
            error = "Выберите файл."
        elif not upload.name.lower().endswith(".xlsx"):
            error = "Нужен файл Excel (.xlsx). В Google Таблицах: Файл → Скачать → Microsoft Excel."
        elif upload.size > MAX_IMPORT_BYTES:
            error = "Файл больше 5 МБ."
        else:
            try:
                parsed = importer.parse_workbook(upload, request.POST.get("sheet") or None)
            except importer.ImportFailure as exc:
                error = str(exc)
            else:
                request.session[SESSION_KEY] = parsed.to_json()
                return redirect("import_preview")
    return render(request, "production/import_upload.html", {"error": error})


@import_required
@require_http_methods(["GET", "POST"])
def import_preview(request):
    raw = request.session.get(SESSION_KEY)
    if not raw:
        return redirect("import_upload")
    parsed = importer.ParsedSheet.from_json(raw)
    error = None
    if request.method == "POST":
        try:
            template = importer.save_techcard(
                parsed, request.POST.get("code"), request.POST.get("name"), replace=request.POST.get("replace") == "1"
            )
        except importer.ImportFailure as exc:
            error = str(exc)
        else:
            request.session.pop(SESSION_KEY, None)
            messages.success(request, f"Техкарта «{template}» сохранена: операций {template.operations.count()}.")
            return redirect(reverse("admin:production_producttemplate_change", args=[template.pk]))
    code = request.POST.get("code", parsed.code) if request.method == "POST" else parsed.code
    name = request.POST.get("name", parsed.name) if request.method == "POST" else parsed.name
    return render(
        request,
        "production/import_preview.html",
        {
            "parsed": parsed,
            "comparison": importer.compare_with_sheet(parsed),
            "code": code,
            "name": name,
            "exists": ProductTemplate.objects.filter(code=code).exists(),
            "error": error,
        },
    )
