import copy
from datetime import datetime
from pathlib import Path
from typing import Any

from nyar_bot.core.context import MessageContext
from nyar_bot.storage.json_store import JsonStore, StorageError


DEFAULT_MEMBER_DATA: dict[str, Any] = {
    "member_openid": "",
    "nickname": "",
    "attributes": {},
    "last_message_id": "",
    "last_message_time": "",
    "last_message_seq": "",
}

DEFAULT_GROUP_DATA: dict[str, Any] = {
    "group_openid": "",
    "last_message_id": "",
    "last_message_time": "",
    "last_message_seq": "",
    "character_cards": [],
    "members": {},
}


class GroupStore:
    """保存群聊及群成员在该群中的最近消息信息。"""

    def __init__(self, file_path: str | Path = "data/groups.json"):
        self.store = JsonStore(file_path)

    def get_all_groups(self) -> dict[str, Any]:
        return self.store.load()

    def get_group(self, group_id: str) -> dict[str, Any] | None:
        return self.store.load().get(self._normalize_id(group_id, "group_id"))

    def list_group_ids(self) -> list[str]:
        """返回所有已记录且可用于主动消息的群 OpenID。"""
        return [
            str(group_id).strip()
            for group_id in self.store.load()
            if str(group_id).strip()
        ]

    def add_character_card(self, group_id: str, card_id: str) -> dict[str, Any]:
        """在群聊数据中保存角色卡 ID 指针，真正卡数据存放在 CharacterCardStore。"""
        group_id = self._normalize_id(group_id, "group_id")
        card_id = self._normalize_id(card_id, "card_id")
        groups = self.store.load()
        current_group = groups.get(group_id, {})
        if not isinstance(current_group, dict):
            raise StorageError(f"群聊数据必须是字典：{group_id}")

        group = self._merge_defaults(DEFAULT_GROUP_DATA, current_group)
        card_ids = group.get("character_cards", [])
        if not isinstance(card_ids, list):
            card_ids = []
        card_ids = [str(saved_id).strip() for saved_id in card_ids if str(saved_id).strip()]
        if card_id not in card_ids:
            card_ids.append(card_id)

        group["group_openid"] = group_id
        group["character_cards"] = card_ids
        groups[group_id] = group
        self.store.save(groups)
        return group

    def list_character_card_ids(self, group_id: str) -> list[str]:
        group = self.get_group(group_id) or {}
        card_ids = group.get("character_cards", [])
        if not isinstance(card_ids, list):
            return []
        return [str(card_id).strip() for card_id in card_ids if str(card_id).strip()]

    def remove_character_cards(self, group_id: str, card_ids: list[str]) -> dict[str, Any]:
        """从群聊数据中移除指定角色卡 ID 指针。"""
        group_id = self._normalize_id(group_id, "group_id")
        normalized_ids = {
            str(card_id).strip()
            for card_id in card_ids
            if str(card_id).strip()
        }
        groups = self.store.load()
        current_group = groups.get(group_id, {})
        if not isinstance(current_group, dict):
            raise StorageError(f"群聊数据必须是字典：{group_id}")

        group = self._merge_defaults(DEFAULT_GROUP_DATA, current_group)
        card_id_list = group.get("character_cards", [])
        if not isinstance(card_id_list, list):
            card_id_list = []

        group["character_cards"] = [
            str(card_id).strip()
            for card_id in card_id_list
            if str(card_id).strip() and str(card_id).strip() not in normalized_ids
        ]
        group["group_openid"] = group_id
        groups[group_id] = group
        self.store.save(groups)
        return group

    def get_member(self, group_id: str, member_id: str) -> dict[str, Any] | None:
        group = self.get_group(group_id)
        if group is None:
            return None

        members = group.get("members", {})
        if not isinstance(members, dict):
            raise StorageError(f"群成员数据必须是字典：{group_id}")

        return members.get(self._normalize_id(member_id, "member_id"))

    def set_member_nickname(
        self,
        group_id: str,
        member_id: str,
        nickname: str,
    ) -> dict[str, Any]:
        """设置成员在指定群聊中的昵称。"""
        group_id = self._normalize_id(group_id, "group_id")
        member_id = self._normalize_id(member_id, "member_id")
        groups = self.store.load()
        current_group = groups.get(group_id, {})

        if not isinstance(current_group, dict):
            raise StorageError(f"群聊数据必须是字典：{group_id}")

        group = self._merge_defaults(DEFAULT_GROUP_DATA, current_group)
        members = group.get("members")
        if not isinstance(members, dict):
            raise StorageError(f"群成员数据必须是字典：{group_id}")

        current_member = members.get(member_id, {})
        if not isinstance(current_member, dict):
            raise StorageError(f"群成员数据必须是字典：{member_id}")

        member = self._merge_defaults(DEFAULT_MEMBER_DATA, current_member)
        member["member_openid"] = member_id
        member["nickname"] = nickname.strip()
        members[member_id] = member
        groups[group_id] = group
        self.store.save(groups)
        return member

    def get_member_attributes(self, group_id: str, member_id: str) -> dict[str, int]:
        member = self.get_member(group_id, member_id)
        if member is None:
            return {}
        attributes = member.get("attributes", {})
        if not isinstance(attributes, dict):
            raise StorageError(f"群成员属性必须是字典：{member_id}")
        return {str(key): int(value) for key, value in attributes.items()}

    def save_member_attributes(
        self,
        group_id: str,
        member_id: str,
        attributes: dict[str, int],
    ) -> None:
        member = self._get_or_create_member(group_id, member_id)
        member["attributes"] = dict(attributes)
        self._save_member(group_id, member_id, member)

    def find_member_ids_by_nickname(
        self,
        group_id: str,
        nickname: str,
    ) -> list[str]:
        """在指定群内按不区分大小写的昵称精确查找成员。"""
        group = self.get_group(group_id)
        if group is None:
            return []

        members = group.get("members", {})
        if not isinstance(members, dict):
            raise StorageError(f"群成员数据必须是字典：{group_id}")

        normalized_nickname = nickname.strip().casefold()
        if not normalized_nickname:
            return []

        matches: list[str] = []
        for member_id, member in members.items():
            if not isinstance(member, dict):
                continue

            saved_nickname = str(member.get("nickname", "")).strip().casefold()
            if saved_nickname == normalized_nickname:
                matches.append(str(member_id))

        return matches

    def _get_or_create_member(self, group_id: str, member_id: str) -> dict[str, Any]:
        group_id = self._normalize_id(group_id, "group_id")
        member_id = self._normalize_id(member_id, "member_id")
        group = self.get_group(group_id) or copy.deepcopy(DEFAULT_GROUP_DATA)
        members = group.get("members", {})
        if not isinstance(members, dict):
            raise StorageError(f"群成员数据必须是字典：{group_id}")
        current_member = members.get(member_id, {})
        if not isinstance(current_member, dict):
            raise StorageError(f"群成员数据必须是字典：{member_id}")
        member = self._merge_defaults(DEFAULT_MEMBER_DATA, current_member)
        member["member_openid"] = member_id
        return member

    def _save_member(
        self,
        group_id: str,
        member_id: str,
        member: dict[str, Any],
    ) -> None:
        groups = self.store.load()
        group = self._merge_defaults(DEFAULT_GROUP_DATA, groups.get(group_id, {}))
        members = group["members"]
        members[member_id] = member
        group["group_openid"] = group_id
        groups[group_id] = group
        self.store.save(groups)

    def record_group_message(self, context: MessageContext) -> dict[str, Any]:
        """同时更新群聊和消息发送成员的最近消息信息。"""
        if not context.is_group_chat():
            raise ValueError("只能将群聊上下文记录到 GroupStore")

        group_id = self._normalize_id(context.group_id or context.chat_id, "group_id")
        groups = self.store.load()
        current_group = groups.get(group_id, {})

        if not isinstance(current_group, dict):
            raise StorageError(f"群聊数据必须是字典：{group_id}")

        group = self._merge_defaults(DEFAULT_GROUP_DATA, current_group)
        message_time = context.timestamp or datetime.now().astimezone().isoformat()

        group["group_openid"] = group_id
        group["last_message_id"] = context.message_id
        group["last_message_time"] = message_time
        group["last_message_seq"] = context.message_seq

        members = group.get("members")
        if not isinstance(members, dict):
            raise StorageError(f"群成员数据必须是字典：{group_id}")

        member_id = str(context.user_id).strip()
        if member_id:
            current_member = members.get(member_id, {})
            if not isinstance(current_member, dict):
                raise StorageError(f"群成员数据必须是字典：{member_id}")

            member = self._merge_defaults(DEFAULT_MEMBER_DATA, current_member)
            member["member_openid"] = member_id
            member["last_message_id"] = context.message_id
            member["last_message_time"] = message_time
            member["last_message_seq"] = context.message_seq
            members[member_id] = member

        groups[group_id] = group
        self.store.save(groups)
        return group

    @staticmethod
    def _normalize_id(value: str, field_name: str) -> str:
        normalized_value = str(value).strip()
        if not normalized_value:
            raise ValueError(f"{field_name} 不能为空")
        return normalized_value

    @staticmethod
    def _merge_defaults(
        defaults: dict[str, Any],
        current_data: dict[str, Any],
    ) -> dict[str, Any]:
        merged = copy.deepcopy(defaults)

        for key, value in current_data.items():
            if isinstance(value, dict) and isinstance(merged.get(key), dict):
                merged[key].update(value)
            else:
                merged[key] = value

        return merged
