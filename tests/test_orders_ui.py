"""Список заказов таблицей и страница заказа с вкладками «Основные параметры» и «Изделия»."""
import re
from decimal import Decimal

import pytest
from django.urls import reverse

from production.models import Client, Order, OrderItem, ProductTemplate

D = Decimal


def make_order(org, title="Блузки", client_name="Заказчик", comment="", workshop="w1", **kw):
    return Order.objects.create(client=Client.objects.create(name=client_name), workshop=org[workshop],
                                title=title, comment=comment, **kw)


def add(order, name, qty, price):
    return OrderItem.objects.create(order=order, name=name, qty=qty, customer_price=D(price))


def digits(html):
    return re.sub(r"\D", "", html)


@pytest.fixture
def two_items(org):
    order = make_order(org, "Блузки и брюки", "ООО Ромашка", "Срочно, ткань от заказчика")
    add(order, "Блузка", 10, "370.00")
    add(order, "Брюки", 5, "500.50")
    return order


# ---------------------------------------------------------------- список заказов

def test_list_is_table_with_required_columns(client, users, two_items):
    client.force_login(users["admin"])
    html = client.get(reverse("order_list")).content.decode()
    head = html.split("<thead>")[1].split("</thead>")[0]
    assert re.findall(r"<th(?:\s[^>]*)?>(.*?)</th>", head) == ["Заказ", "Клиент", "Цех", "Срок", "Статус", "Выполнение", "Сумма"]
    row = html.split("<tbody>")[1].split("</tbody>")[0]
    assert "Блузки и брюки" in row and "ООО Ромашка" in row and "Срочно, ткань от заказчика" in row
    assert two_items.created_at.strftime("%d.%m.%Y") in row
    assert reverse("order_detail", args=[two_items.pk]) in row


def test_list_sum_is_price_times_qty(client, users, two_items):
    client.force_login(users["admin"])
    row = client.get(reverse("order_list")).content.decode().split("<tbody>")[1].split("</tbody>")[0]
    # 370 × 10 + 500,50 × 5 = 6202,50
    assert "620250" in digits(row)


def test_list_total_row_and_empty_order(client, users, org, two_items):
    make_order(org, "Пустой", "Другой")          # без изделий: сумма «—»
    client.force_login(users["admin"])
    html = client.get(reverse("order_list")).content.decode()
    assert "—" in html.split("<tbody>")[1].split("</tbody>")[0]
    assert "620250" in digits(html.split("<tfoot>")[1])


def test_list_hides_sum_from_non_admin(client, users, two_items):
    for key in ("chief", "master"):
        client.force_login(users[key])
        html = client.get(reverse("order_list")).content.decode()
        assert "Сумма" not in html and not re.search(r"\b6(?:\s|&nbsp;)?202(?:50)?\b", html) and "<tfoot>" not in html
        assert "Блузки и брюки" in html and "Срочно" in html


def test_list_status_filter_and_scope(client, users, org, two_items):
    other = make_order(org, "Чужой цех", workshop="w2")
    done = make_order(org, "Готовый", status="done")
    client.force_login(users["admin"])
    html = client.get(reverse("order_list"), {"status": "done"}).content.decode()
    assert "Готовый" in html and "Блузки и брюки" not in html
    client.force_login(users["chief"])               # начальник цеха 1 не видит цех 2
    html = client.get(reverse("order_list")).content.decode()
    assert "Чужой цех" not in html and "Блузки и брюки" in html


def test_list_orders_newest_first_and_long_comment_truncated(client, users, org):
    make_order(org, "Старый")
    make_order(org, "Новый", comment="я" * 300)
    client.force_login(users["admin"])
    html = client.get(reverse("order_list")).content.decode()
    assert html.index("Новый") < html.index("Старый") and "я" * 300 not in html


# ---------------------------------------------------------------- страница заказа: вкладки

def test_detail_opens_on_params_tab(client, users, two_items):
    client.force_login(users["admin"])
    html = client.get(reverse("order_detail", args=[two_items.pk])).content.decode()
    assert 'aria-current="page"' in html.split('aria-label="Разделы заказа"')[1].split("</nav>")[0]
    assert "Параметры" in html and "Изделия" in html
    assert "Дата заказа" in html and "Заказчик" in html and "Срочно, ткань от заказчика" in html
    assert "620250" in digits(html.split("Сумма заказа")[1][:80])
    assert "Название изделия" not in html                     # таблица изделий на другой вкладке


def test_unknown_tab_falls_back_to_params(client, users, two_items):
    client.force_login(users["admin"])
    html = client.get(reverse("order_detail", args=[two_items.pk]), {"tab": "zzz"}).content.decode()
    assert "Название изделия" not in html and 'name="comment"' in html


