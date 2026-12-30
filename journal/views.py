from collections import defaultdict
from datetime import date
from decimal import Decimal
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Sum
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_http_methods

from org.models import Brigade, Seamstress, SeamstressBrigade, Workshop
from org.scope import visible_brigades, visible_seamstresses, visible_workshops
from production.models import ItemOperation, Order, OrderItem

from . import services
from .models import EntryStatus
from .scope import active_orders_for_workshops, manageable_entries, visible_entries


def role_required(*roles):
    def deco(view):
        @wraps(view)
        @login_required
        def wrapper(request, *args, **kwargs):
            if request.user.role not in roles:
                raise PermissionDenied
            return view(request, *args, **kwargs)

        return wrapper

    return deco


staff_required = role_required("admin", "chief", "master")
seamstress_required = role_required("seamstress")


def _parse_date(value, default):
    try:
        return date.fromisoformat(value) if value else default
    except ValueError:
        return default


def _error_text(exc):
    return "; ".join(exc.messages) if isinstance(exc, ValidationError) else str(exc)


# ---------------------------------------------------------------- швея: «Моя выработка»

@seamstress_required
def my_work(request):
    user = request.user
    brigades = list(visible_brigades(user).select_related("workshop"))
    workshop_ids = {b.workshop_id for b in brigades}
    items = (
        OrderItem.objects.filter(order__in=active_orders_for_workshops(workshop_ids))
        .select_related("order__client")
        .order_by("order__due_date", "order__title", "name")
    )
    today = timezone.localdate()
    month_entries = visible_entries(user).filter(entry_date__gte=today.replace(day=1)).exclude(status=EntryStatus.CANCELLED)
    by_status = {r["status"]: r["total"] or Decimal("0") for r in month_entries.values("status").annotate(total=Sum("amount"))}
    today_total = month_entries.filter(entry_date=today).aggregate(t=Sum("amount"))["t"] or Decimal("0")
    recent = visible_entries(user).filter(entry_date__gte=today.replace(day=1)).order_by("-entry_date", "-id")[:30]
    return render(
        request,
        "journal/my_work.html",
        {
            "items": items,
            "entries": recent,
            "today": today,
            "earned_confirmed": by_status.get(EntryStatus.CONFIRMED, Decimal("0")),
            "earned_pending": by_status.get(EntryStatus.PENDING, Decimal("0")),
            "earned_today": today_total,
        },
    )


def _item_for_seamstress(request, item_id):
    workshop_ids = {b.workshop_id for b in visible_brigades(request.user)}
    item = (
        OrderItem.objects.filter(pk=item_id, order__in=active_orders_for_workshops(workshop_ids))
        .select_related("order__client", "order__workshop")
        .first()
    )
    if item is None:
        raise Http404
    return item


@seamstress_required
def my_item(request, item_id):
    item = _item_for_seamstress(request, item_id)
    return render(request, "journal/my_item.html", {"item": item, "progress": services.item_progress(item)})


@seamstress_required
@require_http_methods(["GET", "POST"])
def my_op(request, op_id):
    user = request.user
    op = get_object_or_404(ItemOperation.objects.select_related("item__order__workshop"), pk=op_id)
    item = _item_for_seamstress(request, op.item_id)
    my_brigades = [b for b in visible_brigades(user) if b.workshop_id == item.order.workshop_id]
    if not my_brigades:
        raise Http404
    last = visible_entries(user).filter(brigade__in=my_brigades).order_by("-id").first()
    selected_brigade = last.brigade_id if last else my_brigades[0].pk
    error = None
    qty_value = ""
    date_value = timezone.localdate().isoformat()
    if request.method == "POST":
        qty_value = request.POST.get("qty", "")
        date_value = request.POST.get("date") or date_value
        brigade = next((b for b in my_brigades if str(b.pk) == request.POST.get("brigade", "")), None)
        selected_brigade = brigade.pk if brigade else selected_brigade
        entry_date = _parse_date(request.POST.get("date"), timezone.localdate())
        try:
            if brigade is None:
                raise ValidationError("Выберите бригаду.")
            entry = services.create_entry(user, user.seamstress, brigade, op, qty_value, entry_date)
        except (ValidationError, PermissionDenied) as exc:
            error = _error_text(exc) or "Нельзя сохранить запись."
        else:
            messages.success(request, f"Записано: {op.name}, {entry.qty} шт. Мастер подтвердит выработку.")
            return redirect("my_work")
    totals = services.operation_totals(op)
    return render(
        request,
        "journal/my_op.html",
        {"op": op, "item": item, "brigades": my_brigades, "selected_brigade": selected_brigade,
         "totals": totals, "error": error, "qty_value": qty_value,
         "date_value": date_value, "today": timezone.localdate()},
    )


