from decimal import Decimal

import pytest
from django.urls import reverse

from journal import services as js
from journal.models import PeriodClosure
from payroll import services as ps
from payroll.models import Payout
from tests.test_payroll import PREV, TODAY, day, make_op

D = Decimal


@pytest.fixture
def op1(org):
    return make_op(org["w1"], "Заказ 1")


@pytest.fixture
def worked(users, org, op1):
    return js.create_entry(users["admin"], org["anna"], org["b1"], op1, 100, day(PREV))


def login(client, user):
    client.force_login(user)
    return client


def test_payroll_pages_closed_to_master_and_seamstress(client, users):
    for key in ("master", "seamstress"):
        login(client, users[key])
        for name in ("payroll_statement", "payroll_pay", "payroll_payouts"):
            assert client.get(reverse(name)).status_code == 403
    login(client, users["seamstress"])
    assert client.post(reverse("payroll_close"), {"month": f"{PREV:%Y-%m}", "workshop": "1", "action": "close"}).status_code == 403


def test_my_money_only_for_seamstress(client, users):
    login(client, users["master"])
    assert client.get(reverse("my_money")).status_code == 403


def test_statement_shows_rows_and_totals(client, users, org, worked):
    login(client, users["chief"])
    resp = client.get(reverse("payroll_statement"), {"month": f"{PREV:%Y-%m}"})
    html = resp.content.decode()
    assert resp.status_code == 200 and "Анна" in html and "Итого" in html
    assert resp.context["totals"]["accrued"] == worked.amount


def test_statement_chief_sees_no_other_workshop_controls(client, users, org, worked):
    login(client, users["chief"])
    panel = client.get(reverse("payroll_statement"), {"month": f"{PREV:%Y-%m}"}).context["panel"]
    assert [p["workshop"] for p in panel] == [org["w1"]]
    login(client, users["admin"])
    panel = client.get(reverse("payroll_statement"), {"month": f"{PREV:%Y-%m}"}).context["panel"]
    assert {p["workshop"] for p in panel} == {org["w1"], org["w2"]}


def test_chief_closes_and_admin_reopens_via_post(client, users, org, worked):
    data = {"month": f"{PREV:%Y-%m}", "workshop": org["w1"].pk, "action": "close"}
    login(client, users["chief"])
    assert client.post(reverse("payroll_close"), data).status_code == 302
    assert PeriodClosure.objects.count() == 1
    client.post(reverse("payroll_close"), data | {"action": "reopen"})  # начальник открыть заново не может
    assert PeriodClosure.objects.count() == 1
    login(client, users["admin"])
    client.post(reverse("payroll_close"), data | {"action": "reopen"})
    assert PeriodClosure.objects.count() == 0


def test_chief_cannot_close_other_workshop_by_post(client, users, org, worked):
    login(client, users["chief"])
    client.post(reverse("payroll_close"), {"month": f"{PREV:%Y-%m}", "workshop": org["w2"].pk, "action": "close"})
    assert PeriodClosure.objects.count() == 0


def test_admin_closes_all_workshops(client, users, org, worked):
    login(client, users["admin"])
    client.post(reverse("payroll_close"), {"month": f"{PREV:%Y-%m}", "workshop": "all", "action": "close"})
    assert PeriodClosure.objects.count() == 2


def test_pay_form_hint_and_submit(client, users, org, worked):
    login(client, users["chief"])
    url = reverse("payroll_pay")
    page = client.get(url, {"seamstress": org["anna"].pk, "kind": "advance", "month": f"{PREV:%Y-%m}"})
    assert page.status_code == 200 and page.context["hint"]["remaining"] == worked.amount
    resp = client.post(url, {"seamstress": org["anna"].pk, "kind": "advance", "month": f"{PREV:%Y-%m}", "amount": "50",
                             "method": "cash", "date": TODAY.isoformat()})
    assert resp.status_code == 302
    p = Payout.objects.get()
    assert p.amount == D("50.00") and p.workshop_id == org["w1"].pk and p.created_by == users["chief"]


