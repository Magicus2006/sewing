from decimal import Decimal

import pytest
from django.urls import reverse

from journal import services
from journal.models import EntryStatus, WorkEntry
from production.models import Client, Order, ProductTemplate, TemplateOperation
from production.services import add_item_from_template

D = Decimal


@pytest.fixture
def item(org):
    t = ProductTemplate.objects.create(code="70937", name="Блузка")
    TemplateOperation.objects.create(template=t, seq=1, name="Операция 1", sample_time_sec=270, sample_qty=10)
    TemplateOperation.objects.create(template=t, seq=2, name="Операция 2", sample_time_sec=2210, sample_qty=13)
    order = Order.objects.create(client=Client.objects.create(name="К"), workshop=org["w1"], title="Блузки")
    return add_item_from_template(order, t, qty=10, customer_price=D("370"), tax_pct=D("8"), cutting_cost=D("15"))


def login(client, user):
    client.force_login(user)
    return client


def test_pages_require_login(client):
    for name in ("my_work", "journal_list", "journal_add", "pending_list", "order_list"):
        assert client.get(reverse(name)).status_code == 302


def test_seamstress_four_step_flow(client, users, org, item):
    login(client, users["seamstress"])
    assert "Блузки" in client.get(reverse("my_work")).content.decode()
    assert client.get(reverse("my_item", args=[item.pk])).status_code == 200
    op = item.operations.get(seq=1)
    assert client.get(reverse("my_op", args=[op.pk])).status_code == 200
    resp = client.post(reverse("my_op", args=[op.pk]), {"brigade": org["b1"].pk, "qty": "4", "date": ""})
    assert resp.status_code == 302 and resp.url == reverse("my_work")
    entry = WorkEntry.objects.get()
    assert entry.status == EntryStatus.PENDING and entry.qty == 4 and entry.brigade == org["b1"]


def test_seamstress_overrun_shows_error(client, users, org, item):
    login(client, users["seamstress"])
    op = item.operations.get(seq=1)
    resp = client.post(reverse("my_op", args=[op.pk]), {"brigade": org["b1"].pk, "qty": "99", "date": ""})
    assert resp.status_code == 200 and "осталось 10" in resp.content.decode()
    assert not WorkEntry.objects.exists()


def test_seamstress_cannot_open_staff_pages(client, users):
    login(client, users["seamstress"])
    for name in ("journal_add", "pending_list", "order_list"):
        assert client.get(reverse(name)).status_code == 403


def test_staff_cannot_open_seamstress_flow(client, users, item):
    login(client, users["master"])
    assert client.get(reverse("my_work")).status_code == 403


def test_master_sees_only_own_brigade_in_journal(client, users, org, item):
    op = item.operations.get(seq=1)
    services.create_entry(users["admin"], org["anna"], org["b1"], op, 2)
    services.create_entry(users["admin"], org["olga"], org["b2"], op, 3)
    login(client, users["master"])
    html = client.get(reverse("journal_list")).content.decode()
    assert "Анна" in html and "Ольга" not in html
    login(client, users["chief"])
    html = client.get(reverse("journal_list")).content.decode()
    assert "Анна" in html and "Ольга" in html


def test_entry_of_other_brigade_is_404_for_master_and_seamstress(client, users, org, item):
    e = services.create_entry(users["admin"], org["olga"], org["b2"], item.operations.get(seq=1), 2)
    login(client, users["master"])
    assert client.get(reverse("entry_detail", args=[e.pk])).status_code == 404
    login(client, users["seamstress"])
    assert client.get(reverse("entry_detail", args=[e.pk])).status_code == 404


def test_master_cannot_confirm_foreign_entry_by_post(client, users, org, item):
    e = services.create_entry(users["seamstress"], org["anna"], org["b1"], item.operations.get(seq=1), 2)
    WorkEntry.objects.filter(pk=e.pk).update(brigade=org["b2"])  # запись перенесена в чужую бригаду
    login(client, users["master"])
    client.post(reverse("pending_list"), {"ids": [e.pk]})
    e.refresh_from_db()
    assert e.status == EntryStatus.PENDING


