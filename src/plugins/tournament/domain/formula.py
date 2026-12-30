from __future__ import annotations

import ast
import math
import operator
from collections.abc import Callable, Mapping

from .errors import RuleValidationError, ScoreValidationError

MAX_AST_NODES = 128
MAX_POWER = 16
MAX_EXPR_LENGTH = 1024
MAX_ROUND_NDIGITS = 308


def _safe_round(number: int | float, ndigits: int | float | None = None) -> float:
    value = _to_finite_float(number, "公式函数参数")
    if ndigits is None:
        return float(round(value))
    if type(ndigits) is not int:
        raise ScoreValidationError("round 的小数位数参数必须是整数")
    if abs(ndigits) > MAX_ROUND_NDIGITS:
        raise ScoreValidationError(f"round 的小数位数绝对值不能超过 {MAX_ROUND_NDIGITS}")
    return float(round(value, ndigits))


ALLOWED_FUNCS: dict[str, Callable[..., int | float]] = {
    "min": min,
    "max": max,
    "abs": abs,
    "round": _safe_round,
    "floor": math.floor,
    "ceil": math.ceil,
}

_BIN_OPS: dict[type[ast.operator], Callable[[float, float], float]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY_OPS: dict[type[ast.unaryop], Callable[[object], object]] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
    ast.Not: operator.not_,
}
_BOOL_OPS: dict[type[ast.boolop], Callable[[bool, bool], bool]] = {
    ast.And: operator.and_,
    ast.Or: operator.or_,
}
_COMPARE_OPS: dict[type[ast.cmpop], Callable[[object, object], bool]] = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
}


def _constant_number(node: ast.AST) -> float | None:
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        try:
            return float(node.value)
        except OverflowError:
            return float("inf")
    if (
        isinstance(node, ast.UnaryOp)
        and isinstance(node.op, (ast.UAdd, ast.USub))
        and isinstance(node.operand, ast.Constant)
        and type(node.operand.value) in (int, float)
    ):
        try:
            value = float(node.operand.value)
        except OverflowError:
            value = float("inf")
        return -value if isinstance(node.op, ast.USub) else value
    return None


