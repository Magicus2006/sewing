"""Правка техкарты изделия с историей версий."""
import json
import re
from decimal import Decimal

import pytest
from django.urls import reverse

from journal.models import EntryStatus, WorkEntry
from journal.services import create_entry
from production.calc import CalcError
from production.history import (EditError, apply_operations, describe_changes, ensure_baseline, record_revision,
                                rows_from_snapshot, snapshot)
from production.models import Client, ItemOperation, Order, OrderItem, ProductTemplate, TemplateOperation
from production.services import add_item_from_template, create_item

D = Decimal


def op(name="Стачать", time=270, qty=10, mode="time", fixed=None, id=None):
    return {"id": id, "name": name, "sample_time_sec": time, "sample_qty": qty, "mode": mode, "fixed_rate": fixed}


BASE = [op("Стачать", 270, 10), op("Обметать", 2210, 13), op("Пуговицы", 0, 1, "fixed", D("5.00"))]


@pytest.fixture
def order(org):
    return Order.objects.create(client=Client.objects.create(name="ООО Ромашка"), workshop=org["w1"], title="Блузки")


@pytest.fixture
def item(order, users):
    return create_item(order, name="Блузка", number="РО01", qty=10, customer_price=D("370"), tax_pct=D("8"),
                       cutting_cost=D("15"), shop_pct=D("60"), operations=[dict(o) for o in BASE], user=users["admin"])


def rows(item, edit=None):
    """Текущая техкарта как строки для apply_operations; edit={номер: {поля}} правит отдельные операции."""
    out = []
    for o in item.operations.order_by("seq"):
        row = {"id": o.pk, "name": o.name, "sample_time_sec": o.sample_time_sec, "sample_qty": o.sample_qty, "mode": o.mode,
               "fixed_rate": o.fixed_rate}
        row.update((edit or {}).get(o.seq, {}))
        out.append(row)
    return out


def done(item, seq, qty, org, users):
    e = create_entry(users["admin"], org["anna"], org["b1"], item.operations.get(seq=seq), qty)
    WorkEntry.objects.filter(pk=e.pk).update(status=EntryStatus.CONFIRMED)
    return e


def names(item):
    return [o.name for o in item.operations.order_by("seq")]


@pytest.fixture
def admin_client(client, users):
    client.force_login(users["admin"])
    return client


# ---------------------------------------------------------------- версии

def test_first_revision_is_created_with_item(item, users):
    rev = item.revisions.get()
    assert (rev.number, rev.created_by, rev.note) == (1, users["admin"], "Создано вместе с изделием")
    assert [o["name"] for o in rev.snapshot["ops"]] == ["Стачать", "Обметать", "Пуговицы"]
    assert rev.snapshot["ops"][2]["rate"] == "5.00" and rev.snapshot["params"]["customer_price"] == "370.00"


def test_record_revision_skips_when_nothing_changed(item, users):
    assert record_revision(item, users["admin"]) is None and item.revisions.count() == 1


def test_snapshot_is_the_same_before_and_after_reload_from_db(item):
    assert snapshot(item) == snapshot(OrderItem.objects.get(pk=item.pk))                 # 8 и 8.00 не должны давать «изменение»
    assert item.revisions.get().snapshot["params"]["tax_pct"] == "8.00"


def test_apply_without_changes_creates_no_revision(item, users):
    assert apply_operations(item, rows(item), users["admin"]) is None and item.revisions.count() == 1


def test_edit_creates_new_revision_with_author_and_note(item, users):
    rev = apply_operations(item, rows(item, {1: {"name": "Стачать боковые"}}), users["chief"], "уточнили название")
    assert (rev.number, rev.created_by, rev.note) == (2, users["chief"], "уточнили название")
    assert names(item)[0] == "Стачать боковые"
    assert item.revisions.get(number=1).snapshot["ops"][0]["name"] == "Стачать"          # старая версия не изменилась


def test_note_is_truncated_to_column_size(item, users):
    rev = apply_operations(item, rows(item, {1: {"name": "Новое"}}), users["admin"], "я" * 500)
    assert len(rev.note) == 300


