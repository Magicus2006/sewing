"""Таблица расценок: «Блузка 70934» с ценой за каждую операцию и итогом сверху.

Таблица строится двумя способами:
  - по изделию в заказе: берутся расценки, которые уже посчитаны и сохранены (`ItemOperation.rate`);
  - по техкарте: расценки считаются заново по введённым параметрам (цена заказчика, налог, раскрой, процент цеха).
"""
from dataclasses import dataclass, field
from decimal import Decimal
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from .calc import OpInput, calculate

XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
RATE_FORMAT = '#,##0.00 "₽"'
HEADER = "Цена за операцию (время)"


@dataclass
class SheetRow:
    seq: int
    name: str
    rate: Decimal


@dataclass
class RateSheet:
    title: str
    rows: list = field(default_factory=list)

    @property
    def total(self):
        return sum((r.rate for r in self.rows), Decimal("0"))


def sheet_title(name, code=""):
    return f"{name} {code}".strip()


def sheet_for_item(item):
    """Таблица по изделию заказа: расценки как в заказе и в журнале выработки."""
    code = item.template.code if item.template_id else ""
    rows = [SheetRow(op.seq, op.name, op.rate) for op in item.operations.order_by("seq")]
    return RateSheet(sheet_title(item.name, code), rows)


def sheet_for_template(template, customer_price, tax_pct, cutting_cost, shop_pct):
    """Таблица по техкарте. Бросает CalcError, если параметры не позволяют посчитать расценки."""
    ops = list(template.operations.order_by("seq"))
    calc = calculate(
        customer_price, tax_pct, cutting_cost, shop_pct,
        [OpInput(o.sample_time_sec, o.sample_qty, o.mode, o.fixed_rate, o.name) for o in ops],
    )
    rows = [SheetRow(op.seq, op.name, res.rate) for op, res in zip(ops, calc.ops)]
    return RateSheet(sheet_title(template.name, template.code), rows)


def to_xlsx(sheet):
    """Excel-файл в том же виде, что и исходная таблица. Суммы записываются числами."""
    wb = Workbook()
    ws = wb.active
    ws.title = (sheet.title or "Расценки")[:31]
    thin = Side(style="thin", color="999999")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    ws["A1"], ws["B1"], ws["C1"] = "№", sheet.title, HEADER
    for cell in ws[1]:
        cell.font = Font(bold=True)
        cell.alignment = Alignment(wrap_text=True, vertical="center", horizontal="center" if cell.column != 2 else "left")
        cell.border = border
    ws.row_dimensions[1].height = 48

    ws["B2"], ws["C2"] = "Итого", float(sheet.total)
    for cell in ws[2]:
        cell.font = Font(bold=True)
        cell.fill = PatternFill("solid", fgColor="EEEEEE")
        cell.border = border
    ws["C2"].number_format = RATE_FORMAT

    for r, row in enumerate(sheet.rows, start=3):
        ws.cell(r, 1, row.seq).alignment = Alignment(horizontal="right", vertical="top")
        ws.cell(r, 2, row.name).alignment = Alignment(wrap_text=True, vertical="top")
        rate = ws.cell(r, 3, float(row.rate))
        rate.number_format = RATE_FORMAT
        rate.alignment = Alignment(vertical="top")
        for c in range(1, 4):
            ws.cell(r, c).border = border

    width = max([len(r.name) for r in sheet.rows] + [len(sheet.title), 12])
    for col, w in (("A", 5), ("B", min(width + 2, 60)), ("C", 18)):
        ws.column_dimensions[col].width = w
    ws.freeze_panes = "A3"
    ws.page_setup.fitToWidth = 1
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToHeight = 0

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()
