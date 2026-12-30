"""Сводка заказа, узкие места, выработка из заказа и изделия, обзорный режим техкарты."""
import re
from datetime import date, timedelta
from decimal import Decimal

import pytest
from django.urls import reverse
from django.utils import timezone

from journal.models import EntryStatus, WorkEntry
from journal.services import bottlenecks, create_entry, item_bottleneck, item_progress, order_percent
from production.models import Client, Order, OrderItem
from production.services import create_item
from production.utils import deadline_info

D = Decimal


def op(name, time=100, qty=1):
    return {"name": name, "sample_time_sec": time, "sample_qty": qty, "mode": "time", "fixed_rate": None}


@pytest.fixture
def order(org):
    return Order.objects.create(client=Client.objects.create(name="ООО Ромашка"), workshop=org["w1"], title="Блузки", status="in_progress")


def make_item(order, name, qty, ops, number=None):
    return create_item(order, name=name, number=number, qty=qty, customer_price=D("400"), tax_pct=D(0), cutting_cost=D(0),
                       shop_pct=D(60), operations=ops)


@pytest.fixture
def two_items(order):
    a = make_item(order, "Блузка", 10, [op("Стачать боковые", 100), op("Обметать", 100)], "РО01")
    b = make_item(order, "Брюки", 20, [op("стачать боковые", 100), op("Утюг", 100)], "РО02")
    return a, b


def done(item, seq, qty, org, users, confirmed=True):
    user = users["admin"] if confirmed else users["seamstress"]
    e = create_entry(user, org["anna"], org["b1"], item.operations.get(seq=seq), qty)
    if confirmed:
        WorkEntry.objects.filter(pk=e.pk).update(status=EntryStatus.CONFIRMED)
    return e


def pairs(*items):
    return [(i, item_progress(i)) for i in items]


# ---------------------------------------------------------------- сервисы

def test_order_percent_zero_and_empty(two_items, order):
    assert order_percent(pairs(*two_items)) == 0
    assert order_percent([]) == 0


def test_order_percent_weighs_items_by_quantity_and_rate(two_items, org, users):
    a, b = two_items                                                   # у всех операций равные расценки: вес = количество
    done(a, 1, 10, org, users)                                         # 10 из 10 по одной операции из двух у Блузки
    # работы всего: (10 + 10) для блузки и (20 + 20) для брюк; сделано 10 из 60
    assert order_percent(pairs(a, b)) == 17
    done(b, 1, 20, org, users); done(b, 2, 20, org, users); done(a, 2, 10, org, users)
    assert order_percent(pairs(a, b)) == 100


def test_bottlenecks_merge_ignores_spaces_at_the_edges(order):
    a = make_item(order, "А", 3, [op("Шов")])
    b = make_item(order, "Б", 4, [op("шов")])
    OrderItem.objects.filter(pk=b.pk)                                                           # у реальных операций пробелы по краям убираются при вводе
    b.operations.update(name=" ШОВ ")
    groups = bottlenecks(pairs(a, b))
    assert len(groups) == 1 and groups[0]["remaining"] == 7 and groups[0]["name"] == "Шов"


def test_bottlenecks_merge_same_name_and_sort(two_items):
    a, b = two_items
    groups = bottlenecks(pairs(a, b))
    assert [(g["name"], g["remaining"], g["items_count"]) for g in groups] == [
        ("Стачать боковые", 30, 2), ("Утюг", 20, 1), ("Обметать", 10, 1)]          # «стачать боковые» объединилась (регистр)
    assert [r["item"].name for r in groups[0]["items"]] == ["Брюки", "Блузка"]       # от большего остатка к меньшему


def test_bottlenecks_skip_finished_and_count_pending(two_items, org, users):
    a, b = two_items
    done(a, 1, 10, org, users)                                          # закрыта
    done(b, 1, 5, org, users, confirmed=False)                          # на проверке тоже уменьшает остаток
    groups = {g["name"]: g for g in bottlenecks(pairs(a, b))}
    assert groups["стачать боковые"]["remaining"] == 15 and groups["стачать боковые"]["items_count"] == 1


def test_bottlenecks_limit_and_nothing_left(order, org, users):
    it = make_item(order, "Х", 2, [op(f"Оп {n}") for n in range(8)])
    assert len(bottlenecks(pairs(it))) == 5 and len(bottlenecks(pairs(it), limit=8)) == 8
    for n in range(1, 9):
        done(it, n, 2, org, users)
    assert bottlenecks(pairs(it)) == []


