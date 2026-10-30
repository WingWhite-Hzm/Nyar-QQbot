"""骰点表达式与受限算术求值；不读取配置、存储或聊天上下文。"""

import ast
import operator
import random
import re
from typing import Callable

from nyar_bot.dice.constants import (
    ALLOWED_CHARS_PATTERN,
    BONUS_PENALTY_PATTERN,
    DICE_PATTERN,
    MAX_ABS_RESULT,
    MAX_BONUS_PENALTY_COUNT,
    MAX_DICE_COUNT,
    MAX_DICE_FACE,
    MAX_FORMULA_LENGTH,
    MAX_REPEAT_COUNT,
)
from nyar_bot.dice.models import DiceError, RollResult, SingleRollResult


def validate_roll_expression(
    expression: str,
) -> None:
    normalized = expression.strip().replace(" ", "")
    if len(normalized) > MAX_FORMULA_LENGTH:
        raise DiceError(f"表达式过长，最多 {MAX_FORMULA_LENGTH} 个字符")

    _, formula = parse_repeat(normalized)
    if BONUS_PENALTY_PATTERN.fullmatch(formula):
        parse_bonus_penalty(formula)
        return

    normalized_formula = normalize_expression(formula)
    validation_details: list[str] = []
    calculated = replace_dice_terms(
        normalized_formula,
        validation_details,
        random.Random(0),
    )
    try:
        safe_eval(calculated)
    except ZeroDivisionError as error:
        raise DiceError("表达式不能除以 0") from error


def roll_expression(
    expression: str,
    rng: random.Random | None = None,
) -> RollResult:
    rng = rng or random.Random()
    normalized = expression.strip().replace(" ", "")

    if not normalized:
        raise DiceError("表达式不能为空")
    if len(normalized) > MAX_FORMULA_LENGTH:
        raise DiceError(f"表达式过长，最多 {MAX_FORMULA_LENGTH} 个字符")

    repeat_count, formula = parse_repeat(normalized)
    results: list[SingleRollResult] = []

    for _ in range(repeat_count):
        if BONUS_PENALTY_PATTERN.fullmatch(formula):
            results.append(roll_bonus_penalty(formula, rng))
        else:
            results.append(calculate_single_formula(formula, rng))

    return RollResult(
        original_expression=normalized,
        repeat_count=repeat_count,
        results=results,
    )


def parse_repeat(expression: str) -> tuple[int, str]:
    if "#" not in expression:
        return 1, expression

    parts = expression.split("#")
    if len(parts) != 2:
        raise DiceError("多轮骰点格式错误，应为 3#d100")

    repeat_text, formula = parts
    if not repeat_text.isdigit():
        raise DiceError("多轮骰点次数必须是正整数")

    repeat_count = int(repeat_text)
    if repeat_count < 1:
        raise DiceError("多轮骰点次数至少为 1")
    if repeat_count > MAX_REPEAT_COUNT:
        raise DiceError(f"多轮骰点次数不能超过 {MAX_REPEAT_COUNT}")
    if not formula:
        raise DiceError("多轮骰点缺少表达式")

    return repeat_count, formula


def normalize_expression(expression: str) -> str:
    expression = expression.strip().replace(" ", "")
    if not expression:
        raise DiceError("表达式不能为空")
    if "/" in expression:
        raise DiceError("表达式不支持 / 运算")
    if not ALLOWED_CHARS_PATTERN.fullmatch(expression):
        raise DiceError("表达式包含非法字符")
    return expression


def calculate_single_formula(
    formula: str,
    rng: random.Random,
) -> SingleRollResult:
    resolved_expression = normalize_expression(formula)
    dice_details: list[str] = []
    calculated_expression = replace_dice_terms(
        resolved_expression,
        dice_details,
        rng,
    )

    try:
        total = safe_eval(calculated_expression)
    except ZeroDivisionError as error:
        raise DiceError("表达式不能除以 0") from error

    if abs(total) > MAX_ABS_RESULT:
        raise DiceError(f"计算结果过大，绝对值不能超过 {MAX_ABS_RESULT}")
    if isinstance(total, float) and total.is_integer():
        total = int(total)

    return SingleRollResult(
        total=total,
        expression=formula,
        resolved_expression=resolved_expression,
        calculated_expression=calculated_expression,
        dice_details=dice_details,
        attribute_details=[],
    )


