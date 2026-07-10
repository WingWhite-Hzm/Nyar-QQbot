import re

from nyar_bot.ai.chat_state import AiChatStateStore
from nyar_bot.core.action import Action
from nyar_bot.core.context import MessageContext
from nyar_bot.core.services import CommandServices
from nyar_bot.storage.json_store import StorageError


AI_COMMAND_PATTERN = re.compile(r"^[./]ai(?:\s+|$)", re.IGNORECASE)
def handle_ai_command(
    context: MessageContext,
    services: CommandServices,
) -> list[Action] | None:
    """处理当前聊天域的 AI 聊天开关；不再直接调用模型。"""
    return _handle_ai_switch(context, services)


async def handle_ai_command_async(
    context: MessageContext,
    services: CommandServices,
) -> list[Action] | None:
    """异步分发入口保持兼容；开关读写本身是轻量同步操作。"""
    return _handle_ai_switch(context, services)


def _handle_ai_switch(
    context: MessageContext,
    services: CommandServices,
) -> list[Action] | None:
    argument = _extract_ai_argument(context)
    if argument is None:
        return None

    if not services.ai_config.enabled:
        return [
            Action.reply_text(
                services.reply_templates.render("ai.disabled")
            )
        ]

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
