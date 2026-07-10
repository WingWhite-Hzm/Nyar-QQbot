import re
import random

from nyar_bot.commands.dice import DiceError, calculate_single_formula
from nyar_bot.core.action import Action
from nyar_bot.core.attribute_aliases import (
    canonical_attribute_name,
    canonicalize_attribute_items,
    find_attribute,
)
from nyar_bot.core.context import MessageContext
from nyar_bot.core.services import CommandServices


ATTRIBUTE_COMMAND_PATTERN = re.compile(r"^[./]st(?:\s+|$)", re.IGNORECASE)
ADD_COMMAND_PATTERN = re.compile(r"^[./]add(?:\s+|$)", re.IGNORECASE)
ASSIGNMENT_AT_PATTERN = re.compile(
    r"\s*([A-Za-z_\u4e00-\u9fff][A-Za-z0-9_\u4e00-\u9fff]*?)(\d+)"
)
MAX_ATTRIBUTE_COUNT = 100
MAX_ATTRIBUTE_NAME_LENGTH = 20
MAX_ATTRIBUTE_VALUE = 1_000_000
MAX_CARD_NAME_LENGTH = 60


def handle_attribute_command(
    context: MessageContext,
    services: CommandServices,
) -> list[Action] | None:
    """处理角色卡录入、查看、删除和属性变动命令。"""
    content = context.clean_content.strip()
    if ADD_COMMAND_PATTERN.match(content):
        return _handle_add_command(context, services, content)

    if not ATTRIBUTE_COMMAND_PATTERN.match(content):
        return None

    recorder = services.message_recorder
    if recorder is None:
        return [
            Action.reply_text(
                services.reply_templates.render("attribute.recorder_unavailable")
            )
        ]

    arguments = ATTRIBUTE_COMMAND_PATTERN.sub("", content, count=1).strip()
    parts = arguments.split()
    if not arguments:
        return [
            Action.reply_text(
                services.reply_templates.render("attribute.show_usage")
            )
        ]

    operation = parts[0].lower()
    if operation == "list":
        return _list_character_cards(context, services)

    if operation == "show":
        return _show_attributes(context, services, parts[1:])

    if operation == "clr":
        deleted_count = recorder.clear_character_cards(context)
        return [
            Action.reply_text(
                services.reply_templates.render(
                    "attribute.clear_success",
                    count=deleted_count,
                )
            )
        ]

    if operation == "del":
        if len(parts) < 2:
            return [
                Action.reply_text(
                    services.reply_templates.render("attribute.delete_usage")
                )
            ]
        result = recorder.delete_character_cards(context, parts[1:])
        message_parts = [
            services.reply_templates.render(
                "attribute.delete_summary",
                count=result["deleted"],
            )
        ]
        if result["ambiguous"]:
            message_parts.append(
                services.reply_templates.render(
                    "attribute.delete_ambiguous",
                    names="，".join(result["ambiguous"]),
                )
            )
        if result["forbidden"]:
            message_parts.append(
                services.reply_templates.render(
                    "attribute.delete_forbidden",
                    names="，".join(result["forbidden"]),
                )
            )
        if result["not_found"]:
            message_parts.append(
                services.reply_templates.render(
                    "attribute.delete_not_found",
                    names="，".join(result["not_found"]),
                )
            )
        return [Action.reply_text("\n".join(message_parts))]

    try:
        card_name, assignment_text = _extract_card_name_and_assignment_text(
            arguments,
            context,
            recorder,
        )
    except ValueError:
        return [
            Action.reply_text(
                services.reply_templates.render("attribute.import_usage")
            )
        ]

    card_name_error = _validate_card_name(card_name, services)
    if card_name_error:
        return [Action.reply_text(card_name_error)]

    try:
        parsed_assignments = parse_attribute_assignments(assignment_text)
    except ValueError:
        return [
            Action.reply_text(
                services.reply_templates.render("attribute.import_usage")
            )
        ]

    canonical_attributes = canonicalize_attribute_items(
        (name, value) for name, _, value in parsed_assignments
    )
    if len(canonical_attributes) > MAX_ATTRIBUTE_COUNT:
        return [
            Action.reply_text(
                services.reply_templates.render(
                    "attribute.count_too_large",
                    max_count=MAX_ATTRIBUTE_COUNT,
                )
            )
        ]

    attributes: dict[str, int] = {}
    assignments: dict[str, int] = {}
    for name, value in canonical_attributes.items():
        if abs(value) > MAX_ATTRIBUTE_VALUE:
            return [
                Action.reply_text(
                    services.reply_templates.render(
                        "attribute.value_too_large",
                        attribute=name,
                    )
                )
            ]

        # 同义属性会合并到规范主名，例如 san/san值/理智值 都保存为“理智”。
        attributes[name] = value
        assignments[name] = value
    card = recorder.save_attributes(context, attributes, card_name=card_name)

    name = str(card.get("name", "")).strip() or recorder.get_character_card_display_name(context)
    summary = "，".join(f"{key}={value}" for key, value in assignments.items())
    reply = services.reply_templates.render(
        "attribute.updated",
        name=name,
        count=len(assignments),
        attributes=summary,
    )
    return [Action.reply_text(reply)]