def parse_bonus_penalty(formula: str) -> tuple[str, int]:
    match = BONUS_PENALTY_PATTERN.fullmatch(formula)
    if not match:
        raise DiceError("奖励骰或惩罚骰格式错误")

    mode = match.group(1).lower()
    count = int(match.group(2)) if match.group(2) else 1
    if count < 1 or count > MAX_BONUS_PENALTY_COUNT:
        raise DiceError(
            f"奖励骰或惩罚骰数量必须在 1 到 {MAX_BONUS_PENALTY_COUNT} 之间"
        )
    return mode, count


def roll_bonus_penalty(formula: str, rng: random.Random) -> SingleRollResult:
    mode, count = parse_bonus_penalty(formula)
    unit = rng.randint(0, 9)
    tens = [rng.randint(0, 9) for _ in range(count + 1)]
    candidates = [percentile_value(ten, unit) for ten in tens]
    total = min(candidates) if mode == "b" else max(candidates)
    mode_name = "奖励" if mode == "b" else "惩罚"
    detail = f"{mode}{count}=[D100={tens[0] * 10 + unit}, {mode_name} {' '.join(str(c) for c in tens[1:])}]={total}"

    return SingleRollResult(
        total=total,
        expression=formula,
        resolved_expression=formula,
        calculated_expression=str(total),
        dice_details=[detail],
        attribute_details=[],
    )


def percentile_value(tens: int, unit: int) -> int:
    value = tens * 10 + unit
    return 100 if value == 0 else value


def replace_dice_terms(
    formula: str,
    dice_details: list[str],
    rng: random.Random,
) -> str:
    def replace(match: re.Match) -> str:
        dice_count = int(match.group(1)) if match.group(1) else 1
        dice_face = int(match.group(2))
        validate_dice(dice_count, dice_face)

        rolls = [rng.randint(1, dice_face) for _ in range(dice_count)]
        subtotal = sum(rolls)
        detail = (
            f"1d{dice_face}={subtotal}"
            if dice_count == 1
            else f"{dice_count}d{dice_face}={rolls}={subtotal}"
        )
        dice_details.append(detail)
        return str(subtotal)

    calculated_expression = DICE_PATTERN.sub(replace, formula)
    if "d" in calculated_expression.lower():
        raise DiceError("骰子表达式格式错误")
    return calculated_expression


def validate_dice(dice_count: int, dice_face: int) -> None:
    if dice_count < 1:
        raise DiceError("骰子数量至少为 1")
    if dice_count > MAX_DICE_COUNT:
        raise DiceError(f"单次投掷骰子数量不能超过 {MAX_DICE_COUNT}")
    if dice_face < 1:
        raise DiceError("骰子面数至少为 1")
    if dice_face > MAX_DICE_FACE:
        raise DiceError(f"骰子面数不能超过 {MAX_DICE_FACE}")


def safe_eval(expression: str) -> int | float:
    try:
        tree = ast.parse(expression, mode="eval")
    except SyntaxError as error:
        raise DiceError("表达式格式错误") from error
    return eval_ast_node(tree.body)


def eval_ast_node(node: ast.AST) -> int | float:
    allowed_binary_ops: dict[type, Callable] = {
        ast.Add: operator.add,
        ast.Sub: operator.sub,
        ast.Mult: operator.mul,
    }
    allowed_unary_ops: dict[type, Callable] = {
        ast.UAdd: operator.pos,
        ast.USub: operator.neg,
    }

    if isinstance(node, ast.Constant):
        if isinstance(node.value, int):
            return node.value
        raise DiceError("表达式中只能使用整数")

    if isinstance(node, ast.BinOp):
        op_type = type(node.op)
        if op_type not in allowed_binary_ops:
            raise DiceError("只支持 +、-、* 运算")
        return allowed_binary_ops[op_type](
            eval_ast_node(node.left),
            eval_ast_node(node.right),
        )

    if isinstance(node, ast.UnaryOp):
        op_type = type(node.op)
        if op_type not in allowed_unary_ops:
            raise DiceError("不支持该一元运算")
        return allowed_unary_ops[op_type](eval_ast_node(node.operand))

    raise DiceError("表达式格式错误")
