import copy
from datetime import datetime
from pathlib import Path
from typing import Any

from nyar_bot.core.context import MessageContext
from nyar_bot.storage.json_store import JsonStore, StorageError


DEFAULT_MEMBER_DATA: dict[str, Any] = {
    "member_openid": "",
    "nickname": "",
    "last_message_id": "",
    "last_message_time": "",
    "last_message_seq": "",
}

DEFAULT_GROUP_DATA: dict[str, Any] = {
    "group_openid": "",
    "last_message_id": "",
    "last_message_time": "",
    "last_message_seq": "",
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