def test_legacy_item_gets_baseline_before_first_edit(order, users):
    t = ProductTemplate.objects.create(code="1", name="Блузка")
    TemplateOperation.objects.create(template=t, seq=1, name="Шов", sample_time_sec=100, sample_qty=1)
    legacy = add_item_from_template(order, t, qty=5, customer_price=D("300"), tax_pct=D("8"), cutting_cost=D("15"))
    assert legacy.revisions.count() == 0                                                  # создано до появления истории
    rev = apply_operations(legacy, rows(legacy, {1: {"sample_time_sec": 200}}), users["admin"])
    assert rev.number == 2
    first = legacy.revisions.get(number=1)
    assert first.note == "Исходная версия" and first.snapshot["ops"][0]["sample_time_sec"] == 100   # состояние ДО правки сохранено


def test_ensure_baseline_does_nothing_for_item_without_operations(order):
    empty = OrderItem.objects.create(order=order, name="Пусто", qty=1, customer_price=D("100"))
    assert ensure_baseline(empty) is None and empty.revisions.count() == 0


# ---------------------------------------------------------------- применение правок

def test_edit_keeps_operation_ids_and_recalculates_rates(item, users):
    ids_before = list(item.operations.order_by("seq").values_list("pk", flat=True))
    rates_before = [o.rate for o in item.operations.order_by("seq")]
    apply_operations(item, rows(item, {1: {"sample_time_sec": 540}}), users["admin"])   # вдвое дольше первая операция
    assert list(item.operations.order_by("seq").values_list("pk", flat=True)) == ids_before
    rates = [o.rate for o in item.operations.order_by("seq")]
    assert rates[0] > rates_before[0] and rates[1] < rates_before[1] and rates[2] == D("5.00")
    from production.calc import OpInput, calculate
    calc = calculate(D("370"), D("8"), D("15"), D("60"), [OpInput(540, 10), OpInput(2210, 13), OpInput(0, 1, "fixed", D("5.00"))])
    assert rates == [r.rate for r in calc.ops]


def test_swap_two_operations(item, users):
    data = rows(item)
    data[0], data[1] = data[1], data[0]
    rev = apply_operations(item, data, users["admin"])
    assert names(item) == ["Обметать", "Стачать", "Пуговицы"] and "Изменён порядок операций" in describe_changes(
        item.revisions.get(number=1).snapshot, rev.snapshot)
    assert sorted(item.operations.values_list("seq", flat=True)) == [1, 2, 3]


def test_add_and_delete_operations(item, users):
    data = rows(item)[:2] + [op("Утюг", 60, 1)]                                          # третья удалена, добавлена новая
    rev = apply_operations(item, data, users["admin"])
    assert names(item) == ["Стачать", "Обметать", "Утюг"]
    assert describe_changes(item.revisions.get(number=1).snapshot, rev.snapshot)[:2] == ["Добавлена операция «Утюг»", "Удалена операция «Пуговицы»"]


def test_work_entries_survive_edit_with_old_rate_snapshot(item, users, org):
    e = done(item, 1, 4, org, users)
    old_rate = e.rate_snapshot
    op1_id = item.operations.get(seq=1).pk
    apply_operations(item, rows(item, {1: {"sample_time_sec": 900}}), users["admin"])
    e.refresh_from_db()
    assert e.item_operation_id == op1_id and e.rate_snapshot == old_rate and e.amount == old_rate * 4   # выплаченное не менялось
    assert item.operations.get(pk=op1_id).rate != old_rate                                           # новая выработка пойдёт по новой


def test_cannot_delete_operation_with_work_entries(item, users, org):
    done(item, 2, 3, org, users)
    before = snapshot(item)
    with pytest.raises(EditError, match="Обметать.*выработка"):
        apply_operations(item, [rows(item)[0], rows(item)[2]], users["admin"])           # убрали «Обметать»
    assert snapshot(item) == before and item.revisions.count() == 1                      # ничего не изменилось


def test_cannot_delete_operation_with_cancelled_entry_either(item, users, org):
    e = done(item, 2, 3, org, users)
    WorkEntry.objects.filter(pk=e.pk).update(status=EntryStatus.CANCELLED)
    with pytest.raises(EditError):
        apply_operations(item, rows(item)[:1] + rows(item)[2:], users["admin"])           # запись есть, пусть и отменённая


def test_operation_with_entries_can_be_renamed_and_moved(item, users, org):
    done(item, 1, 4, org, users)
    data = rows(item, {1: {"name": "Стачать плечи"}})
    data.reverse()
    apply_operations(item, data, users["admin"])
    assert names(item) == ["Пуговицы", "Обметать", "Стачать плечи"] and WorkEntry.objects.get().item_operation.name == "Стачать плечи"


