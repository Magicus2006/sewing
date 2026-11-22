from decimal import Decimal

import pytest
from django.urls import reverse

from production.forms import HMSField, HMSWidget
from production.models import (Client, ItemOperation, Order, OrderItem, ProductTemplate,
                               TemplateOperation)
from production.services import add_item_from_template
from production.utils import format_hms

D = Decimal


def test_hms_field_converts_to_seconds():
    f = HMSField()
    assert f.clean(["1", "2", "3"]) == 3723
    assert f.clean(["", "30", ""]) == 1800
    assert f.clean(["", "", ""]) == 0
    assert f.clean([None, None, 45]) == 45


@pytest.mark.parametrize("bad", [["", "60", ""], ["", "", "60"], ["-1", "0", "0"]])
def test_hms_field_rejects_out_of_range(bad):
    from django.core.exceptions import ValidationError

    with pytest.raises(ValidationError):
        HMSField().clean(bad)


def test_hms_widget_splits_seconds():
    w = HMSWidget()
    assert w.decompress(3173) == [0, 52, 53]
    assert w.decompress(3723) == [1, 2, 3]
    assert w.decompress(None) == [None, None, None]


def test_format_hms():
    assert format_hms(3173) == "0:52:53"
    assert format_hms(3723) == "1:02:03"


@pytest.fixture
def techcard(db):
    t = ProductTemplate.objects.create(code="70937", name="Блузка")
    TemplateOperation.objects.create(template=t, seq=1, name="Стачать", sample_time_sec=270, sample_qty=10)
    TemplateOperation.objects.create(template=t, seq=2, name="Пуговицы", mode="fixed", fixed_rate=D("5.00"), sample_qty=1)
    TemplateOperation.objects.create(template=t, seq=3, name="Утюжка", sample_time_sec=2210, sample_qty=13)
    return t


@pytest.fixture
def order(org):
    return Order.objects.create(client=Client.objects.create(name="К"), workshop=org["w1"], title="З")


def test_fixed_operation_in_techcard_is_copied_and_priced(techcard, order):
    item = add_item_from_template(order, techcard, qty=10, customer_price=D("370"), tax_pct=D("8"), cutting_cost=D("15"))
    ops = {o.seq: o for o in item.operations.all()}
    assert ops[2].mode == "fixed" and ops[2].rate == D("5.00")
    assert ops[1].mode == "time" and ops[1].fixed_rate is None
    # сумма расценок по-прежнему равна фонду цеха (211,51) с точностью до округления
    total = sum(o.rate for o in ops.values())
    assert abs(total - D("211.51")) <= D("0.02")


def test_time_ops_share_fund_minus_fixed(techcard, order):
    item = add_item_from_template(order, techcard, qty=10, customer_price=D("370"), tax_pct=D("8"), cutting_cost=D("15"))
    without_fixed = ProductTemplate.objects.create(code="X", name="X")
    TemplateOperation.objects.create(template=without_fixed, seq=1, name="Стачать", sample_time_sec=270, sample_qty=10)
    TemplateOperation.objects.create(template=without_fixed, seq=3, name="Утюжка", sample_time_sec=2210, sample_qty=13)
    plain = add_item_from_template(order, without_fixed, qty=10, customer_price=D("370"), tax_pct=D("8"), cutting_cost=D("15"))
    assert item.operations.get(seq=1).rate < plain.operations.get(seq=1).rate


@pytest.fixture
def admin_client(client, users):
    client.force_login(users["admin"])
    return client


def formset(prefix, rows):
    data = {f"{prefix}-TOTAL_FORMS": str(len(rows)), f"{prefix}-INITIAL_FORMS": "0",
            f"{prefix}-MIN_NUM_FORMS": "0", f"{prefix}-MAX_NUM_FORMS": "1000"}
    for i, r in enumerate(rows):
        data[f"{prefix}-{i}-id"] = ""
        data[f"{prefix}-{i}-template"] = ""
        for k, v in r.items():
            data[f"{prefix}-{i}-{k}"] = v
    return data


