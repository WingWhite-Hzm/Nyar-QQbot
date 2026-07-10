import ast
import operator
import random
import re
from typing import Callable

from nyar_bot.core.action import Action
from nyar_bot.core.attribute_aliases import find_attribute
from nyar_bot.core.context import MessageContext
from nyar_bot.core.reply_templates import ReplyTemplates
from nyar_bot.core.services import CommandServices
from nyar_bot.dice.constants import (
    ALLOWED_CHARS_PATTERN,
    BONUS_PENALTY_PATTERN,
    CHECK_COMMAND_PATTERN,
    CHECK_TEMPLATE_KEYS,
    CHECK_USAGE_TEXT,
    DICE_COMMAND_PATTERN,
    DICE_PATTERN,
    MAX_ABS_RESULT,
    MAX_BONUS_PENALTY_COUNT,
    MAX_DICE_COUNT,
    MAX_DICE_FACE,
    MAX_FORMULA_LENGTH,
    MAX_REPEAT_COUNT,
    OPPOSED_COMMAND_PATTERN,
    OPPOSED_USAGE_TEXT,
    SANITY_COMMAND_PATTERN,
    SANITY_USAGE_TEXT,
    SUCCESS_LEVEL_RANK,
)
from nyar_bot.dice.models import (
    CheckRequest,
    CheckResult,
    DiceError,
    OpposedRequest,
    OpposedResult,
    OpposedSideRequest,
    OpposedSideResult,
    RollRequest,
    RollResult,
    SanityLossSpec,
    SanityRequest,
    SanityResult,
    SingleRollResult,
)


def handle_dice(
    context: MessageContext,
    services: CommandServices,
) -> list[Action] | None:
    """处理普通骰点、暗骰和 D100 属性检定，并使用统一回复模板生成动作。"""
    content = context.clean_content.strip()
    sanity_match = SANITY_COMMAND_PATTERN.match(content)
    if sanity_match:
        return _handle_sanity(context, services, sanity_match.group(1))

    opposed_match = OPPOSED_COMMAND_PATTERN.match(content)
    if opposed_match:
        return _handle_opposed(services, opposed_match.group(1))

    check_match = CHECK_COMMAND_PATTERN.match(content)
    if check_match:
        return _handle_check(context, services, check_match.group(1))

    command_match = DICE_COMMAND_PATTERN.match(content)
    if not command_match:
        return None

    recorder = services.message_recorder
    name = (
        recorder.get_character_card_display_name(context)
        if recorder
        else services.reply_templates.render("common.user_name")
    )

    try:
        request = parse_roll_request(
            command_match.group(1),
            command_match.group(2),
        )
        result = roll_expression(request.expression)
        reply = format_roll_result(result, request.reason, name, services)
    except DiceError as error:
        return [
            Action.reply_text(
                services.reply_templates.render("dice.roll_error", error=error)
            )
        ]

    if not request.hidden or context.is_private_chat():
        return [Action.reply_text(reply)]

    if recorder is None:
        return [
            Action.reply_text(
                services.reply_templates.render("dice.dark_recorder_unavailable")
            )
        ]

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


def handle_dice_command(
    message: str,
    reply_templates: ReplyTemplates | None = None,
) -> str:
    """保留一个不依赖上下文的基础骰点入口，便于独立调用。"""
    match = DICE_COMMAND_PATTERN.match(message.strip())
    if not match:
        return ""

    templates = reply_templates or ReplyTemplates()
    try:
        request = parse_roll_request(match.group(1), match.group(2))
        result = roll_expression(request.expression)
        return _format_plain_result(result, templates)
    except DiceError as error:
        return templates.render("dice.roll_error", error=error)


