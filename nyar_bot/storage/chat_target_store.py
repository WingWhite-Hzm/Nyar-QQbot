from pathlib import Path

from nyar_bot.core.action import TargetType
from nyar_bot.core.context import MessageContext
from nyar_bot.storage.json_store import JsonStore, StorageError


TARGET_KEYS: dict[TargetType, str] = {
    "group": "groups",
    "private": "private_users",
}


class ChatTargetStore:
    """保存机器人曾经接触过的群聊和单聊目标。"""

    def __init__(self, file_path: str | Path = "data/chat_targets.json"):
        self.store = JsonStore(file_path)

    def remember_context(self, context: MessageContext) -> None:
        """记录消息来源，供管理员后续广播使用。"""
        self.remember_target(context.chat_type, context.chat_id)

    def remember_target(self, target_type: TargetType, target_id: str) -> None:
        target_id = str(target_id).strip()
        if not target_id:
            return

        data = self.store.load()
        key = TARGET_KEYS[target_type]
        targets = data.setdefault(key, [])

        if not isinstance(targets, list):
            raise StorageError(f"聊天目标字段必须是列表：{key}")

        if target_id not in targets:
            targets.append(target_id)
            self.store.save(data)

    def get_targets(self, target_type: TargetType) -> list[str]:
        data = self.store.load()
        key = TARGET_KEYS[target_type]
        targets = data.get(key, [])

        if not isinstance(targets, list):
            raise StorageError(f"聊天目标字段必须是列表：{key}")

        # 清理空值和重复项，同时保持首次记录的顺序。
        result: list[str] = []
        for target_id in targets:
            normalized_id = str(target_id).strip()
            if normalized_id and normalized_id not in result:
                result.append(normalized_id)

        return result
