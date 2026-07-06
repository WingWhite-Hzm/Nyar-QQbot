import botpy
from botpy import logging
from botpy.message import C2CMessage, GroupMessage

from nyar_bot.adapters.qq_message import (
    build_c2c_message_context,
    build_group_message_context,
    execute_actions,
)
from nyar_bot.core.dispatcher import dispatch_message
from nyar_bot.storage.message_recorder import MessageRecorder


_log = logging.get_logger()


class NyarClient(botpy.Client):
    """负责接收 QQ 事件，并串联适配层和业务分发层。"""

    def __init__(
        self,
        intents: botpy.Intents,
        admin_openid: str,
        message_recorder: MessageRecorder | None = None,
        **kwargs,
    ):
        super().__init__(intents=intents, **kwargs)
        self.admin_openid = admin_openid
        self.message_recorder = message_recorder or MessageRecorder()

    async def on_ready(self):
        _log.info(f"robot 「{self.robot.name}」 on_ready!")

    async def on_group_at_message_create(self, message: GroupMessage):
        """处理 QQ 群 @ 消息。"""
        context = build_group_message_context(message)
        self.message_recorder.record(context)
        actions = dispatch_message(context, self.message_recorder)
        await execute_actions(message._api, context, actions)

    async def on_c2c_message_create(self, message: C2CMessage):
        """处理 QQ 单聊消息。"""
        context = build_c2c_message_context(message, self.admin_openid)
        self.message_recorder.record(context)
        actions = dispatch_message(context, self.message_recorder)
        await execute_actions(message._api, context, actions)
