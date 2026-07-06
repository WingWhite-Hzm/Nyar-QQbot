import ast
import operator
import random
import re
from dataclasses import dataclass
from typing import Callable

from nyar_bot.core.action import Action
from nyar_bot.core.context import MessageContext
from nyar_bot.core.services import CommandServices


MAX_FORMULA_LENGTH = 80
MAX_REPEAT_COUNT = 19
MAX_DICE_COUNT = 100
MAX_DICE_FACE = 600
MAX_ABS_RESULT = 1_000_000

COMMAND_PATTERN = re.compile(
    r"^[./]?(rd|r)(?=$|\s|[dD0-9()+\-])\s*(.*)$",
    re.IGNORECASE,
)
DICE_PATTERN = re.compile(r"(?<![A-Za-z0-9_])(\d*)d(\d+)(?![A-Za-z0-9_])", re.IGNORECASE)
ALLOWED_CHARS_PATTERN = re.compile(r"^[0-9dD+\-*/() #\s]+$")


class DiceError(Exception):
    pass


@dataclass
class SingleRollResult:
    total: int | float
    expression: str
    calculated_expression: str
    dice_details: list[str]


@dataclass
class RollResult:
    original_expression: str
    repeat_count: int
    results: list[SingleRollResult]


def handle_dice_command(message: str) -> str:
    """
    处理骰子指令。

    输入：
        ".r 1d100"
        "/r 2d6+3"
        "r 3#1d20"
        "rd 1d100"

    输出：
        bot 要回复的字符串。

    注意：
        本函数不依赖 botpy，不直接发送消息。
    """
    message = message.strip()
    match = COMMAND_PATTERN.match(message)

    if not match:
        return ""

    expression = match.group(2).strip()

    if not expression:
        expression = "1d100"

    try:
        result = roll_expression(expression)
        return format_roll_result(result)
    except DiceError as e:
        return f"骰子表达式错误：{e}"


def handle_dice(
    context: MessageContext,
    _services: CommandServices,
) -> list[Action] | None:
    """将独立骰点逻辑适配为统一指令处理器。"""
    reply = handle_dice_command(context.clean_content)
    if not reply:
        return None
    return [Action.reply_text(reply)]


def roll_expression(expression: str, rng: random.Random | None = None) -> RollResult:
    rng = rng or random.Random()

    expression = normalize_expression(expression)
    repeat_count, formula = parse_repeat(expression)

    results = []
    for _ in range(repeat_count):
        single_result = calculate_single_formula(formula, rng)
        results.append(single_result)

    return RollResult(
        original_expression=expression,
        repeat_count=repeat_count,
        results=results,
    )


def normalize_expression(expression: str) -> str:
    expression = expression.strip().replace(" ", "")

    if not expression:
        raise DiceError("表达式不能为空")

    if len(expression) > MAX_FORMULA_LENGTH:
        raise DiceError(f"表达式过长，最多 {MAX_FORMULA_LENGTH} 个字符")

    if not ALLOWED_CHARS_PATTERN.match(expression):
        raise DiceError("表达式包含非法字符")

    return expression


def parse_repeat(expression: str) -> tuple[int, str]:
    """
    解析 3#1d20 这种重复投掷表达式。

    约束：
        1 <= 重复次数 <= 19
    """
    if "#" not in expression:
        return 1, expression

    parts = expression.split("#")

    if len(parts) != 2:
        raise DiceError("重复投掷格式错误，应为 3#1d20")

    repeat_text, formula = parts

    if not repeat_text.isdigit():
        raise DiceError("重复投掷次数必须是正整数")

    repeat_count = int(repeat_text)

    if repeat_count < 1:
        raise DiceError("重复投掷次数至少为 1")

    if repeat_count > MAX_REPEAT_COUNT:
        raise DiceError(f"重复投掷次数必须小于 20")

    if not formula:
        raise DiceError("重复投掷缺少骰子表达式")

    return repeat_count, formula


def calculate_single_formula(formula: str, rng: random.Random) -> SingleRollResult:
    dice_details: list[str] = []

    calculated_expression = replace_dice_terms(formula, dice_details, rng)

    if not calculated_expression:
        raise DiceError("表达式不能为空")

    try:
        total = safe_eval(calculated_expression)
    except ZeroDivisionError:
        raise DiceError("表达式不能除以 0")
    except Exception as e:
        raise DiceError(f"表达式计算失败：{e}") from e

    if abs(total) > MAX_ABS_RESULT:
        raise DiceError(f"计算结果过大，绝对值不能超过 {MAX_ABS_RESULT}")

    if isinstance(total, float) and total.is_integer():
        total = int(total)

    return SingleRollResult(
        total=total,
        expression=formula,
        calculated_expression=calculated_expression,
        dice_details=dice_details,
    )


def replace_dice_terms(
    formula: str,
    dice_details: list[str],
    rng: random.Random,
) -> str:
    def replace(match: re.Match) -> str:
        dice_count_text = match.group(1)
        dice_face_text = match.group(2)

        dice_count = int(dice_count_text) if dice_count_text else 1
        dice_face = int(dice_face_text)

        validate_dice(dice_count, dice_face)

        rolls = [rng.randint(1, dice_face) for _ in range(dice_count)]
        subtotal = sum(rolls)

        if dice_count == 1:
            detail = f"1d{dice_face}={subtotal}"
        else:
            detail = f"{dice_count}d{dice_face}={rolls}={subtotal}"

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
    tree = ast.parse(expression, mode="eval")
    return eval_ast_node(tree.body)


def eval_ast_node(node: ast.AST) -> int | float:
    allowed_binary_ops: dict[type, Callable[[int | float, int | float], int | float]] = {
        ast.Add: operator.add,
        ast.Sub: operator.sub,
        ast.Mult: operator.mul,
        ast.Div: operator.truediv,
    }

    allowed_unary_ops: dict[type, Callable[[int | float], int | float]] = {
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
            raise DiceError("只支持 +、-、*、/ 运算")

        left = eval_ast_node(node.left)
        right = eval_ast_node(node.right)

        return allowed_binary_ops[op_type](left, right)

    if isinstance(node, ast.UnaryOp):
        op_type = type(node.op)

        if op_type not in allowed_unary_ops:
            raise DiceError("不支持该一元运算")

        value = eval_ast_node(node.operand)
        return allowed_unary_ops[op_type](value)

    raise DiceError("表达式格式错误")


def format_roll_result(result: RollResult) -> str:
    if result.repeat_count == 1:
        single = result.results[0]
        detail_text = "，".join(single.dice_details)

        if single.expression == single.calculated_expression:
            return f"骰点结果：{single.total}"

        return (
            f"骰点：{single.expression}\n"
            f"明细：{detail_text}\n"
            f"计算：{single.calculated_expression} = {single.total}"
        )

    lines = [f"重复投掷：{result.original_expression}"]

    for index, single in enumerate(result.results, start=1):
        detail_text = "，".join(single.dice_details)
        lines.append(
            f"{index}. {detail_text}；"
            f"{single.calculated_expression} = {single.total}"
        )

    return "\n".join(lines)