def test_admin_creates_techcard_with_hms_and_fixed(admin_client):
    rows = [
        {"seq": "1", "name": "Стачать", "sample_time_sec_0": "0", "sample_time_sec_1": "4", "sample_time_sec_2": "30",
         "sample_qty": "10", "mode": "time", "fixed_rate": ""},
        {"seq": "2", "name": "Пуговицы", "sample_time_sec_0": "", "sample_time_sec_1": "", "sample_time_sec_2": "",
         "sample_qty": "1", "mode": "fixed", "fixed_rate": "5.00"},
    ]
    resp = admin_client.post(reverse("admin:production_producttemplate_add"),
                             {"code": "T1", "name": "Тест", **formset("operations", rows)})
    assert resp.status_code == 302, resp.content.decode()[:2000]
    ops = {o.seq: o for o in TemplateOperation.objects.filter(template__code="T1")}
    assert ops[1].sample_time_sec == 270 and ops[1].mode == "time"
    assert ops[2].mode == "fixed" and ops[2].fixed_rate == D("5.00") and ops[2].sample_time_sec == 0


@pytest.mark.parametrize(
    "row,message",
    [
        ({"mode": "time", "sample_time_sec_0": "", "sample_time_sec_1": "", "sample_time_sec_2": "", "fixed_rate": ""}, "Укажите время замера"),
        ({"mode": "fixed", "sample_time_sec_0": "", "sample_time_sec_1": "", "sample_time_sec_2": "", "fixed_rate": ""}, "Укажите фиксированную сумму"),
    ],
)
def test_admin_validates_operation(admin_client, row, message):
    base = {"seq": "1", "name": "Оп", "sample_qty": "1"}
    resp = admin_client.post(reverse("admin:production_producttemplate_add"),
                             {"code": "T2", "name": "Т", **formset("operations", [base | row])})
    assert resp.status_code == 200 and message in resp.content.decode()
    assert not ProductTemplate.objects.filter(code="T2").exists()


def test_admin_form_shows_hms_inputs(admin_client, techcard):
    html = admin_client.get(reverse("admin:production_producttemplate_change", args=[techcard.pk])).content.decode()
    assert 'placeholder="мин"' in html and 'aria-label="секунды"' in html
    assert "Техкарта" in html or "техкарт" in html.lower()
    assert 'value="4"' in html and 'value="30"' in html  # 270 сек = 0 ч 4 мин 30 сек


def test_admin_orderitem_add_copies_techcard_operations(admin_client, techcard, order):
    resp = admin_client.post(
        reverse("admin:production_orderitem_add"),
        {"order": order.pk, "template": techcard.pk, "name": "Блузка", "qty": "10", "customer_price": "370",
         "tax_pct": "8", "cutting_cost": "15", "shop_pct": "65", **formset("operations", [])},
    )
    assert resp.status_code == 302, resp.content.decode()[:1500]
    item = OrderItem.objects.get()
    assert item.operations.count() == 3
    assert item.operations.get(seq=2).rate == D("5.00")
    assert item.operations.get(seq=1).rate > 0


def test_admin_action_fills_operations_for_existing_item(admin_client, techcard, order):
    item = OrderItem.objects.create(order=order, template=techcard, name="Брюки", qty=300,
                                    customer_price=D("370"), tax_pct=D("8"), cutting_cost=D("15"))
    assert item.operations.count() == 0
    resp = admin_client.post(reverse("admin:production_orderitem_changelist"),
                             {"action": "fill_from_techcard", "_selected_action": [item.pk]})
    assert resp.status_code == 302
    assert item.operations.count() == 3 and item.operations.get(seq=2).rate == D("5.00")


def test_action_skips_item_without_techcard_or_with_operations(admin_client, techcard, order):
    bare = OrderItem.objects.create(order=order, name="Без техкарты", qty=1, customer_price=D("100"))
    admin_client.post(reverse("admin:production_orderitem_changelist"),
                      {"action": "fill_from_techcard", "_selected_action": [bare.pk]})
    assert bare.operations.count() == 0


def test_seamstress_sees_hint_when_item_has_no_operations(client, users, org, order):
    item = OrderItem.objects.create(order=order, name="Брюки", qty=300, customer_price=D("370"))
    client.force_login(users["seamstress"])
    html = client.get(reverse("my_item", args=[item.pk])).content.decode()
    assert "нет операций" in html


