"""Окно «Новое изделие»: номера с префиксом клиента, цена/количество/сумма, техкарта изделия."""
import json
import re
from decimal import Decimal

import pytest
from django.db import IntegrityError, transaction
from django.urls import reverse

from production import itemform
from production.calc import OpInput, calculate
from production.models import Client, ItemOperation, Order, OrderItem, ProductTemplate, TemplateOperation
from production.numbering import fold, next_number, number_taken, prefix_taken, split_number, suggest_prefix
from production.services import create_item

D = Decimal


def op(name="Стачать", time=270, qty=10, mode="time", fixed=""):
    return {"name": name, "sample_time_sec": time, "sample_qty": qty, "mode": mode, "fixed_rate": fixed}


OPS = [op("Стачать", 270, 10), op("Обметать", 2210, 13), op("Пуговицы", 0, 1, "fixed", "5,00")]


@pytest.fixture
def admin_client(client, users):
    client.force_login(users["admin"])
    return client


@pytest.fixture
def order(org):
    return Order.objects.create(client=Client.objects.create(name="ООО Ромашка"), workshop=org["w1"], title="Блузки")


def initial_ops(html):
    """Операции, которые страница передаёт скрипту (json_script экранирует кириллицу, поэтому разбираем JSON)."""
    raw = re.search(r'<script id="initial-ops" type="application/json">(.*?)</script>', html, re.S).group(1)
    return json.loads(raw)


def post_data(**kw):
    data = {"name": "Блузка", "number": "", "customer_price": "370", "qty": "10", "total": "", "edited": "price",
            "tax_pct": "8", "cutting_cost": "15", "shop_pct": "60", "template_id": "", "operations": json.dumps(OPS)}
    data.update(kw)
    return data


def add(admin_client, order, **kw):
    return admin_client.post(reverse("item_add", args=[order.pk]), post_data(**kw))


# ---------------------------------------------------------------- номера

def test_split_number():
    assert split_number("вк07") == ("ВК", 7) and split_number("AB100") == ("AB", 100)
    assert split_number("A1") is None and split_number("ВК1") is None and split_number("ВАК01") is None and split_number("") is None


def test_fold_treats_lookalike_letters_as_equal():
    assert fold("АВ01") == fold("AB01") == "AB01"
    assert fold("ВК01") != fold("ВЛ01")


def test_suggest_prefix_skips_legal_form_and_avoids_collisions(db):
    c1 = Client.objects.create(name="ООО «Ромашка»")
    assert suggest_prefix(c1) == "РО"
    c1.prefix = "РО"
    c1.save()
    assert suggest_prefix(Client.objects.create(name="Рокот")) == "РК"          # РО занят, берётся следующая пара
    assert suggest_prefix(Client(name="Alpha Ltd")) == "AL"                     # латиница остаётся латиницей
    assert suggest_prefix(Client(name="123")) == "АА"                           # в названии нет букв: запасной вариант


def test_prefix_taken_compares_lookalikes(db):
    Client.objects.create(name="X", prefix="АВ")                                 # русские А и В
    assert prefix_taken("AB") and not prefix_taken("АГ")


def test_next_number_sequence(order):
    client = order.client
    assert next_number(client) == "РО01"
    client.prefix = "ВК"
    client.save()
    assert next_number(client) == "ВК01"
    for n in ("ВК01", "ВК07", "ЗТ50"):
        OrderItem.objects.create(order=order, name="x", qty=1, customer_price=1, number=n)
    assert next_number(client) == "ВК08"                                         # чужие префиксы не учитываются
    OrderItem.objects.create(order=order, name="x", qty=1, customer_price=1, number="ВК99")
    assert next_number(client) == "ВК100"                                        # после 99 разрядность растёт
    OrderItem.objects.create(order=order, name="x", qty=1, customer_price=1, number="BK120")   # латинские B и K похожи на русские В и К и считаются теми же буквами
    assert next_number(client) == "ВК121"


def test_number_taken_and_blank_numbers_do_not_collide(order):
    OrderItem.objects.create(order=order, name="a", qty=1, customer_price=1, number="ab01")   # приводится к верхнему регистру
    OrderItem.objects.create(order=order, name="b", qty=1, customer_price=1, number="")
    OrderItem.objects.create(order=order, name="c", qty=1, customer_price=1)
    assert OrderItem.objects.get(name="a").number == "AB01" and OrderItem.objects.get(name="b").number is None
    assert number_taken("АВ01") and not number_taken("AB02")
    with pytest.raises(IntegrityError), transaction.atomic():
        OrderItem.objects.create(order=order, name="d", qty=1, customer_price=1, number="AB01")


