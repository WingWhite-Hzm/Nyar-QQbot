import hashlib
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from nyar_bot.core.context import MessageContext
from nyar_bot.storage.json_store import JsonStore


GLOBAL_MEMORY_KEY = "global"
INTERNAL_USER_PREFIX = "U"
INTERNAL_GROUP_PREFIX = "G"
INTERNAL_PRIVATE_PREFIX = "P"


class MemoryStoreError(Exception):
    """AI 记忆文件无法读写或内容结构异常。"""


@dataclass(frozen=True, slots=True)
class MemoryIdentity:
    """AI prompt 使用的身份信息；不直接暴露真实 OpenID。"""

    user_ref: str
    chat_ref: str
    chat_label: str
    display_name: str = ""
    display_name_source: str = "fallback"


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
            "user_ref": str(record.get("user_ref", "")).strip()
            or user_ref_from_openid(record.get("user_id", "")),
            "display_name": str(record.get("display_name", "")).strip(),
            "display_name_source": str(
                record.get("display_name_source", "fallback")
            ).strip()
            or "fallback",
            "chat_ref": str(record.get("chat_ref", "")).strip()
            or chat_ref_from_record(record),
            "chat_label": str(record.get("chat_label", "")).strip()
            or chat_label_from_record(record),
            "message_id": str(record.get("message_id", "")).strip(),
            "timestamp": str(record.get("timestamp", "")).strip() or _now_text(),
        }


class SensoryMemoryStore(RollingMemoryStore):
    """感觉记忆：记录收到的原始消息，只做滚动保留。"""

    def append_context(
        self,
        context: MessageContext,
        identity: MemoryIdentity | None = None,
    ) -> None:
        self.append(memory_record_from_context(context, role="user", identity=identity))

    def append_event(
        self,
        context: MessageContext,
        content: str,
        identity: MemoryIdentity | None = None,
    ) -> None:
        """记录命令执行后的事件摘要，避免把 Bot 完整回复当作用户发言。"""
        self.append(
            memory_record_from_context(
                context,
                role="event",
                content=content,
                identity=identity,
            )
        )


