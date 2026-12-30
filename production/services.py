from django.db import transaction

from journal.services import refresh_order_status

from .calc import Calculation, OpInput, calculate
from .models import ItemOperation, OrderItem


def calculation_for_item(item):
    ops = [
        OpInput(
            sample_time_sec=op.sample_time_sec,
            sample_qty=op.sample_qty,
            mode=op.mode,
            fixed_rate=op.fixed_rate,
            name=op.name,
        )
        for op in item.operations.all()
    ]
    return calculate(item.customer_price, item.tax_pct, item.cutting_cost, item.shop_pct, ops)


@transaction.atomic
def recalculate_item(item) -> Calculation:
    """Пересчитывает расценки техкарты изделия и сохраняет их в ItemOperation.rate.

    Количество изделий в расчёт не входит. Уже внесённая выработка хранит свой
    rate_snapshot и этим пересчётом не меняется.
    """
    calc = calculation_for_item(item)
    for op, result in zip(item.operations.order_by("seq"), calc.ops):
        if op.rate != result.rate:
            op.rate = result.rate
            op.save(update_fields=["rate"])
    return calc


def copy_template_operations(item):
    """Копирует операции техкарты в изделие: время замера, режим и фикс. сумму."""
    if not item.template_id:
        return
    ItemOperation.objects.bulk_create(
        [
            ItemOperation(
                item=item,
                seq=op.seq,
                name=op.name,
                sample_time_sec=op.sample_time_sec,
                sample_qty=op.sample_qty,
                mode=op.mode,
                fixed_rate=op.fixed_rate,
            )
            for op in item.template.operations.all()
        ]
    )


@transaction.atomic
def add_item_from_template(order, template, qty, customer_price, tax_pct=0, cutting_cost=0, shop_pct=65, name=None):
    """Создаёт изделие в заказе: копирует операции техкарты, считает расценки."""
    item = OrderItem.objects.create(
        order=order,
        template=template,
        name=name or template.name,
        qty=qty,
        customer_price=customer_price,
        tax_pct=tax_pct,
        cutting_cost=cutting_cost,
        shop_pct=shop_pct,
    )
    copy_template_operations(item)
    recalculate_item(item)
    refresh_order_status(order)
    return item


def template_totals(template):
    """Итоги техкарты: число операций, сумма времени на единицу (секунды, округление как в расчёте) и сумма фикс-цен."""
    from decimal import ROUND_HALF_UP, Decimal

    from .calc import MODE_FIXED

    count, seconds, fixed = 0, Decimal(0), Decimal(0)
    for op in template.operations.all():
        count += 1
        if op.sample_qty:
            seconds += (Decimal(op.sample_time_sec) / Decimal(op.sample_qty)).quantize(Decimal(1), rounding=ROUND_HALF_UP)
        if op.mode == MODE_FIXED and op.fixed_rate is not None:
            fixed += op.fixed_rate
    return {"count": count, "seconds": int(seconds), "fixed": fixed}


@transaction.atomic
def create_item(order, *, name, number, qty, customer_price, tax_pct, cutting_cost, shop_pct, operations, template=None, user=None):
    """Создаёт изделие заказа с собственной техкартой и считает расценки.

    operations: список словарей name, sample_time_sec, sample_qty, mode, fixed_rate в нужном порядке; номера 1..n ставятся здесь.
    Если расчёт невозможен (CalcError), ничего не сохраняется. Если у клиента ещё нет префикса, он берётся из номера изделия.
    """
    from .numbering import prefix_taken, split_number

    item = OrderItem.objects.create(
        order=order, template=template, number=number, name=name, qty=qty,
        customer_price=customer_price, tax_pct=tax_pct, cutting_cost=cutting_cost, shop_pct=shop_pct,
    )
    ItemOperation.objects.bulk_create(
        ItemOperation(
            item=item, seq=seq, name=op["name"], sample_time_sec=op["sample_time_sec"], sample_qty=op["sample_qty"],
            mode=op["mode"], fixed_rate=None if op.get("fixed_rate") in ("", None) else op["fixed_rate"],
        )
        for seq, op in enumerate(operations, start=1)
    )
    recalculate_item(item)
    from .history import record_revision

    record_revision(item, user, "Создано вместе с изделием")
    refresh_order_status(order)
    client = order.client
    parts = split_number(item.number)
    if not client.prefix and parts and not prefix_taken(parts[0], exclude_client_id=client.pk):
        client.prefix = parts[0]
        client.save(update_fields=["prefix"])
    return item
