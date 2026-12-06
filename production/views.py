import json
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError
from django.db.models import DecimalField, ExpressionWrapper, F, Q, Sum
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, render, redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify
from django.views.decorators.http import require_http_methods

from journal.models import EntryStatus, WorkEntry
from journal.scope import manageable_entries
from journal.services import bottlenecks, item_bottleneck, item_percent, item_progress, order_percent
from journal.views import role_required, staff_required

from . import importer, itemform, ratesheet
from .history import EditError, apply_operations, history_rows, rows_from_snapshot, update_price_qty
from .calc import SHOP_PCTS, CalcError, estimate
from .models import Order, OrderItem, OrderStatus, ProductTemplate, TechCardRevision
from .numbering import next_number, suggest_prefix
from .scope import visible_orders
from .services import create_item, template_totals
from .utils import deadline_info, format_hms


ORDER_TABS = ("params", "items")


def order_total_expr():
    """Сумма заказа: цена заказчика × количество по всем изделиям."""
    return Sum(
        ExpressionWrapper(F("items__customer_price") * F("items__qty"), output_field=DecimalField(max_digits=16, decimal_places=2))
    )


@staff_required
def order_list(request):
    status = request.GET.get("status", "")
    deadline_filter = request.GET.get("deadline", "")
    search = request.GET.get("q", "").strip()
    orders_qs = (
        visible_orders(request.user)
        .select_related("client", "workshop")
        .prefetch_related("items__operations")
        .annotate(total=order_total_expr())
    )
    if status in OrderStatus.values:
        orders_qs = orders_qs.filter(status=status)
    if search:
        search_filter = Q(title__icontains=search) | Q(client__name__icontains=search)
        if search.isdigit():
            search_filter |= Q(pk=int(search))
        orders_qs = orders_qs.filter(search_filter)
    if request.user.role == "admin":
        today = timezone.localdate()
        active_statuses = (OrderStatus.NEW, OrderStatus.IN_PROGRESS)
        if deadline_filter == "overdue":
            orders_qs = orders_qs.filter(status__in=active_statuses, due_date__lt=today)
        elif deadline_filter == "soon":
            orders_qs = orders_qs.filter(
                status__in=active_statuses, due_date__gte=today, due_date__lte=today + timedelta(days=3)
            )
        elif deadline_filter == "attention":
            orders_qs = orders_qs.filter(
                status__in=active_statuses, due_date__lte=today + timedelta(days=3)
            )
    orders = list(orders_qs.order_by(F("due_date").asc(nulls_last=True), "-created_at"))

    # Собираем выработку одним запросом для всех изделий списка, а не отдельно для каждой строки.
    item_ids = [item.pk for order in orders for item in order.items.all()]
    totals_by_operation = {}
    if item_ids:
        rows = (
            WorkEntry.objects.filter(item_operation__item_id__in=item_ids)
            .exclude(status=EntryStatus.CANCELLED)
            .values("item_operation_id", "status")
            .annotate(total=Sum("qty"))
        )
        for row in rows:
            totals_by_operation.setdefault(row["item_operation_id"], {})[row["status"]] = row["total"] or 0

    today = timezone.localdate()
    for order in orders:
        pairs = []
        for item in order.items.all():
            progress = []
            for op in item.operations.all():
                totals = totals_by_operation.get(op.pk, {})
                confirmed = totals.get(EntryStatus.CONFIRMED, 0)
                pending = totals.get(EntryStatus.PENDING, 0)
                progress.append({
                    "op": op,
                    "confirmed": confirmed,
                    "pending": pending,
                    "remaining": item.qty - confirmed - pending,
                    "percent": min(100, round(confirmed * 100 / item.qty)) if item.qty else 0,
                })
            pairs.append((item, progress))
        order.progress_percent = order_percent(pairs)
        order.items_count = len(pairs)
        order.deadline = deadline_info(order.due_date, order.status, today)

    show_prices = request.user.role == "admin"
    grand_total = sum((o.total for o in orders if o.total is not None), Decimal("0")) if show_prices else None
    return render(request, "production/order_list.html", {
        "orders": orders,
        "status": status,
        "statuses": OrderStatus.choices,
        "deadline_filter": deadline_filter,
        "search": search,
        "show_prices": show_prices,
        "grand_total": grand_total,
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
        messages.success(request, "Заказ сохранён.")
        return redirect(here)
    show_prices = user.role == "admin"
    item_list = list(order.items.all())
    pairs = [(i, item_progress(i)) for i in item_list]
    context = {
        "order": order, "tab": tab, "can_edit": can_edit, "show_prices": show_prices,
        "statuses": OrderStatus.choices, "items_count": len(item_list),
        # сводка в шапке: общий процент, срок, записи на подтверждение
        "overall_percent": order_percent(pairs),
        "deadline": deadline_info(order.due_date, order.status, timezone.localdate()),
        "pending_count": manageable_entries(user).filter(
            status=EntryStatus.PENDING, item_operation__item__order=order).count(),
        "can_add_entry": order.status in (OrderStatus.NEW, OrderStatus.IN_PROGRESS),
        "return_url": request.get_full_path(),
    }
    if show_prices:
        context["total"] = sum((i.customer_price * i.qty for i in item_list), Decimal("0"))
    if tab == "items":
        rows = [{"item": i, "sum": i.customer_price * i.qty, "percent": item_percent(i, prog), "bn": item_bottleneck(prog)}
                for i, prog in pairs]
        context.update(items=rows, qty_total=sum(i.qty for i in item_list), bottlenecks=bottlenecks(pairs))
    return render(request, "production/order_detail.html", context)


@staff_required
@require_http_methods(["GET", "POST"])
def item_detail(request, order_pk, item_pk):
    """Страница изделия: параметры, смена цены и количества, техкарта с ходом работ по операциям.

    Администратор меняет цену, количество и сумму, начальник цеха только количество (цен он не видит).
    """
    user = request.user
    order = get_object_or_404(visible_orders(user).select_related("client", "workshop"), pk=order_pk)
    item = get_object_or_404(OrderItem.objects.select_related("template"), pk=item_pk, order=order)
    show_prices = user.role == "admin"
    can_edit = user.role in ("admin", "chief")
    form_values = {"customer_price": str(item.customer_price).replace(".", ","), "qty": str(item.qty),
                   "total": str((item.customer_price * item.qty).quantize(Decimal("0.01"))).replace(".", ","), "edited": ""}
    form_errors = {}
    if request.method == "POST":
        if not can_edit:
            raise PermissionDenied
        posted = {k: request.POST.get(k, "").strip() for k in ("customer_price", "qty", "total", "edited")}
        if not show_prices:   # начальник цеха цену не видит и не меняет: она остаётся прежней
            posted.update(customer_price=form_values["customer_price"], total="", edited="price")
        form_values = posted
        price, qty = itemform.parse_price_qty(form_values, form_errors)
        if not form_errors:
            try:
                revision = update_price_qty(item, price, qty, user)
            except CalcError as exc:
                form_errors["customer_price"] = str(exc)
                item.refresh_from_db()
            else:
                messages.success(request, "Изменения сохранены." if revision else "Изменений нет.")
                return redirect("item_detail", order_pk=order.pk, item_pk=item.pk)
    progress = item_progress(item)
    active_operations = [p for p in progress if p["remaining"] > 0]
    progress_summary = {
        "confirmed": sum(p["confirmed"] for p in progress),
        "pending": sum(p["pending"] for p in progress),
        "remaining": sum(max(0, p["remaining"]) for p in progress),
        "completed_operations": sum(1 for p in progress if p["remaining"] <= 0),
        "operations_count": len(progress),
    }
    next_operation = active_operations[0] if active_operations else None
    return render(request, "production/item_detail.html", {
        "order": order, "item": item, "progress": progress, "percent": item_percent(item, progress),
        "progress_summary": progress_summary, "next_operation": next_operation,
        "show_prices": show_prices, "can_edit": can_edit, "total": item.customer_price * item.qty if show_prices else None,
        "rates_total": sum((p["op"].rate for p in progress), Decimal("0")),
        "revisions_count": item.revisions.count(), "form_values": form_values, "form_errors": form_errors,
        "has_work": WorkEntry.objects.filter(item_operation__item=item).exists(),
        "return_url": request.get_full_path(),
        "bottleneck": item_bottleneck(progress), "can_add_entry": order.status in (OrderStatus.NEW, OrderStatus.IN_PROGRESS),
    }, status=400 if form_errors else 200)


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


# ---------------------------------------------------------------- новое изделие в заказе

def _source_options():
    """Откуда можно скопировать техкарту: готовые техкарты и изделия из других заказов."""
    templates = [{"value": f"template:{t.pk}", "label": f"{t.code} {t.name}"} for t in ProductTemplate.objects.all()]
    items = []
    qs = (OrderItem.objects.filter(operations__isnull=False).select_related("order").distinct().order_by("-pk")[:300])
    for i in qs:
        items.append({"value": f"item:{i.pk}", "label": f"{i.number or '—'} · {i.name} · {i.order.title}"})
    return templates, items


def _ops_payload(ops, with_ids=False):
    return [
        {**({"id": o.pk} if with_ids else {}), "name": o.name, "sample_time_sec": o.sample_time_sec, "sample_qty": o.sample_qty, "mode": o.mode,
         "fixed_rate": str(o.fixed_rate).replace(".", ",") if o.fixed_rate is not None else ""}
        for o in ops
    ]


@admin_required
@require_http_methods(["GET", "POST"])
def item_add(request, order_pk):
    """Окно «Новое изделие»: вкладка «Основные параметры» и вкладка «Тех. карта»."""
    order = get_object_or_404(Order.objects.select_related("client"), pk=order_pk)
    client = order.client
    if request.method == "POST":
        cleaned, errors, values = itemform.parse(request.POST, client)
        if cleaned:
            try:
                item = create_item(order, user=request.user, **cleaned)
            except CalcError as exc:
                # ошибка по операции показывается на вкладке техкарты, остальное (цена, налог, процент) на основной
                errors["operations" if str(exc).startswith("Операция") else "customer_price"] = str(exc)
            except IntegrityError:
                errors["number"] = "Этот номер только что заняли. Выберите другой."
            else:
                messages.success(request, f"Изделие {item.number} «{item.name}» добавлено.")
                return redirect(f"{reverse('order_detail', args=[order.pk])}?tab=items")
        try:
            ops = json.loads(values["operations"] or "[]")
        except ValueError:
            ops = []
        tab = itemform.first_error_tab(errors)
    else:
        values = {"name": "", "number": next_number(client), "customer_price": "", "qty": "1", "total": "", "edited": "",
                  "template_id": "", "tax_pct": "8", "cutting_cost": "15", "shop_pct": "60"}
        errors, ops, tab = {}, [], "params"
    templates, items = _source_options()
    return render(request, "production/item_add.html", {
        "order": order, "client": client, "values": values, "errors": errors, "ops": ops, "tab": tab,
        "template_options": templates, "item_options": items, "suggested_prefix": client.prefix or suggest_prefix(client),
        "ops_url": reverse("item_ops_source"),
    })


@admin_required
@require_http_methods(["GET", "POST"])
def item_techcard_edit(request, order_pk, item_pk):
    """Правка техкарты изделия. Каждое сохранение с изменениями создаёт новую версию в истории."""
    order = get_object_or_404(Order.objects.select_related("client"), pk=order_pk)
    item = get_object_or_404(OrderItem, pk=item_pk, order=order)
    errors = {}
    if request.method == "POST":
        raw = request.POST.get("operations", "")
        ops = itemform.parse_operations(raw, errors)
        note = request.POST.get("note", "").strip()
        if not errors:
            try:
                revision = apply_operations(item, ops, request.user, note)
            except (EditError, CalcError) as exc:
                errors["operations"] = str(exc)
            else:
                if revision:
                    messages.success(request, f"Техкарта сохранена, версия {revision.number}.")
                else:
                    messages.info(request, "Изменений нет, новая версия не создана.")
                return redirect("item_detail", order_pk=order.pk, item_pk=item.pk)
        try:
            current = json.loads(raw or "[]")
        except ValueError:
            current = []
    else:
        note = ""
        current = _ops_payload(item.operations.order_by("seq"), with_ids=True)
    templates, items = _source_options()
    return render(request, "production/item_techcard_edit.html", {
        "order": order, "item": item, "ops": current, "errors": errors, "note": note,
        "template_options": templates, "item_options": [o for o in items if o["value"] != f"item:{item.pk}"],
        "ops_url": reverse("item_ops_source"),
        "entries_count": WorkEntry.objects.filter(item_operation__item=item).count(),
    })


@staff_required
def item_techcard_history(request, order_pk, item_pk):
    """История версий техкарты изделия: кто, когда и что изменил."""
    order = get_object_or_404(visible_orders(request.user).select_related("client"), pk=order_pk)
    item = get_object_or_404(OrderItem, pk=item_pk, order=order)
    rows = history_rows(item)
    return render(request, "production/item_techcard_history.html", {
        "order": order, "item": item, "rows": rows, "can_restore": request.user.role == "admin",
        "latest_number": rows[0]["rev"].number if rows else None,
    })


@admin_required
@require_http_methods(["POST"])
def item_techcard_restore(request, order_pk, item_pk, rev_pk):
    """Возврат к старой версии: операции приводятся к её составу, результат записывается как новая версия."""
    order = get_object_or_404(Order, pk=order_pk)
    item = get_object_or_404(OrderItem, pk=item_pk, order=order)
    rev = get_object_or_404(TechCardRevision, pk=rev_pk, item=item)
    back = redirect("item_techcard_history", order_pk=order.pk, item_pk=item.pk)
    try:
        new = apply_operations(item, rows_from_snapshot(rev.snapshot), request.user, f"Возврат к версии {rev.number}")
    except (EditError, CalcError) as exc:
        messages.error(request, str(exc))
        return back
    if new:
        messages.success(request, f"Техкарта возвращена к версии {rev.number}, записана версия {new.number}.")
    else:
        messages.info(request, f"Техкарта уже совпадает с версией {rev.number}.")
    return back


@admin_required
def item_ops_source(request):
    """JSON с операциями техкарты или изделия: для кнопок «Скопировать» в окне нового изделия."""
    kind, pk = request.GET.get("kind", ""), request.GET.get("id", "")
    if not pk.isdigit() or kind not in ("template", "item"):
        return JsonResponse({"error": "Неверный запрос."}, status=400)
    if kind == "template":
        src = get_object_or_404(ProductTemplate, pk=int(pk))
        ops, name, template_id = src.operations.order_by("seq"), src.name, src.pk
    else:
        src = get_object_or_404(OrderItem, pk=int(pk))
        ops, name, template_id = src.operations.order_by("seq"), src.name, src.template_id
    return JsonResponse({"name": name, "template_id": template_id, "ops": _ops_payload(ops)})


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
