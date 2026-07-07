import re

from nyar_bot.core.action import Action
from nyar_bot.core.attribute_aliases import (
    canonical_attribute_name,
    canonicalize_attribute_items,
    find_attribute,
)
from nyar_bot.core.context import MessageContext
from nyar_bot.core.services import CommandServices


ATTRIBUTE_COMMAND_PATTERN = re.compile(r"^[./]st(?:\s+|$)", re.IGNORECASE)
ASSIGNMENT_AT_PATTERN = re.compile(
    r"\s*([A-Za-z_\u4e00-\u9fff][A-Za-z0-9_\u4e00-\u9fff]*?)(\d+)"
)
IMPORT_USAGE_TEXT = "角色卡导入格式错误，请使用：.st 角色名-力量40str40 或 .st 力量40str40"
MAX_ATTRIBUTE_COUNT = 100
MAX_ATTRIBUTE_NAME_LENGTH = 20
MAX_ATTRIBUTE_VALUE = 1_000_000
MAX_CARD_NAME_LENGTH = 60


def handle_attribute_command(
    context: MessageContext,
    services: CommandServices,
) -> list[Action] | None:
    """处理当前窗口默认角色卡；带角色名的 .st 会新建独立角色卡。"""
    content = context.clean_content.strip()
    if not ATTRIBUTE_COMMAND_PATTERN.match(content):
        return None

    recorder = services.message_recorder
    if recorder is None:
        return [Action.reply_text("消息记录器尚未初始化，无法操作属性。")]

    arguments = ATTRIBUTE_COMMAND_PATTERN.sub("", content, count=1).strip()
    parts = arguments.split()
    if not arguments or parts[0].lower() == "show":
        requested_name = parts[1] if len(parts) == 2 else ""
        return _show_attributes(context, services, requested_name)

    operation = parts[0].lower()
    if operation == "clr":
        deleted_count = recorder.clear_character_cards(context)
        return [Action.reply_text(f"已删除当前作用域下你的 {deleted_count} 张角色卡。")]

    if operation == "del":
        if len(parts) < 2:
            return [Action.reply_text("角色卡删除格式：.st del <序号|card_id|角色名> [更多目标...]")]
        result = recorder.delete_character_cards(context, parts[1:])
        message_parts = [f"已删除 {result['deleted']} 张角色卡。"]
        if result["ambiguous"]:
            message_parts.append(
                "以下角色名对应多张角色卡，请改用序号或 card_id："
                + "，".join(result["ambiguous"])
            )
        if result["forbidden"]:
            message_parts.append(
                "以下角色卡不属于你，未删除：" + "，".join(result["forbidden"])
            )
        if result["not_found"]:
            message_parts.append(
                "未找到以下角色卡：" + "，".join(result["not_found"])
            )
        return [Action.reply_text("\n".join(message_parts))]

    try:
        card_name, assignment_text = _extract_card_name_and_assignment_text(
            arguments,
            context,
            recorder,
        )
    except ValueError:
        return [Action.reply_text(IMPORT_USAGE_TEXT)]

    card_name_error = _validate_card_name(card_name)
    if card_name_error:
        return [Action.reply_text(card_name_error)]

    try:
        parsed_assignments = parse_attribute_assignments(assignment_text)
    except ValueError:
        return [Action.reply_text(IMPORT_USAGE_TEXT)]

    canonical_attributes = canonicalize_attribute_items(
        (name, value) for name, _, value in parsed_assignments
    )
    if len(canonical_attributes) > MAX_ATTRIBUTE_COUNT:
        return [Action.reply_text(f"属性数量不能超过 {MAX_ATTRIBUTE_COUNT} 项。")]

    attributes: dict[str, int] = {}
    assignments: dict[str, int] = {}
    for name, value in canonical_attributes.items():
        if abs(value) > MAX_ATTRIBUTE_VALUE:
            return [Action.reply_text(f"属性值过大：{name}")]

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


def _show_attributes(
    context: MessageContext,
    services: CommandServices,
    requested_name: str,
) -> list[Action]:
    recorder = services.message_recorder
    attributes = recorder.get_attributes(context)

    if not attributes:
        return [Action.reply_text("当前人物还没有录入属性。")]

    if requested_name:
        match = find_attribute(attributes, requested_name)
        if match is None:
            return [Action.reply_text(f"未找到属性：{requested_name}")]
        attributes = {match[0]: match[1]}

    summary = "，".join(f"{key}={value}" for key, value in attributes.items())
    reply = services.reply_templates.render(
        "attribute.show",
        name=recorder.get_character_card_display_name(context),
        attributes=summary,
    )
    return [Action.reply_text(reply)]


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


def _validate_card_name(card_name: str) -> str:
    if not card_name:
        return ""
    if len(card_name) > MAX_CARD_NAME_LENGTH:
        return f"角色名过长，最多允许 {MAX_CARD_NAME_LENGTH} 个字符。"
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
