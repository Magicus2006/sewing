from decimal import Decimal

import pytest
from django.urls import reverse

from production.calc import CalcError, estimate

D = Decimal


def test_estimate_formula():
    # 370 - 8% = 340,40; минус раскрой 15 = 325,40; 60% = 195,24
    e = estimate(D("370"), 1, D("8"), D("15"), D("60"))
    assert (e.tax, e.after_tax, e.unit_price, e.shop_fund, e.company_part) == (
        D("29.60"), D("340.40"), D("325.40"), D("195.24"), D("130.16"))


def test_estimate_batch():
    e = estimate(D("370"), 100, D("8"), D("15"), D("60"))
    assert e.batch_shop_fund == D("19524.00") and e.batch_revenue == D("37000")


def test_estimate_matches_techcard_calculation():
    from production.calc import calculate, OpInput
    c = calculate(D("370"), D("8"), D("15"), D("60"), [OpInput(60, 1)])
    assert estimate(D("370"), 1, D("8"), D("15"), D("60")).shop_fund == c.shop_fund


@pytest.mark.parametrize("args", [
    (D("0"), 1, D("8"), D("15"), D("60")), (D("370"), 0, D("8"), D("15"), D("60")), (D("370"), D("1.5"), D("8"), D("15"), D("60")),
    (D("370"), 1, D("100"), D("15"), D("60")), (D("370"), 1, D("8"), D("-1"), D("60")), (D("370"), 1, D("8"), D("15"), D("0")),
    (D("15"), 1, D("8"), D("15"), D("60")),
])
def test_estimate_rejects_bad_input(args):
    with pytest.raises(CalcError):
        estimate(*args)


@pytest.fixture
def admin_client(client, users):
    client.force_login(users["admin"])
    return client


def test_page_defaults_and_result(admin_client):
    html = admin_client.get(reverse("shop_calculator")).content.decode()
    assert 'value="8"' in html and 'value="15"' in html and 'value="60"' in html and "В цех" not in html.split("</form>")[1]
    html = admin_client.get(reverse("shop_calculator"), {"customer_price": "370,00", "quantity": "10"}).content.decode()
    import re
    assert "195,24" in html and "195240" in re.sub(r"\D", "", html.split("Вся партия")[1])  # 1 952,40 ₽ за 10 штук


def test_page_shows_error(admin_client):
    html = admin_client.get(reverse("shop_calculator"), {"customer_price": "abc"}).content.decode()
    assert 'role="alert"' in html


def test_page_admin_only(client, users):
    for key in ("chief", "master", "seamstress"):
        client.force_login(users[key])
        assert client.get(reverse("shop_calculator")).status_code == 403