# ---------------------------------------------------------------- журнал

@login_required
def journal_list(request):
    user = request.user
    today = timezone.localdate()
    date_from = _parse_date(request.GET.get("from"), today.replace(day=1))
    date_to = _parse_date(request.GET.get("to"), today)
    qs = visible_entries(user).filter(entry_date__range=(date_from, date_to))

    seamstress_id = request.GET.get("seamstress", "")
    if seamstress_id.isdigit() and user.role != "seamstress":
        qs = qs.filter(seamstress_id=int(seamstress_id))
    status = request.GET.get("status", "")
    if status in EntryStatus.values:
        qs = qs.filter(status=status)
    order_id = request.GET.get("order", "")
    if order_id.isdigit():
        qs = qs.filter(item_operation__item__order_id=int(order_id))

    sums = {
        r["status"]: r["total"] or Decimal("0")
        for r in qs.values("status").annotate(total=Sum("amount"))
    }
    entries = Paginator(qs, 100).get_page(request.GET.get("page"))
    context = {
        "entries": entries,
        "page": entries,
        "date_from": date_from,
        "date_to": date_to,
        "status": status,
        "seamstress_id": seamstress_id,
        "order_id": order_id,
        "statuses": EntryStatus.choices,
        "seamstresses": visible_seamstresses(user) if user.role != "seamstress" else [],
        "orders": Order.objects.filter(workshop__in=visible_workshops(user)),
        "sum_confirmed": sums.get(EntryStatus.CONFIRMED, Decimal("0")),
        "sum_pending": sums.get(EntryStatus.PENDING, Decimal("0")),
    }
    return render(request, "journal/list.html", context)


def _safe_next(request, value):
    """Адрес для возврата после сохранения: только свой сайт, иначе пусто."""
    value = (value or "").strip()
    ok = value.startswith("/") and url_has_allowed_host_and_scheme(
        value, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    )
    return value if ok else ""


@staff_required
@require_http_methods(["GET", "POST"])
def journal_add(request):
    """Добавление выработки. Из заказа и изделия открывается с параметрами op, item или order (что показать и выбрать)
    и next (куда вернуться после сохранения)."""
    user = request.user
    brigades = list(visible_brigades(user).select_related("workshop"))
    seamstresses = list(visible_seamstresses(user))
    memberships = {}
    for m in SeamstressBrigade.objects.filter(brigade__in=brigades, is_active=True):
        memberships.setdefault(m.seamstress_id, []).append(m.brigade_id)
    workshop_ids = {b.workshop_id for b in brigades}
    # Для формы доступны все заказы видимых цехов, кроме уже отгруженных.
    # active_orders_for_workshops здесь использовать нельзя: он исключает DONE,
    # из-за чего переданная из карточки изделия операция терялась ещё до POST.
    ops = (
        ItemOperation.objects.filter(item__order__workshop_id__in=workshop_ids)
        .exclude(item__order__status="shipped")
        .select_related("item__order__client")
        .order_by("item__order__title", "item__name", "seq")
    )
    # При отправке формы сохраняем исходный контекст URL как резерв:
    # это защищает выбор операции, даже если браузер/клиент не отправил hidden input.
    source = request.POST if request.method == "POST" else request.GET
    query_op = request.GET.get("op", "")
    submitted_op = request.POST.get("op", "") if request.method == "POST" else ""
    operation_id = submitted_op if submitted_op.isdigit() else query_op
    scope = {k: (source.get(k, "") if source.get(k, "").isdigit() else "") for k in ("op", "item", "order")}
    if operation_id.isdigit():
        scope["op"] = operation_id
    next_url = _safe_next(request, source.get("next") or request.GET.get("next"))
    preselect = ""
    shown = list(ops)
    scope_note = ""
    if scope["op"]:
        chosen = next((o for o in shown if str(o.pk) == scope["op"]), None)
        if chosen:
            preselect = str(chosen.pk)
            if not scope["item"] and not scope["order"]:
                scope["item"] = str(chosen.item_id)
    if scope["item"]:
        shown = [o for o in shown if str(o.item_id) == scope["item"]]
        if shown:
            scope_note = f"{shown[0].item.name} (заказ «{shown[0].item.order.title}»)"
    elif scope["order"]:
        shown = [o for o in shown if str(o.item.order_id) == scope["order"]]
        if shown:
            scope_note = f"заказ «{shown[0].item.order.title}»"
    groups = {}
    for op in shown:
        groups.setdefault(f"№{op.item.order_id} {op.item.order.title} — {op.item.number or ''} {op.item.name}", []).append(op)

    form = {"seamstress": "", "brigade": "", "op": preselect, "date": timezone.localdate().isoformat(), "qty": ""}
    error = None
    overrun = None
    if request.method == "POST":
        form = {k: request.POST.get(k, "") for k in form}
        if not form["op"] and operation_id.isdigit():
            form["op"] = operation_id
        try:
            seamstress = next((s for s in seamstresses if str(s.pk) == form["seamstress"]), None)
            brigade = next((b for b in brigades if str(b.pk) == form["brigade"]), None)
            op = next((o for o in shown if str(o.pk) == form["op"]), None)
            if not (seamstress and brigade and op):
                raise ValidationError("Выберите швею, бригаду и операцию.")
            entry = services.create_entry(
                user, seamstress, brigade, op, form["qty"],
                _parse_date(form["date"], timezone.localdate()), force=request.POST.get("force") == "1",
            )
        except services.OverrunError as exc:
            overrun = exc
            error = str(exc.messages[0])
        except (ValidationError, PermissionDenied) as exc:
            error = _error_text(exc) or "Нельзя сохранить запись."
        else:
            messages.success(request, f"Запись добавлена: {seamstress.full_name}, {op.name}, {entry.qty} шт.")
            return redirect(next_url or "journal_add")
    return render(
        request,
        "journal/add.html",
        {"seamstresses": seamstresses, "brigades": brigades, "workshops": visible_workshops(user).filter(is_active=True), "memberships": memberships, "groups": groups,
         "form": form, "error": error, "overrun": overrun, "can_force": user.role in ("admin", "chief"),
         "scope": scope, "scope_note": scope_note, "next_url": next_url},
    )