def test_item_bottleneck(two_items, org, users):
    a, _ = two_items
    assert item_bottleneck(item_progress(a))["op"].seq == 1             # при равенстве берётся более ранняя
    done(a, 1, 7, org, users)
    assert item_bottleneck(item_progress(a))["op"].seq == 2
    done(a, 2, 10, org, users); done(a, 1, 3, org, users)
    assert item_bottleneck(item_progress(a)) is None


TODAY = date(2026, 12, 10)


@pytest.mark.parametrize("due,status,state,text", [
    (None, "new", "none", "срок не задан"),
    (TODAY + timedelta(days=14), "new", "ok", "осталось 14 дн."),
    (TODAY + timedelta(days=3), "in_progress", "soon", "осталось 3 дн."),
    (TODAY + timedelta(days=1), "new", "soon", "осталось 1 дн."),
    (TODAY, "new", "today", "срок сегодня"),
    (TODAY - timedelta(days=3), "in_progress", "overdue", "просрочено на 3 дн."),
    (TODAY - timedelta(days=3), "done", "closed", "срок 07.12.2026"),
    (TODAY - timedelta(days=30), "shipped", "closed", "срок 10.11.2026"),
])
def test_deadline_info(due, status, state, text):
    info = deadline_info(due, status, TODAY)
    assert (info["state"], info["text"]) == (state, text)


# ---------------------------------------------------------------- сводка в шапке заказа

def order_url(order, tab=None):
    return reverse("order_detail", args=[order.pk]) + (f"?tab={tab}" if tab else "")


def summary(html):
    return html.split('aria-label="Состояние заказа"')[1].split("</section>")[0]


def test_summary_on_both_tabs(client, users, order, two_items, org):
    done(two_items[0], 1, 10, org, users)
    client.force_login(users["admin"])
    for tab in (None, "items"):
        html = summary(client.get(order_url(order, tab)).content.decode())
        assert "17%" in html and "2 изделия" in html
        assert "на подтверждении" in html


def test_summary_deadline_states(client, users, order, two_items):
    client.force_login(users["admin"])
    today = timezone.localdate()
    cases = [(today + timedelta(days=10), "workspace-deadline-ok", "осталось 10 дн."), (today - timedelta(days=2), "workspace-deadline-overdue", "просрочено на 2 дн."),
             (today, "workspace-deadline-today", "срок сегодня"), (None, "workspace-deadline-none", "Не установлен")]
    for due, css, text in cases:
        Order.objects.filter(pk=order.pk).update(due_date=due)
        html = summary(client.get(order_url(order)).content.decode())
        assert css in html and text in html


def test_summary_no_overdue_for_finished_order(client, users, order, two_items):
    Order.objects.filter(pk=order.pk).update(due_date=timezone.localdate() - timedelta(days=5), status="done")
    client.force_login(users["admin"])
    html = summary(client.get(order_url(order)).content.decode())
    assert "workspace-deadline-closed" in html and "просрочено" not in html and "Добавить выработку" not in html


def test_summary_pending_count_is_for_this_order_only(client, users, order, two_items, org):
    other = Order.objects.create(client=order.client, workshop=order.workshop, title="Другой", status="in_progress")
    foreign = make_item(other, "Чужое", 5, [op("Шов")])
    done(two_items[0], 1, 3, org, users, confirmed=False)
    done(two_items[1], 2, 4, org, users, confirmed=False)
    done(foreign, 1, 2, org, users, confirmed=False)
    client.force_login(users["admin"])
    html = summary(client.get(order_url(order)).content.decode())
    assert re.search(r"<strong>2</strong>\s*<small>на подтверждении", html)


def test_summary_sum_only_for_admin(client, users, order, two_items):
    client.force_login(users["admin"])
    assert "Сумма заказа" in client.get(order_url(order)).content.decode()
    client.force_login(users["chief"])
    html = client.get(order_url(order)).content.decode()
    assert "Сумма заказа" not in html and "₽" not in summary(html) and "%" in summary(html)


def test_summary_for_empty_order(client, users, order):
    client.force_login(users["admin"])
    html = summary(client.get(order_url(order)).content.decode())
    assert "0%" in html and "0 изделий" in html


# ---------------------------------------------------------------- узкие места в заказе и на изделии

def test_bottleneck_block_on_items_tab(client, users, order, two_items):
    client.force_login(users["admin"])
    html = client.get(order_url(order, "items")).content.decode()
    block = html.split('class="bottlenecks')[1].split("</section>")[0]
    assert block.index("Стачать боковые") < block.index("Утюг") < block.index("Обметать")
    assert "<b>30</b> шт. · изделий: 2" in block
    assert reverse("item_detail", args=[order.pk, two_items[0].pk]) in block and "РО02 Брюки" in block
    assert "Узкие места" not in client.get(order_url(order)).content.decode()          # только на вкладке изделий


