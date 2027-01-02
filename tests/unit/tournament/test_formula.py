from __future__ import annotations

import math

import pytest

from src.plugins.tournament.domain.errors import RuleValidationError, ScoreValidationError
from src.plugins.tournament.domain.formula import evaluate_formula, validate_formula


class TestValidateFormula:
    def test_should_accept_arithmetic_calls_and_declared_variables(self) -> None:
        # Arrange
        expression = "min(4, max(0, score - 96)) + diff_pt * 1.5"

        # Act
        validate_formula(expression, {"score", "diff_pt"})

        # Assert
        assert evaluate_formula(expression, {"score": 100, "diff_pt": 2}) == pytest.approx(7.0)

    def test_should_reject_unknown_name_when_variable_is_not_declared(self) -> None:
        # Arrange
        expression = "score + hidden_bonus"

        # Act
        with pytest.raises(RuleValidationError) as exc_info:
            validate_formula(expression, {"score"})

        # Assert
        assert "hidden_bonus" in exc_info.value.message

    @pytest.mark.parametrize(
        "expression",
        [
            "score.real",
            "scores[0]",
            "(lambda x: x)(score)",
            "[x for x in (1, 2)]",
            "'prefix' + str(score)",
            "None",
        ],
    )
    def test_should_reject_disallowed_ast_nodes_when_expression_uses_them(self, expression: str) -> None:
        # Arrange
        allowed_vars = {"score", "scores"}

        # Act
        with pytest.raises(RuleValidationError):
            validate_formula(expression, allowed_vars)

        # Assert
        assert True

    def test_should_reject_unknown_function_and_keyword_arguments(self) -> None:
        # Arrange
        expressions = ["sum(score, 1)", "round(score, ndigits=2)"]

        # Act & Assert
        for expression in expressions:
            with pytest.raises(RuleValidationError):
                validate_formula(expression, {"score"})

    def test_should_reject_power_above_sixteen_when_exponent_is_constant(self) -> None:
        # Arrange
        expression = "2 ** 17"

        # Act
        with pytest.raises(RuleValidationError):
            validate_formula(expression, set())

        # Assert
        assert evaluate_formula("2 ** 16", {}) == 65536

    def test_should_reject_expression_above_node_budget(self) -> None:
        # Arrange
        expression = "1 + " * 130 + "1"

        # Act
        with pytest.raises(RuleValidationError) as exc_info:
            validate_formula(expression, set())

        # Assert
        assert "128" in exc_info.value.message


class TestEvaluateFormula:
    def test_should_evaluate_boolean_and_conditional_expressions(self) -> None:
        # Arrange
        variables = {"score": 98, "bonus": True}

        # Act
        result = evaluate_formula("score * 2 if score >= 90 and bonus else 0", variables)

        # Assert
        assert result == pytest.approx(196.0)

    def test_should_raise_score_validation_error_when_runtime_division_by_zero(self) -> None:
        # Arrange
        expression = "score / zero"

        # Act
        with pytest.raises(ScoreValidationError):
            evaluate_formula(expression, {"score": 10, "zero": 0})

        # Assert
        assert True

    def test_should_raise_score_validation_error_when_exponent_variable_exceeds_limit(self) -> None:
        # Arrange
        expression = "2 ** exponent"

        # Act
        with pytest.raises(ScoreValidationError):
            evaluate_formula(expression, {"exponent": 17})

        # Assert
        assert True

    @pytest.mark.parametrize("expression", ["1e309", "1e308 * 1e308"])
    def test_should_raise_score_validation_error_when_result_is_not_finite(self, expression: str) -> None:
        # Arrange
        variables: dict[str, int | float | bool] = {}

        # Act
        with pytest.raises(ScoreValidationError):
            evaluate_formula(expression, variables)

        # Assert
        assert True

    def test_should_support_floor_ceil_and_round(self) -> None:
        # Arrange
        expression = "floor(score) + ceil(score) + round(score)"

        # Act
        result = evaluate_formula(expression, {"score": 2.4})

        # Assert
        assert math.isclose(result, 2 + 3 + 2)

    def test_should_block_dos_and_overflow_in_formula_sandbox(self) -> None:
        # Arrange: nested power, negative round ndigits, huge hex literal, non-finite constant, large int overflow
        with pytest.raises(RuleValidationError):
            validate_formula("1e400", set())
        with pytest.raises(RuleValidationError):
            validate_formula("0x" + "f" * 2000, set())

        # Act & Assert: all dangerous runtime evaluations fail fast with ScoreValidationError (never OverflowError/OOM)
        for dangerous in (
            "((((((2**16)**16)**16)**16)**16)**16)",
            "round(1, -1000000000)",
            "((10**16)**16)**2",
        ):
            with pytest.raises(ScoreValidationError):
                evaluate_formula(dangerous, {})

        # Normal 2-arg round still works
        assert evaluate_formula("round(score, 2)", {"score": 100.6666}) == pytest.approx(100.67)
