import inspect
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass

from nyar_bot.core.action import Action
from nyar_bot.core.context import MessageContext
from nyar_bot.core.services import CommandServices


CommandResult = list[Action] | None
CommandHandler = Callable[
    [MessageContext, CommandServices],
    CommandResult | Awaitable[CommandResult],
]


@dataclass(frozen=True, slots=True)
class RegisteredCommand:
    """指令名称及对应处理器。"""

    name: str
    handler: CommandHandler


class CommandRegistry:
    """按注册顺序匹配消息的指令处理器。"""

    def __init__(self, commands: Iterable[RegisteredCommand] = ()):
        self._commands: list[RegisteredCommand] = []
        for command in commands:
            self.register(command.name, command.handler)

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(command.name for command in self._commands)

    def register(self, name: str, handler: CommandHandler) -> None:
        normalized_name = name.strip()
        if not normalized_name:
            raise ValueError("指令注册名称不能为空")

        if normalized_name in self.names:
            raise ValueError(f"指令已经注册：{normalized_name}")

        self._commands.append(
            RegisteredCommand(name=normalized_name, handler=handler)
        )

    def dispatch(
        self,
        context: MessageContext,
        services: CommandServices,
    ) -> list[Action]:
        for command in self._commands:
            actions = command.handler(context, services)
            if inspect.isawaitable(actions):
                close = getattr(actions, "close", None)
                if close is not None:
                    close()
                raise RuntimeError("异步命令处理器需要通过 dispatch_async 调用")
            if actions is not None:
                return actions

        return []

    async def dispatch_async(
        self,
        context: MessageContext,
        services: CommandServices,
    ) -> list[Action]:
        """支持异步命令处理器；普通同步命令会按原样执行。"""
        for command in self._commands:
            actions = command.handler(context, services)
            if inspect.isawaitable(actions):
                actions = await actions
            if actions is not None:
                return actions

        return []
