from datetime import date
from uuid import uuid4

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST

from journal.views import _safe_next, role_required
from org.models import Workshop

from . import services as ps
from .models import Payout, PayoutKind, PayoutMethod

payroll_required = role_required("admin", "chief")
seamstress_required = role_required("seamstress")


def _err(exc):
    return "; ".join(exc.messages) if isinstance(exc, ValidationError) else (str(exc) or "Действие недоступно.")


def _int(value):
    return int(value) if str(value or "").isdigit() else None


def _default_month(today):
    return ps.prev_month(today) if today.day <= 12 else ps.month_start(today)


# ---------------------------------------------------------------- ведомость

@payroll_required
def statement(request):
    user = request.user
    today = timezone.localdate()
    month = ps.parse_month(request.GET.get("month"), _default_month(today))
    requested = _int(request.GET.get("workshop")) if user.role == "admin" else None
    rows, totals, workshop_id = ps.statement_rows(user, month, requested)

    workshops = [user.workshop] if user.role == "chief" else list(Workshop.objects.filter(is_active=True))
    status = ps.closure_status(month, [w.pk for w in workshops])
    finished = ps.month_end(month) < today
    panel = [
        {"workshop": w, "closed": status[w.pk], "pending": ps.pending_in_workshop(month, w.pk), "can_close": finished}
        for w in workshops
    ]
    return render(
        request,
        "payroll/statement.html",
        {
            "rows": rows,
            "totals": totals,
            "month": month,
            "months": ps.recent_months(today),
            "workshops": Workshop.objects.filter(is_active=True) if user.role == "admin" else [],
            "workshop_id": workshop_id,
            "panel": panel,
            "month_param": f"{month:%Y-%m}",
            "month_finished": finished,
        },
    )


def _statement_data(request):
    user = request.user
    today = timezone.localdate()
    month = ps.parse_month(request.GET.get("month"), _default_month(today))
    requested = _int(request.GET.get("workshop")) if user.role == "admin" else None
    rows, totals, workshop_id = ps.statement_rows(user, month, requested)
    workshop_name = Workshop.objects.filter(pk=workshop_id).values_list("name", flat=True).first() or "Все цеха"
    return month, rows, totals, workshop_name


@payroll_required
def statement_export(request):
    from reports.xlsx import workbook_response

    month, rows, totals, workshop_name = _statement_data(request)
    headers = ["Швея", "Перенос", "Начислено", "Премии", "Аванс", "Зарплата выплачена", "К выплате", "Ждёт подтверждения",
               "На дому, принято", "На дому, ожидает", "На дому, выплачено"]
    data = [[r["seamstress"].full_name, r["carry"], r["accrued"], r["bonus"], r["advance"], r["salary"], r["remaining"], r["pending"],
             r["home_accrued"], r["home_pending"], r["home_paid"]] for r in rows]
    t = totals
    return workbook_response(
        f"vedomost-{month:%Y-%m}", f"Ведомость {month:%m.%Y}", headers, data,
        ["Итого", t["carry"], t["accrued"], t["bonus"], t["advance"], t["salary"], t["remaining"], t["pending"],
         t["home_accrued"], t["home_pending"], t["home_paid"]],
        money_columns=range(1, 11), subtitle=workshop_name,
    )


@payroll_required
def statement_print(request):
    month, rows, totals, workshop_name = _statement_data(request)
    return render(request, "payroll/print.html",
                  {"month": month, "rows": rows, "totals": totals, "workshop_name": workshop_name, "now": timezone.now()})


@payroll_required
@require_POST
def close_or_reopen(request):
    user = request.user
    month = ps.parse_month(request.POST.get("month"), None)
    action = request.POST.get("action")
    target = request.POST.get("workshop", "")
    redirect_to = f"/payroll/?month={month:%Y-%m}" if month else "/payroll/"
    if month is None or action not in ("close", "reopen"):
        messages.error(request, "Неверный запрос.")
        return redirect(redirect_to)
    if target == "all" and user.role == "admin":
        ids = list(Workshop.objects.filter(is_active=True).values_list("pk", flat=True))
    elif _int(target):
        ids = [_int(target)]
    else:
        messages.error(request, "Выберите цех.")
        return redirect(redirect_to)
    done = 0
    for wid in ids:
        try:
            (ps.close_period if action == "close" else ps.reopen_period)(user, month, wid)
            done += 1
        except (ValidationError, PermissionDenied) as exc:
            name = Workshop.objects.filter(pk=wid).values_list("name", flat=True).first() or wid
            messages.error(request, f"{name}: {_err(exc)}")
    if done:
        messages.success(request, ("Период закрыт" if action == "close" else "Период открыт заново") + f" для цехов: {done}.")
    return redirect(redirect_to)


# ---------------------------------------------------------------- выплата