def _handle_check(
    context: MessageContext,
    services: CommandServices,
    arguments: str,
) -> list[Action]:
    recorder = services.message_recorder
    if recorder is None:
        return [
            Action.reply_text(
                services.reply_templates.render("dice.check_recorder_unavailable")
            )
        ]

    cards = recorder.get_accessible_character_cards(context)
    if not cards:
        return [
            Action.reply_text(
                services.reply_templates.render("dice.check_no_cards")
            )
        ]

    owned_cards = recorder.get_owned_accessible_character_cards(context)
    # 省略角色名时，如果当前发言者在本窗口只有一张自己的卡，就优先使用它。
    default_card = owned_cards[0] if len(owned_cards) == 1 else None

    try:
        role_name, attribute_spec = _split_check_arguments(arguments.strip())
        if role_name.casefold() == "@all":
            return [
                Action.reply_text(
                    _roll_all_character_checks(cards, attribute_spec, services),
                )
            ]

        request = parse_check_request(arguments, cards, default_card=default_card)
        result = roll_d100_check(request)
    except DiceError as error:
        return [
            Action.reply_text(
                services.reply_templates.render("dice.check_error", error=error)
            )
        ]

    reply = format_check_result(result, services)
    return [Action.reply_text(reply)]


def _handle_opposed(
    services: CommandServices,
    arguments: str,
) -> list[Action]:
    try:
        request = parse_opposed_request(arguments)
        result = roll_opposed_check(request)
    except DiceError as error:
        return [
            Action.reply_text(
                services.reply_templates.render("dice.opposed_error", error=error)
            )
        ]

    reply = format_opposed_result(result, services)
    return [Action.reply_text(reply)]


def _handle_sanity(
    context: MessageContext,
    services: CommandServices,
    arguments: str,
) -> list[Action]:
    recorder = services.message_recorder
    if recorder is None:
        return [
            Action.reply_text(
                services.reply_templates.render("dice.sanity_recorder_unavailable")
            )
        ]

    cards = recorder.get_accessible_character_cards(context)
    if not cards:
        return [
            Action.reply_text(
                services.reply_templates.render("dice.sanity_no_cards")
            )
        ]

    owned_cards = recorder.get_owned_accessible_character_cards(context)
    default_card = owned_cards[0] if len(owned_cards) == 1 else None

    try:
        role_name, loss_spec_text = _split_sanity_arguments(arguments)
        if role_name.casefold() == "@all":
            loss_spec = parse_sanity_loss_spec(loss_spec_text)
            return [
                Action.reply_text(
                    _roll_all_sanity_checks(cards, loss_spec, recorder, services),
                )
            ]

        request = parse_sanity_request(arguments, cards, default_card=default_card)
    except DiceError as error:
        return [
            Action.reply_text(
                services.reply_templates.render("dice.sanity_error", error=error)
            )
        ]

    if str(request.card.get("owner_openid", "")).strip() != context.user_id:
        card_name = _card_display_name(request.card, services)
        return [
            Action.reply_text(
                services.reply_templates.render(
                    "dice.sanity_forbidden",
                    card_name=card_name,
                )
            )
        ]

    try:
        result = roll_sanity_check(request)
    except DiceError as error:
        return [
            Action.reply_text(
                services.reply_templates.render("dice.sanity_error", error=error)
            )
        ]

    _save_sanity_result(recorder, result)

    reply = format_sanity_result(result, services)
    return [Action.reply_text(reply)]


def parse_roll_request(
    command_name: str,
    arguments: str,
) -> RollRequest:
    hidden = command_name.lower() == "rh"
    arguments = arguments.strip()
    if not arguments:
        return RollRequest(expression="d100", reason="", hidden=hidden)

    expression, reason = split_expression_and_reason(arguments)
    return RollRequest(expression=expression, reason=reason, hidden=hidden)


def split_expression_and_reason(
    arguments: str,
) -> tuple[str, str]:
    """从左侧提取最长的有效表达式，剩余内容视为骰点原因。"""
    parts = arguments.split()
    last_error: DiceError | None = None
    for end_index in range(len(parts), 0, -1):
        expression = " ".join(parts[:end_index])
        try:
            validate_roll_expression(expression)
        except DiceError as error:
            last_error = error
            continue
        return expression, " ".join(parts[end_index:])

    if last_error is not None:
        raise last_error
    raise DiceError("无法识别骰点表达式")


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


