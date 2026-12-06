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
