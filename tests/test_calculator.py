from decimal import Decimal

import pytest
from django.urls import reverse

from production.calc import CalcError, estimate

D = Decimal


def test_estimate_formula():
    # 370 - 8% = 340,40; минус раскрой 15 = 325,40; 60% = 195,24
    e = estimate(D("370"), D("8"), D("15"), D("60"))
    assert (e.tax, e.after_tax, e.unit_price, e.shop_fund, e.company_part) == (
        D("29.60"), D("340.40"), D("325.40"), D("195.24"), D("130.16"))


@pytest.mark.parametrize("pct,fund", [(50, "162.70"), (55, "178.97"), (60, "195.24"), (65, "211.51"), (70, "227.78")])
def test_estimate_each_percent(pct, fund):
    assert estimate(D("370"), D("8"), D("15"), D(pct)).shop_fund == D(fund)


def test_estimate_matches_techcard_calculation():
    from production.calc import calculate, OpInput
    c = calculate(D("370"), D("8"), D("15"), D("60"), [OpInput(60, 1)])
    assert estimate(D("370"), D("8"), D("15"), D("60")).shop_fund == c.shop_fund


@pytest.mark.parametrize("args", [
    (D("0"), D("8"), D("15"), D("60")), (D("370"), D("100"), D("15"), D("60")),
    (D("370"), D("8"), D("-1"), D("60")), (D("370"), D("8"), D("15"), D("0")), (D("15"), D("8"), D("15"), D("60")),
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
    assert "Налог 8%" in html and "раскрой 15" in html and 'value="60" checked' in html
    assert "quantity" not in html and "Количество" not in html
    assert "calc-big" not in html
    html = admin_client.get(reverse("shop_calculator"), {"customer_price": "370,00"}).content.decode()
    assert "195,24" in html


def test_page_selected_percent_and_table(admin_client):
    html = admin_client.get(reverse("shop_calculator"), {"customer_price": "370", "shop_pct": "50"}).content.decode()
    assert 'value="50" checked' in html and "162,70" in html
    for fund in ("162,70", "178,97", "195,24", "211,51", "227,78"):   # таблица по всем пяти процентам
        assert fund in html
    assert html.count('class="sel"') == 1


def test_page_unknown_percent_falls_back_to_60(admin_client):
    html = admin_client.get(reverse("shop_calculator"), {"customer_price": "370", "shop_pct": "99"}).content.decode()
    assert 'value="60" checked' in html and "195,24" in html


def test_page_shows_error(admin_client):
    html = admin_client.get(reverse("shop_calculator"), {"customer_price": "abc"}).content.decode()
    assert 'role="alert"' in html
    assert 'role="alert"' in admin_client.get(reverse("shop_calculator"), {"customer_price": "10"}).content.decode()


def test_page_admin_only(client, users):
    for key in ("chief", "master", "seamstress"):
        client.force_login(users[key])
        assert client.get(reverse("shop_calculator")).status_code == 403
