from datetime import timedelta
from decimal import Decimal

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.utils import timezone

from journal import services
from journal.models import AuditLog, EntryStatus, Period, PeriodStatus, WorkEntry
from production.models import Client, Order, OrderStatus, ProductTemplate, TemplateOperation
from production.services import add_item_from_template

D = Decimal


@pytest.fixture
def item(org):
    t = ProductTemplate.objects.create(code="70937", name="Блузка")
    TemplateOperation.objects.create(template=t, seq=1, name="Операция 1", sample_time_sec=270, sample_qty=10)
    TemplateOperation.objects.create(template=t, seq=2, name="Операция 2", sample_time_sec=2210, sample_qty=13)
    order = Order.objects.create(client=Client.objects.create(name="К"), workshop=org["w1"], title="Блузки")
    return add_item_from_template(order, t, qty=10, customer_price=D("370"), tax_pct=D("8"), cutting_cost=D("15"))


@pytest.fixture
def op1(item):
    return item.operations.get(seq=1)


@pytest.fixture
def op2(item):
    return item.operations.get(seq=2)


def test_seamstress_entry_is_pending_with_rate_snapshot(users, org, op1):
    e = services.create_entry(users["seamstress"], org["anna"], org["b1"], op1, 4)
    assert e.status == EntryStatus.PENDING
    assert e.rate_snapshot == op1.rate and e.amount == op1.rate * 4
    assert e.confirmed_by is None


def test_master_entry_is_confirmed_at_once(users, org, op1):
    e = services.create_entry(users["master"], org["anna"], org["b1"], op1, 4)
    assert e.status == EntryStatus.CONFIRMED and e.confirmed_by == users["master"]


def test_rate_snapshot_survives_rate_change(users, org, op1):
    e = services.create_entry(users["master"], org["anna"], org["b1"], op1, 2)
    op1.rate = D("99.00")
    op1.save()
    e.refresh_from_db()
    assert e.rate_snapshot != D("99.00")


def test_seamstress_cannot_enter_for_others_or_foreign_brigade(users, org, op1):
    with pytest.raises(PermissionDenied):
        services.create_entry(users["seamstress"], org["olga"], org["b2"], op1, 1)
    with pytest.raises(PermissionDenied):
        services.create_entry(users["seamstress"], org["anna"], org["b2"], op1, 1)  # Анна не в бригаде Б


def test_master_only_own_brigade(users, org, op1):
    with pytest.raises(PermissionDenied):
        services.create_entry(users["master"], org["olga"], org["b2"], op1, 1)


def test_chief_only_own_workshop(users, org, item):
    # бригада из другого цеха: и швея в ней состоит, но заказ относится к цеху 1
    with pytest.raises(PermissionDenied):
        services.create_entry(users["chief"], org["vera"], org["b3"], item.operations.first(), 1)


def test_brigade_workshop_must_match_order(users, org, op1):
    with pytest.raises(ValidationError, match="другому цеху"):
        services.create_entry(users["admin"], org["anna"], org["b3"], op1, 1)


def test_overrun_blocked_for_seamstress_and_master(users, org, op1):
    with pytest.raises(services.OverrunError) as exc:
        services.create_entry(users["seamstress"], org["anna"], org["b1"], op1, 11)
    assert exc.value.remaining == 10
    with pytest.raises(services.OverrunError):
        services.create_entry(users["master"], org["anna"], org["b1"], op1, 11, force=True)


def test_overrun_allowed_for_admin_after_confirmation(users, org, op1):
    with pytest.raises(services.OverrunError):
        services.create_entry(users["admin"], org["anna"], org["b1"], op1, 11)
    e = services.create_entry(users["admin"], org["anna"], org["b1"], op1, 11, force=True)
    assert e.qty == 11


def test_pending_counts_towards_remaining(users, org, op1):
    services.create_entry(users["seamstress"], org["anna"], org["b1"], op1, 7)
    with pytest.raises(services.OverrunError):
        services.create_entry(users["master"], org["anna"], org["b1"], op1, 4)
    assert services.operation_totals(op1) == {"confirmed": 0, "pending": 7, "remaining": 3}


@pytest.mark.parametrize("qty", [0, -1, "abc", "", 100001])
def test_invalid_qty(users, org, op1, qty):
    with pytest.raises(ValidationError):
        services.create_entry(users["master"], org["anna"], org["b1"], op1, qty)


def test_dates_any_day_in_open_period(users, org, op1):
    today = timezone.localdate()
    with pytest.raises(ValidationError, match="будущем"):
        services.create_entry(users["master"], org["anna"], org["b1"], op1, 1, today + timedelta(days=1))
    # швея вносит за любую дату, пока период открыт, в том числе давнюю
    old = today - timedelta(days=200)
    e = services.create_entry(users["seamstress"], org["anna"], org["b1"], op1, 1, old)
    assert e.entry_date == old and e.status == EntryStatus.PENDING


