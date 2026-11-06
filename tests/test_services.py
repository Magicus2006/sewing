from decimal import Decimal

import pytest

from production.models import Client, Order, ProductTemplate, TemplateOperation
from production.services import add_item_from_template, recalculate_item

D = Decimal


@pytest.fixture
def template(db):
    t = ProductTemplate.objects.create(code="70937", name="Блузка")
    TemplateOperation.objects.create(template=t, seq=1, name="Операция 1", sample_time_sec=270, sample_qty=10)
    TemplateOperation.objects.create(template=t, seq=2, name="Операция 2", sample_time_sec=2210, sample_qty=13)
    TemplateOperation.objects.create(template=t, seq=3, name="Остальные", sample_time_sec=2976, sample_qty=1)
    return t


@pytest.fixture
def order(org):
    client = Client.objects.create(name="ООО Заказчик")
    return Order.objects.create(client=client, workshop=org["w1"], title="Блузки ноябрь")


def test_new_item_copies_template_and_calculates_rates(order, template):
    item = add_item_from_template(order, template, qty=100, customer_price=D("370"), tax_pct=D("8"), cutting_cost=D("15"))
    rates = list(item.operations.order_by("seq").values_list("rate", flat=True))
    assert rates[0] == D("1.80")
    assert rates[1] == D("11.33")
    assert item.operations.count() == 3


def test_changing_quantity_keeps_rates(order, template):
    item = add_item_from_template(order, template, qty=100, customer_price=D("370"), tax_pct=D("8"), cutting_cost=D("15"))
    before = list(item.operations.order_by("seq").values_list("rate", flat=True))
    item.qty = 275
    item.save()
    recalculate_item(item)
    assert list(item.operations.order_by("seq").values_list("rate", flat=True)) == before


def test_new_order_does_not_inherit_old_fixed_rates(order, template):
    first = add_item_from_template(order, template, qty=10, customer_price=D("370"), tax_pct=D("8"), cutting_cost=D("15"))
    op = first.operations.get(seq=1)
    op.mode, op.fixed_rate = "fixed", D("5.00")
    op.save()
    recalculate_item(first)
    second = add_item_from_template(order, template, qty=10, customer_price=D("370"), tax_pct=D("8"), cutting_cost=D("15"))
    fresh = second.operations.get(seq=1)
    assert fresh.mode == "time" and fresh.fixed_rate is None and fresh.rate == D("1.80")