def parse_opposed_request(arguments: str) -> OpposedRequest:
    """解析 .rc 数值A表达式 数值B表达式 [闪避|反击]。"""
    parts = arguments.split()
    if len(parts) not in {2, 3}:
        raise DiceError(OPPOSED_USAGE_TEXT)

    indicator = parts[2] if len(parts) == 3 else ""
    if indicator and indicator not in {"闪避", "反击"}:
        raise DiceError("指示字段只能为“闪避”或“反击”")

    return OpposedRequest(
        side_a=parse_opposed_side_spec("A", parts[0]),
        side_b=parse_opposed_side_spec("B", parts[1]),
        indicator=indicator,
    )


def parse_opposed_side_spec(label: str, spec: str) -> OpposedSideRequest:
    """解析对抗骰一侧的数值和 .rd 同款后缀表达式。"""
    spec = spec.strip()
    match = re.match(r"^(?P<base>\d+)(?P<modifier>.*)$", spec)
    if not match:
        raise DiceError(f"{label} 方数值格式错误")

    base_value = int(match.group("base"))
    if abs(base_value) > MAX_ABS_RESULT:
        raise DiceError(f"{label} 方数值过大，绝对值不能超过 {MAX_ABS_RESULT}")

    modifier, bonus_penalty_count = _parse_check_modifier(match.group("modifier"))
    return OpposedSideRequest(
        label=label,
        original_spec=spec,
        base_value=base_value,
        modifier=modifier,
        bonus_penalty_count=bonus_penalty_count,
    )


def roll_opposed_check(
    request: OpposedRequest,
    rng: random.Random | None = None,
) -> OpposedResult:
    rng = rng or random.Random()
    side_a = roll_opposed_side(request.side_a, rng)
    side_b = roll_opposed_side(request.side_b, rng)
    winner, compare = determine_opposed_winner(
        side_a,
        side_b,
        request.indicator,
    )
    outcome = "成功" if winner == "A" else "失败"
    return OpposedResult(
        request=request,
        side_a=side_a,
        side_b=side_b,
        winner=winner,
        outcome=outcome,
        compare=compare,
    )


def roll_opposed_side(
    request: OpposedSideRequest,
    rng: random.Random,
) -> OpposedSideResult:
    check_request = CheckRequest(
        card_name=request.label,
        attribute_name=request.label,
        attribute_value=request.base_value,
        modifier=request.modifier,
        bonus_penalty_count=request.bonus_penalty_count,
    )
    (
        target_expression,
        calculated_target_expression,
        target_value,
        target_dice_details,
    ) = _calculate_check_target(check_request, rng)
    roll, roll_detail = roll_check_d100(request.bonus_penalty_count, rng)
    success_level = determine_success_level(roll, target_value)
    details = _format_check_details(
        check_request,
        roll_detail,
        target_expression,
        calculated_target_expression,
        target_value,
        target_dice_details,
    )
    return OpposedSideResult(
        request=request,
        roll=roll,
        success_level=success_level,
        details=details,
        target_expression=target_expression,
        target_value=target_value,
    )


def determine_opposed_winner(
    side_a: OpposedSideResult,
    side_b: OpposedSideResult,
    indicator: str = "",
) -> tuple[str, str]:
    rank_a = SUCCESS_LEVEL_RANK[side_a.success_level]
    rank_b = SUCCESS_LEVEL_RANK[side_b.success_level]
    if rank_a > rank_b:
        return "A", "A 方成功等级更高"
    if rank_b > rank_a:
        return "B", "B 方成功等级更高"

    if indicator == "闪避":
        return "B", "成功等级同级，按闪避规则 B 方获胜"
    if indicator == "反击":
        return "A", "成功等级同级，按反击规则 A 方获胜"

    if side_a.roll < side_b.roll:
        return "A", "成功等级同级，A 方点数更低"
    if side_b.roll < side_a.roll:
        return "B", "成功等级同级，B 方点数更低"

    # 对抗骰只输出成功/失败两类结果；完全同点时按 B 方获胜处理。
    return "B", "成功等级同级且点数相同，按 B 方获胜"


def parse_sanity_request(
    arguments: str,
    cards: list[dict],
    default_card: dict | None = None,
) -> SanityRequest:
    """解析 .sc [角色名] 成功减值/失败减值。"""
    role_name, loss_spec_text = _split_sanity_arguments(arguments)
    if role_name.casefold() == "@all":
        raise DiceError("使用 @all 理智检定时必须通过命令批量处理")

    loss_spec = parse_sanity_loss_spec(loss_spec_text)
    card = _select_check_card(cards, role_name, default_card)
    return _build_sanity_request(card, loss_spec)


