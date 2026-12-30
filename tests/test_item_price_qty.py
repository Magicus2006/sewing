"""Цена и количество меняются на странице изделия, а не в таблице изделий заказа; сумма расценок всех операций."""
import re
from decimal import Decimal

import pytest
from django.urls import reverse

from journal.models import EntryStatus, WorkEntry
from journal.services import create_entry
from production.calc import OpInput, calculate
from production.history import snapshot, update_price_qty
from production.models import Client, Order, OrderItem
from production.services import create_item

D = Decimal
OPS = [
    {"name": "Стачать", "sample_time_sec": 270, "sample_qty": 10, "mode": "time", "fixed_rate": None},
    {"name": "Обметать", "sample_time_sec": 2210, "sample_qty": 13, "mode": "time", "fixed_rate": None},
    {"name": "Пуговицы", "sample_time_sec": 0, "sample_qty": 1, "mode": "fixed", "fixed_rate": D("5.00")},
]


def digits(html):
    return re.sub(r"\D", "", html)


@pytest.fixture
def item(org, users):
    order = Order.objects.create(client=Client.objects.create(name="ООО Ромашка"), workshop=org["w1"], title="Блузки")
    return create_item(order, name="Блузка", number="РО01", qty=10, customer_price=D("370"), tax_pct=D("8"), cutting_cost=D("15"),
                       shop_pct=D("60"), operations=[dict(o) for o in OPS], user=users["admin"])


def url(item):
    return reverse("item_detail", args=[item.order_id, item.pk])


def rates(item):
    return [o.rate for o in item.operations.order_by("seq")]


def post(client, user, item, **data):
    client.force_login(user)
    return client.post(url(item), data)


# ---------------------------------------------------------------- вкладка «Изделия» больше не правит количество

def test_items_tab_has_no_quantity_inputs_or_save_button(client, users, item):
    client.force_login(users["admin"])
    html = client.get(reverse("order_detail", args=[item.order_id]), {"tab": "items"}).content.decode()
    assert 'name="qty_' not in html and "Сохранить количество" not in html and "<form" not in html.split("</nav>")[1].split("<script>")[0]
    assert "<td class=\"num\">10</td>" in html                                             # количество показано просто числом


def test_order_page_post_ignores_quantity_fields(client, users, item):
    client.force_login(users["admin"])
    client.post(reverse("order_detail", args=[item.order_id]), {"tab": "items", f"qty_{item.pk}": "99"})
    item.refresh_from_db()
    assert item.qty == 10


# ---------------------------------------------------------------- страница изделия: форма

def test_item_page_has_editable_price_qty_total_for_admin(client, users, item):
    client.force_login(users["admin"])
    html = client.get(url(item)).content.decode()
    assert 'name="customer_price" value="370,00"' in html and 'name="qty" value="10"' in html and 'name="total" value="3700,00"' in html
    assert "js/money_fields.js" in html and "Сохранить параметры</button>" in html


def test_chief_sees_only_quantity_field(client, users, item):
    client.force_login(users["chief"])
    html = client.get(url(item)).content.decode()
    assert 'name="qty" value="10"' in html and 'name="customer_price"' not in html and 'name="total"' not in html
    assert not re.search(r"\b370(?:00)?\b", html) and "Цена за изделие" not in html


def test_master_has_no_form_and_sees_quantity(client, users, item):
    client.force_login(users["master"])
    html = client.get(url(item)).content.decode()
    assert 'id="params-form"' not in html and 'name="qty"' not in html and "Количество" in html and "10 <small>шт.</small>" in html


def test_seamstress_and_master_cannot_post(client, users, item):
    for key in ("master", "seamstress"):
        assert post(client, users[key], item, customer_price="999", qty="99", edited="price").status_code == 403
    item.refresh_from_db()
    assert (item.customer_price, item.qty) == (D("370.00"), 10)


# ---------------------------------------------------------------- смена цены и количества

def test_admin_changes_price_and_rates_are_recalculated(client, users, item):
    before = rates(item)
    resp = post(client, users["admin"], item, customer_price="450", qty="10", total="", edited="price")
    assert resp.status_code == 302 and resp["Location"] == url(item)
    item.refresh_from_db()
    assert item.customer_price == D("450.00")
    calc = calculate(D("450"), D("8"), D("15"), D("60"), [OpInput(270, 10), OpInput(2210, 13), OpInput(0, 1, "fixed", D("5.00"))])
    assert rates(item) == [r.rate for r in calc.ops] and rates(item) != before


def test_admin_changes_quantity_only_rates_stay(client, users, item):
    before = rates(item)
    post(client, users["admin"], item, customer_price="370", qty="25", total="", edited="price")
    item.refresh_from_db()
    assert item.qty == 25 and item.customer_price == D("370.00") and rates(item) == before