def test_bottleneck_block_hidden_when_nothing_left(client, users, order, org):
    it = make_item(order, "Х", 2, [op("Шов")])
    done(it, 1, 2, org, users)
    client.force_login(users["admin"])
    assert "Узкие места" not in client.get(order_url(order, "items")).content.decode()


def test_bottleneck_line_on_each_item(client, users, order, two_items, org):
    done(two_items[0], 1, 10, org, users)
    client.force_login(users["admin"])
    html = client.get(order_url(order, "items")).content.decode()
    assert "Осталось больше всего: «Обметать» — 10 шт." in html and "Осталось больше всего: «стачать боковые» — 20 шт." in html


def test_bottleneck_line_absent_for_finished_item(client, users, order, org):
    it = make_item(order, "Готовое", 2, [op("Шов")])
    done(it, 1, 2, org, users)
    client.force_login(users["admin"])
    assert "Осталось больше всего" not in client.get(order_url(order, "items")).content.decode()


def test_bottleneck_visible_to_chief_and_scoped(client, users, order, two_items, org):
    foreign_order = Order.objects.create(client=order.client, workshop=org["w2"], title="Чужой", status="in_progress")
    make_item(foreign_order, "Чужое", 99, [op("Секретная операция")])
    client.force_login(users["chief"])
    html = client.get(order_url(order, "items")).content.decode()
    assert "Стачать боковые" in html and "Секретная операция" not in html


def test_item_page_highlights_bottleneck(client, users, order, two_items, org):
    a, _ = two_items
    done(a, 1, 7, org, users)
    client.force_login(users["admin"])
    html = client.get(reverse("item_detail", args=[order.pk, a.pk])).content.decode()
    assert "Больше всего работы осталось на операции" in html and "«Обметать» — 10 шт." in html
    assert html.count("row-hot") == 1 and html.count(" op-hot") == 1
    hot_row = next(r for r in re.findall(r"<tr[^>]*>.*?</tr>", html, re.S) if "row-hot" in r)
    assert "Обметать" in hot_row


def test_item_page_no_highlight_when_finished(client, users, order, org):
    it = make_item(order, "Готовое", 2, [op("Шов")])
    done(it, 1, 2, org, users)
    client.force_login(users["admin"])
    html = client.get(reverse("item_detail", args=[order.pk, it.pk])).content.decode()
    assert "row-hot" not in html and "Больше всего работы осталось на операции" not in html


# ---------------------------------------------------------------- «Добавить выработку» с заказа и изделия

def add_url(**params):
    from urllib.parse import urlencode
    return reverse("journal_add") + "?" + urlencode(params)


def test_buttons_present_for_staff_and_hidden_for_shipped(client, users, order, two_items):
    a, _ = two_items
    for key in ("admin", "chief", "master"):
        client.force_login(users[key])
        html = client.get(order_url(order)).content.decode()
        assert f"/journal/add/?order={order.pk}" in html
        item_html = client.get(reverse("item_detail", args=[order.pk, a.pk])).content.decode()
        assert f"/journal/add/?item={a.pk}" in item_html
        assert f"/journal/add/?op={a.operations.get(seq=2).pk}" in item_html                # у каждой операции своя кнопка
    Order.objects.filter(pk=order.pk).update(status="shipped")
    html = client.get(reverse("item_detail", args=[order.pk, a.pk])).content.decode()
    assert "/journal/add/?" not in html                                                         # в боковом меню общая ссылка остаётся


def test_return_link_points_back_to_the_page(client, users, order, two_items):
    client.force_login(users["admin"])
    html = client.get(order_url(order, "items")).content.decode()
    assert f"next=/orders/{order.pk}/%3Ftab%3Ditems" in html


def test_add_page_prefilled_by_op(client, users, order, two_items):
    a, b = two_items
    target = a.operations.get(seq=2)
    client.force_login(users["admin"])
    html = client.get(add_url(op=target.pk, next=f"/orders/{order.pk}/")).content.decode()
    assert f'<option value="{target.pk}" selected>' in html
    assert "Показаны операции" in html and "Блузка" in html and "Брюки" not in html            # показаны операции этого изделия
    assert 'name="next" value="/orders/' in html and f'name="item" value="{a.pk}"' in html


def test_add_page_filtered_by_item_and_order(client, users, order, two_items):
    a, b = two_items
    client.force_login(users["admin"])
    html = client.get(add_url(item=b.pk)).content.decode()
    assert "Утюг" in html and "Обметать" not in html and "selected>" not in html.split('id="op"')[1].split("</select>")[0]
    other = Order.objects.create(client=order.client, workshop=order.workshop, title="Другой", status="in_progress")
    make_item(other, "Чужое", 1, [op("Шов-чужой")])
    html = client.get(add_url(order=order.pk)).content.decode()
    assert "Утюг" in html and "Шов-чужой" not in html and "заказ «Блузки»" in html
    assert "Шов-чужой" in client.get(reverse("journal_add")).content.decode()                  # без параметров показано всё