def _handle_add_command(
    context: MessageContext,
    services: CommandServices,
    content: str,
) -> list[Action]:
    recorder = services.message_recorder
    if recorder is None:
        return [
            Action.reply_text(
                services.reply_templates.render(
                    "attribute.change_recorder_unavailable"
                )
            )
        ]

    arguments = ADD_COMMAND_PATTERN.sub("", content, count=1).strip()
    parts = arguments.split()
    if len(parts) < 2:
        return [
            Action.reply_text(
                services.reply_templates.render("attribute.add_usage")
            )
        ]

    role_name = " ".join(parts[:-2]).strip()
    attribute_name = parts[-2]
    change_expression = parts[-1]

    card, error = _resolve_mutable_card(context, recorder, role_name, services)
    if error:
        return [Action.reply_text(error)]

    card_name = _card_name(card, services)
    attributes = _card_attributes(card)
    match = find_attribute(attributes, attribute_name)
    if match is None:
        return [
            Action.reply_text(
                services.reply_templates.render(
                    "attribute.not_found",
                    card_name=card_name,
                    attribute=attribute_name,
                )
            )
        ]

    saved_name, old_value = match
    try:
        delta, detail = calculate_attribute_delta(
            change_expression,
            reply_templates=services.reply_templates,
        )
    except ValueError as error:
        return [
            Action.reply_text(
                services.reply_templates.render(
                    "attribute.change_invalid",
                    error=error,
                )
            )
        ]

    new_value = old_value + delta
    if abs(new_value) > MAX_ATTRIBUTE_VALUE:
        return [
            Action.reply_text(
                services.reply_templates.render(
                    "attribute.value_too_large",
                    attribute=saved_name,
                )
            )
        ]

    attributes[saved_name] = new_value
    recorder.save_character_card_attributes(str(card.get("card_id", "")), attributes)
    reply = services.reply_templates.render(
        "attribute.changed",
        name=card_name,
        attribute=saved_name,
        old_value=old_value,
        change=delta,
        change_expression=change_expression,
        new_value=new_value,
        details=detail,
    )
    return [Action.reply_text(reply.rstrip())]


def _show_attributes(
    context: MessageContext,
    services: CommandServices,
    arguments: list[str],
) -> list[Action]:
    recorder = services.message_recorder
    cards = recorder.get_accessible_character_cards(context)

    if not arguments:
        return [
            Action.reply_text(
                services.reply_templates.render("attribute.show_usage")
            )
        ]

    if arguments[0].casefold() == "@all":
        if len(arguments) != 2:
            return [
                Action.reply_text(
                    services.reply_templates.render("attribute.show_all_usage")
                )
            ]
        if not cards:
            return [
                Action.reply_text(
                    services.reply_templates.render("attribute.no_viewable_cards")
                )
            ]
        return _show_attribute_for_all_cards(cards, arguments[1], services)

    if not cards:
        return [
            Action.reply_text(
                services.reply_templates.render("attribute.no_viewable_cards")
            )
        ]

    card, requested_name, error = _resolve_show_target(
        context,
        recorder,
        arguments,
        services,
    )
    if error:
        return [Action.reply_text(error)]

    attributes = _card_attributes(card)
    card_name = _card_name(card, services)
    if not attributes:
        return [
            Action.reply_text(
                services.reply_templates.render(
                    "attribute.empty",
                    card_name=card_name,
                )
            )
        ]

    if requested_name:
        match = find_attribute(attributes, requested_name)
        if match is None:
            return [
                Action.reply_text(
                    services.reply_templates.render(
                        "attribute.not_found",
                        card_name=card_name,
                        attribute=requested_name,
                    )
                )
            ]
        attributes = {match[0]: match[1]}

    summary = "，".join(f"{key}={value}" for key, value in attributes.items())
    reply = services.reply_templates.render(
        "attribute.show",
        name=card_name,
        attributes=summary,
    )
    return [Action.reply_text(reply)]