def _validate_node(
    node: ast.AST,
    allowed_vars: set[str],
    *,
    allow_non_finite_literals: bool = False,
) -> None:
    if isinstance(node, ast.Expression):
        _validate_node(
            node.body,
            allowed_vars,
            allow_non_finite_literals=allow_non_finite_literals,
        )
        return
    if isinstance(node, ast.Constant):
        if type(node.value) not in (int, float, bool):
            raise RuleValidationError(f"公式包含不支持的常量类型: {type(node.value).__name__}")
        if type(node.value) in (int, float) and not allow_non_finite_literals:
            try:
                as_float = float(node.value)
            except OverflowError as exc:
                raise RuleValidationError("公式常量超出有限浮点数值范围") from exc
            if not math.isfinite(as_float):
                raise RuleValidationError("公式常量不能是 NaN 或无穷大")
        return
    if isinstance(node, ast.Name):
        if node.id not in allowed_vars:
            raise RuleValidationError(f"公式引用了未声明的变量: {node.id}")
        return
    if isinstance(node, ast.BinOp):
        if type(node.op) not in _BIN_OPS:
            raise RuleValidationError(f"公式包含不支持的运算符: {type(node.op).__name__}")
        if isinstance(node.op, ast.Pow):
            exponent = _constant_number(node.right)
            if exponent is not None and abs(exponent) > MAX_POWER:
                raise RuleValidationError(f"公式幂指数绝对值不能超过 {MAX_POWER}")
        _validate_node(
            node.left,
            allowed_vars,
            allow_non_finite_literals=allow_non_finite_literals,
        )
        _validate_node(
            node.right,
            allowed_vars,
            allow_non_finite_literals=allow_non_finite_literals,
        )
        return
    if isinstance(node, ast.UnaryOp):
        if type(node.op) not in _UNARY_OPS:
            raise RuleValidationError(f"公式包含不支持的一元运算符: {type(node.op).__name__}")
        _validate_node(
            node.operand,
            allowed_vars,
            allow_non_finite_literals=allow_non_finite_literals,
        )
        return
    if isinstance(node, ast.BoolOp):
        if type(node.op) not in _BOOL_OPS:
            raise RuleValidationError(f"公式包含不支持的布尔运算符: {type(node.op).__name__}")
        for value in node.values:
            _validate_node(
                value,
                allowed_vars,
                allow_non_finite_literals=allow_non_finite_literals,
            )
        return
    if isinstance(node, ast.Compare):
        _validate_node(
            node.left,
            allowed_vars,
            allow_non_finite_literals=allow_non_finite_literals,
        )
        for op in node.ops:
            if type(op) not in _COMPARE_OPS:
                raise RuleValidationError(f"公式包含不支持的比较运算符: {type(op).__name__}")
        for comparator in node.comparators:
            _validate_node(
                comparator,
                allowed_vars,
                allow_non_finite_literals=allow_non_finite_literals,
            )
        return
    if isinstance(node, ast.IfExp):
        _validate_node(
            node.test,
            allowed_vars,
            allow_non_finite_literals=allow_non_finite_literals,
        )
        _validate_node(
            node.body,
            allowed_vars,
            allow_non_finite_literals=allow_non_finite_literals,
        )
        _validate_node(
            node.orelse,
            allowed_vars,
            allow_non_finite_literals=allow_non_finite_literals,
        )
        return
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name) or node.func.id not in ALLOWED_FUNCS:
            raise RuleValidationError("公式调用了不在白名单中的函数")
        if node.keywords:
            raise RuleValidationError("公式函数调用不支持关键字参数")
        for argument in node.args:
            _validate_node(
                argument,
                allowed_vars,
                allow_non_finite_literals=allow_non_finite_literals,
            )
        return
    raise RuleValidationError(f"公式包含不允许的语法节点: {type(node).__name__}")


def _parse(
    expr: str,
    allowed_vars: set[str],
    *,
    allow_non_finite_literals: bool = False,
) -> ast.Expression:
    if not expr or not expr.strip():
        raise RuleValidationError("公式不能为空")
    if len(expr) > MAX_EXPR_LENGTH:
        raise RuleValidationError(f"公式长度不能超过 {MAX_EXPR_LENGTH} 个字符")
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as exc:
        raise RuleValidationError(f"公式语法错误: {exc.msg}") from exc
    node_count = sum(1 for _ in ast.walk(tree))
    if node_count > MAX_AST_NODES:
        raise RuleValidationError(f"公式 AST 节点数不能超过 {MAX_AST_NODES}")
    _validate_node(
        tree,
        allowed_vars,
        allow_non_finite_literals=allow_non_finite_literals,
    )
    return tree


def validate_formula(expr: str, allowed_vars: set[str]) -> None:
    """Statically validate an expression against the allowed grammar and names."""

    _parse(expr, allowed_vars, allow_non_finite_literals=False)


def _to_finite_float(value: object, label: str) -> float:
    if type(value) not in (int, float):
        raise ScoreValidationError(f"{label}必须是数值")
    try:
        as_float = float(value)
    except OverflowError as exc:
        raise ScoreValidationError(f"{label}超出有限数值范围") from exc
    if not math.isfinite(as_float):
        raise ScoreValidationError(f"{label}不能是 NaN 或无穷大")
    return as_float


def _ensure_finite(value: object) -> int | float:
    _to_finite_float(value, "公式计算结果")
    return value  # type: ignore[return-value]


def _ensure_numeric_operand(value: object) -> int | float:
    if type(value) is bool:
        return int(value)
    _to_finite_float(value, "公式运算的操作数")
    return value  # type: ignore[return-value]