def test_client_prefix_is_normalized_and_unique(db):
    c = Client.objects.create(name="A", prefix="  вк ")
    assert c.prefix == "ВК"
    Client.objects.create(name="B"); Client.objects.create(name="C")                          # пустые префиксы не мешают друг другу
    with pytest.raises(IntegrityError), transaction.atomic():
        Client.objects.create(name="D", prefix="ВК")


# ---------------------------------------------------------------- разбор формы

def parse(client, **kw):
    from django.http import QueryDict
    q = QueryDict(mutable=True)
    q.update(post_data(**kw))
    return itemform.parse(q, client)


def test_parse_price_and_qty_give_total(order):
    cleaned, errors, values = parse(order.client, customer_price="370,50", qty="3")
    assert not errors and cleaned["customer_price"] == D("370.50") and values["total"] == "1111,50"


def test_parse_total_edited_last_gives_price(order):
    cleaned, errors, values = parse(order.client, customer_price="1", qty="3", total="1000", edited="total")
    assert cleaned["customer_price"] == D("333.33") and values["customer_price"] == "333,33" and values["total"] == "999,99"


def test_parse_price_edited_last_ignores_stale_total(order):
    cleaned, _, values = parse(order.client, customer_price="400", qty="3", total="1000", edited="price")
    assert cleaned["customer_price"] == D("400") and values["total"] == "1200,00"


def test_parse_total_only(order):
    cleaned, errors, _ = parse(order.client, customer_price="", total="2000", edited="", qty="4")
    assert not errors and cleaned["customer_price"] == D("500.00")


@pytest.mark.parametrize("kw,field", [
    ({"name": ""}, "name"), ({"customer_price": "", "total": ""}, "customer_price"), ({"customer_price": "abc"}, "customer_price"),
    ({"customer_price": "0"}, "customer_price"), ({"qty": "0"}, "qty"), ({"qty": "1,5"}, "qty"), ({"qty": ""}, "qty"),
    ({"number": "К1"}, "number"), ({"number": "VK1"}, "number"), ({"number": "VК01"}, "number"),     # последняя: русская К среди латиницы
    ({"tax_pct": "100"}, "tax_pct"), ({"tax_pct": "-1"}, "tax_pct"), ({"shop_pct": "0"}, "shop_pct"), ({"shop_pct": "101"}, "shop_pct"),
    ({"cutting_cost": "-5"}, "cutting_cost"), ({"operations": "[]"}, "operations"), ({"operations": "не json"}, "operations"),
])
def test_parse_rejects_bad_input(order, kw, field):
    cleaned, errors, _ = parse(order.client, **kw)
    assert cleaned is None and field in errors


@pytest.mark.parametrize("row", [
    {"name": "", "sample_time_sec": 10, "sample_qty": 1}, {"name": "А", "sample_time_sec": 0, "sample_qty": 1},
    {"name": "А", "sample_time_sec": -1, "sample_qty": 1}, {"name": "А", "sample_time_sec": 5, "sample_qty": 0},
    {"name": "А", "sample_time_sec": 5, "sample_qty": 1, "mode": "zzz"},
    {"name": "А", "sample_time_sec": 0, "sample_qty": 1, "mode": "fixed", "fixed_rate": ""},
    {"name": "А", "sample_time_sec": 0, "sample_qty": 1, "mode": "fixed", "fixed_rate": "abc"},
    {"name": "А" * 201, "sample_time_sec": 5, "sample_qty": 1},
])
def test_parse_rejects_bad_operations(order, row):
    _, errors, _ = parse(order.client, operations=json.dumps([row]))
    assert "operations" in errors


def test_parse_skips_blank_operation_rows(order):
    ops = [op("Стачать"), {"name": "", "sample_time_sec": 0, "sample_qty": 1, "mode": "time", "fixed_rate": ""}]
    cleaned, errors, _ = parse(order.client, operations=json.dumps(ops))
    assert not errors and len(cleaned["operations"]) == 1


def test_parse_empty_number_is_generated(order):
    cleaned, _, values = parse(order.client)
    assert cleaned["number"] == "РО01" == values["number"]


# ---------------------------------------------------------------- окно

