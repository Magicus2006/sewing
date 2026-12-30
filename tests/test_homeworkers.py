from decimal import Decimal
from uuid import uuid4

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from journal import services as journal
from journal.models import AuditLog
from payroll import services as payroll
from payroll.models import HomeworkContract, HomeworkPayment, HomeworkWork
from production.history import EditError, apply_operations
from production.models import Client, Order, OrderStatus
from production.services import create_item
from reports import services as reports


@pytest.fixture
def item(org, users):
    order = Order.objects.create(client=Client.objects.create(name="Клиент"), workshop=org["w1"], title="Блузки")
    return create_item(
        order, name="Блузка", number="БЛ01", qty=10, customer_price=100, tax_pct=0, cutting_cost=0, shop_pct=60,
        operations=[
            dict(name=name, mode="fixed", sample_time_sec=0, sample_qty=1, fixed_rate=Decimal(rate))
            for name, rate in [("Карманы", 10), ("Воротник", 20)]
        ], user=users["admin"],
    )


@pytest.fixture
def post(item, client, users, org):
    client.force_login(users["chief"])
    url = reverse("order_homeworkers", args=[item.order_id])

    def submit(action, **fields):
        data = {"action": action, "item": item.pk, "seamstress": org["anna"].pk, **fields}
        return client.post(url, data, follow=True)
    return submit


@pytest.mark.parametrize("mode,rate", [("techcard", 10), ("custom", 15), ("package", 18)])
def test_only_selected_operations_affect_work(item, post, mode, rate):
    op, other = item.operations.all()
    response = post("contract", mode=mode, operations=[op.pk], package_name="Пакет", package_rate=18,
                    **{f"rate_{op.pk}": "15"})
    assert response.status_code == 200
    contract = HomeworkContract.objects.get()
    assert contract.operations.get().item_operation == op
    post("work", contract=contract.pk, quantity=10)
    work = HomeworkWork.objects.get()
    assert work.amount == rate * 10
    assert journal.operation_totals(op) == {"confirmed": 0, "pending": 10, "remaining": 0}
    assert journal.operation_totals(other)["remaining"] == 10
    assert reports.orders_profitability()[1]["wages"] == 0
    assert journal.pending_count(contract.created_by, item.order) == 1
    post("accept", work=work.pk)
    assert journal.operation_totals(op)["confirmed"] == 10
    assert reports.orders_profitability()[1]["fact_margin"] == 1000 - rate * 10


def test_invalid_contract_is_atomic(item, post):
    first, second = item.operations.all()
    post("contract", mode="custom", operations=[first.pk, second.pk], **{f"rate_{second.pk}": "ошибка"})
    post("contract", mode="techcard", operations=[])
    post("contract", mode="package", operations=[first.pk, second.pk + 1], package_name="Тест", package_rate=10)
    assert not HomeworkContract.objects.exists()


def test_contract_payroll_progress_and_retries(item, post, users, org, client):
    today = timezone.localdate()
    month = payroll.month_start(today)
    post("contract", mode="techcard", operations=[op.pk for op in item.operations.all()])
    contract = HomeworkContract.objects.get()
    key = str(uuid4())
    for _ in range(2):
        post("work", contract=contract.pk, quantity=5, request_id=key)
    work = contract.work.get()
    row = contract.operations.first()
    post("rate_update", contract=contract.pk, **{f"rate_{row.pk}": "12"})
    work.refresh_from_db()
    assert work.amount == 150 and contract.rate_changes.get().new_rate == 12
    post("accept", work=work.pk)
    post("work", contract=contract.pk, quantity=5)
    post("accept", work=contract.work.get(status="pending").pk)
    item.order.refresh_from_db()
    assert item.order.status == OrderStatus.DONE and journal.item_percent(item) == 100
    assert not reports.remaining_operations()[0]
    assert reports.orders_profitability()[1]["wages"] == 310
    assert reports.wages_for_period(today, today, org["w1"].pk)[1]["confirmed"] == 310
    assert reports.wages_for_period(today, today, org["w2"].pk)[1]["confirmed"] == 0
    key = str(uuid4())
    for _ in range(2):
        post("pay", contract=contract.pk, amount=100, request_id=key)
    post("pay", contract=contract.pk, amount=211)
    assert HomeworkPayment.objects.get().amount == 100
    totals = payroll.statement_rows(users["chief"], month)[1]
    assert (totals["home_accrued"], totals["home_paid"], totals["remaining"]) == (310, 100, 0)
    assert "Работа на дому" in client.get(reverse("payroll_statement"), {"month": f"{month:%Y-%m}"}).content.decode()
    client.force_login(users["seamstress"])
    assert client.get(reverse("my_money")).context["current"]["home_paid"] == 100


