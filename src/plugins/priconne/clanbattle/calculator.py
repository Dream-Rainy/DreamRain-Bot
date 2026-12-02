"""Calculate clan battle refunds from the published time and damage rule."""

import ast
from dataclasses import dataclass
from fractions import Fraction
from math import ceil
import operator
import re


BATTLE_SECONDS = 90
VICTORY_BONUS = 20
_TARGET_MARGIN = Fraction(1, 100_000)
_AMOUNT_PATTERN = re.compile(r"[0-9.+*/()-]+")
_DAMAGE_LITERAL = re.compile(r"([0-9]+(?:\.[0-9]*)?|\.[0-9]+)[wW万]")
_TIMED_ATTACK = re.compile(r"([0-9]+)\+([0-9]+)[sS秒]")
_OPERATIONS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}
_SYNTAX_ERROR = "合刀参数只接受数字、单位、括号和四则运算。"


def refund_seconds(hp: int | float, damage: int | float, remaining: int = 0) -> int:
    """Return the refund for a killing attack with positive damage and known remaining time."""
    used = BATTLE_SECONDS - remaining
    refund = BATTLE_SECONDS + VICTORY_BONUS - used * Fraction(hp) / Fraction(damage)
    return min(BATTLE_SECONDS, ceil(refund))


def _used_time_limit(target: int) -> Fraction:
    # The raw refund must exceed target - 1 second before it is rounded up.
    # Keep the command's 0.00001-second margin when solving for integer damage.
    return BATTLE_SECONDS + VICTORY_BONUS + 1 - target - _TARGET_MARGIN


def _damage_text(damage: int) -> str:
    return f"{damage // 10_000}w" if damage % 10_000 == 0 else str(damage)


@dataclass(frozen=True)
class _Attack:
    damage: int
    remaining: int = 0

    @property
    def used(self) -> int:
        return BATTLE_SECONDS - self.remaining

    def display(self) -> str:
        damage = _damage_text(self.damage)
        return f"{damage}余{self.remaining}s" if self.remaining else damage

    def reference(self) -> str:
        return f"{self.damage}+{self.remaining}s" if self.remaining else str(self.damage)


def _evaluate(node: ast.expr, expression: str) -> Fraction:
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        return Fraction(ast.get_source_segment(expression, node))
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        value = _evaluate(node.operand, expression)
        return -value if isinstance(node.op, ast.USub) else value
    if isinstance(node, ast.BinOp) and (operation := _OPERATIONS.get(type(node.op))) is not None:
        return operation(_evaluate(node.left, expression), _evaluate(node.right, expression))
    raise ValueError(_SYNTAX_ERROR)


def _amount(expression: str) -> int:
    if not _AMOUNT_PATTERN.fullmatch(expression):
        raise ValueError(_SYNTAX_ERROR)
    return int(_evaluate(ast.parse(expression, mode="eval").body, expression))


def _damage(amount: int) -> int:
    return amount * 10_000 if amount < 10_000 else amount


def _parse_argument(text: str) -> _Attack | int:
    if len(text) > 128:
        raise ValueError("合刀参数太长，请缩短算式。")
    timed = _TIMED_ATTACK.fullmatch(text)
    if timed:
        damage, remaining = map(int, timed.groups())
        if not 1 <= remaining < BATTLE_SECONDS:
            raise ValueError("尾刀剩余秒数应为 1 到 89。")
        if damage <= 0:
            raise ValueError("伤害必须为正数。")
        return _Attack(_damage(damage), remaining)

    unit = text[-1]
    if _DAMAGE_LITERAL.search(text[:-1]):
        # A unit inside the expression belongs to its own operand, as in 1000w-300w.
        damage = _amount(_DAMAGE_LITERAL.sub(r"(\1*10000)", text))
    else:
        value = _amount(text[:-1] if unit in "wW万sS秒" else text)
        if unit in "sS秒" or (unit not in "wW万" and value <= BATTLE_SECONDS):
            if not 1 <= value <= BATTLE_SECONDS:
                raise ValueError("剩余秒数应为 1 到 90。")
            return value
        damage = value * 10_000 if unit in "wW万" else _damage(value)
    if damage <= 0:
        raise ValueError("血量和伤害必须为正数。")
    return _Attack(damage)


def _hp_line(hp: int) -> str:
    return f"boss血量={_damage_text(hp)}"


def _minimum_damage(hp: int, target: int, count: int = 1) -> int:
    # The first count - 1 attacks each do the same damage as the killing attack.
    time = _used_time_limit(target) + BATTLE_SECONDS * (count - 1)
    return ceil(max(Fraction(hp, count), BATTLE_SECONDS * hp / time))


def _padding(hp: int, attack: _Attack, target: int) -> int:
    most_hp_at_kill = _used_time_limit(target) * attack.damage / attack.used
    return ceil(hp - min(attack.damage, most_hp_at_kill))


def _damage_table(hp: int, target: int | None = None) -> str:
    lines = [_hp_line(hp)]
    if target is None:
        lines.append("刀数 / 满补所需伤害")
        count = 4
        target = BATTLE_SECONDS
    else:
        lines.extend((f"期望返还时间={target}s", "刀数 / 所需伤害"))
        count = 3
    lines.extend(f"{n}刀 \t {_minimum_damage(hp, target, n)}" for n in range(1, count + 1))
    return "\n".join(lines)