def test_window_is_admin_only(client, users, order):
    for key in ("chief", "master", "seamstress"):
        client.force_login(users[key])
        assert client.get(reverse("item_add", args=[order.pk])).status_code == 403
        assert client.post(reverse("item_add", args=[order.pk]), post_data()).status_code == 403
        assert client.get(reverse("item_ops_source"), {"kind": "template", "id": 1}).status_code == 403
    assert OrderItem.objects.count() == 0


def test_window_get_has_two_tabs_and_defaults(admin_client, order):
    html = admin_client.get(reverse("item_add", args=[order.pk])).content.decode()
    assert "Основные параметры" in html and "Тех. карта" in html
    assert 'value="РО01"' in html and 'name="customer_price"' in html and 'name="total"' in html and 'name="qty" value="1"' in html
    assert 'value="8"' in html and 'value="15"' in html and 'value="60"' in html
    assert "js/item_form.js" in html and 'id="src"' in html


def test_window_lists_sources(admin_client, order):
    t = ProductTemplate.objects.create(code="70937", name="Блузка")
    other = Order.objects.create(client=order.client, workshop=order.workshop, title="Старый заказ")
    item = create_item(other, name="Брюки", number="РО05", qty=1, customer_price=D("500"), tax_pct=D(0), cutting_cost=D(0),
                       shop_pct=D(60), operations=[op()])
    html = admin_client.get(reverse("item_add", args=[order.pk])).content.decode()
    assert "70937 Блузка" in html and f"item:{item.pk}" in html and "РО05 · Брюки · Старый заказ" in html


def test_window_creates_item_with_techcard_and_rates(admin_client, order):
    resp = add(admin_client, order)
    assert resp.status_code == 302 and resp["Location"].endswith(f"{reverse('order_detail', args=[order.pk])}?tab=items")
    item = order.items.get()
    assert (item.number, item.name, item.qty, item.customer_price) == ("РО01", "Блузка", 10, D("370.00"))
    assert (item.tax_pct, item.cutting_cost, item.shop_pct) == (D("8"), D("15"), D("60"))
    ops = list(item.operations.order_by("seq"))
    assert [(o.seq, o.name) for o in ops] == [(1, "Стачать"), (2, "Обметать"), (3, "Пуговицы")]
    assert ops[2].mode == "fixed" and ops[2].rate == D("5.00") and ops[2].fixed_rate == D("5.00")
    calc = calculate(D("370"), D("8"), D("15"), D("60"), [OpInput(270, 10), OpInput(2210, 13), OpInput(0, 1, "fixed", D("5.00"))])
    assert [o.rate for o in ops] == [r.rate for r in calc.ops]
    assert abs(sum(o.rate for o in ops) - calc.shop_fund) <= D("0.02")                       # расценки в сумме равны фонду цеха


def test_window_sets_client_prefix_from_first_number(admin_client, order):
    assert order.client.prefix == ""
    add(admin_client, order, number="вк07")
    order.client.refresh_from_db()
    assert order.client.prefix == "ВК" and order.items.get().number == "ВК07"
    resp = admin_client.get(reverse("item_add", args=[order.pk]))
    assert 'value="ВК08"' in resp.content.decode()                                             # следующий номер клиента


def test_window_does_not_steal_prefix_used_by_another_client(admin_client, order):
    Client.objects.create(name="Другой", prefix="ВК")
    add(admin_client, order, number="ВК01")
    order.client.refresh_from_db()
    assert order.client.prefix == ""


def test_window_duplicate_number_keeps_form_and_operations(admin_client, order):
    add(admin_client, order, number="РО01")
    resp = add(admin_client, order, number="ро01", name="Другое")
    html = resp.content.decode()
    assert resp.status_code == 200 and "уже занят" in html and order.items.count() == 1
    assert 'value="Другое"' in html and 'data-tab="params"' in html
    assert [o["name"] for o in initial_ops(html)] == ["Стачать", "Обметать", "Пуговицы"]       # техкарта не потерялась


def test_window_lookalike_number_is_duplicate(admin_client, order):
    add(admin_client, order, number="АВ01")                                                  # русские буквы
    html = add(admin_client, order, number="AB01").content.decode()                          # латинские
    assert "уже занят" in html and order.items.count() == 1


def test_window_techcard_error_opens_techcard_tab(admin_client, order):
    html = add(admin_client, order, operations="[]").content.decode()
    assert 'data-tab="techcard"' in html and "хотя бы одну операцию" in html and order.items.count() == 0


