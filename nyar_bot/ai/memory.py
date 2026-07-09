from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from nyar_bot.core.context import MessageContext
from nyar_bot.storage.json_store import JsonStore


GLOBAL_MEMORY_KEY = "global"


class MemoryStoreError(Exception):
    """AI 记忆文件无法读写或内容结构异常。"""


class RollingMemoryStore:
    """保存滚动动态记忆；超过限制时直接删除最早记录。"""

    def __init__(
        self,
        file_path: str | Path,
        *,
        max_entries: int,
        max_chars: int,
    ):
        if max_entries <= 0:
            raise ValueError("记忆条数上限必须大于 0")
        if max_chars <= 0:
            raise ValueError("记忆字符上限必须大于 0")

        self.store = JsonStore(file_path)
        self.max_entries = max_entries
        self.max_chars = max_chars

    def append(self, record: dict[str, Any]) -> None:
        self.append_many([record])

    def append_many(self, records: Iterable[dict[str, Any]]) -> None:
        normalized_records = [
            normalized
            for record in records
            if (normalized := self._normalize_record(record)) is not None
        ]
        if not normalized_records:
            return

        data = self.store.load()
        entries = data.get("entries", [])
        if not isinstance(entries, list):
            raise MemoryStoreError(f"记忆文件 entries 必须是列表：{self.store.file_path}")

        entries.extend(normalized_records)
        data["entries"] = self._trim(entries)
        self.store.save(data)

    def recent(
        self,
        *,
        limit: int | None = None,
        exclude_message_id: str = "",
    ) -> list[dict[str, str]]:
        data = self.store.load()
        entries = data.get("entries", [])
        if not isinstance(entries, list):
            raise MemoryStoreError(f"记忆文件 entries 必须是列表：{self.store.file_path}")

        normalized_entries = [
            normalized
            for entry in entries
            if isinstance(entry, dict)
            if (normalized := self._normalize_record(entry)) is not None
        ]
        if exclude_message_id:
            normalized_entries = [
                entry
                for entry in normalized_entries
                if entry.get("message_id", "") != exclude_message_id
            ]

        if limit is None or limit <= 0:
            return normalized_entries
        return normalized_entries[-limit:]

    def render_recent(
        self,
        *,
        limit: int,
        exclude_message_id: str = "",
    ) -> str:
        return render_memory_records(
            self.recent(
                limit=limit,
                exclude_message_id=exclude_message_id,
            )
        )

    def _trim(self, entries: list[dict[str, str]]) -> list[dict[str, str]]:
        trimmed = entries[-self.max_entries :]
        while trimmed and _records_char_count(trimmed) > self.max_chars:
            trimmed = trimmed[1:]
        return trimmed

    @staticmethod
    def _normalize_record(record: dict[str, Any]) -> dict[str, str] | None:
        content = str(record.get("content", "")).strip()
        if not content:
            return None

        return {
            "role": _normalize_role(record.get("role", "user")),
            "content": content,
            "chat_type": str(record.get("chat_type", "")).strip(),
            "chat_id": str(record.get("chat_id", "")).strip(),
            "user_id": str(record.get("user_id", "")).strip(),
            "message_id": str(record.get("message_id", "")).strip(),
            "timestamp": str(record.get("timestamp", "")).strip() or _now_text(),
        }


class SensoryMemoryStore(RollingMemoryStore):
    """感觉记忆：记录收到的原始消息，只做滚动保留。"""

    def append_context(self, context: MessageContext) -> None:
        self.append(memory_record_from_context(context, role="user"))

    def append_event(self, context: MessageContext, content: str) -> None:
        """记录命令执行后的事件摘要，避免把 Bot 完整回复当作用户发言。"""
        self.append(memory_record_from_context(context, role="event", content=content))


class ShortTermMemoryStore(RollingMemoryStore):
    """短时记忆：记录 AI 参与过的问答上下文。"""

    def append_exchange(
        self,
        context: MessageContext,
        *,
        prompt: str,
        reply: str,
    ) -> None:
        self.append_many(
            [
                memory_record_from_context(context, role="user", content=prompt),
                {
                    "role": "assistant",
                    "content": reply,
                    "chat_type": context.chat_type,
                    "chat_id": context.chat_id,
                    "user_id": context.user_id,
                    "message_id": context.message_id,
                    "timestamp": context.timestamp or _now_text(),
                },
            ]
        )


def memory_record_from_context(
    context: MessageContext,
    *,
    role: str,
    content: str | None = None,
) -> dict[str, str]:
    """把 QQ 消息上下文打包成可存储的记忆记录。"""
    return {
        "role": role,
        "content": context.clean_content if content is None else content,
        "chat_type": context.chat_type,
        "chat_id": context.chat_id,
        "user_id": context.user_id,
        "message_id": context.message_id,
        "timestamp": context.timestamp or _now_text(),
    }


def render_memory_records(records: list[dict[str, str]]) -> str:
    lines = []
    for record in records:
        content = " ".join(record.get("content", "").split())
        if not content:
            continue

        speaker = _speaker_text(record)
        timestamp = record.get("timestamp", "")
        prefix = f"[{timestamp}] " if timestamp else ""
        lines.append(f"- {prefix}{speaker}：{content}")
    return "\n".join(lines)


def _speaker_text(record: dict[str, str]) -> str:
    role = record.get("role", "user")
    if role == "assistant":
        return "AI"
    if role == "event":
        return "事件"

    chat_type = record.get("chat_type", "")
    user_id = record.get("user_id", "")
    if chat_type == "group":
        return f"群聊用户 {user_id}" if user_id else "群聊用户"
    if chat_type == "private":
        return f"单聊用户 {user_id}" if user_id else "单聊用户"
    return f"用户 {user_id}" if user_id else "用户"


def _normalize_role(value: Any) -> str:
    role = str(value).strip().lower()
    if role in {"assistant", "ai", "bot"}:
        return "assistant"
    if role in {"event", "bot_event", "system_event"}:
        return "event"
    return "user"


def _records_char_count(records: list[dict[str, str]]) -> int:
    return sum(len(record.get("content", "")) for record in records)


def _now_text() -> str:
    return datetime.now().isoformat(timespec="seconds")
