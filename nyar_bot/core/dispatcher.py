from nyar_bot.commands.admin import handle_admin_command
from nyar_bot.commands.ai import handle_ai_command, handle_ai_command_async
from nyar_bot.commands.attributes import handle_attribute_command
from nyar_bot.commands.dice import handle_dice
from nyar_bot.commands.help import handle_help_command
from nyar_bot.commands.jrrp import handle_jrrp_command
from nyar_bot.commands.nickname import handle_nickname_command
from nyar_bot.commands.picture import handle_picture_command
from nyar_bot.core.action import Action
from nyar_bot.core.command_registry import CommandRegistry, RegisteredCommand
from nyar_bot.core.context import MessageContext
from nyar_bot.core.services import CommandServices


def _build_command_registry(ai_handler) -> CommandRegistry:
    """同步/异步分发表只替换 AI 入口，其余命令顺序保持一致。"""
    return CommandRegistry(
        [
            RegisteredCommand("help", handle_help_command),
            RegisteredCommand("admin", handle_admin_command),
            RegisteredCommand("ai", ai_handler),
            RegisteredCommand("nickname", handle_nickname_command),
            RegisteredCommand("attributes", handle_attribute_command),
            RegisteredCommand("picture", handle_picture_command),
            RegisteredCommand("jrrp", handle_jrrp_command),
            RegisteredCommand("dice", handle_dice),
        ]
    )


DEFAULT_COMMAND_REGISTRY = _build_command_registry(handle_ai_command)
ASYNC_COMMAND_REGISTRY = _build_command_registry(handle_ai_command_async)


def dispatch_message(
    context: MessageContext,
    services: CommandServices | None = None,
    registry: CommandRegistry = DEFAULT_COMMAND_REGISTRY,
) -> list[Action]:
    """通过指令注册表分发标准化消息上下文。"""
    if not context.clean_content.strip():
        return []

    return registry.dispatch(context, services or CommandServices())


async def dispatch_message_async(
    context: MessageContext,
    services: CommandServices | None = None,
    registry: CommandRegistry = ASYNC_COMMAND_REGISTRY,
) -> list[Action]:
    """Bot 事件循环使用的异步分发入口，避免阻塞式命令卡住后续消息。"""
    if not context.clean_content.strip():
        return []

    return await registry.dispatch_async(context, services or CommandServices())
