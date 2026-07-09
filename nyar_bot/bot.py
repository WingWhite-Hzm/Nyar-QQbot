import botpy
from botpy import logging
from botpy.message import C2CMessage, GroupMessage

from nyar_bot.adapters.botpy_compat import install_group_message_parsers
from nyar_bot.adapters.qq_message import (
    build_c2c_message_context,
    build_group_message_context,
    execute_actions,
)
from nyar_bot.core.context import MessageContext
from nyar_bot.core.deduplicator import MessageDeduplicator
from nyar_bot.core.dispatcher import dispatch_message
from nyar_bot.core.services import CommandServices
from nyar_bot.config import AiConfig
from nyar_bot.storage.message_recorder import MessageRecorder


_log = logging.get_logger()


class NyarClient(botpy.Client):
    """负责接收 QQ 事件，并串联适配层和业务分发层。"""

    def __init__(
        self,
        intents: botpy.Intents,
        admin_openid: str,
        ai_config: AiConfig | None = None,
        message_recorder: MessageRecorder | None = None,
        deduplicator: MessageDeduplicator | None = None,
        **kwargs,
    ):
        super().__init__(intents=intents, **kwargs)
        self.admin_openid = admin_openid
        self.message_recorder = message_recorder or MessageRecorder()
        self.deduplicator = deduplicator or MessageDeduplicator()
        self.command_services = CommandServices(
            message_recorder=self.message_recorder,
            ai_config=ai_config or AiConfig(),
        )

    async def _bot_login(self, token):
        """登录后为旧版 SDK 安装官方新增的群全量消息解析器。"""
        await super()._bot_login(token)
        install_group_message_parsers(self)
        _log.info("已注册 GROUP_MESSAGE_CREATE 群全量消息事件解析器")

    async def on_ready(self):
        _log.info(f"robot 「{self.robot.name}」 on_ready!")

    async def on_group_at_message_create(self, message: GroupMessage):
        """处理 QQ 群 @ 消息。"""
        context = build_group_message_context(message)
        await self._handle_message(message._api, context)

    async def on_group_message_create(self, message: GroupMessage):
        """处理群主授权后的 QQ 群全量消息。"""
        context = build_group_message_context(
            message,
            event_type="group_message_create",
            is_at=False,
        )
        await self._handle_message(message._api, context)

    async def on_c2c_message_create(self, message: C2CMessage):
        """处理 QQ 单聊消息。"""
        context = build_c2c_message_context(message, self.admin_openid)
        await self._handle_message(message._api, context)

    async def _handle_message(self, api, context: MessageContext) -> None:
        """统一执行消息过滤、记录、分发和回复。"""
        if context.is_from_bot:
            _log.debug("忽略机器人发送的消息：%s", context.message_id)
            return

        if self.deduplicator.is_duplicate(context.message_id):
            _log.debug("忽略重复消息：%s", context.message_id)
            return

        self.message_recorder.record(context)
        actions = dispatch_message(context, self.command_services)
        await execute_actions(api, context, actions)
