"""Вкладка «Изделия» только таблицей, техкарта и ход работ при открытии изделия, процент выполнения."""
import re
from decimal import Decimal

import pytest
from django.urls import reverse

from journal.models import EntryStatus, WorkEntry
from journal.services import create_entry, item_percent
from production.models import Client, Order, OrderItem, ProductTemplate, TemplateOperation
from production.services import add_item_from_template

D = Decimal


def digits(html):
    return re.sub(r"\D", "", html)


def headers(table_html):
    return re.findall(r"<th(?:\s[^>]*)?>(.*?)</th>", table_html)


@pytest.fixture
def item(org):
    t = ProductTemplate.objects.create(code="70937", name="Блузка")
    TemplateOperation.objects.create(template=t, seq=1, name="Операция 1", sample_time_sec=270, sample_qty=10)
    TemplateOperation.objects.create(template=t, seq=2, name="Операция 2", sample_time_sec=2210, sample_qty=13)
    order = Order.objects.create(client=Client.objects.create(name="К"), workshop=org["w1"], title="Блузки")
    it = add_item_from_template(order, t, qty=10, customer_price=D("370"), tax_pct=D("8"), cutting_cost=D("15"))
    OrderItem.objects.filter(pk=it.pk).update(number="ВК01")
    it.refresh_from_db()
    return it


def done(user, org, item, seq, qty):
    """Записывает выработку и сразу подтверждает её."""
    e = create_entry(user, org["anna"], org["b1"], item.operations.get(seq=seq), qty)
    WorkEntry.objects.filter(pk=e.pk).update(status=EntryStatus.CONFIRMED)


# ---------------------------------------------------------------- процент выполнения

def test_percent_zero_without_work(item):
    assert item_percent(item) == 0


def test_percent_is_weighted_by_rate(item, users, org):
    ops = {o.seq: o.rate for o in item.operations.all()}
    done(users["admin"], org, item, 1, 10)                       # операция 1 сделана целиком
    expected = (ops[1] * 100 / (ops[1] + ops[2])).quantize(D(1), rounding="ROUND_HALF_UP")
    assert item_percent(item) == int(expected)
    assert 0 < item_percent(item) < 100
    done(users["admin"], org, item, 2, 10)
    assert item_percent(item) == 100


def test_percent_partial_quantity(item, users, org):
    done(users["admin"], org, item, 1, 5)
    done(users["admin"], org, item, 2, 5)
    assert item_percent(item) == 50                              # половина штук по каждой операции


def test_percent_ignores_pending_and_cancelled(item, users, org):
    e = create_entry(users["seamstress"], org["anna"], org["b1"], item.operations.get(seq=1), 10)
    assert e.status == EntryStatus.PENDING and item_percent(item) == 0            # запись швеи ещё не подтверждена
    WorkEntry.objects.filter(pk=e.pk).update(status=EntryStatus.CANCELLED)
    assert item_percent(item) == 0


def test_percent_falls_back_when_all_rates_are_zero(item, users, org):
    done(users["admin"], org, item, 1, 10)
    item.operations.update(rate=0)                               # веса нулевые: считается доля подтверждённых штук
    assert item_percent(item) == 50                              # одна операция из двух сделана целиком


def test_percent_zero_for_item_without_operations(org):
    order = Order.objects.create(client=Client.objects.create(name="К"), workshop=org["w1"], title="З")
    it = OrderItem.objects.create(order=order, name="Пусто", qty=5, customer_price=D("100"))
    assert item_percent(it) == 0


# ---------------------------------------------------------------- вкладка «Изделия»

def test_items_tab_is_only_the_table(client, users, org, item):
    client.force_login(users["admin"])
    html = client.get(reverse("order_detail", args=[item.order.pk]), {"tab": "items"}).content.decode()
    table = html.split('class="t items-table"')[1].split("</table>")[0]
    assert headers(table) == ["Изделие", "Прогресс", "Цена", "Кол-во", "Сумма", "Действие"]
    assert "Расценка" not in html and "На проверке" not in html      # таблицы техкарты (расценки, сделано, на проверке) здесь нет
    assert ": ход работ" not in html and "Таблица расценок" not in html     # разделов по каждому изделию больше нет


def test_items_tab_shows_percent_and_links_to_item(client, users, org, item):
    done(users["admin"], org, item, 1, 5)
    done(users["admin"], org, item, 2, 5)
    client.force_login(users["admin"])
    body = client.get(reverse("order_detail", args=[item.order.pk]), {"tab": "items"}).content.decode().split("<tbody>")[1]
    assert "50%" in body and "ВК01" in body
    assert reverse("item_detail", args=[item.order.pk, item.pk]) in body