def _split_sanity_arguments(arguments: str) -> tuple[str, str]:
    parts = arguments.strip().split()
    if not parts:
        raise DiceError(SANITY_USAGE_TEXT)

    # @all 是特殊角色名，只能占用角色名字段，后面必须紧跟一段减值规格。
    if parts[0].casefold() == "@all":
        if len(parts) != 2:
            raise DiceError("使用 @all 理智检定时必须指定减值，例如：.sc @all 0/1D6")
        return "@all", parts[1]

    return " ".join(parts[:-1]).strip(), parts[-1]


def _build_sanity_request(
    card: dict,
    loss_spec: SanityLossSpec,
) -> SanityRequest:
    attributes = card.get("attributes", {})
    if not isinstance(attributes, dict) or not attributes:
        raise DiceError(f"{_card_display_name(card)} 没有可用于理智检定的属性")

    found = find_attribute(
        {str(key): int(value) for key, value in attributes.items()},
        "理智",
    )
    if found is None:
        raise DiceError(f"{_card_display_name(card)} 未找到理智属性")

    attribute_name, sanity_value = found
    return SanityRequest(
        card=card,
        attribute_name=attribute_name,
        sanity_value=sanity_value,
        loss_spec=loss_spec,
    )


def _roll_all_sanity_checks(
    cards: list[dict],
    loss_spec: SanityLossSpec,
    recorder,
    services: CommandServices,
) -> str:
    rng = random.Random()
    lines = [services.reply_templates.render("dice.batch_sanity_header")]

    for index, card in enumerate(cards, start=1):
        card_name = _card_display_name(card, services)
        try:
            request = _build_sanity_request(card, loss_spec)
            result = roll_sanity_check(request, rng)
            _save_sanity_result(recorder, result)
        except DiceError as error:
            lines.append(
                services.reply_templates.render(
                    "dice.batch_sanity_error",
                    index=index,
                    card_name=card_name,
                    error=_format_batch_card_error(card_name, error),
                )
            )
            continue

        lines.append(
            services.reply_templates.render(
                "dice.batch_sanity_item",
                index=index,
                card_name=card_name,
                success_level=result.success_level,
                roll=result.roll,
                old_value=request.sanity_value,
                new_value=result.new_sanity_value,
                loss=result.loss,
                details=result.details,
            )
        )

    return "\n".join(lines)


def _save_sanity_result(recorder, result: SanityResult) -> None:
    # 写回理智时保留角色卡上的其它属性，避免一次检定覆盖整张卡。
    attributes = {
        str(key): int(value)
        for key, value in result.request.card.get("attributes", {}).items()
    }
    attributes[result.request.attribute_name] = result.new_sanity_value
    recorder.save_character_card_attributes(
        str(result.request.card.get("card_id", "")),
        attributes,
    )


def parse_sanity_loss_spec(spec: str) -> SanityLossSpec:
    """解析理智减值；两侧表达式内都不能再包含 /。"""
    parts = spec.split("/")
    if len(parts) != 2 or not parts[0].strip() or not parts[1].strip():
        raise DiceError("理智减值格式应为 <成功减值>/<失败减值>")
    return SanityLossSpec(
        success_expression=parts[0].strip(),
        failure_expression=parts[1].strip(),
    )


def roll_sanity_check(
    request: SanityRequest,
    rng: random.Random | None = None,
) -> SanityResult:
    rng = rng or random.Random()
    roll = rng.randint(1, 100)
    success_level = determine_success_level(roll, request.sanity_value)
    success = _is_success_level(success_level)
    loss_expression = (
        request.loss_spec.success_expression
        if success
        else request.loss_spec.failure_expression
    )
    loss, loss_detail = calculate_sanity_loss(loss_expression, rng)
    new_sanity_value = request.sanity_value - loss
    if abs(new_sanity_value) > MAX_ABS_RESULT:
        raise DiceError(f"理智值过大，绝对值不能超过 {MAX_ABS_RESULT}")

    details = (
        f"理智={request.sanity_value}；"
        f"D100={roll}；"
        f"成功等级={success_level}；"
        f"减值={loss_expression}=>{loss}；"
        f"{loss_detail}"
    )
    return SanityResult(
        request=request,
        roll=roll,
        success_level=success_level,
        success=success,
        loss_expression=loss_expression,
        loss=loss,
        new_sanity_value=new_sanity_value,
        details=details,
    )