@staff_required
@require_http_methods(["POST"])
@transaction.atomic
def quick_create_work_reference(request, kind):
    """Создание бригады или швеи прямо из формы добавления выработки."""
    user = request.user
    name = (request.POST.get("name") or "").strip()
    if not name:
        return JsonResponse({"error": "Укажите название или ФИО."}, status=400)

    if kind == "workshop":
        if user.role != "admin":
            raise PermissionDenied("Создавать цеха может только администратор.")
        workshop, created = Workshop.objects.get_or_create(name=name, defaults={"is_active": True})
        if not workshop.is_active:
            return JsonResponse({"error": "Этот цех неактивен."}, status=400)
        return JsonResponse({"id": workshop.pk, "label": workshop.name, "created": created})

    if kind == "brigade":
        workshop_id = request.POST.get("workshop", "")
        workshop = visible_workshops(user).filter(pk=workshop_id, is_active=True).first()
        if workshop is None:
            return JsonResponse({"error": "Выберите цех."}, status=400)
        brigade, created = Brigade.objects.get_or_create(
            workshop=workshop, name=name, defaults={"is_active": True}
        )
        if not brigade.is_active:
            return JsonResponse({"error": "Эта бригада неактивна."}, status=400)
        return JsonResponse({"id": brigade.pk, "label": brigade.name, "created": created})

    if kind == "seamstress":
        brigade_id = request.POST.get("brigade", "")
        brigade = visible_brigades(user).filter(pk=brigade_id, is_active=True).first()
        if brigade is None:
            return JsonResponse({"error": "Сначала выберите бригаду."}, status=400)
        matches = list(visible_seamstresses(user).filter(full_name=name)[:2])
        if len(matches) > 1:
            return JsonResponse({"error": "Несколько швей с таким ФИО. Выберите карточку по номеру или уточните ФИО."}, status=409)
        seamstress = matches[0] if matches else None
        created = seamstress is None
        if created:
            seamstress = Seamstress.objects.create(full_name=name)
        elif not seamstress.is_active:
            return JsonResponse({"error": "Эта швея неактивна."}, status=400)
        membership, _ = SeamstressBrigade.objects.get_or_create(
            seamstress=seamstress, brigade=brigade, defaults={"is_active": True}
        )
        if not membership.is_active:
            membership.is_active = True
            membership.save(update_fields=["is_active"])
        return JsonResponse({"id": seamstress.pk, "label": seamstress.full_name, "brigade": brigade.pk, "created": created})

    return JsonResponse({"error": "Неизвестный тип справочника."}, status=404)