def test_items_tab_percent_for_non_admin(client, users, org, item):
    done(users["admin"], org, item, 1, 10)
    done(users["admin"], org, item, 2, 10)
    client.force_login(users["chief"])
    html = client.get(reverse("order_detail", args=[item.order.pk]), {"tab": "items"}).content.decode()
    assert headers(html.split('class="t items-table"')[1].split("</table>")[0]) == ["Изделие", "Прогресс", "Кол-во"]
    assert "100%" in html and not re.search(r"\b370(?:00)?\b", html)


# ---------------------------------------------------------------- страница изделия

def test_item_page_shows_techcard_and_progress(client, users, org, item):
    done(users["admin"], org, item, 1, 4)
    client.force_login(users["admin"])
    html = client.get(reverse("item_detail", args=[item.order.pk, item.pk])).content.decode()
    assert "Тех. карта" in html and "Операция 1" in html and "Операция 2" in html
    assert "ВК01" in html and "Блузка" in html and "выполнено" in html
    assert reverse("item_ratesheet", args=[item.order.pk, item.pk]) in html
    assert reverse("order_detail", args=[item.order.pk]) + "?tab=items" in html        # ссылка назад на вкладку «Изделия»
    table = html.split('<table class="t">')[1]                                          # таблица, а не карточки для телефона
    row1 = next(r for r in re.findall(r"<tr[^>]*>.*?</tr>", table, re.S) if "<td>1</td>" in r)
    assert ">4<" in row1 and ">6<" in row1                                              # сделано 4, осталось 6


def test_item_page_prices_only_for_admin(client, users, org, item):
    url = reverse("item_detail", args=[item.order.pk, item.pk])
    client.force_login(users["admin"])
    html = client.get(url).content.decode()
    assert "Цена за изделие" in html and "37000" in digits(html) and "370000" in digits(html)   # цена 370,00 и сумма 3700,00
    assert "налог 8" in html
    for key in ("chief", "master"):
        client.force_login(users[key])
        html = client.get(url).content.decode()
        assert "Цена за изделие" not in html and "налог" not in html and "Операция 1" in html


def test_item_page_scope(client, users, org, item):
    other_order = Order.objects.create(client=item.order.client, workshop=org["w2"], title="Чужой")
    foreign = OrderItem.objects.create(order=other_order, name="Чужое", qty=1, customer_price=D("100"))
    client.force_login(users["chief"])                                                  # начальник цеха 1
    assert client.get(reverse("item_detail", args=[item.order.pk, item.pk])).status_code == 200
    assert client.get(reverse("item_detail", args=[other_order.pk, foreign.pk])).status_code == 404   # другой цех
    assert client.get(reverse("item_detail", args=[item.order.pk, foreign.pk])).status_code == 404    # изделие не из этого заказа
    client.force_login(users["seamstress"])
    assert client.get(reverse("item_detail", args=[item.order.pk, item.pk])).status_code == 403
    client.logout()
    assert client.get(reverse("item_detail", args=[item.order.pk, item.pk])).status_code == 302


def test_item_page_without_operations(client, users, org):
    order = Order.objects.create(client=Client.objects.create(name="К"), workshop=org["w1"], title="З")
    it = OrderItem.objects.create(order=order, name="Пусто", qty=5, customer_price=D("100"))
    client.force_login(users["admin"])
    html = client.get(reverse("item_detail", args=[order.pk, it.pk])).content.decode()
    assert "нет операций" in html and "0%" in html


def test_item_workspace_shows_production_summary_and_next_operation(client, users, org, item):
    done(users["admin"], org, item, 1, 4)
    client.force_login(users["master"])
    html = client.get(reverse("item_detail", args=[item.order.pk, item.pk])).content.decode()
    assert "Состояние изделия" in html
    assert "Подтверждено" in html and "На проверке" in html and "Осталось" in html
    assert "Следующая незакрытая операция" in html
    assert "Операция 1" in html and "Внести выработку" in html
    assert f"?op={item.operations.get(seq=1).pk}" in html


def test_item_workspace_keeps_prices_hidden_from_chief_and_master(client, users, org, item):
    url = reverse("item_detail", args=[item.order.pk, item.pk])
    for key in ("chief", "master"):
        client.force_login(users[key])
        html = client.get(url).content.decode()
        assert "Цена заказчика" not in html
        assert "Расчёт стоимости для цеха" not in html
        assert "Цена за изделие" not in html
        assert "Тех. карта и операции" in html