def test_saving_order_fills_item_operations_from_techcard(admin_client, techcard, order):
    item = OrderItem.objects.create(order=order, template=techcard, name="Брюки", qty=300,
                                    customer_price=D("290"), tax_pct=D("8"), cutting_cost=D("0"))
    data = {
        "client": order.client_id, "workshop": order.workshop_id, "title": order.title, "due_date": "", "status": "in_progress",
        "items-TOTAL_FORMS": "1", "items-INITIAL_FORMS": "1", "items-MIN_NUM_FORMS": "0", "items-MAX_NUM_FORMS": "1000",
        "items-0-id": item.pk, "items-0-order": order.pk, "items-0-template": techcard.pk, "items-0-name": "Брюки",
        "items-0-qty": "300", "items-0-customer_price": "290.00", "items-0-tax_pct": "8.00",
        "items-0-cutting_cost": "0.00", "items-0-shop_pct": "65.00",
    }
    resp = admin_client.post(reverse("admin:production_order_change", args=[order.pk]), data)
    assert resp.status_code == 302, resp.content.decode()[:1500]
    assert item.operations.count() == 3
    assert item.operations.get(seq=2).rate == D("5.00")


def test_empty_techcard_gives_warning_not_silence(admin_client, order, db):
    empty = ProductTemplate.objects.create(code="E", name="Пустая")
    item = OrderItem.objects.create(order=order, template=empty, name="X", qty=1, customer_price=D("100"))
    resp = admin_client.post(reverse("admin:production_orderitem_changelist"),
                             {"action": "fill_from_techcard", "_selected_action": [item.pk]}, follow=True)
    assert "нет операций" in resp.content.decode()


# ---------------------------------------------------------------- авто-номер операций и итоги техкарты

def _inline_post(template_id, rows, total_existing=0, **extra):
    data = {
        "code": "T1", "name": "Блузка",
        "operations-TOTAL_FORMS": str(len(rows) + total_existing), "operations-INITIAL_FORMS": str(total_existing),
        "operations-MIN_NUM_FORMS": "0", "operations-MAX_NUM_FORMS": "1000",
    }
    data.update(extra)
    for i, (seq, name, h, m, s) in enumerate(rows, start=total_existing):
        data.update({f"operations-{i}-seq": seq, f"operations-{i}-name": name, f"operations-{i}-mode": "time",
                     f"operations-{i}-sample_qty": "1", f"operations-{i}-sample_time_sec_0": h,
                     f"operations-{i}-sample_time_sec_1": m, f"operations-{i}-sample_time_sec_2": s,
                     f"operations-{i}-template": template_id or ""})
    return data


def test_admin_numbers_new_operations_automatically(admin_client):
    rows = [("", "Стачать", "", "1", "0"), ("", "Обметать", "", "0", "30"), ("", "Утюг", "", "2", "0")]
    resp = admin_client.post("/admin/production/producttemplate/add/", _inline_post(None, rows))
    assert resp.status_code == 302
    t = ProductTemplate.objects.get(code="T1")
    assert [(o.seq, o.name) for o in t.operations.order_by("seq")] == [(1, "Стачать"), (2, "Обметать"), (3, "Утюг")]


def test_admin_continues_numbering_after_existing_and_respects_manual_seq(admin_client, techcard):
    # в техкарте уже операции 1, 2, 3; новая без номера получает 4, с номером 10 остаётся 10
    ops = list(techcard.operations.order_by("seq"))
    data = _inline_post(techcard.pk, [("", "Новая", "", "1", "0"), ("10", "Ручная", "", "1", "0")], total_existing=3, code="70937", name="Блузка")
    for i, o in enumerate(ops):
        data.update({f"operations-{i}-id": o.pk, f"operations-{i}-seq": o.seq, f"operations-{i}-name": o.name,
                     f"operations-{i}-mode": o.mode, f"operations-{i}-sample_qty": o.sample_qty,
                     f"operations-{i}-fixed_rate": o.fixed_rate or "", f"operations-{i}-template": techcard.pk,
                     f"operations-{i}-sample_time_sec_0": "", f"operations-{i}-sample_time_sec_1": o.sample_time_sec // 60,
                     f"operations-{i}-sample_time_sec_2": o.sample_time_sec % 60})
    resp = admin_client.post(f"/admin/production/producttemplate/{techcard.pk}/change/", data)
    assert resp.status_code == 302, resp.content.decode()[:2000]
    assert sorted(techcard.operations.values_list("seq", "name")) [-2:] == [(4, "Новая"), (10, "Ручная")]


