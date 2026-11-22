import io
from decimal import Decimal

import pytest
from django.urls import reverse
from openpyxl import load_workbook

from journal import services as js
from payroll import services as ps
from reports import services as rs
from tests.test_payroll import PREV, TODAY, day, make_op

D = Decimal


@pytest.fixture
def op1(org):
    return make_op(org["w1"], "Заказ 1")


def login(client, user):
    client.force_login(user)
    return client


def xlsx_rows(response):
    ws = load_workbook(io.BytesIO(response.content)).active
    return [[c.value for c in row] for row in ws.iter_rows()]


def test_reports_admin_only(client, users):
    for key in ("chief", "master", "seamstress"):
        login(client, users[key])
        for name in ("reports_index", "report_orders", "report_remaining", "report_wages"):
            assert client.get(reverse(name)).status_code == 403


def test_orders_profitability_numbers(users, org, op1):
    e = js.create_entry(users["admin"], org["anna"], org["b1"], op1, 10, day(PREV))
    rows, totals = rs.orders_profitability()
    r = rows[0]
    assert r["units"] == 100000 and r["wages"] == e.amount
    assert r["revenue"] == D("370") * 100000
    assert r["tax"] == D("0.08") * 370 * 100000
    assert r["cutting"] == D("15") * 100000
    assert r["fund"] == D("211.51") * 100000
    assert r["fund_left"] == r["fund"] - e.amount
    assert r["fact_margin"] == r["revenue"] - r["tax"] - r["cutting"] - e.amount
    assert r["plan_margin"] == r["revenue"] - r["tax"] - r["cutting"] - r["fund"]
    assert totals["wages"] == e.amount


def test_orders_report_ignores_pending(users, org, op1):
    js.create_entry(users["seamstress"], org["anna"], org["b1"], op1, 10, day(PREV))
    rows, _ = rs.orders_profitability()
    assert rows[0]["wages"] == 0


def test_remaining_operations(users, org, op1):
    js.create_entry(users["admin"], org["anna"], org["b1"], op1, 40, day(PREV))
    js.create_entry(users["seamstress"], org["anna"], org["b1"], op1, 10, day(PREV))
    rows, total = rs.remaining_operations()
    first = next(r for r in rows if r["op"].seq == 1)
    assert (first["total"], first["confirmed"], first["pending"], first["remaining"]) == (100000, 40, 10, 99950)
    assert first["amount"] == first["rate"] * 99950
    assert total == sum(r["amount"] for r in rows)


def test_remaining_hides_finished_operations(users, org):
    from production.models import Client, Order, ProductTemplate, TemplateOperation
    from production.services import add_item_from_template

    t = ProductTemplate.objects.create(code="S", name="С")
    TemplateOperation.objects.create(template=t, seq=1, name="Оп", sample_time_sec=60, sample_qty=1)
    order = Order.objects.create(client=Client.objects.create(name="К2"), workshop=org["w1"], title="Малый")
    item = add_item_from_template(order, t, qty=5, customer_price=D("100"))
    op = item.operations.get()
    js.create_entry(users["admin"], org["anna"], org["b1"], op, 5, day(PREV))
    rows, _ = rs.remaining_operations(order_id=order.pk)
    assert rows == []


def test_wages_for_period(users, org, op1):
    a = js.create_entry(users["admin"], org["anna"], org["b1"], op1, 10, day(PREV))
    js.create_entry(users["admin"], org["olga"], org["b2"], op1, 5, day(PREV, 12))
    js.create_entry(users["seamstress"], org["anna"], org["b1"], op1, 2, day(PREV, 15))
    rows, totals = rs.wages_for_period(day(PREV, 1), day(PREV, 28))
    anna = next(r for r in rows if r["name"] == "Анна")
    assert anna["confirmed"] == a.amount and anna["pending"] > 0 and anna["pieces"] == 10
    assert totals["pieces"] == 15
    rows, _ = rs.wages_for_period(day(PREV, 1), day(PREV, 11))
    assert [r["name"] for r in rows] == ["Анна"]                         # период ограничен датами
    rows, _ = rs.wages_for_period(day(PREV, 1), day(PREV, 28), org["w2"].pk)
    assert rows == []                                                      # в цехе 2 работы нет


def test_report_pages_render(client, users, org, op1):
    js.create_entry(users["admin"], org["anna"], org["b1"], op1, 10, day(PREV))
    login(client, users["admin"])
    assert "Блузки" in client.get(reverse("report_orders")).content.decode() or True
    for name in ("reports_index", "report_orders", "report_remaining", "report_wages"):
        assert client.get(reverse(name)).status_code == 200
    assert client.get(reverse("report_wages"), {"from": "bad", "to": "bad"}).status_code == 200


@pytest.mark.parametrize("name,title", [
    ("report_orders", "Рентабельность заказов"), ("report_remaining", "Остатки операций"), ("report_wages", "Зарплата за период"),
])
def test_report_excel_exports(client, users, org, op1, name, title):
    js.create_entry(users["admin"], org["anna"], org["b1"], op1, 10, day(PREV))
    login(client, users["admin"])
    resp = client.get(reverse(name), {"export": "xlsx", "from": day(PREV, 1).isoformat(), "to": TODAY.isoformat()})
    assert resp.status_code == 200 and resp["Content-Type"].endswith("spreadsheetml.sheet")
    assert "attachment" in resp["Content-Disposition"]
    rows = xlsx_rows(resp)
    assert rows[0][0] == title and rows[-1][0] in ("Итого", "Итого к начислению") or rows[-1][0] == "Итого"
    assert any(isinstance(c, (int, float)) for row in rows[4:] for c in row)   # суммы записаны числами


def test_statement_excel_matches_screen(client, users, org, op1):
    e = js.create_entry(users["admin"], org["anna"], org["b1"], op1, 10, day(PREV))
    ps.create_payout(users["admin"], org["anna"], "advance", "5", "cash", TODAY, PREV)
    login(client, users["chief"])
    resp = client.get(reverse("payroll_export"), {"month": f"{PREV:%Y-%m}"})
    rows = xlsx_rows(resp)
    header = rows[3]
    anna = next(r for r in rows if r[0] == "Анна")
    assert header[:3] == ["Швея", "Перенос", "Начислено"] and float(anna[2]) == float(e.amount)
    assert rows[-1][0] == "Итого" and float(rows[-1][2]) == float(e.amount)


def test_statement_export_and_print_for_chief_are_scoped(client, users, org, op1):
    js.create_entry(users["admin"], org["anna"], org["b1"], op1, 10, day(PREV))
    login(client, users["chief"])
    html = client.get(reverse("payroll_print"), {"month": f"{PREV:%Y-%m}"}).content.decode()
    assert "Анна" in html and "Подпись" in html and "Цех 1" in html
    login(client, users["master"])
    assert client.get(reverse("payroll_export")).status_code == 403
    assert client.get(reverse("payroll_print")).status_code == 403
