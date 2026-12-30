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


def test_page_manual_percent_overrides_buttons(admin_client):
    html = admin_client.get(reverse("shop_calculator"), {"customer_price": "370", "shop_pct": "50", "custom_pct": "57,5"}).content.decode()
    # 325,40 * 57,5% = 187,105 -> 187,11
    assert "187,11" in html and "57,5%" in html
    assert " checked" not in html                       # ни одна кнопка процента не выбрана
    assert 'value="57,5"' in html and "hidden" not in html.split('id="custom-box"')[1].split(">")[0]
    assert html.count('class="sel"') == 1 and "162,70" not in html.split("calc-big")[1].split("</section>")[0]
    assert "211,51" in html                             # остальные проценты в таблице остались


def test_page_manual_percent_equal_to_button_is_not_duplicated(admin_client):
    html = admin_client.get(reverse("shop_calculator"), {"customer_price": "370", "custom_pct": "65"}).content.decode()
    assert html.count("211,51") == 2                         # крупный результат и одна строка таблицы
    assert html.count('class="sel"') == 1
    assert len(html.split("<tbody>")[1].split("</tbody>")[0].split("</tr>")) - 1 == 5   # 65% не добавляется второй раз


@pytest.mark.parametrize("bad", ["abc", "0", "101"])
def test_page_manual_percent_invalid(admin_client, bad):
    html = admin_client.get(reverse("shop_calculator"), {"customer_price": "370", "custom_pct": bad}).content.decode()
    assert 'role="alert"' in html and "calc-big" not in html
    assert f'value="{bad}"' in html                     # введённое значение остаётся в поле


def test_page_without_manual_percent_hides_box(admin_client):
    html = admin_client.get(reverse("shop_calculator")).content.decode()
    assert "hidden" in html.split('id="custom-box"')[1].split(">")[0] and 'id="custom-toggle"' in html


def test_half_cent_tax_matches_techcard():
    from production.calc import OpInput, calculate

    price = D("200.10")
    result = estimate(price, 5, 15, 60)
    assert result.shop_fund == calculate(price, 5, 15, 60, [OpInput(10, 1)]).shop_fund == D("105.06")
    assert result.tax + result.cutting_cost + result.unit_price == price
