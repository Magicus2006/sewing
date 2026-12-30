from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from threading import Barrier
from uuid import uuid4
from decimal import Decimal

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, connections
from django.utils import timezone

from journal import services as js
from journal.models import AuditLog, EntryStatus, PeriodClosure
from org.models import Seamstress, SeamstressBrigade
from payroll import services as ps
from payroll.models import Payout
from production.models import Client, Order, ProductTemplate, TemplateOperation
from production.services import add_item_from_template

D = Decimal
TODAY = timezone.localdate()
PREV = ps.prev_month(TODAY)
PREV2 = ps.prev_month(PREV)


def day(month, n=10):
    return month.replace(day=n)


def make_op(workshop, title="З"):
    t, _ = ProductTemplate.objects.get_or_create(code="T", defaults={"name": "Т"})
    if not t.operations.exists():
        TemplateOperation.objects.create(template=t, seq=1, name="Оп", sample_time_sec=270, sample_qty=10)
        TemplateOperation.objects.create(template=t, seq=2, name="Оп2", sample_time_sec=2210, sample_qty=13)
    order = Order.objects.create(client=Client.objects.get_or_create(name="К")[0], workshop=workshop, title=title)
    item = add_item_from_template(order, t, qty=100000, customer_price=D("370"), tax_pct=D("8"), cutting_cost=D("15"))
    return item.operations.get(seq=1)


@pytest.fixture
def op1(org):
    return make_op(org["w1"], "Заказ 1")


@pytest.fixture
def op_w2(org):
    return make_op(org["w2"], "Заказ 2")


def work(users, org, op, qty, when, brigade="b1", who="anna"):
    return js.create_entry(users["admin"], org[who], org[brigade], op, qty, when)


def pay(user, org, kind, amount, month, who="anna", **kw):
    return ps.create_payout(user, org[who], kind, amount, "cash", kw.pop("pay_date", TODAY), month, **kw)


def bal(org, month, workshop_id=None, who="anna"):
    return ps.remaining_for(org[who].pk, month, workshop_id)


def test_accrued_counts_only_confirmed(users, org, op1):
    e = work(users, org, op1, 10, day(PREV))
    js.create_entry(users["seamstress"], org["anna"], org["b1"], op1, 5, day(PREV))  # на проверке
    b = bal(org, PREV)
    assert b["accrued"] == e.amount and b["remaining"] == e.amount
    assert ps.pending_amounts([org["anna"].pk], PREV)[org["anna"].pk] > 0


def test_advance_salary_bonus_formula(users, org, op1):
    e = work(users, org, op1, 100, day(PREV))
    pay(users["admin"], org, "bonus", "50", PREV)
    pay(users["admin"], org, "advance", "60", PREV)
    b = bal(org, PREV)
    assert b["bonus"] == D("50.00") and b["advance"] == D("60.00")
    assert b["remaining"] == e.amount + D("50") - D("60")


def test_negative_balance_is_carried_positive_is_not(users, org, op1):
    work(users, org, op1, 10, day(PREV2))           # начислено ~18 руб.
    acc1 = bal(org, PREV2)["accrued"]
    pay(users["admin"], org, "advance", str(acc1 + 40), PREV2, force=True)  # аванс больше начисленного
    assert bal(org, PREV2)["remaining"] == D("-40.00")
    e2 = work(users, org, op1, 100, day(PREV))
    b = bal(org, PREV)
    assert b["carry"] == D("-40.00") and b["remaining"] == e2.amount - D("40")
    # положительный остаток прошлого месяца не переносится
    work(users, org, op1, 10, day(PREV), who="olga", brigade="b2")
    assert bal(org, TODAY.replace(day=1), who="olga")["carry"] == 0


def test_chief_sees_and_pays_only_own_workshop(users, org, op1, op_w2):
    e1 = work(users, org, op1, 10, day(PREV))
    e2 = work(users, org, op_w2, 20, day(PREV), brigade="b3")  # Анна работала и в цехе 2
    assert bal(org, PREV)["accrued"] == e1.amount + e2.amount           # администратор видит всё
    assert bal(org, PREV, org["w1"].pk)["accrued"] == e1.amount         # начальник цеха 1 только свой цех
    p = pay(users["chief"], org, "advance", "5", PREV)
    assert p.workshop_id == org["w1"].pk
    pay(users["admin"], org, "advance", "7", PREV)                       # общая выплата без цеха
    assert bal(org, PREV, org["w1"].pk)["advance"] == D("5.00")
    assert bal(org, PREV)["advance"] == D("12.00")


def test_overpay_warns_and_force_allows(users, org, op1):
    e = work(users, org, op1, 10, day(PREV))
    with pytest.raises(ps.OverpayError) as exc:
        pay(users["admin"], org, "advance", str(e.amount + 1), PREV)
    assert exc.value.remaining == e.amount
    p = pay(users["admin"], org, "advance", str(e.amount + 1), PREV, force=True)
    assert AuditLog.objects.get(row_id=p.pk, table_name="payroll_payout").new_json["overpaid"] is True
    pay(users["admin"], org, "bonus", "1000", PREV)  # премия не проверяется на остаток