def test_master_confirms_batch_from_queue(client, users, org, item):
    op = item.operations.get(seq=1)
    ids = [services.create_entry(users["seamstress"], org["anna"], org["b1"], op, 1).pk for _ in range(3)]
    login(client, users["master"])
    html = client.get(reverse("pending_list")).content.decode()
    assert "Анна" in html
    client.post(reverse("pending_list"), {"ids": ids})
    assert WorkEntry.objects.filter(status=EntryStatus.CONFIRMED).count() == 3


def test_staff_add_form_and_force_overrun(client, users, org, item):
    op = item.operations.get(seq=1)
    login(client, users["admin"])
    assert client.get(reverse("journal_add")).status_code == 200
    data = {"seamstress": org["anna"].pk, "brigade": org["b1"].pk, "op": op.pk, "date": "", "qty": "12"}
    resp = client.post(reverse("journal_add"), data)
    assert resp.status_code == 200 and "Всё равно сохранить" in resp.content.decode()
    resp = client.post(reverse("journal_add"), data | {"force": "1"})
    assert resp.status_code == 302
    assert WorkEntry.objects.get().status == EntryStatus.CONFIRMED


def test_master_add_form_lists_only_own_brigade(client, users, org, item):
    login(client, users["master"])
    html = client.get(reverse("journal_add")).content.decode()
    assert "Бригада А" in html and "Бригада Б" not in html and "Ольга" not in html


def test_entry_detail_actions_by_seamstress(client, users, org, item):
    e = services.create_entry(users["seamstress"], org["anna"], org["b1"], item.operations.get(seq=1), 3)
    login(client, users["seamstress"])
    page = client.get(reverse("entry_detail", args=[e.pk])).content.decode()
    assert "Изменить количество" in page and "Подтвердить<" not in page
    client.post(reverse("entry_detail", args=[e.pk]), {"action": "qty", "qty": "5"})
    client.post(reverse("entry_detail", args=[e.pk]), {"action": "confirm"})  # швея подтверждать не может
    e.refresh_from_db()
    assert e.qty == 5 and e.status == EntryStatus.PENDING
    client.post(reverse("entry_detail", args=[e.pk]), {"action": "cancel"})
    e.refresh_from_db()
    assert e.status == EntryStatus.CANCELLED


def test_order_pages_by_role(client, users, org, item):
    login(client, users["master"])
    url = reverse("item_detail", args=[item.order.pk, item.pk])   # операции и цены живут на странице изделия
    html = client.get(url).content.decode()
    assert "Операция 1" in html and "Расчёт стоимости для цеха" not in html
    assert client.post(reverse("order_detail", args=[item.order.pk]), {"status": "done"}).status_code == 403
    login(client, users["admin"])
    assert "Расчёт стоимости для цеха" in client.get(url).content.decode()
    login(client, users["chief"])
    html = client.get(url).content.decode()
    assert "Расчёт стоимости для цеха" not in html
    # количество в заказе не правится (его меняют на странице изделия), статус и срок правятся
    client.post(reverse("order_detail", args=[item.order.pk]), {"status": "in_progress", "due_date": "2026-12-01", f"qty_{item.pk}": "20"})
    item.refresh_from_db(); item.order.refresh_from_db()
    assert item.qty == 10 and str(item.order.due_date) == "2026-12-01" and item.order.status == "in_progress"


def test_chief_of_other_workshop_cannot_see_order(client, users, org, item):
    from accounts.models import Role, User
    other = User.objects.create_user("70000000009", "secret1", full_name="Начальник 2", role=Role.CHIEF, workshop=org["w2"])
    login(client, other)
    assert client.get(reverse("order_detail", args=[item.order.pk])).status_code == 404


def test_rates_unchanged_after_qty_change_on_item_page(client, users, org, item):
    before = list(item.operations.order_by("seq").values_list("rate", flat=True))
    login(client, users["admin"])
    client.post(reverse("item_detail", args=[item.order.pk, item.pk]), {"customer_price": "370", "qty": "275", "edited": "price"})
    item.refresh_from_db()
    assert item.qty == 275 and list(item.operations.order_by("seq").values_list("rate", flat=True)) == before


def test_seamstress_can_enter_old_date_while_period_open(client, users, org, item):
    from datetime import timedelta

    from django.utils import timezone

    login(client, users["seamstress"])
    op = item.operations.get(seq=1)
    old = (timezone.localdate() - timedelta(days=45)).isoformat()
    resp = client.post(reverse("my_op", args=[op.pk]), {"brigade": org["b1"].pk, "qty": "2", "date": old})
    assert resp.status_code == 302
    assert str(WorkEntry.objects.get().entry_date) == old


