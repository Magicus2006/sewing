import io
from decimal import Decimal

import pytest
from django.urls import reverse
from openpyxl import load_workbook

from production import importer, ratesheet
from production.models import Client, Order, ProductTemplate, TemplateOperation
from production.services import add_item_from_template
from tests.test_import import build_sheet

D = Decimal
PARAMS = {"customer_price": "370", "tax_pct": "8", "cutting_cost": "15", "shop_pct": "65"}


@pytest.fixture
def techcard70937(db):
    """Реальная техкарта «70937 Блузка» (22 операции) из проверочной таблицы."""
    return importer.save_techcard(importer.parse_workbook(build_sheet()), "70937", "Блузка")


@pytest.fixture
def admin_client(client, users):
    client.force_login(users["admin"])
    return client


def test_template_sheet_matches_spreadsheet_rates(techcard70937):
    sheet = ratesheet.sheet_for_template(techcard70937, D("370"), D("8"), D("15"), D("65"))
    parsed = importer.parse_workbook(build_sheet())
    assert sheet.title == "Блузка 70937"
    assert [r.seq for r in sheet.rows] == list(range(1, 23))
    assert [r.rate for r in sheet.rows] == [D(o.sheet_rate) for o in parsed.ops]
    assert abs(sheet.total - D("211.51")) <= D("0.02")  # сумма расценок равна фонду цеха


def test_item_sheet_uses_saved_rates(techcard70937, org):
    order = Order.objects.create(client=Client.objects.create(name="К"), workshop=org["w1"], title="З")
    item = add_item_from_template(order, techcard70937, 10, D("370"), D("8"), D("15"))
    sheet = ratesheet.sheet_for_item(item)
    assert sheet.title == "Блузка 70937"
    assert [r.rate for r in sheet.rows] == [o.rate for o in item.operations.order_by("seq")]


def test_xlsx_layout_and_numbers(techcard70937):
    sheet = ratesheet.sheet_for_template(techcard70937, D("370"), D("8"), D("15"), D("65"))
    ws = load_workbook(io.BytesIO(ratesheet.to_xlsx(sheet))).active
    assert [c.value for c in ws[1]] == ["№", "Блузка 70937", "Цена за операцию (время)"]
    assert ws["B2"].value == "Итого" and ws["C2"].value == pytest.approx(float(sheet.total))
    assert ws.max_row == 2 + 22
    assert (ws["A3"].value, ws["B3"].value) == (1, "Операция 1")
    assert isinstance(ws["C3"].value, float) and "₽" in ws["C3"].number_format


def test_techcard_pages_admin_only(client, users, techcard70937):
    urls = [reverse("techcard_list"), reverse("techcard_ratesheet", args=[techcard70937.pk])]
    for key in ("chief", "master", "seamstress"):
        client.force_login(users[key])
        assert all(client.get(u).status_code == 403 for u in urls)


def test_techcard_page_without_parameters_gives_blank_table(admin_client, techcard70937):
    html = admin_client.get(reverse("techcard_ratesheet", args=[techcard70937.pk])).content.decode()
    assert "Операция 22" in html and html.count('class="blank"') == 22
    assert "₽" not in html.split("<tbody>")[1] and "Скачать Excel" in html


def test_blank_sheet_xlsx_has_empty_cells_and_sum_formula(admin_client, techcard70937):
    resp = admin_client.get(reverse("techcard_ratesheet", args=[techcard70937.pk]), {"export": "xlsx"})
    ws = load_workbook(io.BytesIO(resp.content)).active
    assert ws["C1"].value == "Цена за операцию" and ws["B24"].value == "Операция 22"
    assert all(ws.cell(r, 3).value is None for r in range(3, 25))
    assert ws["C2"].value == "=SUM(C3:C24)"


def test_techcard_page_shows_table_and_exports(admin_client, techcard70937):
    url = reverse("techcard_ratesheet", args=[techcard70937.pk])
    html = admin_client.get(url, PARAMS).content.decode()
    assert "Блузка 70937" in html and "Операция 22" in html and "Скачать Excel" in html
    resp = admin_client.get(url, {**PARAMS, "export": "xlsx"})
    assert resp["Content-Type"] == ratesheet.XLSX_TYPE
    assert "rascenki-70937.xlsx" in resp["Content-Disposition"]
    assert load_workbook(io.BytesIO(resp.content)).active["B1"].value == "Блузка 70937"


def test_techcard_page_accepts_comma_decimals(admin_client, techcard70937):
    url = reverse("techcard_ratesheet", args=[techcard70937.pk])
    a = admin_client.get(url, {**PARAMS, "customer_price": "370,00", "tax_pct": "8,0%"}).content.decode()
    assert "Операция 22" in a


