"""История изменений техкарты изделия: версии-снимки, описание отличий, безопасное применение правок.

Каждая правка (или возврат к старой версии) создаёт новую версию. Версии не меняются и не удаляются.
Операции правятся по их id, поэтому уже внесённая выработка остаётся привязанной к своей операции и хранит прежние расценки.
"""
from decimal import Decimal

from django.db import transaction
from django.db.models import F

from journal.services import refresh_order_status

from .models import ItemOperation, Order, TechCardRevision

SEQ_SHIFT = 10000   # временный сдвиг номеров: «один номер на изделие» проверяется базой при каждой записи


class EditError(ValueError):
    """Правку применить нельзя (например, удаляется операция с записанной выработкой). Ничего не изменено."""


def _money(value):
    return None if value is None else str(Decimal(value).quantize(Decimal("0.01")))


def snapshot(item):
    """Состояние техкарты изделия: операции по порядку и параметры расчёта."""
    ops = [
        {
            "id": op.pk, "seq": op.seq, "name": op.name, "sample_time_sec": op.sample_time_sec,
            "sample_qty": op.sample_qty, "mode": op.mode, "fixed_rate": _money(op.fixed_rate), "rate": _money(op.rate),
        }
        for op in item.operations.order_by("seq")
    ]
    params = {
        # все числа приводятся к одному виду: до и после сохранения в базу (8 и 8.00) снимок должен быть одинаковым
        "customer_price": _money(item.customer_price), "tax_pct": _money(item.tax_pct), "cutting_cost": _money(item.cutting_cost),
        "shop_pct": _money(item.shop_pct), "qty": item.qty,
    }
    return {"ops": ops, "params": params}


def _same(a, b):
    """Снимки совпадают, если равны операции (с расценками) и параметры расчёта."""
    return a["ops"] == b["ops"] and a["params"] == b["params"]


def latest_revision(item):
    return item.revisions.order_by("-number").first()


def _add_revision(item, user, note, snap):
    last = latest_revision(item)
    return TechCardRevision.objects.create(
        item=item, number=(last.number + 1 if last else 1), created_by=user, note=note[:300], snapshot=snap
    )


def ensure_baseline(item, user=None):
    """Первая версия для изделия, у которого истории ещё нет (созданного до появления истории или в админке)."""
    if not item.revisions.exists() and item.operations.exists():
        return _add_revision(item, user, "Исходная версия", snapshot(item))
    return None


def record_revision(item, user=None, note=""):
    """Записывает новую версию, если техкарта отличается от последней. Возвращает версию или None, если изменений нет."""
    snap = snapshot(item)
    last = latest_revision(item)
    if last and _same(last.snapshot, snap):
        return None
    if not last and not snap["ops"]:
        return None
    return _add_revision(item, user, note or ("Исходная версия" if not last else ""), snap)


# ---------------------------------------------------------------- описание отличий

def _fmt_time(sec, qty):
    h, m, s = sec // 3600, sec % 3600 // 60, sec % 60
    return (f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}") + f" на {qty} шт."


def describe_changes(old, new):
    """Список понятных строк: чем версия new отличается от old. old=None для первой версии."""
    if old is None:
        return [f"Исходная версия: операций {len(new['ops'])}"]
    lines = []
    old_by_id = {o["id"]: o for o in old["ops"]}
    new_by_id = {o["id"]: o for o in new["ops"]}
    for o in new["ops"]:
        if o["id"] not in old_by_id:
            lines.append(f"Добавлена операция «{o['name']}»")
    for o in old["ops"]:
        if o["id"] not in new_by_id:
            lines.append(f"Удалена операция «{o['name']}»")
    rates_changed = 0
    for o in new["ops"]:
        before = old_by_id.get(o["id"])
        if not before:
            continue
        label = f"«{o['name']}»"
        if before["name"] != o["name"]:
            lines.append(f"Название: «{before['name']}» → «{o['name']}»")
        if before["mode"] != o["mode"]:
            names = {"time": "по времени", "fixed": "фиксированная сумма"}
            lines.append(f"{label}: расчёт {names.get(before['mode'], before['mode'])} → {names.get(o['mode'], o['mode'])}")
        if (before["sample_time_sec"], before["sample_qty"]) != (o["sample_time_sec"], o["sample_qty"]):
            lines.append(
                f"{label}: замер {_fmt_time(before['sample_time_sec'], before['sample_qty'])} → "
                f"{_fmt_time(o['sample_time_sec'], o['sample_qty'])}"
            )
        if before["fixed_rate"] != o["fixed_rate"]:
            lines.append(f"{label}: фикс. сумма {before['fixed_rate'] or '—'} → {o['fixed_rate'] or '—'} ₽")
        if before["rate"] != o["rate"]:
            rates_changed += 1
    common_old = [o["id"] for o in old["ops"] if o["id"] in new_by_id]
    common_new = [o["id"] for o in new["ops"] if o["id"] in old_by_id]
    if common_old != common_new:
        lines.append("Изменён порядок операций")
    if rates_changed:
        lines.append(f"Расценки пересчитаны у операций: {rates_changed}")
    if old["params"] != new["params"]:
        names = {"customer_price": "цена", "tax_pct": "налог", "cutting_cost": "раскрой", "shop_pct": "процент цеха", "qty": "количество"}
        changed = [names[k] for k in names if old["params"].get(k) != new["params"].get(k)]
        lines.append("Изменены параметры изделия: " + ", ".join(changed))
    return lines or ["Изменений в операциях нет"]