def _eval(node: ast.AST, variables: Mapping[str, int | float | bool]) -> object:
    if isinstance(node, ast.Expression):
        return _eval(node.body, variables)
    if isinstance(node, ast.Constant):
        if type(node.value) is bool:
            return node.value
        return _ensure_finite(node.value)
    if isinstance(node, ast.Name):
        if node.id not in variables:
            raise RuleValidationError(f"公式引用了未声明的变量: {node.id}")
        value = variables[node.id]
        if type(value) is bool:
            return value
        if type(value) not in (int, float):
            raise ScoreValidationError(f"变量 {node.id} 不是数值或布尔值")
        return _ensure_numeric_operand(value)
    if isinstance(node, ast.BinOp):
        left = _ensure_numeric_operand(_eval(node.left, variables))
        right = _ensure_numeric_operand(_eval(node.right, variables))
        if isinstance(node.op, ast.Pow):
            if abs(right) > MAX_POWER:
                raise ScoreValidationError(f"公式幂指数绝对值不能超过 {MAX_POWER}")
            left = float(left)
            right = float(right)
        try:
            result = _BIN_OPS[type(node.op)](left, right)
        except ZeroDivisionError as exc:
            raise ScoreValidationError("公式计算发生除零错误") from exc
        except (OverflowError, ValueError) as exc:
            raise ScoreValidationError(f"公式计算失败: {exc}") from exc
        if type(result) not in (int, float):
            raise ScoreValidationError("公式计算结果必须是实数")
        return _ensure_finite(result)
    if isinstance(node, ast.UnaryOp):
        operand = _eval(node.operand, variables)
        if isinstance(node.op, ast.Not):
            return not operand
        numeric = _ensure_numeric_operand(operand)
        return _ensure_finite(_UNARY_OPS[type(node.op)](numeric))
    if isinstance(node, ast.BoolOp):
        is_and = isinstance(node.op, ast.And)
        result: object = is_and
        for value in node.values:
            result = _eval(value, variables)
            if is_and and not result:
                return result
            if not is_and and result:
                return result
        return result
    if isinstance(node, ast.Compare):
        left = _eval(node.left, variables)
        for op, comparator in zip(node.ops, node.comparators, strict=True):
            right = _eval(comparator, variables)
            if not _COMPARE_OPS[type(op)](left, right):
                return False
            left = right
        return True
    if isinstance(node, ast.IfExp):
        return _eval(node.body if _eval(node.test, variables) else node.orelse, variables)
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name) or node.func.id not in ALLOWED_FUNCS:
            raise RuleValidationError("公式调用了不在白名单中的函数")
        if node.keywords:
            raise RuleValidationError("公式函数调用不支持关键字参数")
        arguments = [_eval(argument, variables) for argument in node.args]
        arguments = [
            int(argument) if type(argument) is bool else _ensure_numeric_operand(argument)
            for argument in arguments
        ]
        try:
            result = ALLOWED_FUNCS[node.func.id](*arguments)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ScoreValidationError(f"公式函数调用失败: {exc}") from exc
        return _ensure_finite(result)
    raise RuleValidationError(f"公式包含不允许的语法节点: {type(node).__name__}")


def evaluate_formula(expr: str, variables: Mapping[str, int | float | bool]) -> float:
    """Evaluate a validated expression, rejecting invalid syntax and math errors."""

    tree = _parse(expr, set(variables), allow_non_finite_literals=True)
    for name, value in variables.items():
        if type(value) is bool:
            continue
        if type(value) not in (int, float):
            raise ScoreValidationError(f"变量 {name} 不是数值或布尔值")
    try:
        result = _eval(tree, variables)
        if type(result) is bool:
            return 1.0 if result else 0.0
        return _to_finite_float(_ensure_numeric_operand(result), "公式计算结果")
    except ScoreValidationError:
        raise
    except (ArithmeticError, TypeError, ValueError) as exc:
        raise ScoreValidationError(f"公式计算失败: {exc}") from exc
