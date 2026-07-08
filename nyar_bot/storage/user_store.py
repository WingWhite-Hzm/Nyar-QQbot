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
    "last_sign_image_url": "",
    "character_cards": {
        "private": [],
        "groups": {},
    },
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
        "last_sign_image_url": "https://example.com/sign.jpg",
        "character_cards": {
          "private": ["card_id_002"],
          "groups": {"group_OPENID_1": ["card_id_001"]}},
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

    def update_sign(
        self,
        user_id: str,
        sign_date: str,
        luck: int,
        image_url: str = "",
    ) -> dict[str, Any]:
        user = self.ensure_user(user_id)

        # .jrrp 是当前签到/抽签主入口，日期、幸运值和抽签图一起保存。
        user["last_sign_date"] = sign_date
        user["luck"] = luck
        user["last_sign_image_url"] = image_url.strip()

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

    def add_character_card(
        self,
        user_id: str,
        card_id: str,
        group_id: str = "",
    ) -> dict[str, Any]:
        """在用户数据中保存角色卡 ID 指针，真正卡数据存放在 CharacterCardStore。"""
        user = self.ensure_user(user_id)
        character_cards = self._normalize_character_card_links(user)
        card_id = str(card_id).strip()
        if not card_id:
            raise ValueError("card_id 不能为空")

        group_id = str(group_id).strip()
        if group_id:
            group_cards = character_cards.setdefault("groups", {}).setdefault(
                group_id,
                [],
            )
            if card_id not in group_cards:
                group_cards.append(card_id)
        else:
            private_cards = character_cards.setdefault("private", [])
            if card_id not in private_cards:
                private_cards.append(card_id)

        user["character_cards"] = character_cards
        self.save_user(user_id, user)
        return user

    def list_character_card_ids(self, user_id: str, group_id: str = "") -> list[str]:
        user = self.ensure_user(user_id)
        character_cards = self._normalize_character_card_links(user)
        group_id = str(group_id).strip()
        if group_id:
            return list(character_cards.get("groups", {}).get(group_id, []))
        return list(character_cards.get("private", []))

    def remove_character_cards(
        self,
        user_id: str,
        card_ids: list[str],
        group_id: str = "",
    ) -> dict[str, Any]:
        """从用户数据中移除指定角色卡 ID 指针。"""
        user = self.ensure_user(user_id)
        character_cards = self._normalize_character_card_links(user)
        normalized_ids = {
            str(card_id).strip()
            for card_id in card_ids
            if str(card_id).strip()
        }
        if not normalized_ids:
            return user

        group_id = str(group_id).strip()
        if group_id:
            group_cards = character_cards.setdefault("groups", {}).get(group_id, [])
            character_cards["groups"][group_id] = [
                card_id for card_id in group_cards if card_id not in normalized_ids
            ]
            if not character_cards["groups"][group_id]:
                character_cards["groups"].pop(group_id)
        else:
            private_cards = character_cards.setdefault("private", [])
            character_cards["private"] = [
                card_id for card_id in private_cards if card_id not in normalized_ids
            ]

        user["character_cards"] = character_cards
        self.save_user(user_id, user)
        return user

    def bind_character_card(self, user_id: str, chat_id: str, card_id: str) -> dict[str, Any]:
        """兼容旧调用：chat_id 为 c2c/private 时视作私聊卡，否则视作群卡。"""
        normalized_chat_id = str(chat_id).strip()
        group_id = "" if normalized_chat_id in {"", "c2c", "private"} else normalized_chat_id
        return self.add_character_card(user_id, card_id, group_id)

    def get_character_card_id(self, user_id: str, chat_id: str) -> str:
        """兼容旧调用：返回指定场景下记录的第一张角色卡 ID。"""
        user = self.ensure_user(user_id)
        character_cards = self._normalize_character_card_links(user)
        normalized_chat_id = str(chat_id).strip()
        if normalized_chat_id in {"", "c2c", "private"}:
            cards = character_cards.get("private", [])
        else:
            cards = character_cards.get("groups", {}).get(normalized_chat_id, [])
        return str(cards[0]) if cards else ""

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

    @staticmethod
    def _normalize_character_card_links(user: dict[str, Any]) -> dict[str, Any]:
        """将旧版/异常角色卡指针数据整理成 private + groups 结构。"""
        raw_links = user.get("character_cards", {})
        normalized: dict[str, Any] = {"private": [], "groups": {}}

        if not isinstance(raw_links, dict):
            return normalized

        private_cards = raw_links.get("private", [])
        if isinstance(private_cards, list):
            normalized["private"] = [
                str(card_id).strip()
                for card_id in private_cards
                if str(card_id).strip()
            ]
        elif isinstance(private_cards, str) and private_cards.strip():
            normalized["private"] = [private_cards.strip()]

        groups = raw_links.get("groups", {})
        if isinstance(groups, dict):
            for group_id, card_ids in groups.items():
                group_id = str(group_id).strip()
                if not group_id:
                    continue
                if isinstance(card_ids, list):
                    normalized["groups"][group_id] = [
                        str(card_id).strip()
                        for card_id in card_ids
                        if str(card_id).strip()
                    ]
                elif isinstance(card_ids, str) and card_ids.strip():
                    normalized["groups"][group_id] = [card_ids.strip()]

        # 兼容旧结构：{"c2c": "card1", "group_id": "card2"}。
        for key, value in raw_links.items():
            key = str(key).strip()
            if key in {"private", "groups"} or not key:
                continue
            card_id = str(value).strip()
            if not card_id:
                continue
            if key == "c2c":
                if card_id not in normalized["private"]:
                    normalized["private"].append(card_id)
            else:
                group_cards = normalized["groups"].setdefault(key, [])
                if card_id not in group_cards:
                    group_cards.append(card_id)

        return normalized


_default_user_store: UserStore | None = None


def get_user_store() -> UserStore:
    global _default_user_store

    if _default_user_store is None:
        _default_user_store = UserStore()

    return _default_user_store