def test_items_tab_table(client, users, two_items):
    client.force_login(users["admin"])
    html = client.get(reverse("order_detail", args=[two_items.pk]), {"tab": "items"}).content.decode()
    table = html.split('class="t items-table"')[1].split("</table>")[0]
    assert re.findall(r"<th(?:\s[^>]*)?>(.*?)</th>", table) == ["Изделие", "Прогресс", "Цена", "Кол-во", "Сумма", "Действие"]
    assert "Блузка" in table and "Брюки" in table
    body = table.split("<tbody>")[1].split("</tbody>")[0]
    assert "37000" in digits(body) and "250250" in digits(body)   # 370,00 × 10 = 3700,00; 500,50 × 5 = 2502,50
    assert "370" in digits(body) and "50050" in digits(body)
    assert "620250" in digits(table.split("<tfoot>")[1]) and ">15<" in table.split("<tfoot>")[1]  # итого 15 шт.


def test_items_tab_hides_prices_from_non_admin(client, users, two_items):
    client.force_login(users["chief"])
    html = client.get(reverse("order_detail", args=[two_items.pk]), {"tab": "items"}).content.decode()
    table = html.split('class="t items-table"')[1].split("</table>")[0]
    assert re.findall(r"<th(?:\s[^>]*)?>(.*?)</th>", table) == ["Изделие", "Прогресс", "Кол-во", "Действие"]
    assert not re.search(r"\b370(?:00)?\b", html) and not re.search(r"\b6(?:\s|&nbsp;)?202(?:50)?\b", html)
    client.force_login(users["master"])
    html = client.get(reverse("order_detail", args=[two_items.pk]), {"tab": "items"}).content.decode()
    assert "Сумма заказа" not in client.get(reverse("order_detail", args=[two_items.pk])).content.decode()


def test_items_tab_empty_order(client, users, org):
    order = make_order(org)
    client.force_login(users["admin"])
    html = client.get(reverse("order_detail", args=[order.pk]), {"tab": "items"}).content.decode()
    assert "В заказе пока нет изделий" in html


# ---------------------------------------------------------------- сохранение по вкладкам

def test_params_tab_saves_comment_status_due_and_stays_on_tab(client, users, two_items):
    client.force_login(users["chief"])
    url = reverse("order_detail", args=[two_items.pk])
    resp = client.post(url, {"tab": "params", "status": "in_progress", "due_date": "2026-12-20", "comment": "  Новый комментарий  "})
    assert resp.status_code == 302 and resp["Location"].endswith("?tab=params")
    two_items.refresh_from_db()
    assert (two_items.status, str(two_items.due_date), two_items.comment) == ("in_progress", "2026-12-20", "Новый комментарий")


def test_order_page_does_not_change_quantity(client, users, two_items):
    two_items.due_date = "2026-12-20"
    two_items.save()
    item = two_items.items.get(name="Блузка")
    client.force_login(users["admin"])
    resp = client.post(reverse("order_detail", args=[two_items.pk]), {"tab": "items", f"qty_{item.pk}": "25"})
    assert resp["Location"].endswith("?tab=items")
    item.refresh_from_db(); two_items.refresh_from_db()
    assert item.qty == 10                                                  # количество здесь больше не правится
    assert str(two_items.due_date) == "2026-12-20" and two_items.comment == "Срочно, ткань от заказчика" and two_items.status == "new"


def test_invalid_date_is_rejected_without_changes(client, users, two_items):
    client.force_login(users["admin"])
    resp = client.post(reverse("order_detail", args=[two_items.pk]), {"tab": "params", "due_date": "32.13.2026", "comment": "x"})
    two_items.refresh_from_db()
    assert resp.status_code == 302 and two_items.comment == "Срочно, ткань от заказчика" and two_items.due_date is None


def test_non_editors_cannot_post(client, users, two_items):
    for key in ("master", "seamstress"):
        client.force_login(users[key])
        assert client.post(reverse("order_detail", args=[two_items.pk]), {"comment": "x"}).status_code == 403
    two_items.refresh_from_db()
    assert two_items.comment == "Срочно, ткань от заказчика"


def test_comment_is_escaped(client, users, org):
    order = make_order(org, comment="<script>alert(1)</script>")
    client.force_login(users["admin"])
    for url in (reverse("order_list"), reverse("order_detail", args=[order.pk])):
        html = client.get(url).content.decode()
        assert "<script>alert(1)</script>" not in html and "&lt;script&gt;" in html


def test_admin_form_has_comment(client, users, org):
    client.force_login(users["admin"])
    html = client.get(reverse("admin:production_order_add")).content.decode()
    assert 'name="comment"' in html


def test_order_detail_workspace_prioritizes_progress_and_actions(client, users, two_items):
    client.force_login(users["admin"])
    html = client.get(reverse("order_detail", args=[two_items.pk])).content.decode()
    assert 'class="order-workspace-overview"' in html
    assert "Выполнение заказа" in html
    assert "Срок сдачи" in html
    assert "Выработка" in html and "на подтверждении" in html
    assert "Параметры заказа" in html and "Изменить заказ" in html
    assert 'href="?tab=items"' in html
    assert 'href="?tab=params"' in html


def test_order_detail_workspace_hides_financials_for_non_admin(client, users, two_items):
    client.force_login(users["chief"])
    html = client.get(reverse("order_detail", args=[two_items.pk])).content.decode()
    assert "Сумма заказа" not in html
    assert " ₽" not in html
    assert "Выполнение заказа" in html
    assert "Изменить заказ" in html