def test_seamstress_blocked_in_closed_period(client, users, org, item):
    from datetime import timedelta

    from django.utils import timezone

    from journal.models import Period, PeriodStatus

    day = timezone.localdate() - timedelta(days=45)
    Period.for_date(day)
    Period.objects.filter(start_date=day.replace(day=1)).update(status=PeriodStatus.CLOSED)
    login(client, users["seamstress"])
    op = item.operations.get(seq=1)
    resp = client.post(reverse("my_op", args=[op.pk]), {"brigade": org["b1"].pk, "qty": "2", "date": day.isoformat()})
    assert resp.status_code == 200 and "закрыт" in resp.content.decode()
    assert not WorkEntry.objects.exists()


def test_my_work_shows_earnings(client, users, org, item):
    op = item.operations.get(seq=1)
    e1 = services.create_entry(users["seamstress"], org["anna"], org["b1"], op, 4)   # на проверке
    e2 = services.create_entry(users["seamstress"], org["anna"], org["b1"], op, 3)
    services.confirm_entries(users["master"], [e2.pk])
    cancelled = services.create_entry(users["seamstress"], org["anna"], org["b1"], op, 1)
    services.cancel_entry(users["seamstress"], cancelled.pk)
    e1.refresh_from_db(); e2.refresh_from_db()
    login(client, users["seamstress"])
    resp = client.get(reverse("my_work"))
    assert resp.context["earned_confirmed"] == e2.amount
    assert resp.context["earned_pending"] == e1.amount
    assert resp.context["earned_today"] == e1.amount + e2.amount
    html = resp.content.decode()
    assert "начислено в этом месяце" in html and "ждёт подтверждения" in html


def test_my_work_earnings_zero_without_entries(client, users, org, item):
    login(client, users["seamstress"])
    resp = client.get(reverse("my_work"))
    assert resp.context["earned_confirmed"] == 0 and resp.context["earned_pending"] == 0


def test_same_name_requires_explicit_card(client, users, org):
    from org.models import Seamstress

    client.force_login(users["admin"])
    other = Seamstress.objects.create(full_name=org["anna"].full_name)
    url = reverse("quick_create_work_reference", args=["seamstress"])
    response = client.post(url, {"brigade": org["b1"].pk, "name": other.full_name})
    assert response.status_code == 409 and "карточку" in response.json()["error"]
    assert not other.memberships.exists()


def test_pending_is_not_displayed_as_completed(client, users, item, org):
    for op in item.operations.all():
        services.create_entry(users["seamstress"], org["anna"], org["b1"], op, item.qty)
    client.force_login(users["master"])
    response = client.get(reverse("item_detail", args=[item.order_id, item.pk]))
    assert response.context["progress_summary"]["completed_operations"] == 0
    assert "Ожидает подтверждения" in response.content.decode()
    assert "Все операции по изделию закрыты" not in response.content.decode()


def test_item_work_queries_are_batched(client, users, item, django_assert_max_num_queries):
    from production.models import ItemOperation

    client.force_login(users["admin"])
    ItemOperation.objects.bulk_create([ItemOperation(item=item, seq=i, name=f"Операция {i}") for i in range(3, 101)])
    with django_assert_max_num_queries(14):
        response = client.get(reverse("item_work", args=[item.order_id, item.pk]))
        assert len(response.context["rows"]) == 100


def test_journal_pagination_preserves_filters(client, users, org, item):
    from django.utils import timezone

    client.force_login(users["admin"])
    op = item.operations.first()
    WorkEntry.objects.bulk_create([
        WorkEntry(entry_date=timezone.localdate(), seamstress=org["anna"], brigade=org["b1"], item_operation=op,
                  qty=1, rate_snapshot=1, amount=1, created_by=users["admin"], status=EntryStatus.CONFIRMED)
        for _ in range(301)
    ])
    response = client.get(reverse("journal_list"), {"status": "confirmed", "page": 4})
    assert len(response.context["entries"]) == 1
    assert response.context["sum_confirmed"] == 301
    assert "status=confirmed&amp;page=3" in response.content.decode()
