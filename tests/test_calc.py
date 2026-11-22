from decimal import Decimal

import pytest

from production.calc import CalcError, OpInput, calculate, load_seconds

D = Decimal


def blouse_ops():
    # Контрольный пример из ТЗ: 270 сек на 10 шт. = 27 сек, 2210 сек на 13 шт. = 170 сек,
    # остальные операции в сумме дают 2976 сек; всего 3173 сек (52:53).
    return [
        OpInput(270, 10),
        OpInput(2210, 13),
        OpInput(2976, 1),
    ]


def test_blouse_example_from_spec():
    calc = calculate(D("370"), D("8"), D("15"), D("65"), blouse_ops())
    assert calc.unit_price == D("325.40")
    assert calc.shop_fund == D("211.51")
    assert calc.item_time_sec == D("3173")
    assert calc.price_per_sec.quantize(D("0.00001")) == D("0.06666")
    assert calc.ops[0].time_per_unit == D("27")
    assert calc.ops[0].rate == D("1.80")
    assert calc.ops[1].time_per_unit == D("170")
    assert calc.ops[1].rate == D("11.33")


def test_rates_sum_matches_fund_within_rounding():
    calc = calculate(D("370"), D("8"), D("15"), D("65"), blouse_ops())
    assert abs(calc.rounding_remainder) <= D("0.02")


def test_fixed_rate_is_subtracted_from_fund():
    ops = blouse_ops() + [OpInput(60, 1, mode="fixed", fixed_rate=D("5.00"))]
    calc = calculate(D("370"), D("8"), D("15"), D("65"), ops)
    assert calc.fixed_sum == D("5.00")
    assert calc.ops[3].rate == D("5.00")
    # остальные операции делят 211.51 - 5.00, сумма расценок по-прежнему равна фонду
    assert abs(calc.rounding_remainder) <= D("0.02")
    assert calc.ops[0].rate < D("1.80")


def test_fixed_not_less_than_fund_is_rejected():
    ops = blouse_ops() + [OpInput(60, 1, mode="fixed", fixed_rate=D("300"))]
    with pytest.raises(CalcError, match="Фикс-расценки"):
        calculate(D("370"), D("8"), D("15"), D("65"), ops)


def test_quantity_does_not_affect_rates():
    a = calculate(D("370"), D("8"), D("15"), D("65"), blouse_ops())
    b = calculate(D("370"), D("8"), D("15"), D("65"), blouse_ops())
    assert [o.rate for o in a.ops] == [o.rate for o in b.ops]


def test_load_seconds_uses_quantity():
    assert load_seconds(D("3173"), 100) == D("317300")


@pytest.mark.parametrize(
    "kwargs",
    [
        dict(customer_price=D("10"), tax_pct=D("8"), cutting_cost=D("15"), shop_pct=D("65")),  # цена после раскроя <= 0
        dict(customer_price=D("370"), tax_pct=D("100"), cutting_cost=D("0"), shop_pct=D("65")),
        dict(customer_price=D("370"), tax_pct=D("8"), cutting_cost=D("15"), shop_pct=D("0")),
        dict(customer_price=D("370"), tax_pct=D("8"), cutting_cost=D("15"), shop_pct=D("101")),
    ],
)
def test_invalid_parameters(kwargs):
    with pytest.raises(CalcError):
        calculate(ops=blouse_ops(), **kwargs)


def test_invalid_operations():
    with pytest.raises(CalcError, match="число штук"):
        calculate(D("370"), D("8"), D("15"), D("65"), [OpInput(10, 0)])
    with pytest.raises(CalcError, match="время замера"):
        calculate(D("370"), D("8"), D("15"), D("65"), [OpInput(0, 1)])
    with pytest.raises(CalcError, match="фикс-расценки"):
        calculate(D("370"), D("8"), D("15"), D("65"), [OpInput(10, 1, mode="fixed")])


# Реальная таблица «70937 Блузка»: замер (сек), штук в замере, расценка из таблицы.
SHEET_OPS = [
    (270, 10, "1.80"), (270, 10, "1.80"), (2210, 13, "11.33"), (2462, 13, "12.60"), (4200, 12, "23.33"),
    (925, 12, "5.13"), (660, 12, "3.67"), (900, 12, "5.00"), (2100, 12, "11.67"), (2400, 12, "13.33"),
    (217, 12, "1.20"), (229, 12, "1.27"), (1975, 13, "10.13"), (160, 12, "0.87"), (340, 12, "1.87"),
    (7380, 12, "41.00"), (3780, 12, "21.00"), (1353, 12, "7.53"), (1404, 12, "7.80"), (150, 1, "10.00"),
    (2266, 10, "15.13"), (730, 12, "4.07"),
]


def test_full_sheet_70937_matches_spreadsheet_rates():
    ops = [OpInput(t, q) for t, q, _ in SHEET_OPS]
    calc = calculate(D("370"), D("8"), D("15"), D("65"), ops)
    assert calc.item_time_sec == D("3173")                                   # 0:52:53
    assert calc.price_per_sec.quantize(D("0.00001")) == D("0.06666")        # 6,6659 коп. за секунду
    assert [str(o.rate) for o in calc.ops] == [r for _, _, r in SHEET_OPS]
    assert abs(calc.rounding_remainder) <= D("0.02")                         # в таблице 211,51 ₽, разница от округления
