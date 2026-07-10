import re

from nyar_bot.core.action import Action
from nyar_bot.core.context import MessageContext
from nyar_bot.core.services import CommandServices
from nyar_bot.storage.message_recorder import MessageRecorder


NICKNAME_COMMAND_PATTERN = re.compile(r"^[./]nn(?:\s+|$)", re.IGNORECASE)
MAX_NICKNAME_LENGTH = 20


def handle_nickname_command(
    context: MessageContext,
    services: CommandServices,
) -> list[Action] | None:
    """处理单聊和群聊中的用户自助改名。"""
    content = context.clean_content.strip()
    if not NICKNAME_COMMAND_PATTERN.match(content):
        return None

    message_recorder = services.message_recorder
    if message_recorder is None:
        return [
            Action.reply_text(
                services.reply_templates.render("nickname.recorder_unavailable")
            )
        ]

    parts = content.split(maxsplit=1)
    if len(parts) != 2:
        return [Action.reply_text(_usage_text(services))]

    nickname = parts[1].strip()
    validation_error = _validate_nickname(nickname, services)
    if validation_error:
        return [Action.reply_text(validation_error)]

    if context.is_private_chat():
        return _set_private_nickname(context, nickname, message_recorder, services)

    return _set_group_nickname(context, nickname, message_recorder, services)


def _usage_text(services: CommandServices) -> str:
    return services.reply_templates.render(
        "nickname.usage",
        max_length=MAX_NICKNAME_LENGTH,
    )


def _validate_nickname(nickname: str, services: CommandServices) -> str:
    if not nickname:
        return _usage_text(services)

    if len(nickname) > MAX_NICKNAME_LENGTH:
        return services.reply_templates.render(
            "nickname.too_long",
            max_length=MAX_NICKNAME_LENGTH,
        )

    if any(character.isspace() for character in nickname):
        return services.reply_templates.render("nickname.whitespace")

    return ""


def _set_private_nickname(
    context: MessageContext,
    nickname: str,
    message_recorder: MessageRecorder,
    services: CommandServices,
) -> list[Action]:
    matches = message_recorder.user_store.find_user_ids_by_nickname(nickname)
    conflicts = [user_id for user_id in matches if user_id != context.user_id]
    if conflicts:
        return [
            Action.reply_text(
                services.reply_templates.render("nickname.private_conflict")
            )
        ]

    message_recorder.user_store.set_nickname(context.user_id, nickname)
    return [
        Action.reply_text(
            services.reply_templates.render(
                "nickname.private_updated",
                nickname=nickname,
            )
        )
    ]


def _set_group_nickname(
    context: MessageContext,
    nickname: str,
    message_recorder: MessageRecorder,
    services: CommandServices,
) -> list[Action]:
    group_id = context.group_id or context.chat_id
    matches = message_recorder.group_store.find_member_ids_by_nickname(
        group_id,
        nickname,
    )
    conflicts = [member_id for member_id in matches if member_id != context.user_id]
    if conflicts:
        return [
            Action.reply_text(
                services.reply_templates.render("nickname.group_conflict")
            )
        ]

    message_recorder.group_store.set_member_nickname(
        group_id,
        context.user_id,
        nickname,
    )

    sync_message = _sync_global_nickname_if_empty(
        context,
        nickname,
        message_recorder,
        services,
    )
    return [
        Action.reply_text(
            services.reply_templates.render(
                "nickname.group_updated",
                nickname=nickname,
                sync_message=sync_message,
            )
        )
    ]


def _sync_global_nickname_if_empty(
    context: MessageContext,
    nickname: str,
    message_recorder: MessageRecorder,
    services: CommandServices,
) -> str:
    """群昵称首次设置时，顺手补齐全局昵称，但不破坏全局昵称唯一性。"""
    user = message_recorder.user_store.ensure_user(context.user_id)
    current_global_nickname = str(user.get("nickname", "")).strip()
    if current_global_nickname:
        return ""

    matches = message_recorder.user_store.find_user_ids_by_nickname(nickname)
    conflicts = [user_id for user_id in matches if user_id != context.user_id]
    if conflicts:
        return services.reply_templates.render("nickname.global_sync_conflict")

    # 群聊 member_openid 与单聊 user_openid 同值，因此可以直接写入全局用户表。
    message_recorder.user_store.set_nickname(context.user_id, nickname)
    return services.reply_templates.render("nickname.global_synced")