# ---------------------------------------------------------------- применение правок

@transaction.atomic
def apply_operations(item, rows, user=None, note=""):
    """Приводит техкарту изделия к списку rows (в нужном порядке), пересчитывает расценки и записывает версию.

    rows: словари name, sample_time_sec, sample_qty, mode, fixed_rate (Decimal или None) и необязательный id существующей операции.
    Операции с id обновляются на месте, остальные создаются. Удалить можно только операцию, по которой нет записей выработки,
    иначе EditError и ничего не меняется. Ошибка расчёта (CalcError) тоже откатывает всё. Возвращает новую версию или None.
    """
    from .services import recalculate_item

    Order.objects.select_for_update().get(pk=item.order_id)
    item.refresh_from_db()
    ensure_baseline(item, user)
    existing = {op.pk: op for op in item.operations.all()}
    used, plan = set(), []
    for row in rows:
        pk = row.get("id")
        if pk in existing and pk not in used:
            used.add(pk)
            plan.append((existing[pk], row))
        else:
            plan.append((None, row))
    doomed = [op for pk, op in existing.items() if pk not in used]
    for op in doomed:
        if op.homework_contract_rows.exists():
            raise EditError(f"Операцию «{op.name}» нельзя удалить: она входит в договорённость с надомницей.")
        done = op.entries.count()
        if done:
            raise EditError(
                f"Операцию «{op.name}» нельзя удалить: по ней уже внесена выработка (записей: {done}). "
                "Её можно переименовать или оставить в техкарте."
            )
    ItemOperation.objects.filter(item=item).update(seq=F("seq") + SEQ_SHIFT)
    ItemOperation.objects.filter(pk__in=[op.pk for op in doomed]).delete()
    for seq, (op, row) in enumerate(plan, start=1):
        values = {
            "seq": seq, "name": row["name"], "sample_time_sec": row["sample_time_sec"], "sample_qty": row["sample_qty"],
            "mode": row["mode"], "fixed_rate": row.get("fixed_rate") if row["mode"] == "fixed" else None,
        }
        if op is None:
            ItemOperation.objects.create(item=item, **values)
        else:
            for key, value in values.items():
                setattr(op, key, value)
            op.save()
    recalculate_item(item)
    refresh_order_status(item.order)
    return record_revision(item, user, note)


@transaction.atomic
def update_price_qty(item, price, qty, user=None):
    """Меняет цену и количество изделия. Цена влияет на расценки, поэтому они пересчитываются, а изменение пишется в историю.

    Количество на расценки не влияет. Внесённая выработка хранит свои расценки и не меняется. В заметке версии суммы не
    указываются: историю видят и те, кому цену заказчика показывать нельзя. Возвращает версию или None, если ничего не изменилось.
    Если расчёт с новой ценой невозможен, бросает CalcError и ничего не сохраняет.
    """
    from .services import recalculate_item

    Order.objects.select_for_update().get(pk=item.order_id)
    item.refresh_from_db()
    if user and user.is_chief:
        price = item.customer_price
    price_changed, qty_changed = price != item.customer_price, qty != item.qty
    if not (price_changed or qty_changed):
        return None
    ensure_baseline(item, user)
    parts = []
    if price_changed:
        parts.append("изменена цена")
    if qty_changed:
        parts.append(f"количество {item.qty} → {qty}")
    item.customer_price, item.qty = price, qty
    item.save(update_fields=["customer_price", "qty"])
    if price_changed:
        recalculate_item(item)
    if qty_changed:
        refresh_order_status(item.order)
    note = ", ".join(parts)
    return record_revision(item, user, note[:1].upper() + note[1:])


def rows_from_snapshot(snap):
    """Строки для apply_operations из снимка версии (для возврата к ней)."""
    return [
        {
            "id": o["id"], "name": o["name"], "sample_time_sec": o["sample_time_sec"], "sample_qty": o["sample_qty"],
            "mode": o["mode"], "fixed_rate": Decimal(o["fixed_rate"]) if o["fixed_rate"] is not None else None,
        }
        for o in snap["ops"]
    ]


def history_rows(item):
    """Версии от новых к старым с описанием отличий от предыдущей версии."""
    revisions = list(item.revisions.select_related("created_by").order_by("number"))
    rows, prev = [], None
    for rev in revisions:
        rows.append({"rev": rev, "changes": describe_changes(prev.snapshot if prev else None, rev.snapshot), "ops": rev.snapshot["ops"]})
        prev = rev
    rows.reverse()
    return rows