def test_calc_error_rolls_everything_back(item, users):
    before = snapshot(item)
    bad = rows(item, {1: {"sample_time_sec": 0}})                                      # по времени без времени: расчёт невозможен
    with pytest.raises(CalcError):
        apply_operations(item, bad + [op("Новая", 60, 1)], users["admin"])
    assert snapshot(item) == before and item.revisions.count() == 1 and names(item) == ["Стачать", "Обметать", "Пуговицы"]


def test_unknown_and_duplicate_ids_are_treated_as_new(item, users):
    data = rows(item)
    data.append({**data[0], "id": 999999, "name": "Чужая"})                              # id не из этого изделия
    data.append({**data[0], "name": "Дубль"})                                            # id уже использован выше
    apply_operations(item, data, users["admin"])
    assert names(item) == ["Стачать", "Обметать", "Пуговицы", "Чужая", "Дубль"] and item.operations.count() == 5


def test_fixed_rate_cleared_when_mode_back_to_time(item, users):
    apply_operations(item, rows(item, {3: {"mode": "time", "sample_time_sec": 60, "sample_qty": 1}}), users["admin"])
    assert item.operations.get(seq=3).fixed_rate is None


def test_other_items_are_not_touched(item, order, users):
    other = create_item(order, name="Брюки", number="РО02", qty=1, customer_price=D("500"), tax_pct=D(0), cutting_cost=D(0),
                        shop_pct=D(60), operations=[op("Шов", 100, 1)], user=users["admin"])
    before = snapshot(other)
    apply_operations(item, rows(item, {1: {"name": "X"}}), users["admin"])
    assert snapshot(other) == before and other.revisions.count() == 1


# ---------------------------------------------------------------- описание отличий

def snap(*ops, **params):
    base = {"customer_price": "370.00", "tax_pct": "8", "cutting_cost": "15.00", "shop_pct": "60", "qty": 10}
    base.update(params)
    return {"ops": list(ops), "params": base}


def sop(id, name="А", time=60, qty=1, mode="time", fixed=None, rate="1.00", seq=1):
    return {"id": id, "seq": seq, "name": name, "sample_time_sec": time, "sample_qty": qty, "mode": mode, "fixed_rate": fixed, "rate": rate}


def test_describe_first_version():
    assert describe_changes(None, snap(sop(1), sop(2))) == ["Исходная версия: операций 2"]


def test_describe_each_kind_of_change():
    old = snap(sop(1, "Стачать", 270, 10), sop(2, "Утюг", 60, 1, rate="2.00"))
    assert describe_changes(old, snap(sop(1, "Стачать", 270, 10), sop(2, "Утюг", 60, 1, rate="2.00"))) == ["Изменений в операциях нет"]
    assert describe_changes(old, snap(sop(1, "Стачать плечи", 270, 10), sop(2, "Утюг", 60, 1, rate="2.00")))[0] == "Название: «Стачать» → «Стачать плечи»"
    assert describe_changes(old, snap(sop(1, "Стачать", 330, 10), sop(2, "Утюг", 60, 1, rate="2.00")))[0] == "«Стачать»: замер 4:30 на 10 шт. → 5:30 на 10 шт."
    assert describe_changes(old, snap(sop(1, "Стачать", 270, 5), sop(2, "Утюг", 60, 1, rate="2.00")))[0].endswith("→ 4:30 на 5 шт.")
    assert describe_changes(old, snap(sop(1, "Стачать", 3700, 10), sop(2, "Утюг", 60, 1, rate="2.00")))[0].endswith("→ 1:01:40 на 10 шт.")
    fixed = describe_changes(old, snap(sop(1, "Стачать", 270, 10), sop(2, "Утюг", 0, 1, "fixed", "5.00", "2.00")))
    assert "«Утюг»: расчёт по времени → фиксированная сумма" in fixed and "«Утюг»: фикс. сумма — → 5.00 ₽" in fixed


def test_describe_added_removed_order_rates_params():
    old = snap(sop(1, "А", seq=1), sop(2, "Б", seq=2))
    assert describe_changes(old, snap(sop(2, "Б", seq=1), sop(1, "А", seq=2))) == ["Изменён порядок операций"]
    assert describe_changes(old, snap(sop(1, "А"), sop(3, "В", seq=2))) == ["Добавлена операция «В»", "Удалена операция «Б»"]
    assert describe_changes(old, snap(sop(1, "А", rate="3.00"), sop(2, "Б", rate="4.00"))) == ["Расценки пересчитаны у операций: 2"]
    assert describe_changes(old, snap(sop(1, "А"), sop(2, "Б", seq=2), customer_price="400.00", qty=20)) == ["Изменены параметры изделия: цена, количество"]