def test_pay_overpay_requires_confirmation(client, users, org, worked):
    login(client, users["admin"])
    data = {"seamstress": org["anna"].pk, "kind": "advance", "month": f"{PREV:%Y-%m}",
            "amount": str(worked.amount + 100), "method": "card", "date": TODAY.isoformat()}
    resp = client.post(reverse("payroll_pay"), data)
    assert resp.status_code == 200 and "Всё равно выплатить" in resp.content.decode() and not Payout.objects.exists()
    assert client.post(reverse("payroll_pay"), data | {"force": "1"}).status_code == 302
    assert Payout.objects.count() == 1


def test_pay_validation_message(client, users, org, worked):
    login(client, users["admin"])
    resp = client.post(reverse("payroll_pay"), {"seamstress": org["anna"].pk, "kind": "advance", "month": f"{PREV:%Y-%m}",
                                                "amount": "abc", "method": "cash", "date": TODAY.isoformat()})
    assert resp.status_code == 200 and "числом" in resp.content.decode()


def test_chief_cannot_pay_seamstress_of_other_workshop(client, users, org, worked):
    login(client, users["chief"])
    resp = client.post(reverse("payroll_pay"), {"seamstress": org["vera"].pk, "kind": "advance", "month": f"{PREV:%Y-%m}",
                                                "amount": "1", "method": "cash", "date": TODAY.isoformat()})
    assert resp.status_code == 200 and "Выберите швею" in resp.content.decode()
    assert not Payout.objects.exists()


def test_payouts_list_scope_and_cancel(client, users, org, worked):
    own = ps.create_payout(users["chief"], org["anna"], "advance", "10", "cash", TODAY, PREV)
    general = ps.create_payout(users["admin"], org["anna"], "advance", "5", "cash", TODAY, PREV)
    login(client, users["chief"])
    listed = {p.pk for p in client.get(reverse("payroll_payouts")).context["payouts"]}
    assert listed == {own.pk}                       # общая выплата администратора начальнику не видна
    client.post(reverse("payroll_payout_cancel", args=[general.pk]), {"reason": "x"})
    general.refresh_from_db()
    assert not general.is_cancelled
    client.post(reverse("payroll_payout_cancel", args=[own.pk]), {"reason": "Ошибка"})
    own.refresh_from_db()
    assert own.is_cancelled
    login(client, users["admin"])
    assert {p.pk for p in client.get(reverse("payroll_payouts")).context["payouts"]} == {own.pk, general.pk}


def test_my_money_shows_own_numbers_only(client, users, org, op1, worked):
    js.create_entry(users["admin"], org["olga"], org["b2"], op1, 50, day(PREV))
    ps.create_payout(users["admin"], org["anna"], "advance", "20", "cash", TODAY, PREV)
    ps.create_payout(users["admin"], org["olga"], "advance", "7", "cash", TODAY, PREV)
    login(client, users["seamstress"])  # Анна
    resp = client.get(reverse("my_money"), {"month": f"{PREV:%Y-%m}"})
    cur = resp.context["current"]
    assert cur["accrued"] == worked.amount and cur["advance"] == D("20.00")
    assert cur["remaining"] == worked.amount - 20
    assert [p.amount for p in resp.context["payouts"]] == [D("20.00")]
    assert "Ольга" not in resp.content.decode()


def test_my_money_history_lists_months(client, users, org, worked):
    login(client, users["seamstress"])
    history = client.get(reverse("my_money")).context["history"]
    assert any(h["month"] == PREV and h["accrued"] == worked.amount for h in history)


def test_home_reminders_render(client, users, org, worked, monkeypatch):
    from payroll import services

    monkeypatch.setattr("accounts.views.reminders", lambda user: [{"text": "Пора выплатить аванс", "url": "/payroll/pay/"}])
    login(client, users["admin"])
    assert "Пора выплатить аванс" in client.get(reverse("home")).content.decode()


def test_cancelled_payout_excluded_in_statement(client, users, org, worked):
    p = ps.create_payout(users["admin"], org["anna"], "advance", "30", "cash", TODAY, PREV)
    ps.cancel_payout(users["admin"], p.pk, "Ошибка")
    login(client, users["admin"])
    totals = client.get(reverse("payroll_statement"), {"month": f"{PREV:%Y-%m}"}).context["totals"]
    assert totals["advance"] == 0 and totals["remaining"] == worked.amount