def test_window_price_too_low_for_calculation(admin_client, order):
    html = add(admin_client, order, customer_price="15", edited="price").content.decode()
    assert "должна быть больше нуля" in html and 'data-tab="params"' in html
    assert order.items.count() == 0 and ItemOperation.objects.count() == 0


def test_window_allows_techcard_of_only_fixed_prices(admin_client, order):
    add(admin_client, order, operations=json.dumps([op("Пошив", 0, 1, "fixed", "50,00")]))
    assert order.items.get().operations.get().rate == D("50.00")


def test_window_total_edited_gives_price(admin_client, order):
    add(admin_client, order, customer_price="1", qty="4", total="2000", edited="total")
    assert order.items.get().customer_price == D("500.00")


def test_window_keeps_chosen_template(admin_client, order):
    t = ProductTemplate.objects.create(code="70937", name="Блузка")
    add(admin_client, order, template_id=str(t.pk))
    assert order.items.get().template == t


def test_window_unknown_order_404(admin_client):
    assert admin_client.get(reverse("item_add", args=[9999])).status_code == 404


def test_window_item_appears_on_items_tab_with_number(admin_client, order):
    add(admin_client, order)
    html = admin_client.get(reverse("order_detail", args=[order.pk]), {"tab": "items"}).content.decode()
    assert "РО01" in html and "Блузка" in html and reverse("item_add", args=[order.pk]) in html
    assert "370" in re.sub(r"\D", "", html.split("<tbody>")[1])


def test_add_button_only_for_admin(client, users, order):
    client.force_login(users["chief"])
    html = client.get(reverse("order_detail", args=[order.pk]), {"tab": "items"}).content.decode()
    assert reverse("item_add", args=[order.pk]) not in html


# ---------------------------------------------------------------- копирование техкарты

@pytest.fixture
def template(db):
    t = ProductTemplate.objects.create(code="70937", name="Блузка")
    TemplateOperation.objects.create(template=t, seq=1, name="Стачать", sample_time_sec=270, sample_qty=10)
    TemplateOperation.objects.create(template=t, seq=2, name="Пуговицы", mode="fixed", fixed_rate=D("5.50"), sample_qty=1)
    return t


def test_ops_source_template(admin_client, template):
    data = admin_client.get(reverse("item_ops_source"), {"kind": "template", "id": template.pk}).json()
    assert data["name"] == "Блузка" and data["template_id"] == template.pk
    assert data["ops"] == [op("Стачать", 270, 10), op("Пуговицы", 0, 1, "fixed", "5,50")]


def test_ops_source_item(admin_client, order, template):
    item = create_item(order, name="Брюки", number="РО01", qty=1, customer_price=D("500"), tax_pct=D(0), cutting_cost=D(0),
                       shop_pct=D(60), operations=[op("Шов", 100, 1)], template=template)
    data = admin_client.get(reverse("item_ops_source"), {"kind": "item", "id": item.pk}).json()
    assert data["ops"] == [op("Шов", 100, 1)] and data["template_id"] == template.pk


@pytest.mark.parametrize("params", [{}, {"kind": "zzz", "id": "1"}, {"kind": "item", "id": "x"}, {"kind": "item"}])
def test_ops_source_bad_request(admin_client, params):
    assert admin_client.get(reverse("item_ops_source"), params).status_code == 400


def test_ops_source_unknown_id(admin_client):
    assert admin_client.get(reverse("item_ops_source"), {"kind": "template", "id": 999}).status_code == 404


def test_copied_then_edited_techcard_does_not_touch_source(admin_client, order, template):
    copied = admin_client.get(reverse("item_ops_source"), {"kind": "template", "id": template.pk}).json()["ops"]
    copied[0]["name"] = "Стачать боковые"
    copied.append(op("Утюг", 60, 1))
    add(admin_client, order, operations=json.dumps(copied), template_id=str(template.pk))
    item = order.items.get()
    assert [o.name for o in item.operations.order_by("seq")] == ["Стачать боковые", "Пуговицы", "Утюг"]
    assert [o.name for o in template.operations.order_by("seq")] == ["Стачать", "Пуговицы"]


def test_admin_client_form_has_prefix(admin_client):
    assert 'name="prefix"' in admin_client.get(reverse("admin:production_client_add")).content.decode()