def test_describe_does_not_confuse_reorder_with_add_remove():
    old = snap(sop(1, "А"), sop(2, "Б"), sop(3, "В"))
    new = snap(sop(1, "А"), sop(3, "В"))
    assert describe_changes(old, new) == ["Удалена операция «Б»"]                          # порядок остальных не менялся


# ---------------------------------------------------------------- страницы

def edit_url(item):
    return reverse("item_techcard_edit", args=[item.order_id, item.pk])


def post_edit(client, item, data, note=""):
    payload = [{"id": r["id"], "name": r["name"], "sample_time_sec": r["sample_time_sec"], "sample_qty": r["sample_qty"],
                "mode": r["mode"], "fixed_rate": "" if r["fixed_rate"] is None else str(r["fixed_rate"])} for r in data]
    return client.post(edit_url(item), {"operations": json.dumps(payload), "note": note})


def initial_ops(html):
    raw = re.search(r'<script id="initial-ops" type="application/json">(.*?)</script>', html, re.S).group(1)
    return json.loads(raw)


def test_edit_page_is_admin_only(client, users, item):
    for key in ("chief", "master", "seamstress"):
        client.force_login(users[key])
        assert client.get(edit_url(item)).status_code == 403
        assert client.post(edit_url(item), {"operations": "[]"}).status_code == 403
    assert item.revisions.count() == 1


def test_edit_page_shows_operations_with_ids(admin_client, item, order):
    html = admin_client.get(edit_url(item)).content.decode()
    ops = initial_ops(html)
    assert [o["name"] for o in ops] == ["Стачать", "Обметать", "Пуговицы"]
    assert [o["id"] for o in ops] == list(item.operations.order_by("seq").values_list("pk", flat=True))
    assert ops[2]["fixed_rate"] == "5,00" and 'name="note"' in html and "ops_editor.js" in html
    assert "выработка" not in html                                                        # предупреждение только при наличии выработки


def test_edit_page_warns_about_existing_work_and_hides_itself_from_sources(admin_client, item, order, users, org):
    done(item, 1, 2, org, users)
    other = create_item(order, name="Брюки", number="РО02", qty=1, customer_price=D("500"), tax_pct=D(0), cutting_cost=D(0),
                        shop_pct=D(60), operations=[op("Шов", 100, 1)], user=users["admin"])
    html = admin_client.get(edit_url(item)).content.decode()
    assert "внесена выработка (записей: 1)" in html
    assert f"item:{other.pk}" in html and f"item:{item.pk}" not in html


def test_edit_post_saves_and_redirects_to_item(admin_client, item, users):
    data = rows(item, {2: {"sample_time_sec": 3000}})
    resp = post_edit(admin_client, item, data, "поправили обметку")
    assert resp.status_code == 302 and resp["Location"] == reverse("item_detail", args=[item.order_id, item.pk])
    rev = item.revisions.get(number=2)
    assert (rev.note, rev.created_by) == ("поправили обметку", users["admin"])
    assert item.operations.get(seq=2).sample_time_sec == 3000


def test_edit_post_without_changes_makes_no_version(admin_client, item):
    assert post_edit(admin_client, item, rows(item)).status_code == 302
    assert item.revisions.count() == 1


def test_edit_post_errors_keep_the_form(admin_client, item):
    resp = admin_client.post(edit_url(item), {"operations": "[]", "note": "x"})
    html = resp.content.decode()
    assert resp.status_code == 200 and "хотя бы одну операцию" in html and 'value="x"' in html
    bad = rows(item)
    bad[0]["name"] = ""
    bad[0]["sample_time_sec"] = 10
    assert "впишите название" in post_edit(admin_client, item, bad).content.decode()
    assert item.revisions.count() == 1 and names(item)[0] == "Стачать"


def test_edit_post_blocked_delete_shows_message_and_submitted_rows(admin_client, item, users, org):
    done(item, 2, 3, org, users)
    data = rows(item)[:1] + rows(item)[2:]
    resp = post_edit(admin_client, item, data)
    html = resp.content.decode()
    assert resp.status_code == 200 and "Обметать" in html and "нельзя удалить" in html
    assert [o["name"] for o in initial_ops(html)] == ["Стачать", "Пуговицы"]               # то, что пользователь отправил
    assert names(item) == ["Стачать", "Обметать", "Пуговицы"]


