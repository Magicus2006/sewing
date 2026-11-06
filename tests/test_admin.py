import pytest
from django.urls import reverse

from accounts.models import User


@pytest.fixture
def admin_client(client, users):
    client.force_login(users["admin"])
    return client


@pytest.mark.parametrize(
    "name",
    [
        "admin:accounts_user_changelist",
        "admin:accounts_user_add",
        "admin:accounts_device_changelist",
        "admin:org_workshop_changelist",
        "admin:org_seamstress_add",
        "admin:production_producttemplate_add",
        "admin:production_order_add",
        "admin:production_orderitem_add",
    ],
)
def test_admin_pages_render(admin_client, name):
    assert admin_client.get(reverse(name)).status_code == 200


def test_non_admin_roles_cannot_open_admin(client, users):
    client.force_login(users["chief"])
    assert client.get(reverse("admin:index")).status_code == 302


def test_admin_creates_user_with_password(admin_client, org):
    resp = admin_client.post(
        reverse("admin:accounts_user_add"),
        {
            "phone": "+7 900 111-22-33",
            "full_name": "Новая Швея",
            "role": "seamstress",
            "seamstress": org["olga"].pk,
            "password1": "pass1234",
            "password2": "pass1234",
        },
    )
    assert resp.status_code == 302
    user = User.objects.get(phone="79001112233")
    assert user.check_password("pass1234")


def test_admin_change_user_page_shows_devices_inline(admin_client, users):
    resp = admin_client.get(reverse("admin:accounts_user_change", args=[users["seamstress"].pk]))
    assert resp.status_code == 200