@payroll_required
@require_http_methods(["GET", "POST"])
def pay(request):
    user = request.user
    today = timezone.localdate()
    source = request.POST if request.method == "POST" else request.GET
    kind = source.get("kind") if source.get("kind") in PayoutKind.values else ("advance" if today.day >= 20 else "salary")
    default_month = ps.month_start(today) if kind != "salary" else ps.prev_month(today)
    month = ps.parse_month(source.get("month"), default_month)
    seamstresses = list(payroll_seamstresses_active(user))
    seamstress = next((s for s in seamstresses if str(s.pk) == source.get("seamstress", "")), None)
    requested_ws = _int(source.get("workshop")) if user.role == "admin" else None
    workshop_id = ps.scope_workshop_id(user, requested_ws)

    form = {
        "amount": source.get("amount", ""),
        "method": source.get("method", PayoutMethod.CASH),
        "date": source.get("date") or today.isoformat(),
        "comment": source.get("comment", ""),
    }
    error = overpay = None
    if request.method == "POST":
        try:
            if seamstress is None:
                raise ValidationError("Выберите швею.")
            try:
                pay_date = date.fromisoformat(form["date"])
            except ValueError:
                raise ValidationError("Неверная дата выплаты.")
            payout = ps.create_payout(
                user, seamstress, kind, form["amount"], form["method"], pay_date, month,
                workshop_id=requested_ws, request_id=source.get("request_id"), comment=form["comment"], force=request.POST.get("force") == "1",
            )
        except ps.OverpayError as exc:
            overpay, error = exc, str(exc.messages[0])
        except (ValidationError, PermissionDenied) as exc:
            error = _err(exc)
        else:
            messages.success(request, f"Выплата внесена: {seamstress.full_name}, {payout.get_kind_display().lower()}, {payout.amount} ₽.")
            return redirect(f"/payroll/?month={month:%Y-%m}")

    hint = ps.remaining_for(seamstress.pk, month, workshop_id) if seamstress else None
    return render(
        request,
        "payroll/pay.html",
        {
            "seamstresses": seamstresses,
            "seamstress": seamstress,
            "kind": kind,
            "kinds": PayoutKind.choices,
            "methods": PayoutMethod.choices,
            "month": month,
            "months": ps.recent_months(today, 6),
            "workshops": Workshop.objects.filter(is_active=True) if user.role == "admin" else [],
            "workshop_id": requested_ws,
            "form": form,
            "request_id": uuid4(),
            "error": error,
            "overpay": overpay,
            "hint": hint,
        },
    )


def payroll_seamstresses_active(user):
    return ps.payroll_seamstresses(user).filter(is_active=True).order_by("full_name")


# ---------------------------------------------------------------- журнал выплат

@payroll_required
def payouts(request):
    user = request.user
    qs = Payout.objects.select_related("seamstress", "workshop", "period", "created_by")
    if user.role == "chief":
        qs = qs.filter(workshop_id=user.workshop_id)
    month = ps.parse_month(request.GET.get("month"), None)
    if month:
        qs = qs.filter(period__start_date=month)
    seamstress_id = _int(request.GET.get("seamstress"))
    if seamstress_id:
        qs = qs.filter(seamstress_id=seamstress_id)
    kind = request.GET.get("kind", "")
    if kind in PayoutKind.values:
        qs = qs.filter(kind=kind)
    page = Paginator(qs, 100).get_page(request.GET.get("page"))
    return render(
        request,
        "payroll/payouts.html",
        {
            "payouts": page,
            "page": page,
            "month": month,
            "months": ps.recent_months(timezone.localdate()),
            "seamstresses": payroll_seamstresses_active(user),
            "seamstress_id": seamstress_id,
            "kinds": PayoutKind.choices,
            "kind": kind,
        },
    )


@payroll_required
@require_POST
def payout_cancel(request, pk):
    try:
        ps.cancel_payout(request.user, pk, request.POST.get("reason", ""))
        messages.success(request, "Выплата отменена.")
    except (ValidationError, PermissionDenied) as exc:
        messages.error(request, _err(exc))
    return redirect(_safe_next(request, request.POST.get("next")) or "payroll_payouts")


# ---------------------------------------------------------------- мои деньги (швея)

@seamstress_required
def my_money(request):
    user = request.user
    today = timezone.localdate()
    sid = user.seamstress_id
    month = ps.parse_month(request.GET.get("month"), ps.month_start(today))
    data = ps.ledger([sid]).get(sid, {})
    current = ps.balance(data, month)
    pending = ps.pending_amounts([sid], month).get(sid, ps.ZERO)
    homework = ps.homework_months([sid])
    month_keys = sorted(set(data) | {m for _, m in homework} | {ps.month_start(today), month}, reverse=True)
    current.update(homework[sid, month])
    history = [{"month": m, **ps.balance(data, m)} for m in month_keys]
    payouts_list = Payout.objects.filter(seamstress_id=sid, period__start_date=month, is_cancelled=False).order_by("-pay_date", "-id")
    return render(
        request,
        "payroll/my_money.html",
        {"month": month, "current": current, "pending": pending, "history": history, "payouts": payouts_list},
    )
