"""Импорт техкарты из таблицы Excel (.xlsx) вида «70937 Блузка».

Ожидаемая структура листа:
  сверху параметры: «Название модели», «Цена заказчика», «Налог %», «Цена раскроя», «Процент для цеха», «Количество…»
  таблица операций с заголовками: «№», «Операция», «Ед.», «Время», «Расчет по времени»,
  «Цена за операцию (время)», «Цена за операцию (фикс)».
Расценки из таблицы используются только для сверки с расчётом приложения.
"""
import datetime
import json
import re
from dataclasses import asdict, dataclass, field
from decimal import Decimal, InvalidOperation

from openpyxl import load_workbook

from .calc import MODE_FIXED, MODE_TIME, CalcError, OpInput, calculate

PARAM_LABELS = {
    "название модели": "model",
    "цена заказчика": "customer_price",
    "налог": "tax_pct",
    "цена раскроя": "cutting_cost",
    "процент для цеха": "shop_pct",
    "количество": "qty",
}


class ImportFailure(ValueError):
    """Файл не удалось разобрать. Текст готов для показа пользователю."""


@dataclass
class ParsedOp:
    seq: int
    name: str
    sample_time_sec: int
    sample_qty: int
    mode: str = MODE_TIME
    fixed_rate: str | None = None
    sheet_rate: str | None = None  # расценка из таблицы, для сверки


@dataclass
class ParsedSheet:
    sheet_name: str
    model_name: str = ""
    code: str = ""
    name: str = ""
    params: dict = field(default_factory=dict)
    ops: list = field(default_factory=list)
    warnings: list = field(default_factory=list)

    def to_json(self):
        return json.dumps(asdict(self), ensure_ascii=False)

    @classmethod
    def from_json(cls, raw):
        data = json.loads(raw)
        data["ops"] = [ParsedOp(**o) for o in data["ops"]]
        return cls(**data)


def _norm(value):
    return re.sub(r"\s+", " ", str(value if value is not None else "")).strip().lower()


def to_number(value, percent_format=False):
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float, Decimal)):
        number = Decimal(str(value))
        return number * 100 if percent_format and abs(number) <= 1 else number
    text = re.sub(r"[^\d,.\-]", "", str(value).replace("\xa0", ""))
    if not text or text in ("-", ".", ","):
        return None
    try:
        number = Decimal(text.replace(",", "."))
    except InvalidOperation:
        return None
    return number