def calculate_sanity_loss(
    expression: str,
    rng: random.Random,
) -> tuple[int, str]:
    """计算理智减值；减值不支持 / 或 #，且结果不能为负。"""
    expression = expression.strip()
    if not expression:
        raise DiceError("理智减值不能为空")
    if "/" in expression:
        raise DiceError("单个理智减值表达式不能包含 /")
    if "#" in expression:
        raise DiceError("理智减值不支持 # 奖惩骰或多轮骰点")

    result = calculate_single_formula(expression, rng)
    loss = int(result.total)
    if result.total != loss:
        raise DiceError("理智减值必须计算为整数")
    if loss < 0:
        raise DiceError("理智减值不能为负数")
    if abs(loss) > MAX_ABS_RESULT:
        raise DiceError(f"理智减值过大，绝对值不能超过 {MAX_ABS_RESULT}")

    detail_parts = []
    if result.dice_details:
        detail_parts.append(f"减值骰：{'；'.join(result.dice_details)}")
    if (
        result.calculated_expression != str(result.total)
        or result.resolved_expression != result.calculated_expression
    ):
        detail_parts.append(f"计算={result.calculated_expression}")
    return loss, "；".join(detail_parts) or "直接取值"


def _is_success_level(success_level: str) -> bool:
    return success_level in {"大成功", "极难成功", "困难成功", "成功"}


def parse_check_request(
    arguments: str,
    cards: list[dict],
    default_card: dict | None = None,
) -> CheckRequest:
    """解析 .rd [角色名] 属性名[修正表达式]。"""
    arguments = arguments.strip()
    if not arguments:
        raise DiceError(CHECK_USAGE_TEXT)

    role_name, attribute_spec = _split_check_arguments(arguments)
    card = _select_check_card(cards, role_name, default_card)
    return _build_check_request(card, attribute_spec)


def _build_check_request(
    card: dict,
    attribute_spec: str,
) -> CheckRequest:
    attribute_name, attribute_value, modifier, bonus_penalty_count = _parse_attribute_spec(
        card,
        attribute_spec,
    )
    return CheckRequest(
        card_name=str(card.get("name", "")).strip() or "未命名角色",
        attribute_name=attribute_name,
        attribute_value=attribute_value,
        modifier=modifier,
        bonus_penalty_count=bonus_penalty_count,
    )


def _roll_all_character_checks(
    cards: list[dict],
    attribute_spec: str,
    services: CommandServices,
) -> str:
    rng = random.Random()
    lines = [
        services.reply_templates.render(
            "dice.batch_check_header",
            attribute_spec=attribute_spec,
        )
    ]

    for index, card in enumerate(cards, start=1):
        card_name = _card_display_name(card, services)
        try:
            request = _build_check_request(card, attribute_spec)
            result = roll_d100_check(request, rng)
        except DiceError as error:
            lines.append(
                services.reply_templates.render(
                    "dice.batch_check_error",
                    index=index,
                    card_name=card_name,
                    error=_format_batch_card_error(card_name, error),
                )
            )
            continue

        lines.append(
            services.reply_templates.render(
                "dice.batch_check_item",
                index=index,
                card_name=card_name,
                success_level=result.success_level,
                roll=result.roll,
                target=result.target_value,
                details=result.details,
            )
        )

    return "\n".join(lines)


