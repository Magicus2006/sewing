from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from production.models import Client, Order


@pytest.fixture
def admin_orders(org):
    client = Client.objects.create(name="ООО Ромашка")
    today = timezone.localdate()
    overdue = Order.objects.create(
        client=client, workshop=org["w1"], title="Просроченный заказ",
        due_date=today - timedelta(days=2), status="in_progress",
    )
    soon = Order.objects.create(
        client=client, workshop=org["w2"], title="Срочный заказ",
        due_date=today + timedelta(days=2), status="new",
    )
    no_deadline = Order.objects.create(
        client=client, workshop=org["w1"], title="Без срока", status="in_progress",
    )
    completed = Order.objects.create(
        client=client, workshop=org["w1"], title="Завершённый заказ",
        due_date=today - timedelta(days=5), status="done",
    )
    return overdue, soon, no_deadline, completed


@pytest.mark.django_db
def test_admin_home_prioritizes_deadline_problems(client, users, admin_orders):
    client.force_login(users["admin"])
    response = client.get(reverse("home"))
    html = response.content.decode()

    assert response.status_code == 200
    assert "Требуют внимания" in html
    assert "Просроченный заказ" in html
    assert "Срочный заказ" in html
    assert "Без срока" not in html
    assert "Завершённый заказ" not in html
    assert "2" in html


@pytest.mark.django_db
def test_non_admin_home_keeps_existing_role_dashboard(client, users):
    client.force_login(users["chief"])
    response = client.get(reverse("home"))
    html = response.content.decode()

    assert response.status_code == 200
    assert "Ваш цех:" in html
    assert "ПАНЕЛЬ УПРАВЛЕНИЯ" not in html


@pytest.mark.django_db
def test_admin_home_has_clear_empty_state(client, users, org):
    client.force_login(users["admin"])
    response = client.get(reverse("home"))
    html = response.content.decode()

    assert response.status_code == 200
    assert "Срочных проблем со сроками нет" in html


@pytest.mark.django_db
def test_admin_order_deadline_filters_are_actionable(client, users, admin_orders):
    overdue, soon, no_deadline, completed = admin_orders
    client.force_login(users["admin"])

    overdue_html = client.get(reverse("order_list") + "?deadline=overdue").content.decode()
    assert overdue.title in overdue_html
    assert soon.title not in overdue_html
    assert completed.title not in overdue_html

    soon_html = client.get(reverse("order_list") + "?deadline=soon").content.decode()
    assert soon.title in soon_html
    assert overdue.title not in soon_html
    assert no_deadline.title not in soon_html


@pytest.mark.django_db
def test_order_list_searches_by_title_and_number(client, users, admin_orders):
    overdue, soon, no_deadline, completed = admin_orders
    client.force_login(users["admin"])

    by_title = client.get(reverse("order_list") + "?q=Срочный")
    assert by_title.status_code == 200
    assert "Срочный заказ" in by_title.content.decode()
    assert "Просроченный заказ" not in by_title.content.decode()

    by_number = client.get(reverse("order_list") + f"?q={overdue.pk}")
    assert by_number.status_code == 200
    assert "Просроченный заказ" in by_number.content.decode()
    assert "Срочный заказ" not in by_number.content.decode()


@pytest.mark.django_db
def test_order_list_renders_compact_progress_and_deadline(client, users, admin_orders):
    client.force_login(users["admin"])
    response = client.get(reverse("order_list"))
    html = response.content.decode()

    assert response.status_code == 200
    assert "Выполнено" in html
    assert "просрочено на 2 дн." in html
    assert "0%" in html
