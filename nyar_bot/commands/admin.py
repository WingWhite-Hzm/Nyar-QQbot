import re

from nyar_bot.core.action import Action, TargetType
from nyar_bot.core.context import MessageContext
from nyar_bot.core.services import CommandServices
from nyar_bot.storage.message_recorder import MessageRecorder


ADMIN_COMMAND_PATTERN = re.compile(r"^[./]admin(?:\s+|$)", re.IGNORECASE)

TARGET_TYPE_ALIASES: dict[str, TargetType] = {
    "group": "group",
    "群聊": "group",
    "private": "private",
    "单聊": "private",
}

USAGE_TEXT = (
    "管理员指令格式：\n"
    ".admin send group <群OpenID> <消息>\n"
    ".admin send private <用户OpenID> <消息>\n"
    ".admin broadcast group <消息>\n"
    ".admin broadcast private <消息>"
)


def _parse_target_type(value: str) -> TargetType | None:
    return TARGET_TYPE_ALIASES.get(value.lower())


def handle_admin_command(
    context: MessageContext,
    services: CommandServices,
) -> list[Action] | None:
    """
    处理管理员主动消息指令。

    返回 None 表示消息不是管理员指令；返回空列表表示识别到指令，
    但当前消息没有管理员权限，因此保持静默。
    """
    content = context.clean_content.strip()
    if not ADMIN_COMMAND_PATTERN.match(content):
        return None

    # 管理员指令只允许从配置管理员的单聊中发起。
    if not context.can_use_admin_command():
        return []

    message_recorder = services.message_recorder

    command_parts = content.split(maxsplit=2)
    if len(command_parts) < 2:
        return [Action.reply_text(USAGE_TEXT)]

    operation = command_parts[1].lower()

    if operation in {"send", "发送"}:
        return _handle_send(
            content.split(maxsplit=4),
            message_recorder,
        )

    if operation in {"broadcast", "广播"}:
        return _handle_broadcast(
            content.split(maxsplit=3),
            context,
            message_recorder,
        )

    return [Action.reply_text(USAGE_TEXT)]


def _handle_send(
    parts: list[str],
    message_recorder: MessageRecorder | None,
) -> list[Action]:
    if len(parts) != 5:
        return [Action.reply_text(USAGE_TEXT)]

    target_type = _parse_target_type(parts[2])
    target_id = parts[3].strip()
    message = parts[4].strip()

    if target_type is None or not target_id or not message:
        return [Action.reply_text(USAGE_TEXT)]

    if target_type == "private" and message_recorder is not None:
        nickname_matches = message_recorder.find_private_targets_by_nickname(target_id)
        if len(nickname_matches) > 1:
            return [Action.reply_text("该昵称对应多个用户，暂时无法确定发送目标。")]
        if nickname_matches:
            # 昵称解析优先于把输入内容直接视为 OpenID。
            target_id = nickname_matches[0]

    target_name = "群聊" if target_type == "group" else "单聊"
    return [
        Action.send_text(target_type, target_id, message),
        Action.reply_text(f"已提交{target_name}主动消息：{target_id}"),
    ]


def _handle_broadcast(
    parts: list[str],
    context: MessageContext,
    message_recorder: MessageRecorder | None,
) -> list[Action]:
    # broadcast 只需要四段，消息正文中的空格会保留在最后一段。
    if len(parts) != 4:
        return [Action.reply_text(USAGE_TEXT)]

    target_type = _parse_target_type(parts[2])
    message = parts[3].strip()

    if target_type is None or not message:
        return [Action.reply_text(USAGE_TEXT)]

    if message_recorder is None:
        return [Action.reply_text("消息记录器尚未初始化，无法执行广播。")]

    target_ids = message_recorder.list_targets(target_type)

    # 单聊广播不重复发给正在下达指令的管理员本人。
    if target_type == "private":
        target_ids = [target_id for target_id in target_ids if target_id != context.user_id]

    if not target_ids:
        target_name = "群聊" if target_type == "group" else "单聊"
        return [Action.reply_text(f"没有可用的{target_name}广播目标。")]

    actions = [
        Action.send_text(target_type, target_id, message)
        for target_id in target_ids
    ]
    target_name = "群聊" if target_type == "group" else "单聊"
    actions.append(
        Action.reply_text(f"已提交{target_name}广播，共 {len(target_ids)} 个目标。")
    )
    return actions
