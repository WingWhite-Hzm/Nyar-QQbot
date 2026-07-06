import botpy
from botpy import logging
from botpy.message import C2CMessage, GroupMessage

from nyar_bot.core.action import Action, TargetType
from nyar_bot.core.context import MessageContext
from nyar_bot.core.dispatcher import dispatch_message


_log = logging.get_logger()


def _to_string(value) -> str:
    """将 SDK 中可能为空的字段统一转换为字符串。"""
    return "" if value is None else str(value)


class ActionExecutionError(Exception):
    """动作内容无法由 QQ 适配层执行。"""


async def _send_text(
    api,
    target_type: TargetType,
    target_id: str,
    content: str,
    reply_message_id: str = "",
    reply_sequence: int = 1,
) -> None:
    """根据目标类型调用对应的 QQ 文字消息接口。"""
    if not target_id:
        raise ActionExecutionError("文字动作缺少目标 ID")

    if not content:
        raise ActionExecutionError("文字动作缺少消息内容")

    common_arguments = {
        "msg_type": 0,
        "content": content,
    }

    # msg_id 仅用于回复当前消息；主动发送时不能携带来源消息 ID。
    if reply_message_id:
        common_arguments["msg_id"] = reply_message_id
        common_arguments["msg_seq"] = reply_sequence

    if target_type == "group":
        await api.post_group_message(
            group_openid=target_id,
            **common_arguments,
        )
        return

    if target_type == "private":
        await api.post_c2c_message(
            openid=target_id,
            **common_arguments,
        )
        return

    raise ActionExecutionError(f"不支持的文字动作目标类型：{target_type}")


async def execute_actions(
    api,
    context: MessageContext,
    actions: list[Action],
) -> None:
    """按顺序将业务动作转换为 QQ API 调用。"""
    reply_sequence = 1

    for action in actions:
        if action.type == "none":
            continue

        if action.type == "reply_text":
            await _send_text(
                api=api,
                target_type=context.chat_type,
                target_id=context.chat_id,
                content=action.content,
                reply_message_id=context.message_id,
                reply_sequence=reply_sequence,
            )
            # 同一来源消息的多次回复必须使用不同序号，否则 QQ 会判定重复。
            reply_sequence += 1
            continue

        if action.type == "send_text":
            if not action.target_type:
                raise ActionExecutionError("主动文字动作缺少目标类型")

            await _send_text(
                api=api,
                target_type=action.target_type,
                target_id=action.target_id,
                content=action.content,
            )
            continue

        raise ActionExecutionError(f"尚未实现的动作类型：{action.type}")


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
        actions = dispatch_message(context)
        await execute_actions(message._api, context, actions)

    async def on_c2c_message_create(self, message: C2CMessage):
        """
        QQ 单聊消息。
        """
        context = build_c2c_message_context(message, self.admin_openid)
        actions = dispatch_message(context)
        await execute_actions(message._api, context, actions)
