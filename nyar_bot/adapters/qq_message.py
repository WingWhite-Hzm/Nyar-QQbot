import base64
import inspect
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from pathlib import Path

from botpy.message import C2CMessage, GroupMessage
from botpy.http import Route

from nyar_bot.core.action import Action, TargetType
from nyar_bot.core.context import MessageContext


class ActionExecutionError(Exception):
    """动作内容无法由 QQ 适配层执行。"""


class TextSendError(ActionExecutionError):
    """QQ 文字消息接口异常或未返回可确认的结果。"""


class ActionExpiredError(ActionExecutionError):
    """动作在调用 QQ 发送接口前已过期。"""


class ImageActionError(ActionExecutionError):
    """图片上传或图片消息发送失败。"""


class ImageUploadError(ImageActionError):
    """QQ 图片上传接口未返回可用于发送的媒体数据。"""


class ImageSendError(ImageActionError):
    """图片已上传，但 QQ 图片消息发送失败。"""


def _to_string(value) -> str:
    """将 SDK 中可能为空的字段统一转换为字符串。"""
    return "" if value is None else str(value)


def build_group_message_context(
    message: GroupMessage,
    event_type: str = "group_at_message_create",
    is_at: bool = True,
) -> MessageContext:
    """将 botpy 群聊事件转换为项目内部的统一消息上下文。"""
    raw_content = message.content
    content = _to_string(raw_content)
    group_id = _to_string(message.group_openid)

    return MessageContext(
        chat_type="group",
        event_type=event_type,
        chat_id=group_id,
        group_id=group_id,
        user_id=_to_string(message.author.member_openid),
        content=content,
        clean_content=content.strip(),
        message_id=_to_string(message.id),
        message_seq=_to_string(message.msg_seq),
        timestamp=_to_string(message.timestamp),
        is_at=is_at,
        is_from_bot=bool(getattr(message.author, "bot", False)),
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
        response = await api.post_group_message(
            group_openid=target_id,
            **common_arguments,
        )
        if response is None:
            raise TextSendError("群聊文字消息接口未返回响应")
        return

    if target_type == "private":
        response = await api.post_c2c_message(
            openid=target_id,
            **common_arguments,
        )
        if response is None:
            raise TextSendError("单聊文字消息接口未返回响应")
        return

    raise ActionExecutionError(f"不支持的文字动作目标类型：{target_type}")


async def _upload_image_media(
    api,
    target_type: TargetType,
    target_id: str,
    image_url: str,
    image_path: str,
):
    """把图片 URL 或本地文件上传为 QQ 可发送的 media 数据。"""
    if image_path:
        path = Path(image_path)
        if not path.is_file():
            raise FileNotFoundError(f"本地图片不存在：{path}")
        file_data = base64.b64encode(path.read_bytes()).decode("ascii")
        payload = {
            "file_type": 1,
            "file_data": file_data,
            "srv_send_msg": False,
        }
        if target_type == "group":
            route = Route(
                "POST",
                "/v2/groups/{group_openid}/files",
                group_openid=target_id,
            )
            return await api._http.request(route, json=payload)
        if target_type == "private":
            route = Route(
                "POST",
                "/v2/users/{openid}/files",
                openid=target_id,
            )
            return await api._http.request(route, json=payload)
        raise ActionExecutionError(f"不支持的图片动作目标类型：{target_type}")

    if target_type == "group":
        return await api.post_group_file(
            group_openid=target_id,
            file_type=1,
            url=image_url,
            srv_send_msg=False,
        )

    if target_type == "private":
        return await api.post_c2c_file(
            openid=target_id,
            file_type=1,
            url=image_url,
            srv_send_msg=False,
        )

    raise ActionExecutionError(f"不支持的图片动作目标类型：{target_type}")


async def _send_image(
    api,
    target_type: TargetType,
    target_id: str,
    image_url: str,
    image_path: str = "",
    content: str = "",
    reply_message_id: str = "",
    reply_sequence: int = 1,
) -> None:
    """根据目标类型发送 URL 或本地图片。"""
    if not target_id:
        raise ActionExecutionError("图片动作缺少目标 ID")

    if bool(image_url) == bool(image_path):
        raise ActionExecutionError("图片动作必须且只能提供图片 URL 或本地路径")

    try:
        media = await _upload_image_media(
            api,
            target_type,
            target_id,
            image_url,
            image_path,
        )
    except Exception as error:
        raise ImageUploadError(
            f"图片上传接口调用失败：{error or type(error).__name__}"
        ) from error

    file_info = (
        media.get("file_info")
        if isinstance(media, dict)
        else getattr(media, "file_info", None)
    )
    if not str(file_info or "").strip():
        raise ImageUploadError("图片上传接口未返回有效 file_info")

    common_arguments = {
        "msg_type": 7,
        "content": content,
        "media": media,
    }

    # 图片回复同样使用 msg_id/msg_seq 绑定当前消息，避免和主动消息频次混在一起。
    if reply_message_id:
        common_arguments["msg_id"] = reply_message_id
        common_arguments["msg_seq"] = reply_sequence

    if target_type == "group":
        try:
            response = await api.post_group_message(
                group_openid=target_id,
                **common_arguments,
            )
        except Exception as error:
            raise ImageSendError(
                f"群聊图片消息发送失败：{error or type(error).__name__}"
            ) from error
        if response is None:
            raise ImageSendError("群聊图片消息接口未返回响应")
        return

    if target_type == "private":
        try:
            response = await api.post_c2c_message(
                openid=target_id,
                **common_arguments,
            )
        except Exception as error:
            raise ImageSendError(
                f"单聊图片消息发送失败：{error or type(error).__name__}"
            ) from error
        if response is None:
            raise ImageSendError("单聊图片消息接口未返回响应")
        return

    raise ActionExecutionError(f"不支持的图片动作目标类型：{target_type}")


async def execute_actions(
    api,
    context: MessageContext,
    actions: list[Action],
    on_before_send: Callable[
        [Action, TargetType, str],
        Awaitable[bool | None] | bool | None,
    ]
    | None = None,
    on_sent: Callable[[Action, TargetType, str], Awaitable[None] | None] | None = None,
    on_failed: Callable[
        [Action, TargetType, str, Exception],
        Awaitable[None] | None,
    ]
    | None = None,
) -> None:
    """按顺序将业务动作转换为 QQ API 调用。"""
    reply_sequence = 1

    for action in actions:
        if action.type == "none":
            continue

        if action.type == "reply_text":
            try:
                _ensure_reply_not_expired(action)
                should_send = await _call_action_callback(
                    on_before_send,
                    action,
                    context.chat_type,
                    context.chat_id,
                )
                if should_send is False:
                    continue
                # 前置持久化或异步回调可能耗尽有效期，发送前须重新检查。
                _ensure_reply_not_expired(action)
                await _send_text(
                    api=api,
                    target_type=context.chat_type,
                    target_id=context.chat_id,
                    content=action.content,
                    reply_message_id=context.message_id,
                    reply_sequence=reply_sequence,
                )
            except ActionExpiredError as error:
                await _call_action_callback(
                    on_failed,
                    action,
                    context.chat_type,
                    context.chat_id,
                    error,
                )
                # 过期是发送前的确定性抑制，不应触发通用发送失败回复。
                continue
            except Exception as error:
                await _call_action_callback(
                    on_failed,
                    action,
                    context.chat_type,
                    context.chat_id,
                    error,
                )
                raise
            await _call_action_callback(
                on_sent,
                action,
                context.chat_type,
                context.chat_id,
            )
            # 同一来源消息的多次回复必须使用不同序号，否则 QQ 会判定重复。
            reply_sequence += 1
            continue

        if action.type == "send_text":
            if not action.target_type:
                raise ActionExecutionError("主动文字动作缺少目标类型")

            try:
                await _send_text(
                    api=api,
                    target_type=action.target_type,
                    target_id=action.target_id,
                    content=action.content,
                )
            except Exception as error:
                await _call_action_callback(
                    on_failed,
                    action,
                    action.target_type,
                    action.target_id,
                    error,
                )
                raise
            await _call_action_callback(
                on_sent,
                action,
                action.target_type,
                action.target_id,
            )
            continue

        if action.type == "send_image":
            is_active_send = bool(action.target_type)
            target_type = action.target_type or context.chat_type
            target_id = action.target_id if is_active_send else context.chat_id
            try:
                await _send_image(
                    api=api,
                    target_type=target_type,
                    target_id=target_id,
                    image_url=action.image_url,
                    image_path=action.image_path,
                    content=action.content,
                    reply_message_id="" if is_active_send else context.message_id,
                    reply_sequence=reply_sequence,
                )
            except Exception as error:
                await _call_action_callback(
                    on_failed,
                    action,
                    target_type,
                    target_id,
                    error,
                )
                raise
            await _call_action_callback(on_sent, action, target_type, target_id)
            if not is_active_send:
                reply_sequence += 1
            continue

        raise ActionExecutionError(f"尚未实现的动作类型：{action.type}")


def _ensure_reply_not_expired(action: Action) -> None:
    expires_at = action.expires_at
    if expires_at is None:
        return
    if expires_at.tzinfo is None or expires_at.utcoffset() is None:
        raise ActionExecutionError("回复动作过期时间缺少时区")
    if expires_at.astimezone(timezone.utc) <= datetime.now(timezone.utc):
        raise ActionExpiredError("回复动作已过期")


async def _call_action_callback(callback, *args):
    if callback is None:
        return None
    result = callback(*args)
    if inspect.isawaitable(result):
        return await result
    return result
