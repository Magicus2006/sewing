from datetime import date

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, render, redirect
from django.views.decorators.http import require_http_methods

from journal.services import item_progress
from journal.views import staff_required

from .models import OrderStatus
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