@staff_required
@require_http_methods(["GET", "POST"])
def pending_list(request):
    user = request.user
    entries = manageable_entries(user).filter(status=EntryStatus.PENDING)
    homework = services.pending_homework(user).select_related("contract__order", "contract__seamstress", "contract__item")
    order_id = request.GET.get("order", "")
    if order_id.isdigit():
        homework = homework.filter(contract__order_id=order_id)
        entries = entries.filter(item_operation__item__order_id=order_id)
    if request.method == "POST":
        ids = [int(i) for i in request.POST.getlist("ids") if i.isdigit()]
        count = services.confirm_entries(user, entries.filter(pk__in=ids).values_list("pk", flat=True))
        messages.success(request, f"Подтверждено записей: {count}.")
        return redirect(request.get_full_path())
    entries = entries.order_by("seamstress__full_name", "entry_date", "id")
    return render(request, "journal/pending.html", {"entries": entries, "homework": homework})


@login_required
@require_http_methods(["GET", "POST"])
def entry_detail(request, pk):
    user = request.user
    entry = get_object_or_404(visible_entries(user), pk=pk)
    error = None
    overrun = None
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "confirm":
                if services.confirm_entries(user, [entry.pk]) == 0:
                    raise PermissionDenied("Запись нельзя подтвердить.")
                messages.success(request, "Запись подтверждена.")
            elif action == "qty":
                services.update_entry_qty(user, entry.pk, request.POST.get("qty"), force=request.POST.get("force") == "1")
                messages.success(request, "Количество изменено.")
            elif action == "cancel":
                services.cancel_entry(user, entry.pk, request.POST.get("reason", ""))
                messages.success(request, "Запись отменена.")
            else:
                raise ValidationError("Неизвестное действие.")
            return redirect("entry_detail", pk=entry.pk)
        except services.OverrunError as exc:
            overrun, error = exc, str(exc.messages[0])
        except (ValidationError, PermissionDenied) as exc:
            error = _error_text(exc) or "Действие недоступно."
        entry.refresh_from_db()
    is_manager = user.role != "seamstress"
    own_pending = user.role == "seamstress" and entry.status == EntryStatus.PENDING and entry.created_by_id == user.pk
    return render(
        request,
        "journal/entry.html",
        {
            "entry": entry,
            "history": services.entry_history(entry),
            "error": error,
            "overrun": overrun,
            "can_edit": (is_manager and entry.status != EntryStatus.CANCELLED) or own_pending,
            "can_confirm": is_manager and entry.status == EntryStatus.PENDING,
            "can_force": user.role in ("admin", "chief"),
            "needs_reason": is_manager,
        },
    )


# ---------------------------------------------------------------- выработка изделия: сводная таблица и одобрение записей

@staff_required
@require_http_methods(["GET", "POST"])
def item_work(request, order_pk, item_pk):
    """Таблица выработки по операциям изделия; одобрение каждой записи отдельно."""
    from production.scope import visible_orders

    order = get_object_or_404(visible_orders(request.user).select_related("client", "workshop"), pk=order_pk)
    item = get_object_or_404(OrderItem.objects.prefetch_related("operations"), pk=item_pk, order=order)

    if request.method == "POST":
        entry_id = request.POST.get("entry_id", "")
        entry = manageable_entries(request.user).filter(
            pk=entry_id, item_operation__item=item, status=EntryStatus.PENDING
        ).first()
        if entry is None:
            messages.error(request, "Запись не найдена или у вас нет прав на её одобрение.")
        else:
            count = services.confirm_entries(request.user, [entry.pk])
            if count:
                messages.success(request, f"Выработка {entry.qty} шт. от {entry.seamstress.full_name} одобрена.")
            else:
                messages.error(request, "Запись нельзя одобрить: возможно, расчётный период закрыт.")
        return redirect("item_work", order_pk=order.pk, item_pk=item.pk)

    rows = []
    pending_total = confirmed_total = 0
    entries = manageable_entries(request.user).filter(item_operation__item=item)
    confirmed_by_op = dict(
        entries.filter(status=EntryStatus.CONFIRMED).values("item_operation_id")
        .annotate(total=Sum("qty")).values_list("item_operation_id", "total")
    )
    pending_by_op = defaultdict(list)
    for entry in entries.filter(status=EntryStatus.PENDING).order_by("entry_date", "id"):
        pending_by_op[entry.item_operation_id].append(entry)
    for op in item.operations.all():
        pending_entries = pending_by_op[op.pk]
        pending = sum(e.qty for e in pending_entries)
        confirmed = confirmed_by_op.get(op.pk, 0)
        pending_total += pending
        confirmed_total += confirmed
        rows.append({
            "op": op,
            "pending": pending,
            "confirmed": confirmed,
            "total": pending + confirmed,
            "pending_entries": pending_entries,
        })

    return render(request, "journal/item_work.html", {
        "order": order,
        "item": item,
        "rows": rows,
        "pending_total": pending_total,
        "confirmed_total": confirmed_total,
        "all_total": pending_total + confirmed_total,
        "back_url": reverse("item_detail", args=[order.pk, item.pk]),
    })