def test_item_page_links(client, users, item):
    url = reverse("item_detail", args=[item.order_id, item.pk])
    client.force_login(users["admin"])
    html = client.get(url).content.decode()
    assert edit_url(item) in html and history_url(item) in html and "История · 1" in html
    client.force_login(users["chief"])
    html = client.get(url).content.decode()
    assert edit_url(item) not in html and history_url(item) in html and "История · 1" in html


# ---------------------------------------------------------------- страница истории

def history_url(item):
    return reverse("item_techcard_history", args=[item.order_id, item.pk])


def test_history_lists_versions_newest_first(admin_client, item, users):
    apply_operations(item, rows(item, {1: {"name": "Стачать плечи"}}), users["admin"], "переименовали")
    apply_operations(item, rows(item)[:2] + [op("Утюг", 60, 1)], users["admin"])
    html = admin_client.get(history_url(item)).content.decode()
    assert html.index("Версия 3") < html.index("Версия 2") < html.index("Версия 1")
    assert "Название: «Стачать» → «Стачать плечи»" in html and "«переименовали»" in html
    assert "Добавлена операция «Утюг»" in html and "Исходная версия: операций 3" in html
    assert "Админ" in html and "текущая" in html


def test_history_roles_and_scope(client, users, item, org):
    foreign_order = Order.objects.create(client=item.order.client, workshop=org["w2"], title="Чужой")
    foreign = create_item(foreign_order, name="Чужое", number="РО09", qty=1, customer_price=D("100"), tax_pct=D(0),
                          cutting_cost=D(0), shop_pct=D(60), operations=[op("Шов", 100, 1)])
    for key in ("admin", "chief", "master"):
        client.force_login(users[key])
        assert client.get(history_url(item)).status_code == 200
    client.force_login(users["chief"])
    assert client.get(history_url(foreign)).status_code == 404                           # другой цех
    assert client.get(reverse("item_techcard_history", args=[item.order_id, foreign.pk])).status_code == 404
    client.force_login(users["seamstress"])
    assert client.get(history_url(item)).status_code == 403


def test_history_hides_prices_and_restore_from_non_admin(client, users, item):
    apply_operations(item, rows(item, {1: {"name": "Новое"}}), users["admin"])
    client.force_login(users["chief"])
    html = client.get(history_url(item)).content.decode()
    assert "Вернуть эту версию" not in html and "37000" not in re.sub(r"\D", "", html)


def test_history_get_does_not_create_versions(admin_client, order, users):
    t = ProductTemplate.objects.create(code="1", name="Блузка")
    TemplateOperation.objects.create(template=t, seq=1, name="Шов", sample_time_sec=100, sample_qty=1)
    legacy = add_item_from_template(order, t, qty=5, customer_price=D("300"), tax_pct=D("8"), cutting_cost=D("15"))
    html = admin_client.get(history_url(legacy)).content.decode()
    assert "История пока не велась" in html and legacy.revisions.count() == 0


def test_restore_button_not_on_latest_version(admin_client, item, users):
    apply_operations(item, rows(item, {1: {"name": "Новое"}}), users["admin"])
    html = admin_client.get(history_url(item)).content.decode()
    assert html.count("Вернуть эту версию") == 1
    assert reverse("item_techcard_restore", args=[item.order_id, item.pk, item.revisions.get(number=1).pk]) in html


# ---------------------------------------------------------------- возврат к версии

def restore_url(item, number):
    return reverse("item_techcard_restore", args=[item.order_id, item.pk, item.revisions.get(number=number).pk])


def test_restore_returns_operations_and_records_new_version(admin_client, item, users):
    apply_operations(item, rows(item, {1: {"name": "Новое", "sample_time_sec": 900}}), users["admin"])
    rates_v1 = item.revisions.get(number=1).snapshot["ops"]
    resp = admin_client.post(restore_url(item, 1))
    assert resp.status_code == 302 and resp["Location"] == history_url(item)
    assert names(item) == ["Стачать", "Обметать", "Пуговицы"]
    rev = item.revisions.get(number=3)
    assert rev.note == "Возврат к версии 1" and rev.created_by == users["admin"]
    assert [o["rate"] for o in rev.snapshot["ops"]] == [o["rate"] for o in rates_v1]           # расценки вернулись
    assert item.revisions.count() == 3                                                          # старые версии на месте