def test_template_totals(techcard):
    from production.services import template_totals

    t = template_totals(techcard)
    # 270/10 = 27 сек, 2210/13 = 170 сек, фикс-операция без времени; фикс-цена 5,00
    assert t == {"count": 3, "seconds": 197, "fixed": D("5.00")}


def test_admin_shows_totals(admin_client, techcard):
    html = admin_client.get(f"/admin/production/producttemplate/{techcard.pk}/change/").content.decode()
    assert "операций: 3" in html and "0:03:17" in html and "5.00" in html.replace(",", ".")
    assert "3 / 0:03:17" in admin_client.get("/admin/production/producttemplate/").content.decode()


def test_techcard_pages_show_totals(admin_client, techcard):
    assert "0:03:17" in admin_client.get(reverse("techcard_list")).content.decode()
    assert "0:03:17" in admin_client.get(reverse("techcard_ratesheet", args=[techcard.pk])).content.decode()


# ---------------------------------------------------------------- перестановка операций перетаскиванием

def _change_post(techcard, seqs, delete=(), extra_rows=()):
    """POST формы техкарты: seqs — новые номера существующих операций по порядку их номеров."""
    ops = list(techcard.operations.order_by("seq"))
    data = _inline_post(techcard.pk, list(extra_rows), total_existing=len(ops), code=techcard.code, name=techcard.name)
    for i, (o, seq) in enumerate(zip(ops, seqs)):
        data.update({f"operations-{i}-id": o.pk, f"operations-{i}-seq": seq, f"operations-{i}-name": o.name,
                     f"operations-{i}-mode": o.mode, f"operations-{i}-sample_qty": o.sample_qty,
                     f"operations-{i}-fixed_rate": o.fixed_rate or "", f"operations-{i}-template": techcard.pk,
                     f"operations-{i}-sample_time_sec_0": o.sample_time_sec // 3600,
                     f"operations-{i}-sample_time_sec_1": o.sample_time_sec % 3600 // 60,
                     f"operations-{i}-sample_time_sec_2": o.sample_time_sec % 60})
        if i in delete:
            data[f"operations-{i}-DELETE"] = "on"
    return data


def _order(techcard):
    return [o.name for o in techcard.operations.order_by("seq")]


def test_admin_swaps_operations(admin_client, techcard):
    assert _order(techcard) == ["Стачать", "Пуговицы", "Утюжка"]
    resp = admin_client.post(f"/admin/production/producttemplate/{techcard.pk}/change/", _change_post(techcard, [2, 1, 3]))
    assert resp.status_code == 302, resp.content.decode()[:1500]
    assert _order(techcard) == ["Пуговицы", "Стачать", "Утюжка"]


def test_admin_rotates_all_operations(admin_client, techcard):
    resp = admin_client.post(f"/admin/production/producttemplate/{techcard.pk}/change/", _change_post(techcard, [3, 1, 2]))
    assert resp.status_code == 302
    assert _order(techcard) == ["Пуговицы", "Утюжка", "Стачать"]
    assert sorted(techcard.operations.values_list("seq", flat=True)) == [1, 2, 3]


def test_admin_reorder_with_delete_and_new_row(admin_client, techcard):
    data = _change_post(techcard, [1, 2, 3], delete=(0,), extra_rows=[("2", "Новая", "", "1", "0")])
    data["operations-0-seq"], data["operations-1-seq"], data["operations-2-seq"] = 3, 1, 2   # удаляется первая операция
    data["operations-3-seq"] = 4
    resp = admin_client.post(f"/admin/production/producttemplate/{techcard.pk}/change/", data)
    assert resp.status_code == 302, resp.content.decode()[:1500]
    assert _order(techcard) == ["Пуговицы", "Утюжка", "Новая"]


def test_admin_duplicate_numbers_are_still_rejected(admin_client, techcard):
    resp = admin_client.post(f"/admin/production/producttemplate/{techcard.pk}/change/", _change_post(techcard, [1, 1, 3]))
    assert resp.status_code == 200 and _order(techcard) == ["Стачать", "Пуговицы", "Утюжка"]


def test_change_page_loads_reorder_script(admin_client, techcard):
    html = admin_client.get(f"/admin/production/producttemplate/{techcard.pk}/change/").content.decode()
    assert "js/techcard_reorder.js" in html
    from django.contrib.staticfiles import finders

    assert finders.find("js/techcard_reorder.js")   # файл попадёт в collectstatic
