from dataclasses import dataclass
from datetime import datetime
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
    image_url: str = ""
    delivery_action_id: str = ""
    expires_at: datetime | None = None

    @staticmethod
    def reply_text(
        content: str,
        *,
        delivery_action_id: str = "",
        expires_at: datetime | None = None,
    ) -> "Action":
        return Action(
            type="reply_text",
            content=content,
            delivery_action_id=delivery_action_id,
            expires_at=expires_at,
        )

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
    def send_image(
        content: str,
        image_url: str,
        target_type: TargetType | Literal[""] = "",
        target_id: str = "",
    ) -> "Action":
        return Action(
            type="send_image",
            content=content,
            target_type=target_type,
            target_id=target_id,
            image_url=image_url,
        )

    @staticmethod
    def send_local_image(
        content: str,
        image_path: str,
        target_type: TargetType | Literal[""] = "",
        target_id: str = "",
    ) -> "Action":
        return Action(
            type="send_image",
            content=content,
            target_type=target_type,
            target_id=target_id,
            image_path=image_path,
        )

    @staticmethod
    def none() -> "Action":
        return Action(type="none")