def test_restore_recreates_deleted_operation(admin_client, item, users):
    apply_operations(item, rows(item)[:2], users["admin"])                                      # «Пуговицы» удалена
    admin_client.post(restore_url(item, 1))
    assert names(item) == ["Стачать", "Обметать", "Пуговицы"] and item.operations.get(seq=3).fixed_rate == D("5.00")


def test_restore_equal_version_makes_no_new_one(admin_client, item, users):
    apply_operations(item, rows(item, {1: {"name": "Новое"}}), users["admin"])
    admin_client.post(restore_url(item, 2))                                                     # текущая версия
    assert item.revisions.count() == 2


def test_restore_blocked_by_work_entries(admin_client, item, users, org):
    apply_operations(item, rows(item) + [op("Утюг", 60, 1)], users["admin"])
    done(item, 4, 2, org, users)                                                                # по новой операции есть выработка
    resp = admin_client.post(restore_url(item, 1), follow=True)
    assert "нельзя удалить" in resp.content.decode() and names(item)[-1] == "Утюг" and item.revisions.count() == 2


def test_restore_permissions_and_method(client, users, item):
    apply_operations(item, rows(item, {1: {"name": "Новое"}}), users["admin"])
    url = restore_url(item, 1)
    client.force_login(users["admin"])
    assert client.get(url).status_code == 405
    for key in ("chief", "master", "seamstress"):
        client.force_login(users[key])
        assert client.post(url).status_code == 403
    assert names(item)[0] == "Новое"


def test_restore_revision_of_other_item_is_404(admin_client, item, order, users):
    other = create_item(order, name="Брюки", number="РО02", qty=1, customer_price=D("500"), tax_pct=D(0), cutting_cost=D(0),
                        shop_pct=D(60), operations=[op("Шов", 100, 1)], user=users["admin"])
    url = reverse("item_techcard_restore", args=[item.order_id, item.pk, other.revisions.get().pk])
    assert admin_client.post(url).status_code == 404


def test_rows_from_snapshot_roundtrip(item):
    assert [r["name"] for r in rows_from_snapshot(snapshot(item))] == ["Стачать", "Обметать", "Пуговицы"]


# ---------------------------------------------------------------- админка

def test_revision_admin_is_read_only(admin_client, item):
    assert admin_client.get(reverse("admin:production_techcardrevision_changelist")).status_code == 200
    assert admin_client.get(reverse("admin:production_techcardrevision_add")).status_code == 403
    rev = item.revisions.get()
    assert admin_client.post(reverse("admin:production_techcardrevision_delete", args=[rev.pk]), {"post": "yes"}).status_code == 403
    assert item.revisions.count() == 1


def test_admin_item_edit_is_recorded_with_baseline(admin_client, order, users):
    t = ProductTemplate.objects.create(code="1", name="Блузка")
    TemplateOperation.objects.create(template=t, seq=1, name="Шов", sample_time_sec=100, sample_qty=1)
    legacy = add_item_from_template(order, t, qty=5, customer_price=D("300"), tax_pct=D("8"), cutting_cost=D("15"))
    o1 = legacy.operations.get()
    data = {"order": order.pk, "template": t.pk, "number": "", "name": "Блузка", "qty": 5, "customer_price": "300.00",
            "tax_pct": "8", "cutting_cost": "15.00", "shop_pct": "60",
            "operations-TOTAL_FORMS": "1", "operations-INITIAL_FORMS": "1", "operations-MIN_NUM_FORMS": "0",
            "operations-MAX_NUM_FORMS": "1000", "operations-0-id": o1.pk, "operations-0-item": legacy.pk,
            "operations-0-seq": 1, "operations-0-name": "Шов двойной", "operations-0-mode": "time",
            "operations-0-sample_qty": 1, "operations-0-sample_time_sec_0": 0, "operations-0-sample_time_sec_1": 3,
            "operations-0-sample_time_sec_2": 20, "operations-0-fixed_rate": ""}
    resp = admin_client.post(reverse("admin:production_orderitem_change", args=[legacy.pk]), data)
    assert resp.status_code == 302, resp.content.decode()[:3000]
    first, second = legacy.revisions.order_by("number")
    assert first.snapshot["ops"][0]["name"] == "Шов" and first.note == "Исходная версия"       # состояние до правки
    assert second.snapshot["ops"][0]["name"] == "Шов двойной" and second.note == "Правка в админке"
    assert second.snapshot["ops"][0]["sample_time_sec"] == 200
