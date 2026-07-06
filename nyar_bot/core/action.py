from dataclasses import dataclass
from typing import Literal


TargetType = Literal["private", "group"]

ActionType = Literal[
    "reply_text",
    "send_text",
    "send_image",
    "none",
]


@dataclass(frozen=True, slots=True)
class Action:
    """描述业务层希望 QQ 适配层执行的动作。"""

    type: ActionType
    content: str = ""

    target_type: TargetType | Literal[""] = ""
    target_id: str = ""

    image_path: str = ""

    @staticmethod
    def reply_text(content: str) -> "Action":
        return Action(type="reply_text", content=content)

    @staticmethod
    def send_text(
        target_type: TargetType,
        target_id: str,
        content: str,
    ) -> "Action":
        return Action(
            type="send_text",
            target_type=target_type,
            target_id=target_id,
            content=content,
        )

    @staticmethod
    def none() -> "Action":
        return Action(type="none")