def test_sum_edit_gives_price(client, users, item):
    post(client, users["admin"], item, customer_price="370", qty="3", total="1000", edited="total")
    item.refresh_from_db()
    assert (item.qty, item.customer_price) == (3, D("333.33"))
    assert rates(item) == [r.rate for r in calculate(D("333.33"), D("8"), D("15"), D("60"),
                                                     [OpInput(270, 10), OpInput(2210, 13), OpInput(0, 1, "fixed", D("5.00"))]).ops]


def test_stale_sum_is_ignored_when_price_edited_last(client, users, item):
    post(client, users["admin"], item, customer_price="400", qty="2", total="99999", edited="price")
    item.refresh_from_db()
    assert (item.customer_price, item.qty) == (D("400.00"), 2)


def test_comma_decimals(client, users, item):
    post(client, users["admin"], item, customer_price="412,50", qty="10", total="", edited="price")
    item.refresh_from_db()
    assert item.customer_price == D("412.50")


def test_chief_changes_quantity_but_not_price(client, users, item):
    before = rates(item)
    resp = post(client, users["chief"], item, customer_price="1", qty="40", total="1", edited="total")     # лишнее игнорируется
    assert resp.status_code == 302
    item.refresh_from_db()
    assert item.qty == 40 and item.customer_price == D("370.00") and rates(item) == before


@pytest.mark.parametrize("data,field", [
    ({"customer_price": "abc", "qty": "10"}, "customer_price"), ({"customer_price": "0", "qty": "10"}, "customer_price"),
    ({"customer_price": "", "qty": "10", "total": ""}, "customer_price"), ({"customer_price": "370", "qty": "0"}, "qty"),
    ({"customer_price": "370", "qty": "1,5"}, "qty"), ({"customer_price": "370", "qty": ""}, "qty"),
])
def test_invalid_input_changes_nothing_and_shows_error(client, users, item, data, field):
    resp = post(client, users["admin"], item, edited="price", **data)
    html = resp.content.decode()
    assert resp.status_code == 400 and 'role="alert"' in html
    item.refresh_from_db()
    assert (item.customer_price, item.qty) == (D("370.00"), 10) and item.revisions.count() == 1


def test_price_too_low_for_calculation_is_rejected_and_rolled_back(client, users, item):
    before = rates(item)
    resp = post(client, users["admin"], item, customer_price="15", qty="99", edited="price")       # после налога и раскроя ничего не остаётся
    assert resp.status_code == 400 and "больше нуля" in resp.content.decode()
    item.refresh_from_db()
    assert (item.customer_price, item.qty) == (D("370.00"), 10) and rates(item) == before and item.revisions.count() == 1
    html = resp.content.decode()
    assert 'name="customer_price" value="15,00"' in html and 'name="qty" value="99"' in html        # введённое осталось в полях


def test_no_change_means_no_new_version(client, users, item):
    resp = post(client, users["admin"], item, customer_price="370", qty="10", total="", edited="price")
    assert resp.status_code == 302 and item.revisions.count() == 1


# ---------------------------------------------------------------- история и выработка

def test_change_is_recorded_in_history_without_amounts(client, users, item):
    post(client, users["admin"], item, customer_price="450", qty="20", total="", edited="price")
    rev = item.revisions.get(number=2)
    assert rev.note == "Изменена цена, количество 10 → 20" and rev.created_by == users["admin"]
    assert "450" not in rev.note and rev.snapshot["params"]["customer_price"] == "450.00" and rev.snapshot["params"]["qty"] == 20
    client.force_login(users["chief"])                                                              # историю видят и те, кому цена не показывается
    html = client.get(reverse("item_techcard_history", args=[item.order_id, item.pk])).content.decode()
    assert "Изменены параметры изделия: цена, количество" in html
    # Склеивание всех цифр страницы иногда давало «450» из случайных символов CSRF-токена.
    assert not re.search(r"\b450(?:00)?\b", html)


def test_quantity_change_only_note(users, item):
    rev = update_price_qty(item, D("370.00"), 15, users["chief"])
    assert rev.note == "Количество 10 → 15" and "цен" not in rev.note.lower()


def test_legacy_item_gets_baseline_before_price_change(users, org):
    from production.models import ProductTemplate, TemplateOperation
    from production.services import add_item_from_template

    t = ProductTemplate.objects.create(code="1", name="Блузка")
    TemplateOperation.objects.create(template=t, seq=1, name="Шов", sample_time_sec=100, sample_qty=1)
    order = Order.objects.create(client=Client.objects.create(name="К"), workshop=org["w1"], title="З")
    legacy = add_item_from_template(order, t, qty=5, customer_price=D("300"), tax_pct=D("8"), cutting_cost=D("15"))
    update_price_qty(legacy, D("350.00"), 5, users["admin"])
    first, second = legacy.revisions.order_by("number")
    assert first.snapshot["params"]["customer_price"] == "300.00" and second.snapshot["params"]["customer_price"] == "350.00"