def _single_attack(hp: int, attack: _Attack) -> str:
    if attack.damage < hp:
        if attack.remaining:
            return f"参数不合法：boss血量[{hp}]高于尾刀伤害[{attack.damage}余{attack.remaining}s]"
        return _target_for_attack(hp, attack, BATTLE_SECONDS, show_target=False)

    refund = refund_seconds(hp, attack.damage, attack.remaining)
    lines = [_hp_line(hp), f"对boss伤害={attack.display()}"]
    if attack.remaining:
        lines.append(f"使用了{attack.used}s，返还{refund}s")
        required = attack.used + 1
        prefix = f"需返还{required}s以一穿二"
        if refund >= required:
            lines.append(f"{prefix}，当前已足够")
        else:
            lines.append(f"{prefix}，还需垫入{_padding(hp, attack, required)}伤害")
    else:
        lines.append(f"补偿{refund}s")
    if refund < BATTLE_SECONDS:
        lines.append(f"垫入{_padding(hp, attack, BATTLE_SECONDS)}伤害可满补")
    return "\n".join(lines)


def _target_for_attack(hp: int, attack: _Attack, target: int, *, show_target: bool = True) -> str:
    lines = [_hp_line(hp)]
    if attack.damage >= hp:
        refund = refund_seconds(hp, attack.damage, attack.remaining)
        lines.append(f"对boss伤害={attack.display()} (返还{refund}s)")
        advice = "已满足" if refund >= target else f"还需垫入{_padding(hp, attack, target)}伤害"
        lines.append(f"期望返还时间={target}s, {advice}")
    elif attack.remaining:
        return f"参数不合法：boss血量[{hp}]高于尾刀伤害[{attack.damage}余{attack.remaining}s]"
    else:
        lines.append(f"对boss伤害={attack.display()}")
        before = _padding(hp, attack, target)
        after = _minimum_damage(hp - attack.damage, target)
        if show_target:
            lines.append(f"期望返还时间={target}s")
            lines.append(f"若{attack.damage}后出，需先垫入{before}伤害")
            lines.append(f"若{attack.damage}先出，需再接上{after}伤害")
        else:
            warning = "（高于boss血量）" if after > hp else ""
            lines.append(f"若{attack.display()}先出，后出刀需{after}伤害{warning}才能满补")
            lines.append(f"若{attack.display()}后出，先出刀需{before}伤害可满补")
    return "\n".join(lines)


def _attack_orders(hp: int, first: _Attack, second: _Attack) -> str:
    if first.remaining and second.remaining:
        return "合刀只能为尾刀提供剩余时间。"
    if first.remaining:
        first, second = second, first
    lines = [_hp_line(hp), f"对boss伤害={first.display()} | {second.display()}"]
    if second.remaining and second.damage < hp:
        lines.append("参数不合法：boss血量高于尾刀伤害")
    elif first.damage >= hp and second.damage >= hp:
        lines.append("两刀均斩杀boss，无法合刀，请检查输入")
    elif first.damage + second.damage < hp:
        lines.append(f"剩余{hp - first.damage - second.damage}血")
    else:
        orders = ((first, second), (second, first))
        valid = [(early, late, refund_seconds(hp - early.damage, late.damage, late.remaining))
                 for early, late in orders if not early.remaining and early.damage < hp]
        if len(valid) == 2 and valid[0][2] == valid[1][2]:
            lines.append(f"无论哪刀先出，均补偿{valid[0][2]}s")
        else:
            for early, late, refund in valid:
                lines.append(f"若[{early.reference()}]先出，[{late.reference()}]后出，补偿{refund}s")
        for solo, skipped in orders:
            if solo.damage >= hp:
                refund = refund_seconds(hp, solo.damage, solo.remaining)
                lines.append(f"若[{solo.reference()}]直出，不出[{skipped.reference()}]，补偿{refund}s")
    return "\n".join(lines)


def calculate(arguments: str) -> str:
    """Return the replies for the supported cal command interpretations."""
    tokens = arguments.split()
    if not tokens:
        return "什么都不发，你让我算啥呢？"
    if len(tokens) > 3:
        return "参数过多，请先合并已知伤害。例如：cal 1000-750 700 85s"
    try:
        boss, *values = map(_parse_argument, tokens)
    except ZeroDivisionError:
        return "合刀参数的除数不能为 0。"
    except SyntaxError:
        return _SYNTAX_ERROR
    except ValueError as error:
        return str(error)
    if isinstance(boss, int) or boss.remaining:
        return "第一个参数请填 boss 剩余血量。"
    hp = boss.damage
    if not values:
        return _damage_table(hp)
    first = values[0]
    if len(values) == 1:
        if isinstance(first, _Attack):
            return _single_attack(hp, first)
        target = _damage_table(hp, first)
        if first == BATTLE_SECONDS:
            return target
        return f"{_single_attack(hp, _Attack(hp, first))}\n\n{target}"

    second = values[1]
    if isinstance(first, int):
        if first == BATTLE_SECONDS:
            return "尾刀剩余秒数应为 1 到 89。"
        first = _Attack(hp, first)
    if isinstance(second, _Attack):
        return _attack_orders(hp, first, second)
    target = _target_for_attack(hp, first, second)
    if second < BATTLE_SECONDS and first.damage < hp and not first.remaining:
        return f"{_attack_orders(hp, first, _Attack(hp, second))}\n\n{target}"
    return target
