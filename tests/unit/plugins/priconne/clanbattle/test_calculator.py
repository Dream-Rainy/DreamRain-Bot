from textwrap import dedent

import pytest


@pytest.mark.parametrize(
    ("hp", "damage", "remaining", "expected"),
    [(7_000_000, 7_000_000, 30, 50), (4_000_000, 7_000_000, 0, 59), (3_000_000, 9_000_000, 30, 90)],
)
def test_refund_seconds_uses_the_battle_formula(app, hp, damage, remaining, expected):
    from src.plugins.priconne.clanbattle.calculator import refund_seconds

    result = refund_seconds(hp, damage, remaining)

    assert result == expected


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        ("70744w 61s", """
            boss血量=70744w
            对boss伤害=70744w余61s
            使用了29s，返还81s
            需返还30s以一穿二，当前已足够
            垫入195156107伤害可满补

            boss血量=70744w
            期望返还时间=61s
            刀数 / 所需伤害
            1刀 \t 1273392255
            2刀 \t 454782890
            3刀 \t 276824360
        """),
        ("70744w 45769w 61s", """
            boss血量=70744w
            对boss伤害=45769w | 70744w余61s
            若[457690000]先出，[707440000+61s]后出，补偿90s
            若[707440000+61s]直出，不出[457690000]，补偿81s

            boss血量=70744w
            对boss伤害=45769w
            期望返还时间=61s
            若457690000后出，需先垫入453167829伤害
            若457690000先出，需再接上449550090伤害
        """),
    ],
)
def test_calculator_replies_with_the_requested_high_hp_examples(app, arguments, expected):
    from src.plugins.priconne.clanbattle.calculator import calculate

    result = calculate(arguments)

    assert result == dedent(expected).strip()


def test_calculator_contrasts_both_attack_orders_at_the_full_refund_boundary(app):
    from src.plugins.priconne.clanbattle.calculator import calculate

    result = calculate("1000-300 500万 600W")

    assert "boss血量=700w" in result
    assert "若[5000000]先出，[6000000]后出，补偿80s" in result
    assert "若[6000000]先出，[5000000]后出，补偿90s" in result


@pytest.mark.parametrize("boss_hp", ["1000w-300w", "(1000W-300万)", "1000-300w"])
def test_calculator_should_accept_damage_units_in_arithmetic(app, boss_hp):
    from src.plugins.priconne.clanbattle.calculator import calculate

    result = calculate(f"{boss_hp} 700w")

    assert result.splitlines() == [
        "boss血量=700w",
        "对boss伤害=700w",
        "补偿20s",
        "垫入5366668伤害可满补",
    ]


@pytest.mark.parametrize(("arguments", "error"), [
    ("700 91s", "剩余秒数应为 1 到 90"),
    ("700 1/0s", "除数不能为 0"),
])
def test_calculator_reports_invalid_arguments(app, arguments, error):
    from src.plugins.priconne.clanbattle.calculator import calculate

    result = calculate(arguments)

    assert error in result
