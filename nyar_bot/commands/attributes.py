import re

from nyar_bot.core.action import Action
from nyar_bot.core.context import MessageContext
from nyar_bot.core.services import CommandServices


ATTRIBUTE_COMMAND_PATTERN = re.compile(r"^[./]st(?:\s+|$)", re.IGNORECASE)
ASSIGNMENT_PATTERN = re.compile(
    r"^([A-Za-z_\u4e00-\u9fff][A-Za-z0-9_\u4e00-\u9fff]*?)([-+]?)(\d+)$"
)
MAX_ATTRIBUTE_COUNT = 100
MAX_ATTRIBUTE_NAME_LENGTH = 20
MAX_ATTRIBUTE_VALUE = 1_000_000


def handle_attribute_command(
    context: MessageContext,
    services: CommandServices,
) -> list[Action] | None:
    """处理当前单聊或群聊人物的简化 COC 属性卡。"""
    content = context.clean_content.strip()
    if not ATTRIBUTE_COMMAND_PATTERN.match(content):
        return None

    recorder = services.message_recorder
    if recorder is None:
        return [Action.reply_text("消息记录器尚未初始化，无法操作属性。")]

    parts = content.split()
    if len(parts) == 1 or parts[1].lower() == "show":
        requested_name = parts[2] if len(parts) == 3 else ""
        return _show_attributes(context, services, requested_name)

    operation = parts[1].lower()
    if operation == "clr":
        recorder.save_attributes(context, {})
        return [Action.reply_text("已清空当前人物的全部属性。")]

    if operation == "del":
        if len(parts) < 3:
            return [Action.reply_text("属性删除格式：.st del <属性> [属性...]")]
        attributes = recorder.get_attributes(context)
        for attribute_name in parts[2:]:
            _delete_attribute_case_insensitive(attributes, attribute_name)
        recorder.save_attributes(context, attributes)
        return [Action.reply_text("已删除指定属性。")]

    parsed_assignments: list[tuple[str, str, int]] = []
    for raw_assignment in parts[1:]:
        match = ASSIGNMENT_PATTERN.fullmatch(raw_assignment)
        if not match:
            return [
                Action.reply_text(
                    "属性录入格式错误，请使用：.st 侦查60 力量50"
                )
            ]

        name = match.group(1)
        operation_sign = match.group(2)
        value = int(match.group(3))
        if len(name) > MAX_ATTRIBUTE_NAME_LENGTH:
            return [Action.reply_text(f"属性名过长：{name}")]
        if abs(value) > MAX_ATTRIBUTE_VALUE:
            return [Action.reply_text(f"属性值过大：{name}")]
        parsed_assignments.append((name, operation_sign, value))

    attributes = recorder.get_attributes(context)
    incoming_names = {name for name, _, _ in parsed_assignments}
    if len(set(attributes) | incoming_names) > MAX_ATTRIBUTE_COUNT:
        return [Action.reply_text(f"属性数量不能超过 {MAX_ATTRIBUTE_COUNT} 项。")]

    assignments: dict[str, int] = {}
    for name, operation_sign, value in parsed_assignments:
        current_value = _get_attribute_case_insensitive(attributes, name)
        if operation_sign == "+":
            value = current_value + value
        elif operation_sign == "-":
            value = current_value - value

        if abs(value) > MAX_ATTRIBUTE_VALUE:
            return [Action.reply_text(f"属性值过大：{name}")]

        # 新录入的同名属性会覆盖旧值，并统一保留本次输入的大小写。
        _delete_attribute_case_insensitive(attributes, name)
        attributes[name] = value
        assignments[name] = value
    recorder.save_attributes(context, attributes)

    name = recorder.get_display_name(context)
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

    if requested_name:
        matches = [
            (name, value)
            for name, value in attributes.items()
            if name.casefold() == requested_name.casefold()
        ]
        if not matches:
            return [Action.reply_text(f"未找到属性：{requested_name}")]
        attributes = dict(matches)

    if not attributes:
        return [Action.reply_text("当前人物还没有录入属性。")]

    summary = "，".join(f"{key}={value}" for key, value in attributes.items())
    reply = services.reply_templates.render(
        "attribute.show",
        name=recorder.get_display_name(context),
        attributes=summary,
    )
    return [Action.reply_text(reply)]


def _delete_attribute_case_insensitive(
    attributes: dict[str, int],
    attribute_name: str,
) -> None:
    normalized_name = attribute_name.casefold()
    for saved_name in list(attributes):
        if saved_name.casefold() == normalized_name:
            attributes.pop(saved_name)


def _get_attribute_case_insensitive(
    attributes: dict[str, int],
    attribute_name: str,
) -> int:
    normalized_name = attribute_name.casefold()
    for saved_name, value in attributes.items():
        if saved_name.casefold() == normalized_name:
            return int(value)
    return 0