def test_shared_limit_and_period_closure(item, post, users, org):
    op = item.operations.first()
    previous = payroll.prev_month(timezone.localdate())
    for _ in range(2):
        post("contract", mode="techcard", operations=[op.pk])
    first, second = HomeworkContract.objects.all()
    post("work", contract=first.pk, quantity=7, work_date=previous)
    post("work", contract=second.pk, quantity=4, work_date=previous)
    assert HomeworkWork.objects.count() == 1
    with pytest.raises(journal.OverrunError):
        journal.create_entry(users["master"], org["anna"], org["b1"], op, 4)
    with pytest.raises(ValidationError, match="неподтверждённые"):
        payroll.close_period(users["chief"], previous, org["w1"].pk)
    post("accept", work=first.work.get().pk)
    payroll.close_period(users["chief"], previous, org["w1"].pk)
    post("work", contract=second.pk, quantity=1, work_date=previous)
    assert HomeworkWork.objects.count() == 1


def test_protected_operation_and_visibility(item, post, client, users):
    first, second = item.operations.all()
    post("contract", mode="techcard", operations=[first.pk])
    with pytest.raises(EditError, match="договорённость"):
        apply_operations(item, [{"id": second.pk}], users["admin"])
    assert item.operations.count() == 2
    client.force_login(users["master"])
    url = reverse("order_homeworkers", args=[item.order_id])
    assert url not in client.get(reverse("order_detail", args=[item.order_id])).content.decode()
    assert client.get(url).status_code == 403


def test_cancel_pending_releases_quantity_and_allows_closing(item, post, users, org):
    op = item.operations.first()
    previous = payroll.prev_month(timezone.localdate())
    post("contract", mode="techcard", operations=[op.pk])
    result = post("work", contract=HomeworkContract.objects.get().pk, quantity=10, work_date=previous)
    assert "Отменить сдачу" in result.content.decode()
    work = HomeworkWork.objects.get()
    post("cancel", work=work.pk, reason=" ")
    assert journal.operation_totals(op)["remaining"] == 0
    post("cancel", work=work.pk, reason="Повторная сдача")
    post("accept", work=work.pk)
    work.refresh_from_db()
    assert work.status == HomeworkWork.Status.CANCELLED
    record = AuditLog.objects.get(table_name=work._meta.db_table, row_id=work.pk, action="cancel")
    assert record.user == users["chief"] and record.new_json["reason"] == "Повторная сдача"
    assert journal.operation_totals(op)["remaining"] == 10
    item.order.refresh_from_db()
    assert item.order.status == OrderStatus.NEW
    payroll.close_period(users["chief"], previous, org["w1"].pk)


def test_cannot_cancel_accepted_homework(item, post):
    op = item.operations.first()
    post("contract", mode="techcard", operations=[op.pk])
    post("work", contract=HomeworkContract.objects.get().pk, quantity=2)
    work = HomeworkWork.objects.get()
    result = post("accept", work=work.pk)
    assert "Отменить сдачу" not in result.content.decode()
    post("cancel", work=work.pk, reason="Ошибка")
    work.refresh_from_db()
    assert work.status == HomeworkWork.Status.ACCEPTED
    assert journal.operation_totals(op)["confirmed"] == 2