@pytest.mark.parametrize("raw", ["", "abc", "0", "-5"])
def test_invalid_amount(users, org, op1, raw):
    work(users, org, op1, 10, day(PREV))
    with pytest.raises(ValidationError):
        pay(users["admin"], org, "advance", raw, PREV)


def test_amount_accepts_comma(users, org, op1):
    work(users, org, op1, 100, day(PREV))
    assert pay(users["admin"], org, "advance", "10,50", PREV).amount == D("10.50")


def test_only_admin_and_chief_create_payouts(users, org, op1):
    work(users, org, op1, 10, day(PREV))
    for key in ("master", "seamstress"):
        with pytest.raises(PermissionDenied):
            pay(users[key], org, "advance", "1", PREV)
    with pytest.raises(PermissionDenied):
        pay(users["chief"], org, "advance", "1", PREV, who="vera")  # Вера только в цехе 2


def test_salary_requires_closed_period_and_advance_requires_open(users, org, op1):
    work(users, org, op1, 100, day(PREV))
    with pytest.raises(ValidationError, match="закрытый период"):
        pay(users["chief"], org, "salary", "5", PREV)
    ps.close_period(users["chief"], PREV, org["w1"].pk)
    p = pay(users["chief"], org, "salary", "5", PREV)
    assert p.kind == "salary"
    with pytest.raises(ValidationError, match="Период закрыт"):
        pay(users["chief"], org, "advance", "5", PREV)


def test_payout_dated_inside_closed_period_is_rejected(users, org, op1):
    work(users, org, op1, 100, day(PREV2))
    ps.close_period(users["admin"], PREV2, org["w1"].pk)
    with pytest.raises(ValidationError, match="закрыт"):
        pay(users["chief"], org, "salary", "5", PREV2, pay_date=day(PREV2, 20))


def test_future_dates_rejected(users, org, op1):
    work(users, org, op1, 10, day(PREV))
    with pytest.raises(ValidationError, match="будущем"):
        pay(users["admin"], org, "advance", "1", PREV, pay_date=TODAY + timedelta(days=1))
    nxt = (TODAY.replace(day=28) + timedelta(days=8)).replace(day=1)
    with pytest.raises(ValidationError, match="не начался"):
        pay(users["admin"], org, "bonus", "1", nxt)


def test_close_period_rules(users, org, op1):
    with pytest.raises(ValidationError, match="не закончился"):
        ps.close_period(users["admin"], TODAY.replace(day=1), org["w1"].pk)
    js.create_entry(users["seamstress"], org["anna"], org["b1"], op1, 3, day(PREV))   # на проверке
    with pytest.raises(ValidationError, match="неподтверждённые"):
        ps.close_period(users["chief"], PREV, org["w1"].pk)
    entry = org["anna"].entries.get()
    js.confirm_entries(users["master"], [entry.pk])
    with pytest.raises(PermissionDenied):
        ps.close_period(users["chief"], PREV, org["w2"].pk)        # чужой цех
    with pytest.raises(PermissionDenied):
        ps.close_period(users["master"], PREV, org["w1"].pk)
    ps.close_period(users["chief"], PREV, org["w1"].pk)
    with pytest.raises(ValidationError, match="уже закрыт"):
        ps.close_period(users["admin"], PREV, org["w1"].pk)


def test_closure_blocks_only_that_workshop(users, org, op1, op_w2):
    work(users, org, op1, 3, day(PREV))
    ps.close_period(users["admin"], PREV, org["w1"].pk)
    with pytest.raises(ValidationError, match="закрыт"):
        work(users, org, op1, 1, day(PREV, 12))
    work(users, org, op_w2, 1, day(PREV, 12), brigade="b3")        # цех 2 ещё открыт
    assert PeriodClosure.objects.count() == 1


def test_reopen_only_admin(users, org, op1):
    work(users, org, op1, 3, day(PREV))
    ps.close_period(users["chief"], PREV, org["w1"].pk)
    with pytest.raises(PermissionDenied):
        ps.reopen_period(users["chief"], PREV, org["w1"].pk)
    ps.reopen_period(users["admin"], PREV, org["w1"].pk)
    work(users, org, op1, 1, day(PREV, 12))  # снова можно