@pytest.mark.parametrize("bad", [{"customer_price": "abc"}, {"customer_price": "10"}, {"shop_pct": "0"}, {"tax_pct": "100"}])
def test_techcard_page_shows_friendly_error(admin_client, techcard70937, bad):
    resp = admin_client.get(reverse("techcard_ratesheet", args=[techcard70937.pk]), {**PARAMS, **bad})
    assert resp.status_code == 200
    html = resp.content.decode()
    assert 'role="alert"' in html and html.count('class="blank"') == 22  # ошибка видна, пустую таблицу всё равно можно печатать


def test_techcard_without_operations(admin_client, db):
    t = ProductTemplate.objects.create(code="1", name="Пусто")
    html = admin_client.get(reverse("techcard_ratesheet", args=[t.pk]), PARAMS).content.decode()
    assert "нет операций" in html


def test_techcard_with_fixed_operation(admin_client, db):
    t = ProductTemplate.objects.create(code="2", name="Фикс")
    TemplateOperation.objects.create(template=t, seq=1, name="Стачать", sample_time_sec=100, sample_qty=1)
    TemplateOperation.objects.create(template=t, seq=2, name="Пуговицы", mode="fixed", fixed_rate=D("5.00"), sample_qty=1)
    sheet = ratesheet.sheet_for_template(t, D("370"), D("8"), D("15"), D("65"))
    assert sheet.rows[1].rate == D("5.00")
    assert abs(sheet.total - D("211.51")) <= D("0.02")


def test_item_sheet_scope_and_export(client, users, org, techcard70937):
    order = Order.objects.create(client=Client.objects.create(name="К"), workshop=org["w1"], title="З")
    other = Order.objects.create(client=order.client, workshop=org["w2"], title="Чужой")
    item = add_item_from_template(order, techcard70937, 10, D("370"), D("8"), D("15"))
    foreign = add_item_from_template(other, techcard70937, 10, D("370"), D("8"), D("15"))
    url = reverse("item_ratesheet", args=[order.pk, item.pk])

    client.force_login(users["chief"])  # начальник цеха 1
    html = client.get(url).content.decode()
    assert "Операция 22" in html and "370" not in html   # цены заказчика в таблице нет
    resp = client.get(url, {"export": "xlsx"})
    assert resp["Content-Type"] == ratesheet.XLSX_TYPE
    assert client.get(reverse("item_ratesheet", args=[other.pk, foreign.pk])).status_code == 404  # цех 2
    assert client.get(reverse("item_ratesheet", args=[order.pk, foreign.pk])).status_code == 404  # изделие другого заказа

    client.force_login(users["seamstress"])
    assert client.get(url).status_code == 403


def test_order_page_links_to_item_sheet(admin_client, org, techcard70937):
    order = Order.objects.create(client=Client.objects.create(name="К"), workshop=org["w1"], title="З")
    item = add_item_from_template(order, techcard70937, 10, D("370"), D("8"), D("15"))
    html = admin_client.get(reverse("item_detail", args=[order.pk, item.pk])).content.decode()
    assert reverse("item_ratesheet", args=[order.pk, item.pk]) in html


def test_admin_list_has_ratesheet_link(admin_client, techcard70937):
    html = admin_client.get("/admin/production/producttemplate/").content.decode()
    assert reverse("techcard_ratesheet", args=[techcard70937.pk]) in html


def test_blank_sheet_keeps_fixed_prices(admin_client, db):
    t = ProductTemplate.objects.create(code="3", name="Смесь")
    TemplateOperation.objects.create(template=t, seq=1, name="Стачать", sample_time_sec=100, sample_qty=1)
    TemplateOperation.objects.create(template=t, seq=2, name="Пуговицы", mode="fixed", fixed_rate=D("5.00"), sample_qty=1)
    html = admin_client.get(reverse("techcard_ratesheet", args=[t.pk])).content.decode()
    assert html.count('class="blank"') == 1 and "5,00 ₽" in html
    ws = load_workbook(io.BytesIO(admin_client.get(reverse("techcard_ratesheet", args=[t.pk]), {"export": "xlsx"}).content)).active
    assert ws["C3"].value is None and ws["C4"].value == 5.0 and ws["C2"].value == "=SUM(C3:C4)"


def test_all_fixed_techcard_is_not_blank_and_has_total(admin_client, db):
    t = ProductTemplate.objects.create(code="4", name="Фикс")
    TemplateOperation.objects.create(template=t, seq=1, name="А", mode="fixed", fixed_rate=D("5.00"), sample_qty=1)
    TemplateOperation.objects.create(template=t, seq=2, name="Б", mode="fixed", fixed_rate=D("7.50"), sample_qty=1)
    html = admin_client.get(reverse("techcard_ratesheet", args=[t.pk])).content.decode()
    assert 'class="blank"' not in html and "12,50 ₽" in html


def test_sheet_title_with_slash_preserves_display_name(techcard70937):
    techcard70937.name = "Блузка 1/2"
    sheet = ratesheet.blank_sheet_for_template(techcard70937)
    ws = load_workbook(io.BytesIO(ratesheet.to_xlsx(sheet))).active
    assert "/" not in ws.title
    assert ws["B1"].value == sheet.title
