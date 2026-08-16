import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nyar_bot.core.context import MessageContext
from nyar_bot.storage.json_store import JsonStore, StorageError


@dataclass(frozen=True, slots=True)
class ReplayStatus:
    enabled: bool
    log_path: Path
    message_count: int


class ReplayStore:
    """Persist per-chat replay switches and compact local transcripts."""

    def __init__(
        self,
        state_path: str | Path = "data/replay/state.json",
        log_directory: str | Path = "data/replay/logs",
    ):
        self.store = JsonStore(state_path)
        self.log_directory = Path(log_directory)

    def is_enabled(self, context: MessageContext) -> bool:
        data = self.store.load()
        record = self._domains(data).get(chat_domain_key(context), {})
        if not isinstance(record, dict):
            return False
        return bool(record.get("enabled", False))

    def status(self, context: MessageContext) -> ReplayStatus:
        data = self.store.load()
        record = self._domain_record(data, context)
        return ReplayStatus(
            enabled=bool(record.get("enabled", False)),
            log_path=Path(str(record.get("log_file", ""))),
            message_count=int(record.get("message_count", 0) or 0),
        )

    def set_enabled(self, context: MessageContext, enabled: bool) -> ReplayStatus:
        with self.store.locked():
            data = self.store.load()
            record = self._domain_record(data, context)
            record["enabled"] = bool(enabled)
            self._save_record(data, context, record)
            return ReplayStatus(
                enabled=bool(record["enabled"]),
                log_path=Path(str(record["log_file"])),
                message_count=int(record.get("message_count", 0) or 0),
            )

    def append_message(
        self,
        context: MessageContext,
        display_name: str = "",
    ) -> ReplayStatus | None:
        return self._append_text(
            context,
            text=context.clean_content,
            display_name=display_name,
            use_user_fallback=True,
        )

    def append_reply(
        self,
        context: MessageContext,
        text: str,
        display_name: str = "奈亚子",
    ) -> ReplayStatus | None:
        """追加机器人已成功发送的回复，沿用当前聊天域的回放开关。"""
        return self._append_text(
            context,
            text=text,
            display_name=display_name,
        )

    def _append_text(
        self,
        context: MessageContext,
        *,
        text: str,
        display_name: str,
        use_user_fallback: bool = False,
    ) -> ReplayStatus | None:
        text = str(text).strip()
        if not text:
            return None

        with self.store.locked():
            data = self.store.load()
            record = self._domain_record(data, context)
            if not bool(record.get("enabled", False)):
                return None

            sender = display_name.strip()
            if not sender and use_user_fallback:
                sender = self._fallback_sender(record, context)
            if not sender:
                sender = "奈亚子"
            log_path = Path(str(record["log_file"]))
            log_path.parent.mkdir(parents=True, exist_ok=True)
            line = json.dumps(
                {"sender": sender, "text": text},
                ensure_ascii=False,
                separators=(",", ":"),
            )
            with log_path.open("a", encoding="utf-8") as file:
                file.write(line + "\n")

            record["message_count"] = int(record.get("message_count", 0) or 0) + 1
            self._save_record(data, context, record)
            return ReplayStatus(
                enabled=True,
                log_path=log_path,
                message_count=int(record["message_count"]),
            )

    def _domain_record(
        self,
        data: dict[str, Any],
        context: MessageContext,
    ) -> dict[str, Any]:
        domains = self._domains(data)
        key = chat_domain_key(context)
        record = domains.get(key, {})
        if record and not isinstance(record, dict):
            raise StorageError(f"回放状态数据必须是字典：{key}")

        normalized = dict(record)
        normalized.setdefault("enabled", False)
        normalized["chat_type"] = context.chat_type
        normalized["chat_id"] = context.group_id or context.private_id or context.chat_id
        normalized.setdefault("log_file", str(self._default_log_path(key, context)))
        normalized.setdefault("message_count", 0)
        user_indexes = normalized.get("user_indexes", {})
        if not isinstance(user_indexes, dict):
            user_indexes = {}
        normalized["user_indexes"] = {
            str(user_id): int(index)
            for user_id, index in user_indexes.items()
            if str(user_id).strip()
        }
        normalized.setdefault(
            "next_user_index",
            self._next_user_index(normalized["user_indexes"]),
        )
        return normalized

    def _save_record(
        self,
        data: dict[str, Any],
        context: MessageContext,
        record: dict[str, Any],
    ) -> None:
        domains = self._domains(data)
        domains[chat_domain_key(context)] = record
        data["domains"] = domains
        self.store.save(data)

    def _fallback_sender(self, record: dict[str, Any], context: MessageContext) -> str:
        user_id = str(context.user_id).strip()
        if not user_id:
            return "用户"

        user_indexes = record.get("user_indexes", {})
        if not isinstance(user_indexes, dict):
            user_indexes = {}

        if user_id not in user_indexes:
            index = int(record.get("next_user_index", 1) or 1)
            user_indexes[user_id] = index
            record["next_user_index"] = index + 1

        record["user_indexes"] = user_indexes
        return f"用户{user_indexes[user_id]}"

    def _default_log_path(self, key: str, context: MessageContext) -> Path:
        digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]
        return self.log_directory / f"{context.chat_type}_{digest}.jsonl"

    @staticmethod
    def _domains(data: dict[str, Any]) -> dict[str, Any]:
        domains = data.get("domains", {})
        if not isinstance(domains, dict):
            return {}
        return domains

    @staticmethod
    def _next_user_index(user_indexes: dict[str, int]) -> int:
        if not user_indexes:
            return 1
        return max(user_indexes.values()) + 1


def chat_domain_key(context: MessageContext) -> str:
    """Replay scope: group chats by group, private chats by user."""
    if context.is_group_chat():
        return f"group:{context.group_id or context.chat_id}"
    return f"private:user:{context.user_id or context.private_id or context.chat_id}"
