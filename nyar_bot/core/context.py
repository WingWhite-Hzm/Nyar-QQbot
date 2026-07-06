from dataclasses import dataclass, field
from typing import Any, Literal


ChatType = Literal["private", "group"]


@dataclass(slots=True)
class MessageContext:
    """与具体 QQ SDK 解耦的统一消息上下文。"""

    chat_type: ChatType
    event_type: str

    chat_id: str
    user_id: str

    content: str
    clean_content: str

    message_id: str
    message_seq: str = ""
    timestamp: str = ""

    group_id: str = ""
    private_id: str = ""

    is_at: bool = False
    is_admin: bool = False
    is_from_bot: bool = False

    # 每条消息都需要独立列表，避免不同上下文共享附件数据。
    attachments: list[Any] = field(default_factory=list)
    raw_content: Any = None

    def is_private_chat(self) -> bool:
        return self.chat_type == "private"

    def is_group_chat(self) -> bool:
        return self.chat_type == "group"

    def user_key(self) -> str:
        if self.is_group_chat():
            return f"group:{self.group_id}:user:{self.user_id}"
        return f"private:user:{self.user_id}"

    def can_use_admin_command(self) -> bool:
        return self.is_private_chat() and self.is_admin