def test_existing_work_keeps_old_rates_after_price_change(client, users, org, item):
    e = create_entry(users["admin"], org["anna"], org["b1"], item.operations.get(seq=1), 4)
    WorkEntry.objects.filter(pk=e.pk).update(status=EntryStatus.CONFIRMED)
    old = WorkEntry.objects.get(pk=e.pk).rate_snapshot
    post(client, users["admin"], item, customer_price="500", qty="10", total="", edited="price")
    e.refresh_from_db()
    assert e.rate_snapshot == old and item.operations.get(seq=1).rate != old
    client.force_login(users["admin"])
    assert "внесена выработка" in client.get(url(item)).content.decode()


def test_other_items_untouched(client, users, item):
    other = create_item(item.order, name="Брюки", number="РО02", qty=3, customer_price=D("500"), tax_pct=D(0), cutting_cost=D(0),
                        shop_pct=D(60), operations=[dict(OPS[0])], user=users["admin"])
    snap = snapshot(other)
    post(client, users["admin"], item, customer_price="999", qty="7", total="", edited="price")
    other.refresh_from_db()
    assert snapshot(other) == snap and other.qty == 3


# ---------------------------------------------------------------- сумма расценок всех операций

def test_rates_total_shown_on_item_page(client, users, item):
    total = sum(rates(item))
    client.force_login(users["admin"])
    html = client.get(url(item)).content.decode()
    assert "Сумма расценок" in html                                                        # в сводке сверху
    footer = html.split("<tfoot>")[1].split("</tfoot>")[0]
    assert "Сумма расценок" in footer and digits(str(total)) in digits(footer)             # и итогом под таблицей
    summary = html.split("Сумма расценок")[1].split("</div>")[0]
    assert digits(str(total)) in digits(summary)


def test_rates_total_equals_shop_fund(client, users, item):
    calc = calculate(D("370"), D("8"), D("15"), D("60"), [OpInput(270, 10), OpInput(2210, 13), OpInput(0, 1, "fixed", D("5.00"))])
    assert abs(sum(rates(item)) - calc.shop_fund) <= D("0.02")


def test_rates_total_visible_to_all_staff_and_follows_edits(client, users, item):
    for key in ("chief", "master"):
        client.force_login(users[key])
        assert "Сумма расценок" in client.get(url(item)).content.decode()
    post(client, users["admin"], item, customer_price="450", qty="10", total="", edited="price")
    client.force_login(users["chief"])
    html = client.get(url(item)).content.decode()
    assert digits(str(sum(rates(item)))) in digits(html.split("<tfoot>")[1])


def test_item_without_operations_has_no_footer(client, users, org):
    order = Order.objects.create(client=Client.objects.create(name="К"), workshop=org["w1"], title="З")
    it = OrderItem.objects.create(order=order, name="Пусто", qty=5, customer_price=D("100"))
    client.force_login(users["admin"])
    html = client.get(url(it)).content.decode()
    assert "<tfoot>" not in html and "0,00 ₽" in html


def test_qty_change_reopens_order_and_restores_remaining_report(item, users, org, client):
    from reports.services import remaining_operations

    for op in item.operations.all():
        create_entry(users["admin"], org["anna"], org["b1"], op, item.qty)
    item.order.refresh_from_db()
    assert item.order.status == "done"
    response = post(client, users["chief"], item, qty="20")
    assert response.status_code == 302
    item.order.refresh_from_db()
    assert item.order.status == "in_progress"
    rows, _ = remaining_operations(item.order_id)
    assert [row["remaining"] for row in rows] == [10, 10, 10]


def test_admin_order_price_edit_recalculates_and_rolls_back_on_error(client, users, item):
    client.force_login(users["admin"])
    url = reverse("admin:production_order_change", args=[item.order_id])
    data = {
        "client": item.order.client_id, "workshop": item.order.workshop_id, "title": item.order.title, "status": "new",
        "items-TOTAL_FORMS": "1", "items-INITIAL_FORMS": "1", "items-MIN_NUM_FORMS": "0", "items-MAX_NUM_FORMS": "1000",
        "items-0-id": item.pk, "items-0-order": item.order_id, "items-0-name": item.name, "items-0-number": item.number,
        "items-0-qty": "10", "items-0-customer_price": "450", "items-0-tax_pct": "8",
        "items-0-cutting_cost": "15", "items-0-shop_pct": "60",
    }
    assert client.post(url, data).status_code == 302
    item.refresh_from_db()
    assert item.customer_price == 450 and sum(rates(item)) == D("239.40")
    assert item.revisions.count() == 2 and item.revisions.latest("number").snapshot == snapshot(item)
    data["items-0-customer_price"] = "1"
    response = client.post(url, data, follow=True)
    assert "Изменения не сохранены" in response.content.decode()
    item.refresh_from_db()
    assert item.customer_price == 450 and item.revisions.count() == 2
