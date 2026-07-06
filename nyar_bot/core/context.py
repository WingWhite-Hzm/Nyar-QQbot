from typing import Any


class MessageContext:
    raw_content: Any = None

    chat_type: str
    event_type: str

    chat_id: str
    user_id: str

    content: str
    clean_content: str

    message_id: str
    message_seq: str
    timestamp: str

    group_id: str = ""
    private_id: str = ""

    is_at: bool = False

    is_admin: bool = False

    attachments: list = []

    def is_private_chat(self) -> bool:
        return self.chat_type == "private"

    def is_group_chat(self) -> bool:
        return self.chat_type == "group"

    def user_key(self) -> str:
        if self.is_group_chat():
            return f"group:{self.group_id}:user:{self.user_id}"
        return f"private:user:{self.user_id}"

    def can_use_admin_command(self) -> bool:
        return self.chat_type == "private" and self.is_admin