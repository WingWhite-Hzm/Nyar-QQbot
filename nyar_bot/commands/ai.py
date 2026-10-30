import re
from collections.abc import Awaitable

from nyar_bot.ai.chat_state import AiChatStateStore, chat_domain_key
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
                    + _reply_mode_status(context, services, enabled=enabled)
                )
            ]

        if argument == "on":
            state_store.set_enabled(context, True)
            return [
                Action.reply_text(
                    services.reply_templates.render("ai.switch.enabled")
                    + _reply_mode_status(context, services, enabled=True)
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


def _reply_mode_status(
    context: MessageContext, services: CommandServices, *, enabled: bool,
) -> str:
    config = services.ai_config
    if config.backend != "dsh":
        return ""
    templates = services.reply_templates
    if config.window_reply_enabled and chat_domain_key(context) in config.window_reply_scope_keys:
        if enabled and config.context_decision_enabled and chat_domain_key(context) in config.context_decision_scope_keys:
            return "\n" + templates.render("ai.window.status.decision", interval_seconds=f"{config.window_reply_interval_seconds:g}")
        key = "ai.window.status.enabled" if enabled else "ai.window.status.paused"
        return "\n" + templates.render(key, interval_seconds=f"{config.window_reply_interval_seconds:g}")
    mode_key = "ai.reply.group" if context.is_group_chat() else "ai.reply.private"
    reason_key = "ai.window.status.excluded" if config.window_reply_enabled else "ai.window.status.disabled"
    return "\n" + templates.render(mode_key) + templates.render(reason_key)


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
