"""骰点命令编排：获取当前域角色卡、生成回复动作并写回理智。"""

import random

from nyar_bot.core.action import Action
from nyar_bot.core.context import MessageContext
from nyar_bot.core.reply_templates import ReplyTemplates
from nyar_bot.core.services import CommandServices
from nyar_bot.dice.checks import roll_d100_check, roll_opposed_check, roll_sanity_check
from nyar_bot.dice.constants import (
    CHECK_COMMAND_PATTERN,
    CHECK_TEMPLATE_KEYS,
    DICE_COMMAND_PATTERN,
    OPPOSED_COMMAND_PATTERN,
    SANITY_COMMAND_PATTERN,
)
from nyar_bot.dice.expression import roll_expression
from nyar_bot.dice.models import (
    CheckResult,
    DiceError,
    OpposedResult,
    RollResult,
    SanityLossSpec,
    SanityResult,
    SingleRollResult,
)
from nyar_bot.dice.requests import (
    build_check_request,
    build_sanity_request,
    parse_check_request,
    parse_opposed_request,
    parse_roll_request,
    parse_sanity_loss_spec,
    parse_sanity_request,
    split_check_arguments,
    split_sanity_arguments,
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
        recorder.get_reply_display_name(context)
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
        role_name, attribute_spec = split_check_arguments(arguments.strip())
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
        role_name, loss_spec_text = split_sanity_arguments(arguments)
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
            request = build_sanity_request(card, loss_spec)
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
            request = build_check_request(card, attribute_spec)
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
        for single in result.results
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