def _split_check_arguments(arguments: str) -> tuple[str, str]:
    parts = arguments.split()
    if not parts:
        raise DiceError(CHECK_USAGE_TEXT)

    if parts[0].casefold() == "@all" and (
        len(parts) == 1 or parts[1][0] in "+-#"
    ):
        raise DiceError("使用 @all 检定时必须指定属性名，例如：.rd @all 侦查")

    # 允许把表达式和属性名分开写，例如“.rd 侦查 #1+10”等价于“.rd 侦查#1+10”。
    if len(parts) >= 2 and parts[-1][0] in "+-#":
        attribute_spec = f"{parts[-2]}{parts[-1]}"
        role_name = " ".join(parts[:-2]).strip()
        return role_name, attribute_spec

    attribute_spec = parts[-1]
    role_name = " ".join(parts[:-1]).strip()
    return role_name, attribute_spec


def _select_check_card(
    cards: list[dict],
    role_name: str,
    default_card: dict | None = None,
) -> dict:
    if not cards:
        raise DiceError("当前没有可用于检定的角色卡")

    if not role_name:
        if default_card is not None:
            return default_card
        return cards[0]

    normalized_role_name = role_name.casefold()
    matches = [
        card
        for card in cards
        if str(card.get("name", "")).strip().casefold() == normalized_role_name
    ]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise DiceError(f"角色名 {role_name} 对应多张角色卡，请先使用更明确的选择方式")
    raise DiceError(f"未找到角色卡：{role_name}")


def _parse_attribute_spec(
    card: dict,
    attribute_spec: str,
) -> tuple[str, int, str, int]:
    attributes = card.get("attributes", {})
    if not isinstance(attributes, dict) or not attributes:
        raise DiceError(f"{card.get('name', '角色卡')} 没有可用于检定的属性")

    attribute_spec = attribute_spec.strip()
    for split_index in range(len(attribute_spec), 0, -1):
        attribute_name = attribute_spec[:split_index]
        raw_modifier = attribute_spec[split_index:]
        if raw_modifier and raw_modifier[0] not in "+-#":
            continue

        found = find_attribute(
            {str(key): int(value) for key, value in attributes.items()},
            attribute_name,
        )
        if found is None:
            continue

        saved_name, value = found
        modifier, bonus_penalty_count = _parse_check_modifier(raw_modifier)
        return saved_name, value, modifier, bonus_penalty_count

    raise DiceError(f"未找到属性：{attribute_spec}")


def _parse_check_modifier(raw_modifier: str) -> tuple[str, int]:
    """拆分 .rd 后缀：# 控制 D100 奖惩骰，剩余 +/- 表达式只修正目标值。"""
    if not raw_modifier:
        return "", 0

    if raw_modifier[0] in "+-":
        return raw_modifier, 0

    match = re.match(r"^#(?P<count>[+-]?\d+)(?P<modifier>.*)$", raw_modifier)
    if not match:
        raise DiceError("奖惩骰格式应为 #次数，例如 #1、#-2 或 #1+10")

    bonus_penalty_count = int(match.group("count"))
    if bonus_penalty_count == 0:
        raise DiceError("奖惩骰次数不能为 0")
    if abs(bonus_penalty_count) > MAX_BONUS_PENALTY_COUNT:
        raise DiceError(f"奖惩骰次数不能超过 {MAX_BONUS_PENALTY_COUNT}")

    modifier = match.group("modifier")
    if modifier and modifier[0] not in "+-":
        raise DiceError("奖惩骰后的目标值修正必须以 + 或 - 开头")
    return modifier, bonus_penalty_count


def _calculate_check_target(
    request: CheckRequest,
    rng: random.Random,
) -> tuple[str, str, int, list[str]]:
    raw_expression = f"{request.attribute_value}{request.modifier}"
    if len(raw_expression) > MAX_FORMULA_LENGTH:
        raise DiceError(f"检定修正表达式过长，最多 {MAX_FORMULA_LENGTH} 个字符")
    if "/" in raw_expression:
        raise DiceError("检定修正表达式不支持 / 运算")
    if not ALLOWED_CHARS_PATTERN.fullmatch(raw_expression):
        raise DiceError("检定修正表达式只能包含整数、D、+、-、* 和括号")

    dice_details: list[str] = []
    calculated_expression = replace_dice_terms(raw_expression, dice_details, rng)

    try:
        target_value = safe_eval(calculated_expression)
    except ZeroDivisionError as error:
        raise DiceError("检定修正表达式不能除以 0") from error

    if isinstance(target_value, float):
        target_value = int(target_value)
    if abs(target_value) > MAX_ABS_RESULT:
        raise DiceError(f"检定目标值过大，绝对值不能超过 {MAX_ABS_RESULT}")
    return raw_expression, calculated_expression, int(target_value), dice_details


