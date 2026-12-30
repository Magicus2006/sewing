import datetime
import io
from decimal import Decimal

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from openpyxl import Workbook

from production import importer
from production.models import ProductTemplate
from tests.test_calc import SHEET_OPS

D = Decimal
NAMES = [f"Операция {i}" for i in range(1, 23)]


def hms(seconds):
    return datetime.time(seconds // 3600, seconds % 3600 // 60, seconds % 60)


def build_sheet(ops=SHEET_OPS, fixed_for=None, extra_sheet=True, qty=275):
    """Книга в формате таблицы «70937 Блузка»."""
    wb = Workbook()
    ws = wb.active
    ws.title = "70937 Блузка"
    ws["B2"], ws["C2"] = "Название модели", "Блузка 70937"
    ws["B3"], ws["C3"] = "Цена заказчика", 370
    ws["B4"], ws["C4"] = "Налог %", 0.08
    ws["C4"].number_format = "0.00%"
    ws["B5"], ws["C5"], ws["D5"], ws["E5"] = "Цена раскроя", 15, 410, 35
    ws["B7"], ws["C7"] = "Процент для цеха", 65
    ws["B11"], ws["C11"] = "Количество едениц в партии", qty
    ws["A14"], ws["B14"], ws["C14"], ws["D14"] = "№", "Операция", "Ед.", "Время"
    ws["E14"], ws["F14"] = "Время за ед.", "Расчет \nпо времени"
    ws["G14"], ws["H14"], ws["I14"], ws["J14"] = "Цена за операции", "Цена за операцию\n(время)", "Цена за операцию\n(фикс)", "Кол-во\nопераций"
    ws["G15"] = 211.51  # строка итогов без номера
    for i, (sec_total, n, rate) in enumerate(ops, start=1):
        r = 15 + i
        ws.cell(r, 1, i)
        ws.cell(r, 2, NAMES[i - 1])
        ws.cell(r, 3, n)
        ws.cell(r, 4, hms(sec_total))
        fix = (fixed_for or {}).get(i)
        ws.cell(r, 6, "Нет" if fix else "Да")
        ws.cell(r, 8, float(rate))
        if fix:
            ws.cell(r, 9, fix)
        ws.cell(r, 10, 0)
    if extra_sheet:
        wb.create_sheet("Расчет")["A1"] = "служебный лист"
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


def test_parse_reads_parameters_and_all_operations():
    parsed = importer.parse_workbook(build_sheet())
    assert (parsed.code, parsed.name) == ("70937", "Блузка")
    assert parsed.params["customer_price"] == "370" and parsed.params["tax_pct"] == "8.00"
    assert parsed.params["cutting_cost"] == "15" and parsed.params["shop_pct"] == "65" and parsed.params["qty"] == "275"
    assert len(parsed.ops) == 22                     # строка итогов без номера пропущена
    first, third = parsed.ops[0], parsed.ops[2]
    assert (first.seq, first.sample_time_sec, first.sample_qty, first.mode) == (1, 270, 10, "time")
    assert (third.sample_time_sec, third.sample_qty, third.sheet_rate) == (2210, 13, "11.33")


def test_comparison_matches_spreadsheet_on_all_22_operations():
    result = importer.compare_with_sheet(importer.parse_workbook(build_sheet()))
    assert result["error"] is None and result["mismatches"] == 0
    assert [str(r["rate"]) for r in result["rows"]] == [r for _, _, r in SHEET_OPS]


def test_comparison_flags_wrong_rate():
    ops = list(SHEET_OPS)
    ops[3] = (ops[3][0], ops[3][1], "99.00")
    result = importer.compare_with_sheet(importer.parse_workbook(build_sheet(ops)))
    assert result["mismatches"] == 1 and result["rows"][3]["same"] is False


def test_fixed_operation_when_not_calculated_by_time():
    parsed = importer.parse_workbook(build_sheet(fixed_for={7: 5.0}))
    op = parsed.ops[6]
    assert op.mode == "fixed" and D(op.fixed_rate) == D("5")
    assert all(o.mode == "time" for i, o in enumerate(parsed.ops) if i != 6)


def test_time_formats():
    assert importer.to_seconds(datetime.time(1, 10, 0)) == 4200
    assert importer.to_seconds(datetime.timedelta(hours=2, minutes=3)) == 7380
    assert importer.to_seconds("0:36:50") == 2210
    assert importer.to_seconds("4:30") == 270
    assert importer.to_seconds(0.5) == 43200
    assert importer.to_seconds("abc") is None


def test_number_formats():
    assert importer.to_number("370,00 ₽") == D("370.00")
    assert importer.to_number("8,00%") == D("8.00")
    assert importer.to_number(0.08, percent_format=True) == D("8.00")
    assert importer.to_number("") is None


def test_split_model():
    assert importer.split_model("Блузка 70937") == ("70937", "Блузка")
    assert importer.split_model("226 Брюки") == ("226", "Брюки")
    assert importer.split_model("Костюм") == ("", "Костюм")


@pytest.mark.parametrize("payload", [b"not an excel file", b""])
def test_broken_file_gives_friendly_error(payload):
    with pytest.raises(importer.ImportFailure, match="Excel"):
        importer.parse_workbook(io.BytesIO(payload))


def test_file_without_operation_table():
    wb = Workbook()
    wb.active["A1"] = "пусто"
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    with pytest.raises(importer.ImportFailure, match="Не найдена таблица"):
        importer.parse_workbook(buf)


def test_operation_without_time_is_skipped_with_warning():
    ops = list(SHEET_OPS)
    ops[1] = (0, 10, "1.80")
    parsed = importer.parse_workbook(build_sheet(ops))
    assert len(parsed.ops) == 21 and any("не указано время" in w for w in parsed.warnings)


def test_save_techcard_create_and_replace(db):
    parsed = importer.parse_workbook(build_sheet())
    t = importer.save_techcard(parsed, "70937", "Блузка")
    assert t.operations.count() == 22 and t.operations.get(seq=3).sample_time_sec == 2210
    with pytest.raises(importer.ImportFailure, match="уже есть"):
        importer.save_techcard(parsed, "70937", "Блузка")
    again = importer.save_techcard(parsed, "70937", "Блузка 2", replace=True)
    assert again.pk == t.pk and again.name == "Блузка 2" and again.operations.count() == 22


def test_json_roundtrip():
    parsed = importer.parse_workbook(build_sheet())
    back = importer.ParsedSheet.from_json(parsed.to_json())
    assert back.ops == parsed.ops and back.params == parsed.params


# ---- экраны

@pytest.fixture
def admin_client(client, users):
    client.force_login(users["admin"])
    return client


def upload(client, buf, name="t.xlsx"):
    return client.post(reverse("import_upload"), {"file": SimpleUploadedFile(name, buf.getvalue())})


def test_import_pages_admin_only(client, users):
    for key in ("chief", "master", "seamstress"):
        client.force_login(users[key])
        assert client.get(reverse("import_upload")).status_code == 403


def test_import_flow_upload_preview_save(admin_client):
    resp = upload(admin_client, build_sheet())
    assert resp.status_code == 302 and resp.url == reverse("import_preview")
    page = admin_client.get(reverse("import_preview"))
    html = page.content.decode()
    assert "Расценки приложения совпали с таблицей" in html and "Операция 22" in html
    resp = admin_client.post(reverse("import_preview"), {"code": "70937", "name": "Блузка"})
    assert resp.status_code == 302
    assert ProductTemplate.objects.get(code="70937").operations.count() == 22
    assert admin_client.get(reverse("import_preview")).status_code == 302   # предпросмотр очищен


def test_import_rejects_wrong_extension_and_garbage(admin_client):
    resp = admin_client.post(reverse("import_upload"), {"file": SimpleUploadedFile("t.csv", b"a,b")})
    assert "xlsx" in resp.content.decode()
    resp = upload(admin_client, io.BytesIO(b"garbage"))
    assert resp.status_code == 200 and "Не удалось открыть" in resp.content.decode()


def test_import_existing_code_requires_replace(admin_client):
    upload(admin_client, build_sheet())
    admin_client.post(reverse("import_preview"), {"code": "70937", "name": "Блузка"})
    upload(admin_client, build_sheet())
    resp = admin_client.post(reverse("import_preview"), {"code": "70937", "name": "Блузка"})
    assert resp.status_code == 200 and "уже есть" in resp.content.decode()
    resp = admin_client.post(reverse("import_preview"), {"code": "70937", "name": "Блузка", "replace": "1"})
    assert resp.status_code == 302


def test_fractional_sample_quantity_is_rejected():
    with pytest.raises(importer.ImportFailure, match="целым"):
        importer.parse_workbook(build_sheet(ops=[(270, 1.5, "1.80")]))
