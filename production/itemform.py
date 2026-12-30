"""Разбор и проверка формы «Новое изделие»: основные параметры и техкарта изделия."""
import json
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from .calc import CENT, MODE_FIXED, MODE_TIME
from .models import ProductTemplate
from .numbering import NUMBER_RE, next_number, number_taken

DEFAULTS = {"tax_pct": "8", "cutting_cost": "15", "shop_pct": "60", "qty": "1"}
TAB_OF_FIELD = {"operations": "techcard"}  # остальные поля на вкладке «Основные параметры»


def _dec(raw, label, errors, key, minimum=None, allow_zero=True):
    text = str(raw if raw is not None else "").strip().replace(",", ".").replace(" ", "").replace("\xa0", "")
    try:
        value = Decimal(text)
    except InvalidOperation:
        errors[key] = f"«{label}»: введите число."
        return None
    if not value.is_finite() or value.adjusted() > 18:
        errors[key] = f"«{label}»: проверьте величину числа."
        return None
    if value < 0 or (value == 0 and not allow_zero):
        errors[key] = f"«{label}»: должно быть больше нуля." if not allow_zero else f"«{label}»: не может быть отрицательным."
        return None
    return value


def parse_operations(raw, errors):
    """Разбирает JSON со строками техкарты. Совсем пустые строки пропускаются."""
    try:
        rows = json.loads(raw or "[]")
        if not isinstance(rows, list):
            raise ValueError
    except ValueError:
        errors["operations"] = "Не удалось прочитать операции техкарты. Обновите страницу и повторите."
        return []
    ops = []
    for n, row in enumerate(rows, start=1):
        if not isinstance(row, dict):
            errors["operations"] = f"Операция {n}: неверные данные."
            return []
        name = str(row.get("name", "")).strip()
        mode = row.get("mode", MODE_TIME)
        try:
            raw_time, raw_qty = row.get("sample_time_sec"), row.get("sample_qty")
            time = 0 if raw_time in (None, "") else int(raw_time)
            qty = 1 if raw_qty in (None, "") else int(raw_qty)   # 0 не подменяется единицей, а даёт ошибку ниже
        except (TypeError, ValueError):
            errors["operations"] = f"Операция {n}: время и количество в замере должны быть числами."
            return []
        if not name and not time and not row.get("fixed_rate"):
            continue
        if not name:
            errors["operations"] = f"Операция {n}: впишите название."
            return []
        if len(name) > 200:
            errors["operations"] = f"Операция {n}: название длиннее 200 символов."
            return []
        if mode not in (MODE_TIME, MODE_FIXED):
            errors["operations"] = f"Операция {n}: неизвестный вид расчёта."
            return []
        if time < 0 or qty < 1:
            errors["operations"] = f"Операция {n}: время не может быть отрицательным, штук в замере не меньше 1."
            return []
        fixed = None
        if mode == MODE_FIXED:
            fixed = _dec(row.get("fixed_rate"), f"Операция {n}: фикс. сумма", {}, "x")
            if fixed is None:
                errors["operations"] = f"Операция {n}: впишите фиксированную сумму числом (например 5,50)."
                return []
            fixed = fixed.quantize(CENT, rounding=ROUND_HALF_UP)
        elif time == 0:
            errors["operations"] = f"Операция {n} «{name}»: укажите время замера или выберите фиксированную сумму."
            return []
        op_id = row.get("id")
        ops.append({"id": int(op_id) if str(op_id or "").isdigit() else None, "name": name, "sample_time_sec": time,
                    "sample_qty": qty, "mode": mode, "fixed_rate": fixed})
    if not ops and "operations" not in errors:
        errors["operations"] = "Добавьте хотя бы одну операцию в техкарту изделия."
    return ops


def parse_price_qty(values, errors):
    """Цена, количество и сумма: цена × количество = сумма, при изменении суммы пересчитывается цена.

    values: строки customer_price, qty, total, edited. Если последним менялась сумма (edited == "total") или цены нет,
    цена считается как сумма / количество, иначе сумма как цена × количество. Пересчитанные цена и сумма записываются
    обратно в values, чтобы показать их в форме. Возвращает (цена или None, количество или None); ошибки попадают в errors.
    """
    qty = None
    raw_qty = values["qty"]
    if raw_qty.isdigit() and int(raw_qty) >= 1:
        qty = int(raw_qty)
    else:
        errors["qty"] = "Количество: целое число не меньше 1."

    price = _dec(values["customer_price"], "Цена за изделие", errors, "customer_price", allow_zero=False) if values["customer_price"] else None
    total = _dec(values["total"], "Сумма", errors, "total", allow_zero=False) if values["total"] else None
    if "customer_price" not in errors and "total" not in errors and qty:
        if total is not None and (values["edited"] == "total" or price is None):
            price = (total / qty).quantize(CENT, rounding=ROUND_HALF_UP)
        elif price is not None:
            price = price.quantize(CENT, rounding=ROUND_HALF_UP)
        if price is None:
            errors["customer_price"] = "Впишите цену за изделие или сумму."
        elif price <= 0:
            errors["customer_price"] = "Цена получилась нулевой: проверьте сумму и количество."
        else:
            values["customer_price"] = str(price).replace(".", ",")
            values["total"] = str((price * qty).quantize(CENT)).replace(".", ",")
    return price, qty


def parse(post, client):
    """Возвращает (cleaned, errors, values). cleaned готов для services.create_item; values нужны, чтобы заново показать форму."""
    errors = {}
    values = {k: post.get(k, "").strip() for k in ("name", "number", "customer_price", "qty", "total", "edited", "template_id",
                                                    "tax_pct", "cutting_cost", "shop_pct", "operations")}
    for key, default in DEFAULTS.items():
        if key not in post:   # поле вообще не прислано: берём значение по умолчанию; пустое поле считается ошибкой
            values[key] = default

    name = values["name"]
    if not name:
        errors["name"] = "Впишите название изделия."
    elif len(name) > 200:
        errors["name"] = "Название длиннее 200 символов."

    number = values["number"].upper().replace(" ", "")
    if not number:
        number = next_number(client)
        values["number"] = number
    elif not NUMBER_RE.match(number):
        errors["number"] = "Номер: две буквы и не меньше двух цифр, например ВК01. Буквы только русские или только латинские."
    elif number_taken(number):
        errors["number"] = f"Номер {number} уже занят другим изделием (русские и латинские буквы-двойники считаются одинаковыми)."

    price, qty = parse_price_qty(values, errors)

    tax = _dec(values["tax_pct"], "Налог", errors, "tax_pct")
    cutting = _dec(values["cutting_cost"], "Раскрой", errors, "cutting_cost")
    shop = _dec(values["shop_pct"], "Процент цеха", errors, "shop_pct", allow_zero=False)
    if tax is not None and tax >= 100:
        errors["tax_pct"] = "Налог должен быть меньше 100%."
    if shop is not None and shop > 100:
        errors["shop_pct"] = "Процент цеха не больше 100."

    ops = parse_operations(values["operations"], errors)

    template = None
    if values["template_id"].isdigit():
        template = ProductTemplate.objects.filter(pk=int(values["template_id"])).first()

    cleaned = None
    if not errors:
        cleaned = {
            "name": name, "number": number, "qty": qty, "customer_price": price, "tax_pct": tax,
            "cutting_cost": cutting, "shop_pct": shop, "operations": ops, "template": template,
        }
    return cleaned, errors, values


def first_error_tab(errors):
    """Вкладка, на которой нужно показать форму после ошибки: сначала основные параметры."""
    if any(k not in TAB_OF_FIELD for k in errors):
        return "params"
    return "techcard"