def to_seconds(value):
    """Время ячейки в секундах: время Excel, длительность, число-доля суток или строка «ч:мм:сс»."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime.datetime):
        value = value.time()
    if isinstance(value, datetime.time):
        return value.hour * 3600 + value.minute * 60 + value.second
    if isinstance(value, datetime.timedelta):
        return int(round(value.total_seconds()))
    if isinstance(value, (int, float)):
        return int(round(value * 86400)) if 0 < value < 1 else int(round(value))
    parts = str(value).strip().split(":")
    try:
        nums = [int(float(p.replace(",", "."))) for p in parts]
    except ValueError:
        return None
    if len(nums) == 3:
        return nums[0] * 3600 + nums[1] * 60 + nums[2]
    if len(nums) == 2:
        return nums[0] * 60 + nums[1]
    return None


def split_model(text):
    """«Блузка 70937» -> ('70937', 'Блузка'): кодом считается слово с цифрами."""
    tokens = (text or "").split()
    code = next((t for t in tokens if re.search(r"\d", t)), "")
    name = " ".join(t for t in tokens if t != code).strip()
    return code, name or (text or "").strip()


def _find_header(ws):
    for row in ws.iter_rows():
        cells = {c.column: _norm(c.value) for c in row if c.value is not None}
        if "№" in cells.values() and any(v == "операция" for v in cells.values()):
            return row[0].row, cells
    return None, None


def _columns(cells):
    cols = {}
    for col, text in cells.items():
        if text == "операция":
            cols["name"] = col
        elif text in ("ед.", "ед"):
            cols["qty"] = col
        elif text == "время":
            cols["time"] = col
        elif text == "№":
            cols["seq"] = col
        elif "расчет" in text or "расчёт" in text:
            cols["by_time"] = col
        elif "фикс" in text:
            cols["fixed"] = col
        elif "(время)" in text:
            cols["rate"] = col
    return cols


def sheet_candidates(workbook):
    return [ws.title for ws in workbook.worksheets if _find_header(ws)[0] is not None]


def parse_workbook(file, sheet=None):
    try:
        wb = load_workbook(file, data_only=True)
    except Exception as exc:  # битый или не Excel-файл
        raise ImportFailure("Не удалось открыть файл. Загрузите таблицу в формате Excel (.xlsx).") from exc
    candidates = sheet_candidates(wb)
    if not candidates:
        raise ImportFailure(
            "Не найдена таблица операций. Нужны заголовки «№» и «Операция», а также «Ед.» и «Время»."
        )
    ws = wb[sheet] if sheet in candidates else wb[candidates[0]]
    header_row, header_cells = _find_header(ws)
    cols = _columns(header_cells)
    for required, label in (("name", "Операция"), ("qty", "Ед."), ("time", "Время")):
        if required not in cols:
            raise ImportFailure(f"В таблице нет колонки «{label}».")

    parsed = ParsedSheet(sheet_name=ws.title)
    if len(candidates) > 1:
        parsed.warnings.append(f"В файле несколько подходящих листов, взят «{ws.title}».")

    # параметры над таблицей
    for row in ws.iter_rows(min_row=1, max_row=header_row - 1):
        cells = [c for c in row if c.value not in (None, "")]
        for i, cell in enumerate(cells):
            key = next((v for k, v in PARAM_LABELS.items() if _norm(cell.value).startswith(k)), None)
            if not key or i + 1 >= len(cells) or key in parsed.params or (key == "model" and parsed.model_name):
                continue
            nxt = cells[i + 1]
            if key == "model":
                parsed.model_name = str(nxt.value).strip()
            else:
                number = to_number(nxt.value, percent_format="%" in (nxt.number_format or "") or "%" in str(nxt.value))
                if number is not None:
                    parsed.params[key] = str(number)
    if not parsed.model_name:
        parsed.model_name = ws.title
    parsed.code, parsed.name = split_model(parsed.model_name)

    # операции
    for row in ws.iter_rows(min_row=header_row + 1):
        by_col = {c.column: c for c in row}

        def val(key):
            cell = by_col.get(cols.get(key))
            return cell.value if cell is not None else None

        seq = to_number(val("seq"))
        name = str(val("name") or "").strip()
        if seq is None or seq != seq.to_integral_value() or not name:
            continue  # строка итогов, пустая строка или примечание
        qty = to_number(val("qty"))
        seconds = to_seconds(val("time"))
        fixed = to_number(val("fixed")) if "fixed" in cols else None
        by_time = _norm(val("by_time")) if "by_time" in cols else "да"
        mode = MODE_FIXED if (by_time != "да" and fixed and fixed > 0) else MODE_TIME
        if qty is not None and qty != qty.to_integral_value():
            raise ImportFailure(f"Операция {int(seq)} «{name}»: число штук в замере должно быть целым.")
        if qty is None or qty <= 0:
            if mode == MODE_TIME:
                parsed.warnings.append(f"Операция {int(seq)} «{name}» пропущена: не указано число штук в замере.")
                continue
            qty = Decimal(1)
        if mode == MODE_TIME and not seconds:
            parsed.warnings.append(f"Операция {int(seq)} «{name}» пропущена: не указано время замера.")
            continue
        rate = to_number(val("rate")) if "rate" in cols else None
        parsed.ops.append(
            ParsedOp(
                seq=int(seq), name=name, sample_time_sec=int(seconds or 0), sample_qty=int(qty), mode=mode,
                fixed_rate=str(fixed) if mode == MODE_FIXED else None,
                sheet_rate=str(rate) if rate is not None else None,
            )
        )
    if not parsed.ops:
        raise ImportFailure("В таблице не найдено ни одной операции с временем замера.")
    if len({o.seq for o in parsed.ops}) != len(parsed.ops):
        raise ImportFailure("В таблице повторяются номера операций.")
    return parsed


def compare_with_sheet(parsed):
    """Считает расценки приложением по параметрам таблицы и сверяет с расценками таблицы.

    Возвращает (список строк для показа, общий вывод). Строка: операция, расценка приложения, расценка таблицы, совпало ли.
    """
    p = parsed.params
    needed = ("customer_price", "tax_pct", "cutting_cost", "shop_pct")
    if not all(k in p for k in needed):
        return None
    try:
        calc = calculate(
            Decimal(p["customer_price"]), Decimal(p["tax_pct"]), Decimal(p["cutting_cost"]), Decimal(p["shop_pct"]),
            [
                OpInput(o.sample_time_sec, o.sample_qty, o.mode, Decimal(o.fixed_rate) if o.fixed_rate else None, o.name)
                for o in parsed.ops
            ],
        )
    except CalcError as exc:
        return {"error": str(exc), "rows": []}
    rows, mismatches = [], 0
    for op, res in zip(parsed.ops, calc.ops):
        sheet = Decimal(op.sheet_rate) if op.sheet_rate else None
        same = sheet is None or abs(sheet - res.rate) <= Decimal("0.01")
        mismatches += 0 if same else 1
        rows.append({"op": op, "rate": res.rate, "sheet": sheet, "same": same})
    return {"error": None, "rows": rows, "mismatches": mismatches, "calc": calc}


def save_techcard(parsed, code, name, replace=False):
    """Создаёт техкарту. Если код занят, операции заменяются только при replace=True."""
    from django.db import transaction

    from .models import ProductTemplate, TemplateOperation

    code, name = (code or "").strip(), (name or "").strip()
    if not code or not name:
        raise ImportFailure("Укажите код и название техкарты.")
    with transaction.atomic():
        template = ProductTemplate.objects.filter(code=code).first()
        if template and not replace:
            raise ImportFailure(f"Техкарта с кодом {code} уже есть. Отметьте «Заменить операции» или измените код.")
        if template:
            template.name = name
            template.save(update_fields=["name"])
            template.operations.all().delete()
        else:
            template = ProductTemplate.objects.create(code=code, name=name)
        TemplateOperation.objects.bulk_create(
            [
                TemplateOperation(
                    template=template, seq=o.seq, name=o.name, sample_time_sec=o.sample_time_sec,
                    sample_qty=o.sample_qty, mode=o.mode,
                    fixed_rate=Decimal(o.fixed_rate) if o.fixed_rate else None,
                )
                for o in parsed.ops
            ]
        )
    return template
