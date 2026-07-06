from typing import Any

from botpy.message import GroupMessage


def install_group_message_parsers(client: Any) -> None:
    """
    为旧版 qq-botpy 注册普通群全量消息解析器。

    官方在 SDK 1.2.1 发布后增加了 GROUP_MESSAGE_CREATE，因此在项目适配层
    补充解析，而不直接修改虚拟环境中的第三方源码。
    """
    connection = getattr(client, "_connection", None)
    if connection is None:
        raise RuntimeError("botpy 连接尚未初始化，无法安装群消息解析器")

    connection.parser["group_at_message_create"] = _create_group_parser(
        client,
        "group_at_message_create",
    )
    connection.parser["group_message_create"] = _create_group_parser(
        client,
        "group_message_create",
    )


def _create_group_parser(client: Any, event_name: str):
    def parse(payload: dict[str, Any]) -> None:
        data = payload.get("d", {})
        message = GroupMessage(
            client.api,
            payload.get("id"),
            data,
        )

        # 旧 SDK 未保存这两个官方字段，这里补充到 author 对象中。
        author_data = data.get("author", {})
        message.author.member_role = author_data.get("member_role", "")
        message.author.bot = bool(author_data.get("bot", False))
        client.ws_dispatch(event_name, message)

    return parse
