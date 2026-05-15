import botpy
from botpy import logging
from botpy.message import C2CMessage, GroupMessage, Message

from nyar_bot.core.dispatcher import dispatch_message


_log = logging.get_logger()


class NyarClient(botpy.Client):
    async def on_ready(self):
        _log.info(f"robot 「{self.robot.name}」 on_ready!")

    async def on_at_message_create(self, message: Message):
        """
        频道 @ 消息。
        """
        reply = dispatch_message(message.content)

        if reply:
            await message.reply(content=reply)

    async def on_group_at_message_create(self, message: GroupMessage):
        """
        QQ 群 @ 消息。
        """
        reply = dispatch_message(message.content)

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
        reply = dispatch_message(message.content)

        if reply:
            await message._api.post_c2c_message(
                openid=message.author.user_openid,
                msg_type=0,
                msg_id=message.id,
                content=reply,
            )