def _list_character_cards(
    context: MessageContext,
    services: CommandServices,
) -> list[Action]:
    recorder = services.message_recorder
    cards = recorder.get_accessible_character_cards(context)

    if not cards:
        return [
            Action.reply_text(
                services.reply_templates.render("attribute.no_accessible_cards")
            )
        ]

    lines = [services.reply_templates.render("attribute.list_header")]
    for index, card in enumerate(cards, start=1):
        card_id = str(card.get("card_id", "")).strip()
        attributes = _card_attributes(card)
        scope = str(card.get("scope", "")).strip()
        scope_name = "群聊" if scope == "group" else "私聊"
        lines.append(
            services.reply_templates.render(
                "attribute.list_item",
                index=index,
                card_name=_card_name(card, services),
                scope=scope,
                scope_name=scope_name,
                count=len(attributes),
                card_id=card_id,
            )
        )

    return [Action.reply_text("\n".join(lines))]


def _show_attribute_for_all_cards(
    cards: list[dict],
    requested_name: str,
    services: CommandServices,
) -> list[Action]:
    lines = [
        services.reply_templates.render(
            "attribute.show_all_header",
            attribute=requested_name,
        )
    ]

    for index, card in enumerate(cards, start=1):
        attributes = _card_attributes(card)
        match = find_attribute(attributes, requested_name)
        if match is None:
            lines.append(
                services.reply_templates.render(
                    "attribute.show_all_missing",
                    index=index,
                    card_name=_card_name(card, services),
                    attribute=requested_name,
                )
            )
            continue

        attribute_name, value = match
        lines.append(
            services.reply_templates.render(
                "attribute.show_all_item",
                index=index,
                card_name=_card_name(card, services),
                attribute=attribute_name,
                requested_attribute=requested_name,
                value=value,
            )
        )

    return [Action.reply_text("\n".join(lines))]


def _resolve_mutable_card(
    context: MessageContext,
    recorder,
    role_name: str,
    services: CommandServices,
) -> tuple[dict, str]:
    """定位可修改的角色卡；省略角色名时沿用 .rd 的默认选卡规则。"""
    if role_name:
        card = recorder.resolve_accessible_character_card(context, role_name)
        if card == "ambiguous":
            return {}, services.reply_templates.render("attribute.card_ambiguous")
        if card is None:
            return {}, services.reply_templates.render(
                "attribute.card_not_found",
                selector=role_name,
            )
    else:
        owned_cards = recorder.get_owned_accessible_character_cards(context)
        card = owned_cards[0] if len(owned_cards) == 1 else recorder.get_current_character_card(context)
        if card is None:
            return {}, services.reply_templates.render("attribute.no_mutable_cards")

    if str(card.get("owner_openid", "")).strip() != context.user_id:
        return {}, services.reply_templates.render(
            "attribute.card_forbidden",
            card_name=_card_name(card, services),
        )
    return card, ""


def calculate_attribute_delta(
    expression: str,
    rng: random.Random | None = None,
    reply_templates=None,
) -> tuple[int, str]:
    """计算 .add 的属性变动值；不支持 #，D 表达式沿用骰点正整数骰数规则。"""
    expression = expression.strip()
    if not expression:
        raise ValueError("变动值不能为空")
    if "#" in expression:
        raise ValueError("变动值不支持 # 奖惩骰或多轮骰点")

    try:
        result = calculate_single_formula(expression, rng or random.Random())
    except DiceError as error:
        raise ValueError(str(error)) from error

    delta = int(result.total)
    if result.total != delta:
        raise ValueError("变动值必须计算为整数")
    if abs(delta) > MAX_ATTRIBUTE_VALUE:
        raise ValueError(f"变动值过大，绝对值不能超过 {MAX_ATTRIBUTE_VALUE}")

    detail_parts = []
    if result.dice_details:
        dice_details = "；".join(result.dice_details)
        detail_parts.append(
            reply_templates.render(
                "attribute.delta_dice_detail",
                details=dice_details,
            )
            if reply_templates is not None
            else f"变动骰：{dice_details}"
        )
    if (
        result.calculated_expression != str(result.total)
        or result.resolved_expression != result.calculated_expression
    ):
        detail_parts.append(
            reply_templates.render(
                "attribute.delta_calculation_detail",
                expression=result.calculated_expression,
            )
            if reply_templates is not None
            else f"计算={result.calculated_expression}"
        )
    direct_detail = (
        reply_templates.render("attribute.delta_direct")
        if reply_templates is not None
        else "直接取值"
    )
    return delta, "；".join(detail_parts) or direct_detail