def test_cancel_payout_rules(users, org, op1):
    work(users, org, op1, 100, day(PREV))
    p = pay(users["chief"], org, "advance", "10", PREV)
    with pytest.raises(ValidationError, match="причину"):
        ps.cancel_payout(users["chief"], p.pk, " ")
    other = pay(users["admin"], org, "advance", "5", PREV)            # без цеха: чужая для начальника
    with pytest.raises(PermissionDenied):
        ps.cancel_payout(users["chief"], other.pk, "ошибка")
    ps.cancel_payout(users["chief"], p.pk, "Ошибка суммы")
    p.refresh_from_db()
    assert p.is_cancelled and Payout.objects.filter(pk=p.pk).exists()
    assert bal(org, PREV)["advance"] == D("5.00")                      # отменённая не учитывается
    actions = sorted(AuditLog.objects.filter(table_name="payroll_payout", row_id=p.pk).values_list("action", flat=True))
    assert actions == ["cancel", "create"]


def test_statement_rows_scope(users, org, op1, op_w2):
    work(users, org, op1, 10, day(PREV))
    work(users, org, op_w2, 10, day(PREV), brigade="b3", who="vera")
    rows, totals, ws = ps.statement_rows(users["chief"], PREV)
    names = [r["seamstress"].full_name for r in rows]
    assert names == ["Анна", "Ольга"] and ws == org["w1"].pk       # Вера работает только в цехе 2
    assert rows[0]["accrued"] > 0 and rows[1]["accrued"] == 0
    rows, totals, _ = ps.statement_rows(users["admin"], PREV)
    assert {r["seamstress"].full_name for r in rows} == {"Анна", "Ольга", "Вера"}
    assert totals["accrued"] == sum(r["accrued"] for r in rows)
    rows, _, _ = ps.statement_rows(users["admin"], PREV, org["w2"].pk)
    assert [r["seamstress"].full_name for r in rows] == ["Анна", "Вера"]  # Анна состоит и в бригаде цеха 2


def test_reminders(users, org, op1):
    assert ps.reminders(users["seamstress"], date(2026, 11, 25)) == []
    r = ps.reminders(users["admin"], date(2026, 11, 25))
    assert any("аванс" in x["text"] for x in r)
    work(users, org, op1, 5, day(PREV))
    first = TODAY.replace(day=1)
    r = ps.reminders(users["chief"], first)
    assert any("Закройте период" in x["text"] for x in r)
    ps.close_period(users["chief"], PREV, org["w1"].pk)
    assert not any("Закройте период" in x["text"] for x in ps.reminders(users["chief"], first))
    r = ps.reminders(users["admin"], first.replace(day=10))
    assert any("зарплату" in x["text"] for x in r)


def test_month_helpers():
    assert ps.prev_month(date(2026, 1, 15)) == date(2025, 12, 1)
    assert ps.month_end(date(2026, 2, 1)) == date(2026, 2, 28)
    assert ps.parse_month("2026-03", None) == date(2026, 3, 1)
    assert ps.parse_month("bad", "x") == "x"


def test_general_salary_respects_closure_and_limits_workshop_payment(users, org, op1):
    entry = work(users, org, op1, 10, day(PREV))
    with pytest.raises(ValidationError, match="закрытый период"):
        pay(users["admin"], org, "salary", entry.amount, PREV)
    ps.close_period(users["chief"], PREV, org["w1"].pk)
    pay(users["admin"], org, "salary", entry.amount, PREV)
    with pytest.raises(ValidationError, match="остаток"):
        pay(users["chief"], org, "salary", entry.amount, PREV)
    assert bal(org, PREV)["remaining"] == 0
    assert Payout.objects.count() == 1


def test_general_salary_requires_all_worked_workshops_closed(users, org, op1, op_w2):
    work(users, org, op1, 10, day(PREV))
    work(users, org, op_w2, 10, day(PREV), brigade="b3")
    ps.close_period(users["chief"], PREV, org["w1"].pk)
    with pytest.raises(ValidationError, match="закрытый период"):
        pay(users["admin"], org, "salary", 1, PREV)
    ps.close_period(users["admin"], PREV, org["w2"].pk)
    pay(users["admin"], org, "salary", 1, PREV)


def test_duplicate_payout_submission(client, users, org, op1):
    work(users, org, op1, 100, day(PREV))
    client.force_login(users["admin"])
    data = dict(seamstress=org["anna"].pk, kind="advance", month=f"{PREV:%Y-%m}",
                amount="1", request_id=str(uuid4()))
    assert client.post("/payroll/pay/", data).status_code == 302
    assert "уже сохранена" in client.post("/payroll/pay/", data).content.decode()
    assert Payout.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_concurrent_salary_requests(users, org, op1):
    if not connection.features.has_select_for_update:
        pytest.skip("Нужна база с блокировкой строк")
    entry = work(users, org, op1, 10, day(PREV))
    ps.close_period(users["chief"], PREV, org["w1"].pk)
    ready = Barrier(2, timeout=15)

    def attempt(actor):
        try:
            ready.wait()
            pay(actor, org, "salary", entry.amount, PREV)
            return True
        except ValidationError:
            return False
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sum(pool.map(attempt, [users["admin"], users["chief"]])) == 1
    assert Payout.objects.count() == 1
    assert bal(org, PREV)["remaining"] == 0
