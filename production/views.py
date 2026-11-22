from datetime import date

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, render, redirect
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from journal.services import item_progress
from journal.views import role_required, staff_required

from . import importer
from .models import OrderStatus, ProductTemplate
from .scope import visible_orders


@staff_required
def order_list(request):
    status = request.GET.get("status", "")
    orders = visible_orders(request.user).select_related("client", "workshop")
    if status in OrderStatus.values:
        orders = orders.filter(status=status)
    return render(request, "production/order_list.html", {"orders": orders, "status": status, "statuses": OrderStatus.choices})


@staff_required
@require_http_methods(["GET", "POST"])
def order_detail(request, pk):
    user = request.user
    order = get_object_or_404(visible_orders(user).select_related("client", "workshop"), pk=pk)
    can_edit = user.role in ("admin", "chief")
    if request.method == "POST":
        if not can_edit:
            raise PermissionDenied
        raw_date = request.POST.get("due_date", "")
        try:
            order.due_date = date.fromisoformat(raw_date) if raw_date else None
        except ValueError:
            messages.error(request, "Неверная дата.")
            return redirect("order_detail", pk=order.pk)
        status = request.POST.get("status", order.status)
        if status in OrderStatus.values:
            order.status = status
        order.save(update_fields=["due_date", "status"])
        for item in order.items.all():
            raw = request.POST.get(f"qty_{item.pk}", "")
            if raw.isdigit() and int(raw) > 0 and int(raw) != item.qty:
                item.qty = int(raw)
                item.save(update_fields=["qty"])
        messages.success(request, "Заказ сохранён.")
        return redirect("order_detail", pk=order.pk)
    items = [{"item": item, "progress": item_progress(item)} for item in order.items.all()]
    return render(
        request,
        "production/order_detail.html",
        {"order": order, "items": items, "can_edit": can_edit, "show_prices": user.role == "admin", "statuses": OrderStatus.choices},
    )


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