def _resolve_show_target(
    context: MessageContext,
    recorder,
    arguments: list[str],
    services: CommandServices,
) -> tuple[dict, str, str]:
    """解析 show 参数；角色卡必须唯一，属性名只允许额外占用最后一段。"""
    selector = " ".join(arguments).strip()
    card = recorder.resolve_accessible_character_card(context, selector)
    if isinstance(card, dict):
        return card, "", ""
    full_selector_was_ambiguous = card == "ambiguous"

    if len(arguments) >= 2:
        selector = " ".join(arguments[:-1]).strip()
        requested_name = arguments[-1]
        card = recorder.resolve_accessible_character_card(context, selector)
        if isinstance(card, dict):
            return card, requested_name, ""

    if card == "ambiguous" or full_selector_was_ambiguous:
        return {}, "", services.reply_templates.render("attribute.card_ambiguous")
    return {}, "", services.reply_templates.render(
        "attribute.card_not_found",
        selector=" ".join(arguments),
    )


def _card_attributes(card: dict) -> dict[str, int]:
    attributes = card.get("attributes", {})
    if not isinstance(attributes, dict):
        return {}
    return {str(key): int(value) for key, value in attributes.items()}


def _card_name(card: dict, services: CommandServices) -> str:
    return str(card.get("name", "")).strip() or services.reply_templates.render(
        "common.unnamed_character"
    )


def _extract_card_name_and_assignment_text(
    arguments: str,
    context: MessageContext,
    recorder,
) -> tuple[str, str]:
    """识别 .st 角色名-属性...；无角色名时使用当前昵称作为角色名。"""
    arguments = arguments.strip()
    if not arguments:
        raise ValueError("缺少角色卡导入内容")

    if "-" not in arguments:
        if any(character.isspace() for character in arguments):
            raise ValueError("无角色名导入不能使用空格分隔属性")
        return recorder.get_display_name(context), arguments

    card_name, assignment_text = arguments.split("-", maxsplit=1)
    card_name = card_name.strip()
    assignment_text = assignment_text.strip()
    try:
        parse_attribute_assignments(assignment_text)
    except ValueError:
        raise ValueError("角色卡属性格式错误")
    if not card_name:
        raise ValueError("角色名不能为空")
    return card_name, assignment_text


def _validate_card_name(card_name: str, services: CommandServices) -> str:
    if not card_name:
        return ""
    if len(card_name) > MAX_CARD_NAME_LENGTH:
        return services.reply_templates.render(
            "attribute.card_name_too_long",
            max_length=MAX_CARD_NAME_LENGTH,
        )
    return ""


def parse_attribute_assignments(text: str) -> list[tuple[str, str, int]]:
    """解析空格分隔或连续书写的属性，如 力量40str40敏捷50。"""
    assignments: list[tuple[str, str, int]] = []
    position = 0
    while position < len(text):
        match = ASSIGNMENT_AT_PATTERN.match(text, position)
        if not match:
            raise ValueError("属性录入格式错误")

        name = canonical_attribute_name(match.group(1))
        value_text = match.group(2)
        operation_sign = ""

        if len(name) > MAX_ATTRIBUTE_NAME_LENGTH:
            raise ValueError(f"属性名过长：{name}")

        value = int(value_text)
        if abs(value) > MAX_ATTRIBUTE_VALUE:
            raise ValueError(f"属性值过大：{name}")

        assignments.append((name, operation_sign, value))
        position = match.end()

    if not assignments:
        raise ValueError("属性录入格式错误")
    return assignments
