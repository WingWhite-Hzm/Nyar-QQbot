import copy
from pathlib import Path
from typing import Any
from datetime import datetime

from nyar_bot.core.context import MessageContext
from nyar_bot.storage.json_store import JsonStore


DEFAULT_USER_DATA: dict[str, Any] = {
    "user_openid": "",
    "nickname": "",
    "attributes": {},
    "last_message_id": "",
    "last_message_time": "",
    "last_message_seq": "",
    "last_reply_count": 0,
    "last_sign_date": "",
    "luck": 0,
    "character_cards": {},
}


class UserStore:
    """
    用户数据存储。

    文件结构示例：
    {
      "user_openid": {
        "nickname": "Alice",
        "last_message_time": "2026-05-17T21:30:00+09:00",
        "last_reply_count": 0,
        "last_sign_date": "2026-05-17",
        "luck": 100,
        "character_cards": {
          "group_OPENID_1": "card_id_001",
          "c2c": "card_id_002"},
      }
    }
    """

    def __init__(self, file_path: str | Path = "data/users.json"):
        self.store = JsonStore(file_path)

    def get_all_users(self) -> dict[str, Any]:
        return self.store.load()

    def list_user_ids(self) -> list[str]:
        """返回所有可用于 C2C 主动消息的用户 OpenID。"""
        return [
            str(user_id).strip()
            for user_id in self.store.load()
            if str(user_id).strip()
        ]

    def get_user(self, user_id: str) -> dict[str, Any] | None:
        users = self.store.load()
        return users.get(self._normalize_user_id(user_id))

    def ensure_user(self, user_id: str) -> dict[str, Any]:
        user_id = self._normalize_user_id(user_id)
        users = self.store.load()

        if user_id not in users:
            user = copy.deepcopy(DEFAULT_USER_DATA)
            user["user_openid"] = user_id
            users[user_id] = user
            self.store.save(users)
            return user

        user = self._merge_default_fields(users[user_id])
        user["user_openid"] = user_id

        users[user_id] = user
        self.store.save(users)

        return user

    def set_nickname(self, user_id: str, nickname: str) -> dict[str, Any]:
        user = self.ensure_user(user_id)
        user["nickname"] = nickname.strip()

        self.save_user(user_id, user)
        return user

    def save_user(self, user_id: str, user_data: dict[str, Any]) -> None:
        user_id = self._normalize_user_id(user_id)
        users = self.store.load()
        users[user_id] = user_data
        self.store.save(users)

    def update_sign(self, user_id: str, sign_date: str, luck: int) -> dict[str, Any]:
        user = self.ensure_user(user_id)

        user["last_sign_date"] = sign_date
        user["luck"] = luck

        self.save_user(user_id, user)
        return user

    def touch_message(self, user_id: str, message_time: datetime | None = None) -> dict[str, Any]:
        user = self.ensure_user(user_id)

        message_time = message_time or datetime.now().astimezone()

        user["last_message_time"] = message_time.isoformat()
        user["last_reply_count"] = 0

        self.save_user(user_id, user)
        return user

    def find_user_ids_by_nickname(self, nickname: str) -> list[str]:
        """按不区分大小写的昵称精确查找单聊用户。"""
        normalized_nickname = nickname.strip().casefold()
        if not normalized_nickname:
            return []

        matches: list[str] = []
        for user_id, user in self.store.load().items():
            if not isinstance(user, dict):
                continue

            saved_nickname = str(user.get("nickname", "")).strip().casefold()
            if saved_nickname == normalized_nickname:
                matches.append(str(user_id))

        return matches

    def get_attributes(self, user_id: str) -> dict[str, int]:
        user = self.ensure_user(user_id)
        attributes = user.get("attributes", {})
        if not isinstance(attributes, dict):
            return {}
        return {str(key): int(value) for key, value in attributes.items()}

    def save_attributes(self, user_id: str, attributes: dict[str, int]) -> None:
        user = self.ensure_user(user_id)
        user["attributes"] = dict(attributes)
        self.save_user(user_id, user)

    def record_private_message(self, context: MessageContext) -> dict[str, Any]:
        """记录一条单聊消息，并保留用户已有的昵称和业务数据。"""
        if not context.is_private_chat():
            raise ValueError("只能将单聊上下文记录到 UserStore")

        user_id = self._normalize_user_id(context.user_id)
        users = self.store.load()
        current_user = users.get(user_id, {})

        if not isinstance(current_user, dict):
            current_user = {}

        user = self._merge_default_fields(current_user)
        user["user_openid"] = user_id
        user["last_message_id"] = context.message_id
        user["last_message_time"] = (
            context.timestamp or datetime.now().astimezone().isoformat()
        )
        user["last_message_seq"] = context.message_seq
        user["last_reply_count"] = 0

        users[user_id] = user
        self.store.save(users)
        return user

    def increase_last_reply_count(self, user_id: str) -> int:
        user = self.ensure_user(user_id)

        user["last_reply_count"] = int(user.get("last_reply_count", 0)) + 1

        self.save_user(user_id, user)
        return user["last_reply_count"]

    def bind_character_card(self, user_id: str, chat_id: str, card_id: str) -> dict[str, Any]:
        user = self.ensure_user(user_id)

        character_cards = user.setdefault("character_cards", {})
        character_cards[str(chat_id)] = str(card_id)

        self.save_user(user_id, user)
        return user

    def get_character_card_id(self, user_id: str, chat_id: str) -> str:
        user = self.ensure_user(user_id)

        character_cards = user.get("character_cards", {})
        return character_cards.get(str(chat_id), "")

    @staticmethod
    def _normalize_user_id(user_id: str) -> str:
        user_id = str(user_id).strip()

        if not user_id:
            raise ValueError("user_id 不能为空")

        return user_id

    @staticmethod
    def _merge_default_fields(user: dict[str, Any]) -> dict[str, Any]:
        merged = copy.deepcopy(DEFAULT_USER_DATA)

        for key, value in user.items():
            if isinstance(value, dict) and isinstance(merged.get(key), dict):
                merged[key].update(value)
            else:
                merged[key] = value

        return merged


_default_user_store: UserStore | None = None


def get_user_store() -> UserStore:
    global _default_user_store

    if _default_user_store is None:
        _default_user_store = UserStore()

    return _default_user_store
