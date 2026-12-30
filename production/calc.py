"""Расчёт расценок. Чистые функции без обращений к базе данных.

Правила (см. ТЗ, раздел «Формулы расчёта»):

    unit_price    = customer_price * (1 - tax_pct / 100) - cutting_cost
    shop_fund     = unit_price * shop_pct / 100
    op_time       = round(sample_time_sec / sample_qty)   # до целых секунд, как в вашей таблице
    fixed_sum     = сумма фикс-расценок
    price_per_sec = (shop_fund - fixed_sum) / сумма op_time операций «по времени»
    rate          = fixed_rate, либо round(op_time * price_per_sec, 2)

Фикс-расценка вычитается из фонда цеха до расчёта цены секунды, поэтому сумма
всех расценок остаётся равной фонду цеха (с точностью до округления).
"""
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

CENT = Decimal("0.01")
MODE_TIME = "time"
MODE_FIXED = "fixed"


class CalcError(ValueError):
    """Ошибка входных данных расчёта. Текст готов для показа пользователю."""


def money(value):
    return Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class OpInput:
    sample_time_sec: int
    sample_qty: int
    mode: str = MODE_TIME
    fixed_rate: Decimal | None = None
    name: str = ""


@dataclass
class OpResult:
    time_per_unit: Decimal
    rate: Decimal


@dataclass
class Calculation:
    unit_price: Decimal
    shop_fund: Decimal
    fixed_sum: Decimal
    price_per_sec: Decimal
    item_time_sec: Decimal
    ops: list[OpResult] = field(default_factory=list)

    @property
    def rates_total(self):
        return sum((op.rate for op in self.ops), Decimal("0"))

    @property
    def rounding_remainder(self):
        """Разница между фондом цеха и суммой расценок: влияние округления."""
        return self.shop_fund - self.rates_total


def _unit_price(customer_price, tax_pct, cutting_cost):
    # Сохраняем правило исходной таблицы: округлять сумму после вычета налога и раскроя.
    return money(customer_price * (1 - tax_pct / 100) - cutting_cost)


def calculate(customer_price, tax_pct, cutting_cost, shop_pct, ops):
    customer_price = Decimal(customer_price)
    tax_pct = Decimal(tax_pct)
    cutting_cost = Decimal(cutting_cost)
    shop_pct = Decimal(shop_pct)

    if not all(v.is_finite() for v in (customer_price, tax_pct, cutting_cost, shop_pct)):
        raise CalcError("Проверьте числовые параметры.")
    if customer_price < 0 or cutting_cost < 0:
        raise CalcError("Цена заказчика и цена раскроя не могут быть отрицательными.")
    if not (Decimal(0) <= tax_pct < Decimal(100)):
        raise CalcError("Налог должен быть от 0 до 100 процентов.")
    if not (Decimal(0) < shop_pct <= Decimal(100)):
        raise CalcError("Процент цеха должен быть больше 0 и не больше 100.")

    unit_price = _unit_price(customer_price, tax_pct, cutting_cost)
    if unit_price <= 0:
        raise CalcError("Цена единицы после налога и раскроя должна быть больше нуля.")
    shop_fund = money(unit_price * shop_pct / 100)

    times = []
    for i, op in enumerate(ops, start=1):
        if op.sample_qty <= 0:
            raise CalcError(f"Операция {i}: число штук в замере должно быть больше нуля.")
        if op.sample_time_sec < 0:
            raise CalcError(f"Операция {i}: время замера не может быть отрицательным.")
        if op.mode == MODE_FIXED:
            if op.fixed_rate is None or Decimal(op.fixed_rate) < 0:
                raise CalcError(f"Операция {i}: для фикс-расценки укажите сумму.")
        elif op.mode == MODE_TIME:
            if op.sample_time_sec == 0:
                raise CalcError(f"Операция {i}: для расчёта по времени нужно время замера.")
        else:
            raise CalcError(f"Операция {i}: неизвестный режим расчёта «{op.mode}».")
        # время на единицу округляется до целых секунд: так считает исходная таблица (сумма 52:53 = 3173 сек)
        times.append((Decimal(op.sample_time_sec) / Decimal(op.sample_qty)).quantize(Decimal(1), rounding=ROUND_HALF_UP))

    fixed_sum = sum(
        (money(op.fixed_rate) for op in ops if op.mode == MODE_FIXED), Decimal("0")
    )
    time_total = sum((t for t, op in zip(times, ops) if op.mode == MODE_TIME), Decimal("0"))

    if time_total > 0:
        pool = shop_fund - fixed_sum
        if pool <= 0:
            raise CalcError(
                f"Фикс-расценки ({fixed_sum} ₽) не меньше фонда цеха ({shop_fund} ₽). "
                "Уменьшите фиксы или повысьте процент цеха."
            )
        price_per_sec = pool / time_total
    else:
        price_per_sec = Decimal("0")

    results = []
    for t, op in zip(times, ops):
        rate = money(op.fixed_rate) if op.mode == MODE_FIXED else money(t * price_per_sec)
        results.append(OpResult(time_per_unit=t, rate=rate))

    return Calculation(
        unit_price=unit_price,
        shop_fund=shop_fund,
        fixed_sum=fixed_sum,
        price_per_sec=price_per_sec,
        item_time_sec=sum(times, Decimal("0")),
        ops=results,
    )


def load_seconds(item_time_sec, qty):
    """Загрузка цеха по изделию в секундах: время изделия на количество."""
    return Decimal(item_time_sec) * Decimal(qty)


SHOP_PCTS = (50, 55, 60, 65, 70)  # проценты цеха, которые можно выбрать в калькуляторе


@dataclass
class Estimate:
    """Прикидка: сколько денег пойдёт в цех с одной единицы."""
    customer_price: Decimal
    tax: Decimal          # налог с единицы
    after_tax: Decimal
    cutting_cost: Decimal
    unit_price: Decimal   # после налога и раскроя
    shop_pct: Decimal
    shop_fund: Decimal    # в цех с единицы
    company_part: Decimal  # остаток, который в цех не идёт


def estimate(customer_price, tax_pct, cutting_cost, shop_pct):
    """Цена единицы минус налог, минус раскрой; из остатка shop_pct процентов идёт в цех."""
    customer_price = Decimal(customer_price)
    tax_pct = Decimal(tax_pct)
    cutting_cost = Decimal(cutting_cost)
    shop_pct = Decimal(shop_pct)
    if not all(v.is_finite() for v in (customer_price, tax_pct, cutting_cost, shop_pct)):
        raise CalcError("Проверьте числовые параметры.")
    if customer_price <= 0:
        raise CalcError("Цена единицы должна быть больше нуля.")
    if cutting_cost < 0:
        raise CalcError("Цена раскроя не может быть отрицательной.")
    if not (Decimal(0) <= tax_pct < Decimal(100)):
        raise CalcError("Налог должен быть от 0 до 100 процентов.")
    if not (Decimal(0) < shop_pct <= Decimal(100)):
        raise CalcError("Процент цеха должен быть больше 0 и не больше 100.")
    unit_price = _unit_price(customer_price, tax_pct, cutting_cost)
    if unit_price <= 0:
        raise CalcError("После налога и раскроя ничего не остаётся: цена единицы слишком мала.")
    after_tax = unit_price + money(cutting_cost)
    tax = money(customer_price) - after_tax
    shop_fund = money(unit_price * shop_pct / 100)
    return Estimate(money(customer_price), tax, after_tax, money(cutting_cost), unit_price,
                    shop_pct, shop_fund, unit_price - shop_fund)
