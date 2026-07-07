import ast
import operator
import random
import re
from dataclasses import dataclass
from typing import Callable

from nyar_bot.core.action import Action
from nyar_bot.core.attribute_aliases import build_attribute_lookup
from nyar_bot.core.context import MessageContext
from nyar_bot.core.services import CommandServices


MAX_FORMULA_LENGTH = 80
MAX_REPEAT_COUNT = 19
MAX_DICE_COUNT = 100
MAX_DICE_FACE = 600
MAX_BONUS_PENALTY_COUNT = 10
MAX_ABS_RESULT = 1_000_000

COMMAND_PATTERN = re.compile(
    r"^[./]?(rh|roll|rd|r)(?=$|\s)\s*(.*)$",
    re.IGNORECASE,
)
DICE_PATTERN = re.compile(
    r"(?<![A-Za-z0-9_])(\d*)d(\d+)(?![A-Za-z0-9_])",
    re.IGNORECASE,
)
BONUS_PENALTY_PATTERN = re.compile(r"^([bp])(\d*)$", re.IGNORECASE)
TOKEN_PATTERN = re.compile(
    r"(?P<dice>(?<![A-Za-z0-9_])\d*d\d+(?![A-Za-z0-9_]))"
    r"|(?P<name>[A-Za-z_\u4e00-\u9fff][A-Za-z0-9_\u4e00-\u9fff]*)",
    re.IGNORECASE,
)
ALLOWED_CHARS_PATTERN = re.compile(r"^[0-9dD+\-*/()\s]+$")


class DiceError(Exception):
    pass


@dataclass(slots=True)
class SingleRollResult:
    total: int | float
    expression: str
    resolved_expression: str
    calculated_expression: str
    dice_details: list[str]
    attribute_details: list[str]


@dataclass(slots=True)
class RollResult:
    original_expression: str
    repeat_count: int
    results: list[SingleRollResult]


@dataclass(frozen=True, slots=True)
class RollRequest:
    expression: str
    reason: str
    hidden: bool


def handle_dice(
    context: MessageContext,
    services: CommandServices,
) -> list[Action] | None:
    """处理普通骰点和暗骰，并使用统一回复模板生成动作。"""
    command_match = COMMAND_PATTERN.match(context.clean_content.strip())
    if not command_match:
        return None

    recorder = services.message_recorder
    attributes = recorder.get_attributes(context) if recorder else {}
    name = recorder.get_character_card_display_name(context) if recorder else "用户"

    try:
        request = parse_roll_request(
            command_match.group(1),
            command_match.group(2),
            attributes,
        )
        result = roll_expression(request.expression, attributes=attributes)
        reply = format_roll_result(result, request.reason, name, services)
    except DiceError as error:
        return [Action.reply_text(f"骰子表达式错误：{error}")]

    if not request.hidden or context.is_private_chat():
        return [Action.reply_text(reply)]

    if recorder is None:
        return [Action.reply_text("消息记录器尚未初始化，无法发送暗骰结果。")]

    notice = services.reply_templates.render("dice.dark_notice", name=name)
    private_result = services.reply_templates.render(
        "dice.dark_result",
        result=reply,
        name=name,
    )
    return [
        # 已通过实际 QQ 环境确认 member_openid 可直接用于同用户的 C2C 发送。
        Action.send_text("private", context.user_id, private_result),
        Action.reply_text(notice),
    ]


def handle_dice_command(message: str) -> str:
    """保留一个不依赖上下文的基础骰点入口，便于独立调用。"""
    match = COMMAND_PATTERN.match(message.strip())
    if not match:
        return ""

    try:
        request = parse_roll_request(match.group(1), match.group(2), {})
        result = roll_expression(request.expression)
        return _format_plain_result(result)
    except DiceError as error:
        return f"骰子表达式错误：{error}"


def parse_roll_request(
    command_name: str,
    arguments: str,
    attributes: dict[str, int],
) -> RollRequest:
    hidden = command_name.lower() == "rh"
    arguments = arguments.strip()
    if not arguments:
        return RollRequest(expression="d100", reason="", hidden=hidden)

    expression, reason = split_expression_and_reason(arguments, attributes)
    return RollRequest(expression=expression, reason=reason, hidden=hidden)


