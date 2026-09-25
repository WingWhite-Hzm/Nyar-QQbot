import re
from collections.abc import Awaitable

from nyar_bot.ai.chat_state import AiChatStateStore
from nyar_bot.core.action import Action
from nyar_bot.core.context import MessageContext
from nyar_bot.core.services import CommandServices
from nyar_bot.storage.json_store import StorageError


AI_COMMAND_PATTERN = re.compile(r"^[./]ai(?:\s+|$)", re.IGNORECASE)


def handle_ai_command(
    context: MessageContext,
    services: CommandServices,
) -> list[Action] | Awaitable[list[Action]] | None:
    """处理当前聊天域的 AI 聊天开关。"""
    argument = _extract_ai_argument(context)
    if argument is None:
        return None

    if not services.ai_config.enabled:
        return [
            Action.reply_text(
                services.reply_templates.render("ai.disabled")
            )
        ]

    if argument == "reset":
        if services.ai_config.backend != "dsh":
            return [
                Action.reply_text(
                    services.reply_templates.render("ai.session.reset_unavailable")
                )
            ]
        return _reset_dsh_session(context, services)

    try:
        state_store = _state_store_from_services(services)
        if argument in {"", "status"}:
            enabled = state_store.is_enabled(context)
            status = "开启" if enabled else "关闭"
            return [
                Action.reply_text(
                    services.reply_templates.render(
                        "ai.switch.status",
                        status=status,
                        enabled=enabled,
                    )
                )
            ]

        if argument == "on":
            state_store.set_enabled(context, True)
            return [
                Action.reply_text(
                    services.reply_templates.render("ai.switch.enabled")
                )
            ]

        if argument == "off":
            state_store.set_enabled(context, False)
            cancel_pending = services.ai_chat_cancel_pending
            if callable(cancel_pending):
                cancel_pending(context)
            return [
                Action.reply_text(
                    services.reply_templates.render("ai.switch.disabled")
                )
            ]
    except (OSError, StorageError, ValueError) as error:
        return [
            Action.reply_text(
                services.reply_templates.render(
                    "ai.switch.state_error",
                    error=error,
                )
            )
        ]

    return [Action.reply_text(services.reply_templates.render("ai.switch.usage"))]


async def _reset_dsh_session(
    context: MessageContext,
    services: CommandServices,
) -> list[Action]:
    reset_session = services.ai_chat_reset_session
    if not callable(reset_session):
        return [
            Action.reply_text(
                services.reply_templates.render("ai.session.reset_failed")
            )
        ]
    try:
        await reset_session(context)
    except Exception:
        return [
            Action.reply_text(
                services.reply_templates.render("ai.session.reset_failed")
            )
        ]
    return [
        Action.reply_text(
            services.reply_templates.render("ai.session.reset_success")
        )
    ]


def _extract_ai_argument(context: MessageContext) -> str | None:
    content = context.clean_content.strip()
    if not AI_COMMAND_PATTERN.match(content):
        return None
    argument = AI_COMMAND_PATTERN.sub("", content, count=1).strip()
    if not argument:
        return ""
    parts = argument.split()
    if len(parts) != 1:
        return argument.lower()
    return parts[0].lower()


def _state_store_from_services(services: CommandServices) -> AiChatStateStore:
    if services.ai_chat_state_store is not None:
        return services.ai_chat_state_store
    return AiChatStateStore(services.ai_config.chat_state_path)