def roll_d100_check(
    request: CheckRequest,
    rng: random.Random | None = None,
) -> CheckResult:
    rng = rng or random.Random()
    (
        target_expression,
        calculated_target_expression,
        target_value,
        target_dice_details,
    ) = _calculate_check_target(request, rng)
    roll, roll_detail = roll_check_d100(request.bonus_penalty_count, rng)
    success_level = determine_success_level(roll, target_value)
    details = _format_check_details(
        request,
        roll_detail,
        target_expression,
        calculated_target_expression,
        target_value,
        target_dice_details,
    )
    return CheckResult(
        request=request,
        roll=roll,
        success_level=success_level,
        details=details,
        target_expression=target_expression,
        target_value=target_value,
    )


def roll_check_d100(
    bonus_penalty_count: int,
    rng: random.Random,
) -> tuple[int, str]:
    if bonus_penalty_count == 0:
        roll = rng.randint(1, 100)
        return roll, f"D100={roll}"

    reroll_count = abs(bonus_penalty_count)
    unit = rng.randint(0, 9)
    tens = [rng.randint(0, 9) for _ in range(reroll_count + 1)]
    candidates = [_percentile_value(ten, unit) for ten in tens]
    if bonus_penalty_count > 0:
        roll = min(candidates)
        mode_name = "奖励"
    else:
        roll = max(candidates)
        mode_name = "惩罚"

    detail = (
        f"D100{mode_name}{reroll_count}："
        f"个位={unit}，十位={tens}，候选={candidates}=>{roll}"
    )
    return roll, detail


def determine_success_level(roll: int, target_value: int) -> str:
    if 1 <= roll <= 5:
        return "大成功"
    if 96 <= roll <= 100:
        return "大失败"
    if roll <= target_value // 5:
        return "极难成功"
    if roll <= target_value // 2:
        return "困难成功"
    if roll <= target_value:
        return "成功"
    return "失败"


def _format_check_details(
    request: CheckRequest,
    roll_detail: str,
    target_expression: str,
    calculated_target_expression: str,
    target_value: int,
    target_dice_details: list[str],
) -> str:
    thresholds = (
        f"极难≤{target_value // 5}，"
        f"困难≤{target_value // 2}，"
        f"成功≤{target_value}"
    )
    details = [
        f"{request.attribute_name}={request.attribute_value}",
        roll_detail,
        f"阈值：{thresholds}",
    ]
    if request.modifier:
        if calculated_target_expression != target_expression:
            target_detail = (
                f"目标={target_expression}->{calculated_target_expression}={target_value}"
            )
        else:
            target_detail = f"目标={target_expression}={target_value}"
        details.insert(1, target_detail)
    if target_dice_details:
        details.insert(2, f"修正骰：{'；'.join(target_dice_details)}")
    return "；".join(details)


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