def split_expression_and_reason(
    arguments: str,
    attributes: dict[str, int],
) -> tuple[str, str]:
    """从左侧提取最长的有效表达式，剩余内容视为骰点原因。"""
    parts = arguments.split()
    last_error: DiceError | None = None
    for end_index in range(len(parts), 0, -1):
        expression = " ".join(parts[:end_index])
        try:
            validate_roll_expression(expression, attributes)
        except DiceError as error:
            last_error = error
            continue
        return expression, " ".join(parts[end_index:])

    if last_error is not None:
        raise last_error
    raise DiceError("无法识别骰点表达式")


def validate_roll_expression(
    expression: str,
    attributes: dict[str, int],
) -> None:
    normalized = expression.strip().replace(" ", "")
    if len(normalized) > MAX_FORMULA_LENGTH:
        raise DiceError(f"表达式过长，最多 {MAX_FORMULA_LENGTH} 个字符")

    _, formula = parse_repeat(normalized)
    if BONUS_PENALTY_PATTERN.fullmatch(formula):
        parse_bonus_penalty(formula)
        return

    resolved, _ = resolve_attributes(formula, attributes)
    normalized_formula = normalize_expression(resolved)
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
    attributes: dict[str, int] | None = None,
) -> RollResult:
    rng = rng or random.Random()
    attributes = attributes or {}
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
            results.append(calculate_single_formula(formula, rng, attributes))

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


def resolve_attributes(
    formula: str,
    attributes: dict[str, int],
) -> tuple[str, list[str]]:
    attribute_lookup = build_attribute_lookup(attributes)
    used_attributes: dict[str, int] = {}

    def replace(match: re.Match) -> str:
        if match.group("dice") is not None:
            return match.group("dice")

        requested_name = match.group("name")
        found = attribute_lookup.get(requested_name.casefold())
        if found is None:
            raise DiceError(f"未找到属性：{requested_name}")

        saved_name, value = found
        used_attributes[saved_name] = value
        return str(value)

    resolved = TOKEN_PATTERN.sub(replace, formula)
    details = [f"{name}={value}" for name, value in used_attributes.items()]
    return resolved, details


def normalize_expression(expression: str) -> str:
    expression = expression.strip().replace(" ", "")
    if not expression:
        raise DiceError("表达式不能为空")
    if not ALLOWED_CHARS_PATTERN.fullmatch(expression):
        raise DiceError("表达式包含非法字符")
    return expression


def calculate_single_formula(
    formula: str,
    rng: random.Random,
    attributes: dict[str, int],
) -> SingleRollResult:
    resolved_expression, attribute_details = resolve_attributes(formula, attributes)
    resolved_expression = normalize_expression(resolved_expression)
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
        attribute_details=attribute_details,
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
    candidates = [_percentile_value(ten, unit) for ten in tens]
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


def _percentile_value(tens: int, unit: int) -> int:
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
        ast.Div: operator.truediv,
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
            raise DiceError("只支持 +、-、*、/ 运算")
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


def format_roll_result(
    result: RollResult,
    reason: str,
    name: str,
    services: CommandServices,
) -> str:
    reason_prefix = f"由于{reason}，" if reason else ""
    if result.repeat_count == 1:
        single = result.results[0]
        return services.reply_templates.render(
            "dice.single",
            reason_prefix=reason_prefix,
            name=name,
            expression=result.original_expression,
            total=single.total,
            details=_format_single_details(single),
        ).rstrip()

    result_lines = [
        f"{_format_single_details(single)}"
        for index, single in enumerate(result.results, start=1)
    ]
    return services.reply_templates.render(
        "dice.repeat",
        reason_prefix=reason_prefix,
        name=name,
        expression=result.original_expression,
        count=result.repeat_count,
        results="\n".join(result_lines),
    ).rstrip()


def _format_single_details(single: SingleRollResult) -> str:
    details = single.attribute_details + single.dice_details
    if single.calculated_expression != str(single.total):
        details.append(f"计算={single.calculated_expression}")
    return "；".join(details) or "直接取值"


def _format_plain_result(result: RollResult) -> str:
    if result.repeat_count == 1:
        single = result.results[0]
        return (
            f"骰点：{result.original_expression}\n"
            f"结果：{single.total}\n"
            f"明细：{_format_single_details(single)}"
        )

    lines = [f"重复投掷：{result.original_expression}"]
    lines.extend(
        f"{index}. {single.total}（{_format_single_details(single)}）"
        for index, single in enumerate(result.results, start=1)
    )
    return "\n".join(lines)
