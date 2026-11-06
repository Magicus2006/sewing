from datetime import timedelta

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from accounts.models import Device, Role, User, validate_pin
from accounts.views import DEVICE_COOKIE


def password_login(client, phone="70000000001", password="secret1"):
    return client.post(reverse("login_password"), {"phone": phone, "password": password})


def set_pin(client, pin="2468"):
    return client.post(reverse("set_pin"), {"pin": pin, "pin2": pin})


def test_first_login_requires_password_then_pin(client, users):
    resp = password_login(client)
    assert resp.status_code == 302 and resp.url == reverse("set_pin")
    assert client.get(reverse("home")).status_code == 302  # ещё не вошли

    resp = set_pin(client)
    assert resp.status_code == 302 and resp.url == reverse("home")
    assert client.get(reverse("home")).status_code == 200
    assert DEVICE_COOKIE in resp.cookies
    assert resp.cookies[DEVICE_COOKIE]["httponly"]
    device = Device.objects.get()
    assert device.user == users["admin"]
    assert "2468" not in device.pin_hash  # PIN хранится только хэшем


def test_phone_is_normalized_on_login(client, users):
    resp = password_login(client, phone="+7 (000) 000-00-01")
    assert resp.url == reverse("set_pin")


def test_wrong_password_is_rejected(client, users):
    resp = password_login(client, password="wrong")
    assert resp.status_code == 200
    assert "Неверный телефон или пароль" in resp.content.decode()


def test_inactive_user_cannot_login(client, users):
    users["admin"].is_active = False
    users["admin"].save()
    assert password_login(client).status_code == 200


def test_after_logout_same_device_uses_pin_only(client, users):
    password_login(client)
    set_pin(client)
    client.post(reverse("logout"))
    assert client.get(reverse("entry")).url == reverse("login_pin")
    resp = client.post(reverse("login_pin"), {"pin": "2468"})
    assert resp.status_code == 302 and resp.url == reverse("home")
    assert client.get(reverse("home")).status_code == 200


def test_new_device_without_cookie_needs_password(client, users):
    password_login(client)
    set_pin(client)
    client.cookies.clear()
    client.post(reverse("logout"))
    assert client.get(reverse("entry")).url == reverse("login_password")
    assert client.post(reverse("login_pin"), {"pin": "2468"}).url == reverse("login_password")


def test_wrong_pin_five_times_locks_device(client, users):
    password_login(client)
    set_pin(client)
    client.post(reverse("logout"))
    for _ in range(5):
        client.post(reverse("login_pin"), {"pin": "1357"})
    device = Device.objects.get()
    assert device.is_locked()
    resp = client.post(reverse("login_pin"), {"pin": "2468"})  # верный PIN при блокировке не принимается
    assert resp.status_code == 200
    assert client.get(reverse("home")).status_code == 302


def test_lock_expires(client, users):
    password_login(client)
    set_pin(client)
    client.post(reverse("logout"))
    for _ in range(5):
        client.post(reverse("login_pin"), {"pin": "1357"})
    Device.objects.update(locked_until=timezone.now() - timedelta(minutes=1))
    resp = client.post(reverse("login_pin"), {"pin": "2468"})
    assert resp.status_code == 302 and resp.url == reverse("home")


def test_ten_wrong_pins_revoke_device(client, users):
    password_login(client)
    set_pin(client)
    client.post(reverse("logout"))
    for _ in range(10):
        Device.objects.update(locked_until=None)  # обходим 15-минутную блокировку
        client.post(reverse("login_pin"), {"pin": "1357"})
    assert Device.objects.get().is_active is False
    assert client.get(reverse("entry")).url == reverse("login_password")


def test_admin_revokes_device(client, users):
    password_login(client)
    set_pin(client)
    client.post(reverse("logout"))
    Device.objects.update(is_active=False)
    assert client.get(reverse("entry")).url == reverse("login_password")


def test_forgotten_pin_sets_new_pin_on_same_device(client, users):
    password_login(client)
    set_pin(client, "2468")
    client.post(reverse("logout"))
    password_login(client)
    set_pin(client, "9753")
    assert Device.objects.count() == 1
    client.post(reverse("logout"))
    assert client.post(reverse("login_pin"), {"pin": "2468"}).status_code == 200
    assert client.post(reverse("login_pin"), {"pin": "9753"}).status_code == 302


@pytest.mark.parametrize("pin,ok", [("2468", True), ("123", False), ("1234567", False), ("1111", False), ("abcd", False)])
def test_pin_validation(pin, ok):
    assert (validate_pin(pin) is None) == ok


def test_pin_confirmation_must_match(client, users):
    password_login(client)
    resp = client.post(reverse("set_pin"), {"pin": "2468", "pin2": "2469"})
    assert resp.status_code == 200 and "не совпадают" in resp.content.decode()
    assert not Device.objects.exists()


def test_set_pin_requires_password_step(client, users):
    assert client.get(reverse("set_pin")).url == reverse("login_password")


def test_password_throttle(client, users):
    for _ in range(10):
        password_login(client, password="wrong")
    resp = password_login(client, password="secret1")  # даже верный пароль после лимита не принимается
    assert resp.status_code == 200 and "Слишком много попыток" in resp.content.decode()


def test_role_requirements(org):
    with pytest.raises(ValidationError):
        User(phone="79", full_name="Н", role=Role.CHIEF).full_clean(exclude=["password"])
    with pytest.raises(ValidationError):
        User(phone="78", full_name="М", role=Role.MASTER).full_clean(exclude=["password"])


def test_only_admin_role_gets_admin_site_access(users):
    assert users["admin"].is_staff and users["admin"].is_superuser
    for key in ("chief", "master", "seamstress"):
        assert not users[key].is_staff


def test_home_shows_role_scope(client, users):
    password_login(client, phone="70000000003")
    set_pin(client)
    html = client.get(reverse("home")).content.decode()
    assert "Бригада А" in html and "Мастер" in html
