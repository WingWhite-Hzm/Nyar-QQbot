import botpy
from botpy import logging
from botpy.message import C2CMessage, GroupMessage

from nyar_bot.core.context import MessageContext
from nyar_bot.core.dispatcher import dispatch_message


_log = logging.get_logger()


def _to_string(value) -> str:
    """将 SDK 中可能为空的字段统一转换为字符串。"""
    return "" if value is None else str(value)


def build_group_message_context(message: GroupMessage) -> MessageContext:
    """将 botpy 群聊事件转换为项目内部的统一消息上下文。"""
    raw_content = message.content
    content = _to_string(raw_content)
    group_id = _to_string(message.group_openid)

    return MessageContext(
        chat_type="group",
        event_type="group_at_message_create",
        chat_id=group_id,
        group_id=group_id,
        user_id=_to_string(message.author.member_openid),
        content=content,
        clean_content=content.strip(),
        message_id=_to_string(message.id),
        message_seq=_to_string(message.msg_seq),
        timestamp=_to_string(message.timestamp),
        is_at=True,
        attachments=list(message.attachments or []),
        raw_content=raw_content,
    )


def build_c2c_message_context(
    message: C2CMessage,
    admin_openid: str = "",
) -> MessageContext:
    """将 botpy 单聊事件转换为项目内部的统一消息上下文。"""
    raw_content = message.content
    content = _to_string(raw_content)
    user_id = _to_string(message.author.user_openid)

    return MessageContext(
        chat_type="private",
        event_type="c2c_message_create",
        chat_id=user_id,
        private_id=user_id,
        user_id=user_id,
        content=content,
        clean_content=content.strip(),
        message_id=_to_string(message.id),
        message_seq=_to_string(message.msg_seq),
        timestamp=_to_string(message.timestamp),
        # 管理权限只会在单聊上下文中赋予，空管理员配置永远不会匹配。
        is_admin=bool(admin_openid) and user_id == admin_openid,
        attachments=list(message.attachments or []),
        raw_content=raw_content,
    )


class NyarClient(botpy.Client):
    def __init__(
        self,
        intents: botpy.Intents,
        admin_openid: str,
        **kwargs,
    ):
        super().__init__(intents=intents, **kwargs)
        self.admin_openid = admin_openid

    async def on_ready(self):
        _log.info(f"robot 「{self.robot.name}」 on_ready!")

    async def on_group_at_message_create(self, message: GroupMessage):
        """
        QQ 群 @ 消息。
        """
        context = build_group_message_context(message)
        reply = dispatch_message(context)

        if reply:
            await message._api.post_group_message(
                group_openid=message.group_openid,
                msg_type=0,
                msg_id=message.id,
                content=reply,
            )

    async def on_c2c_message_create(self, message: C2CMessage):
        """
        QQ 单聊消息。
        """
        context = build_c2c_message_context(message, self.admin_openid)
        reply = dispatch_message(context)

        if reply:
            await message._api.post_c2c_message(
                openid=message.author.user_openid,
                msg_type=0,
                msg_id=message.id,
                content=reply,
            )