def format_roll_result(
    result: RollResult,
    reason: str,
    name: str,
    services: CommandServices,
) -> str:
    reason_prefix = (
        services.reply_templates.render("dice.reason_prefix", reason=reason)
        if reason
        else ""
    )
    if result.repeat_count == 1:
        single = result.results[0]
        return services.reply_templates.render(
            "dice.single",
            reason_prefix=reason_prefix,
            name=name,
            expression=result.original_expression,
            total=single.total,
            details=_format_single_details(single, services.reply_templates),
        ).rstrip()

    result_lines = [
        _format_single_details(single, services.reply_templates)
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


def format_check_result(
    result: CheckResult,
    services: CommandServices,
) -> str:
    request = result.request
    template_key = _select_check_template_key(result.success_level, services)
    return services.reply_templates.render(
        template_key,
        name=request.card_name,
        attribute=request.attribute_name,
        attribute_value=request.attribute_value,
        modifier=request.modifier,
        expression=result.target_expression,
        target=result.target_value,
        roll=result.roll,
        success_level=result.success_level,
        details=result.details,
    ).rstrip()


def format_opposed_result(
    result: OpposedResult,
    services: CommandServices,
) -> str:
    template_key = (
        "dice.opposed.success"
        if result.outcome == "成功"
        else "dice.opposed.failure"
    )
    side_a = result.side_a
    side_b = result.side_b
    return services.reply_templates.render(
        template_key,
        outcome=result.outcome,
        winner=result.winner,
        indicator=result.request.indicator or "普通",
        compare=result.compare,
        a_expression=side_a.request.original_spec,
        a_target_expression=side_a.target_expression,
        a_target=side_a.target_value,
        a_roll=side_a.roll,
        a_success_level=side_a.success_level,
        a_details=side_a.details,
        b_expression=side_b.request.original_spec,
        b_target_expression=side_b.target_expression,
        b_target=side_b.target_value,
        b_roll=side_b.roll,
        b_success_level=side_b.success_level,
        b_details=side_b.details,
        details=_format_opposed_details(result, services.reply_templates),
    ).rstrip()


def format_sanity_result(
    result: SanityResult,
    services: CommandServices,
) -> str:
    template_key = (
        "dice.sanity.success"
        if result.success
        else "dice.sanity.failure"
    )
    card_name = _card_display_name(result.request.card, services)
    return services.reply_templates.render(
        template_key,
        name=card_name,
        attribute=result.request.attribute_name,
        old_value=result.request.sanity_value,
        new_value=result.new_sanity_value,
        loss=result.loss,
        loss_expression=result.loss_expression,
        roll=result.roll,
        success_level=result.success_level,
        details=result.details,
    ).rstrip()


def _format_opposed_details(result: OpposedResult, reply_templates: ReplyTemplates) -> str:
    return reply_templates.render(
        "dice.opposed_details",
        a_details=result.side_a.details,
        b_details=result.side_b.details,
    )


def _card_display_name(
    card: dict,
    services: CommandServices | None = None,
) -> str:
    if str(card.get("name", "")).strip():
        return str(card.get("name", "")).strip()
    if services is not None:
        return services.reply_templates.render("common.unnamed_character")
    return "未命名角色"


def _format_batch_card_error(card_name: str, error: DiceError) -> str:
    message = str(error)
    # 批量输出本身已经带有角色名；若底层错误也带卡名，这里去掉重复前缀。
    prefix = f"{card_name} "
    if message.startswith(prefix):
        return message[len(prefix):]
    return message


def _select_check_template_key(success_level: str, services: CommandServices) -> str:
    level_template_key = CHECK_TEMPLATE_KEYS.get(success_level)
    if level_template_key is None:
        return "dice.check"

    # 兼容旧版个性化配置：只改 dice.check 时，继续作为所有成功等级的通用模板。
    has_generic_override = services.reply_templates.has_custom_template("dice.check")
    has_level_override = services.reply_templates.has_custom_template(level_template_key)
    if has_generic_override and not has_level_override:
        return "dice.check"
    return level_template_key


def _format_single_details(
    single: SingleRollResult,
    reply_templates: ReplyTemplates,
) -> str:
    details = single.attribute_details + single.dice_details
    if single.calculated_expression != str(single.total):
        details.append(
            reply_templates.render(
                "dice.single_calculation_detail",
                expression=single.calculated_expression,
            )
        )
    return "；".join(details) or reply_templates.render("dice.single_direct_detail")


def _format_plain_result(result: RollResult, reply_templates: ReplyTemplates) -> str:
    if result.repeat_count == 1:
        single = result.results[0]
        return reply_templates.render(
            "dice.plain_single",
            expression=result.original_expression,
            total=single.total,
            details=_format_single_details(single, reply_templates),
        )

    lines = [
        reply_templates.render(
            "dice.plain_repeat_header",
            expression=result.original_expression,
        )
    ]
    lines.extend(
        reply_templates.render(
            "dice.plain_repeat_item",
            index=index,
            total=single.total,
            details=_format_single_details(single, reply_templates),
        )
        for index, single in enumerate(result.results, start=1)
    )
    return "\n".join(lines)
