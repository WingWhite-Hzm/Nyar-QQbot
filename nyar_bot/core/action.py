from dataclasses import dataclass
from typing import Literal


ActionType = Literal[
    "reply_text",
    "send_text",
    "send_image",
    "none",
]


@dataclass
class Action:
    type: ActionType
    content: str = ""

    target_type: str = ""
    target_id: str = ""

    image_path: str = ""

    @staticmethod
    def reply_text(content: str) -> "Action":
        return Action(type="reply_text", content=content)

    @staticmethod
    def send_text(target_type: str, target_id: str, content: str) -> "Action":
        return Action(
            type="send_text",
            target_type=target_type,
            target_id=target_id,
            content=content,
        )

    @staticmethod
    def none() -> "Action":
        return Action(type="none")