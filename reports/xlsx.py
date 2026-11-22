from io import BytesIO

from django.http import HttpResponse
from django.utils.text import slugify
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font
from openpyxl.utils import get_column_letter

XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MONEY = "#,##0.00"


def workbook_response(filename, title, headers, rows, totals=None, money_columns=(), subtitle=None):
    """Excel-файл: заголовок, шапка, строки и итоговая строка. Суммы пишутся числами, а не текстом."""
    wb = Workbook()
    ws = wb.active
    ws.title = title[:31]
    ws.append([title])
    ws["A1"].font = Font(bold=True, size=14)
    ws.append([subtitle or ""])
    ws.append([])
    ws.append(headers)
    header_row = ws.max_row
    for cell in ws[header_row]:
        cell.font = Font(bold=True)
        cell.alignment = Alignment(wrap_text=True, vertical="top")
    for row in rows:
        ws.append(list(row))
    if totals is not None:
        ws.append(list(totals))
        for cell in ws[ws.max_row]:
            cell.font = Font(bold=True)
    for col in money_columns:
        for r in range(header_row + 1, ws.max_row + 1):
            ws.cell(r, col + 1).number_format = MONEY
    for idx, header in enumerate(headers, start=1):
        width = max([len(str(header))] + [len(str(r[idx - 1])) for r in rows if idx - 1 < len(r)] + [8])
        ws.column_dimensions[get_column_letter(idx)].width = min(width + 2, 60)
    ws.freeze_panes = ws.cell(header_row + 1, 1)
    buf = BytesIO()
    wb.save(buf)
    response = HttpResponse(buf.getvalue(), content_type=XLSX_TYPE)
    safe = slugify(filename, allow_unicode=False) or "report"
    response["Content-Disposition"] = f'attachment; filename="{safe}.xlsx"'
    return response