def test_add_page_ignores_bad_or_foreign_params(client, users, order, two_items, org):
    foreign_order = Order.objects.create(client=order.client, workshop=org["w2"], title="Чужой", status="in_progress")
    foreign = make_item(foreign_order, "Чужое", 5, [op("Секрет")])
    client.force_login(users["chief"])                                                           # начальник цеха 1
    html = client.get(add_url(op=foreign.operations.get().pk)).content.decode()
    assert "Секрет" not in html and "Показаны операции" not in html
    for bad in ({"op": "abc"}, {"item": "1; drop"}, {"order": "-5"}, {"op": "999999"}):
        assert client.get(add_url(**bad)).status_code == 200


def test_saving_returns_to_next_page(client, users, order, two_items, org):
    a, _ = two_items
    target = a.operations.get(seq=1)
    client.force_login(users["admin"])
    back = f"/orders/{order.pk}/items/{a.pk}/"
    resp = client.post(reverse("journal_add"), {"seamstress": org["anna"].pk, "brigade": org["b1"].pk, "op": target.pk,
                                                "date": timezone.localdate().isoformat(), "qty": "4", "next": back, "item": a.pk})
    assert resp.status_code == 302 and resp["Location"] == back
    assert WorkEntry.objects.get().qty == 4


def test_saving_without_next_goes_to_journal_add(client, users, order, two_items, org):
    target = two_items[0].operations.get(seq=1)
    client.force_login(users["admin"])
    resp = client.post(reverse("journal_add"), {"seamstress": org["anna"].pk, "brigade": org["b1"].pk, "op": target.pk,
                                                "date": timezone.localdate().isoformat(), "qty": "1"})
    assert resp["Location"] == reverse("journal_add")


@pytest.mark.parametrize("evil", ["https://evil.example/x", "//evil.example/x", "javascript:alert(1)", "\\\\evil.example", "http:evil", ""])
def test_next_must_stay_on_our_site(client, users, order, two_items, org, evil):
    target = two_items[0].operations.get(seq=1)
    client.force_login(users["admin"])
    resp = client.post(reverse("journal_add"), {"seamstress": org["anna"].pk, "brigade": org["b1"].pk, "op": target.pk,
                                                "date": timezone.localdate().isoformat(), "qty": "1", "next": evil})
    assert resp["Location"] == reverse("journal_add")
    html = client.get(add_url(next=evil)).content.decode()
    assert evil == "" or evil not in html


def test_error_keeps_scope_and_next(client, users, order, two_items, org):
    a, _ = two_items
    target = a.operations.get(seq=1)
    client.force_login(users["admin"])
    back = f"/orders/{order.pk}/items/{a.pk}/"
    resp = client.post(reverse("journal_add"), {"seamstress": org["anna"].pk, "brigade": org["b1"].pk, "op": target.pk,
                                                "date": timezone.localdate().isoformat(), "qty": "9999", "next": back, "item": a.pk})
    html = resp.content.decode()
    assert resp.status_code == 200 and f'name="next" value="{back}"' in html and "Брюки" not in html


def test_seamstress_cannot_use_add_page(client, users, order, two_items):
    client.force_login(users["seamstress"])
    assert client.get(add_url(item=two_items[0].pk)).status_code == 403


# ---------------------------------------------------------------- техкарта: обзор и подробно

def test_techcard_has_overview_toggle_and_big_remaining(client, users, order, two_items):
    client.force_login(users["admin"])
    html = client.get(reverse("item_detail", args=[order.pk, two_items[0].pk])).content.decode()
    assert 'data-view="full"' in html and 'data-set-view="overview"' in html and 'data-set-view="full"' in html
    assert "js/techcard_view.js" in html
    assert '<span class="op-remaining"><b>10</b><small>ост.</small></span>' in html
    table = html.split('<table class="t">')[1]
    assert table.count("col-detail") >= 8                                                          # столбцы деталей прячутся в обзоре


def test_toggle_available_to_master(client, users, order, two_items):
    client.force_login(users["master"])
    html = client.get(reverse("item_detail", args=[order.pk, two_items[0].pk])).content.decode()
    assert 'data-set-view="overview"' in html and "Расценка" in html


def test_static_files_exist():
    from django.contrib.staticfiles import finders
    assert finders.find("js/techcard_view.js")