class ShortTermMemoryStore(RollingMemoryStore):
    """短时记忆：记录 AI 参与过的问答上下文。"""

    def append_exchange(
        self,
        context: MessageContext,
        *,
        prompt: str,
        reply: str,
        identity: MemoryIdentity | None = None,
    ) -> None:
        self.append_many(
            [
                memory_record_from_context(
                    context,
                    role="user",
                    content=prompt,
                    identity=identity,
                ),
                {
                    "role": "assistant",
                    "content": reply,
                    "chat_type": context.chat_type,
                    "chat_id": context.chat_id,
                    "user_id": context.user_id,
                    **memory_identity_to_record(
                        identity or memory_identity_from_context(context)
                    ),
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
    identity: MemoryIdentity | None = None,
) -> dict[str, str]:
    """把 QQ 消息上下文打包成可存储的记忆记录。"""
    memory_identity = identity or memory_identity_from_context(context)
    return {
        "role": role,
        "content": context.clean_content if content is None else content,
        "chat_type": context.chat_type,
        "chat_id": context.chat_id,
        "user_id": context.user_id,
        **memory_identity_to_record(memory_identity),
        "message_id": context.message_id,
        "timestamp": context.timestamp or _now_text(),
    }


def render_memory_records(records: list[dict[str, str]]) -> str:
    lines = []
    for record in records:
        content = " ".join(record.get("content", "").split())
        if not content:
            continue

        domain = _domain_text(record)
        speaker = _speaker_text(record)
        timestamp = record.get("timestamp", "")
        prefix = f"[{timestamp}] " if timestamp else ""
        lines.append(f"- {prefix}{domain}{speaker}：{content}")
    return "\n".join(lines)


def memory_identity_from_context(
    context: MessageContext,
    *,
    display_name: str = "",
    display_name_source: str = "fallback",
) -> MemoryIdentity:
    """根据上下文生成 AI 可见身份；真实 OpenID 只用于生成短标识。"""
    return MemoryIdentity(
        user_ref=user_ref_from_openid(context.user_id),
        chat_ref=chat_ref_from_context(context),
        chat_label=chat_label_from_context(context),
        display_name=display_name.strip(),
        display_name_source=display_name_source.strip() or "fallback",
    )


def memory_identity_to_record(identity: MemoryIdentity) -> dict[str, str]:
    return {
        "user_ref": identity.user_ref,
        "display_name": identity.display_name,
        "display_name_source": identity.display_name_source,
        "chat_ref": identity.chat_ref,
        "chat_label": identity.chat_label,
    }


def format_memory_identity(identity: MemoryIdentity) -> str:
    display_name = identity.display_name.strip() or "这位用户"
    if identity.user_ref:
        return f"{display_name}（内部用户 {identity.user_ref}）"
    return display_name


def user_ref_from_openid(openid: Any) -> str:
    normalized_openid = str(openid).strip()
    if not normalized_openid:
        return f"{INTERNAL_USER_PREFIX}-unknown"
    return f"{INTERNAL_USER_PREFIX}-{_stable_hash(normalized_openid)}"


def chat_ref_from_context(context: MessageContext) -> str:
    chat_id = context.group_id or context.chat_id
    prefix = INTERNAL_GROUP_PREFIX if context.is_group_chat() else INTERNAL_PRIVATE_PREFIX
    return f"{prefix}-{_stable_hash(f'{context.chat_type}:{chat_id}')}"


def chat_ref_from_record(record: dict[str, Any]) -> str:
    chat_type = str(record.get("chat_type", "")).strip()
    chat_id = str(record.get("chat_id", "")).strip()
    prefix = INTERNAL_GROUP_PREFIX if chat_type == "group" else INTERNAL_PRIVATE_PREFIX
    return f"{prefix}-{_stable_hash(f'{chat_type}:{chat_id}')}" if chat_id else ""


def chat_label_from_context(context: MessageContext) -> str:
    if context.is_group_chat():
        return "群聊"
    if context.is_private_chat():
        return "单聊"
    return "未知会话"


def chat_label_from_record(record: dict[str, Any]) -> str:
    chat_type = str(record.get("chat_type", "")).strip()
    if chat_type == "group":
        return "群聊"
    if chat_type == "private":
        return "单聊"
    return "未知会话"


def _domain_text(record: dict[str, str]) -> str:
    chat_label = record.get("chat_label", "") or chat_label_from_record(record)
    chat_ref = record.get("chat_ref", "")
    if chat_label == "群聊" and chat_ref:
        return f"[{chat_label} {chat_ref}] "
    return f"[{chat_label}] " if chat_label else ""


def _speaker_text(record: dict[str, str]) -> str:
    role = record.get("role", "user")
    if role == "assistant":
        return "AI"
    if role == "event":
        return f"事件（{_identity_text(record)}）"

    return _identity_text(record)


def _identity_text(record: dict[str, str]) -> str:
    return format_memory_identity(
        MemoryIdentity(
            user_ref=record.get("user_ref", "").strip(),
            chat_ref=record.get("chat_ref", "").strip(),
            chat_label=record.get("chat_label", "").strip(),
            display_name=record.get("display_name", "").strip(),
            display_name_source=record.get("display_name_source", "fallback").strip(),
        )
    )


def _normalize_role(value: Any) -> str:
    role = str(value).strip().lower()
    if role in {"assistant", "ai", "bot"}:
        return "assistant"
    if role in {"event", "bot_event", "system_event"}:
        return "event"
    return "user"


def _records_char_count(records: list[dict[str, str]]) -> int:
    return sum(len(record.get("content", "")) for record in records)


def _stable_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:8]


def _now_text() -> str:
    return datetime.now().isoformat(timespec="seconds")