def test_closed_period_blocks_everything(users, org, op1):
    day = timezone.localdate() - timedelta(days=70)
    entry = services.create_entry(users["seamstress"], org["anna"], org["b1"], op1, 2, day)
    period = Period.for_date(day)
    period.status = PeriodStatus.CLOSED
    period.save()
    with pytest.raises(ValidationError, match="закрыт"):
        services.create_entry(users["seamstress"], org["anna"], org["b1"], op1, 1, day)
    with pytest.raises(ValidationError, match="закрыт"):
        services.create_entry(users["admin"], org["anna"], org["b1"], op1, 1, day)
    with pytest.raises(ValidationError, match="закрыт"):
        services.update_entry_qty(users["admin"], entry.pk, 3)
    with pytest.raises(ValidationError, match="закрыт"):
        services.cancel_entry(users["master"], entry.pk, "ошибка")
    assert services.confirm_entries(users["master"], [entry.pk]) == 0
    entry.refresh_from_db()
    assert entry.status == EntryStatus.PENDING and entry.qty == 2
    # текущий период по-прежнему открыт
    services.create_entry(users["seamstress"], org["anna"], org["b1"], op1, 1)


def test_period_is_calendar_month(db):
    from datetime import date

    p = Period.for_date(date(2026, 2, 17))
    assert (p.start_date, p.end_date) == (date(2026, 2, 1), date(2026, 2, 28))
    assert Period.for_date(date(2026, 2, 3)).pk == p.pk


def test_shipped_order_rejects_entries(users, org, op1, item):
    item.order.status = OrderStatus.SHIPPED
    item.order.save()
    with pytest.raises(ValidationError, match="отгружен"):
        services.create_entry(users["master"], org["anna"], org["b1"], op1, 1)


def test_confirm_only_within_scope(users, org, op1):
    own = services.create_entry(users["seamstress"], org["anna"], org["b1"], op1, 2)
    other = services.create_entry(users["admin"], org["olga"], org["b2"], op1, 1)
    other.status = EntryStatus.PENDING
    other.save()
    assert services.confirm_entries(users["master"], [own.pk, other.pk]) == 1  # Бригада Б мастеру не видна
    own.refresh_from_db(); other.refresh_from_db()
    assert own.status == EntryStatus.CONFIRMED and other.status == EntryStatus.PENDING
    assert services.confirm_entries(users["seamstress"], [other.pk]) == 0  # швея подтверждать не может
    assert services.confirm_entries(users["chief"], [other.pk]) == 1


def test_seamstress_edits_and_cancels_only_own_pending(users, org, op1):
    e = services.create_entry(users["seamstress"], org["anna"], org["b1"], op1, 3)
    services.update_entry_qty(users["seamstress"], e.pk, 5)
    e.refresh_from_db()
    assert e.qty == 5 and e.amount == e.rate_snapshot * 5
    services.confirm_entries(users["master"], [e.pk])
    with pytest.raises(PermissionDenied):
        services.update_entry_qty(users["seamstress"], e.pk, 2)
    with pytest.raises(PermissionDenied):
        services.cancel_entry(users["seamstress"], e.pk)


def test_master_cancel_needs_reason_and_keeps_record(users, org, op1):
    e = services.create_entry(users["master"], org["anna"], org["b1"], op1, 3)
    with pytest.raises(ValidationError, match="причину"):
        services.cancel_entry(users["master"], e.pk, " ")
    services.cancel_entry(users["master"], e.pk, "Ошибка ввода")
    e.refresh_from_db()
    assert e.status == EntryStatus.CANCELLED and e.cancel_reason == "Ошибка ввода"
    assert WorkEntry.objects.filter(pk=e.pk).exists()  # запись не удаляется
    assert services.operation_totals(op1)["remaining"] == 10  # отменённая не занимает остаток


def test_edit_cannot_exceed_remaining(users, org, op1):
    e = services.create_entry(users["master"], org["anna"], org["b1"], op1, 4)
    services.update_entry_qty(users["master"], e.pk, 10)
    with pytest.raises(services.OverrunError):
        services.update_entry_qty(users["master"], e.pk, 11)


def test_audit_log_records_changes(users, org, op1):
    e = services.create_entry(users["seamstress"], org["anna"], org["b1"], op1, 3)
    services.update_entry_qty(users["seamstress"], e.pk, 4)
    services.confirm_entries(users["master"], [e.pk])
    actions = list(AuditLog.objects.filter(row_id=e.pk).order_by("id").values_list("action", flat=True))
    assert actions == ["create", "update_qty", "confirm"]
    changed = AuditLog.objects.get(action="update_qty")
    assert changed.old_json["qty"] == 3 and changed.new_json["qty"] == 4 and changed.user == users["seamstress"]


def test_order_status_follows_confirmed_work(users, org, item, op1, op2):
    order = item.order
    assert order.status == OrderStatus.NEW
    e1 = services.create_entry(users["seamstress"], org["anna"], org["b1"], op1, 10)
    order.refresh_from_db()
    assert order.status == OrderStatus.IN_PROGRESS
    services.create_entry(users["master"], org["anna"], org["b1"], op2, 10)
    order.refresh_from_db()
    assert order.status == OrderStatus.IN_PROGRESS  # первая операция ещё на проверке
    services.confirm_entries(users["master"], [e1.pk])
    order.refresh_from_db()
    assert order.status == OrderStatus.DONE
    services.cancel_entry(users["master"], e1.pk, "Пересчёт")
    order.refresh_from_db()
    assert order.status == OrderStatus.IN_PROGRESS


def test_item_progress(users, org, item, op1):
    services.create_entry(users["master"], org["anna"], org["b1"], op1, 4)
    services.create_entry(users["seamstress"], org["anna"], org["b1"], op1, 3)
    first = services.item_progress(item)[0]
    assert (first["confirmed"], first["pending"], first["remaining"], first["percent"]) == (4, 3, 3, 40)
