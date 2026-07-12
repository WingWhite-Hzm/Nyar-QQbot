import hashlib
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from nyar_bot.ai.memory_repository import (
    JsonRollingMemoryRepository,
    LazySqliteMemoryConnectionFactory,
    MemoryRecord,
    MemoryRepositoryError,
    RollingMemoryRepository,
    SqliteMemoryConnectionSettings,
    SqliteRollingMemoryRepository,
)
from nyar_bot.config import AiConfig
from nyar_bot.core.context import MessageContext


GLOBAL_MEMORY_KEY = "global"
INTERNAL_USER_PREFIX = "U"
INTERNAL_GROUP_PREFIX = "G"
INTERNAL_PRIVATE_PREFIX = "P"
PRIVATE_USER_SCOPE_PREFIX = "private:user"
GROUP_SCOPE_PREFIX = "group"
GROUP_USER_SCOPE_PREFIX = "group_user"
CARD_SCOPE_PREFIX = "card"
SHORT_TERM_SUMMARY_ROLE = "summary"
DEFAULT_SHORT_TERM_PROMPT_RECENT_ENTRIES = 4
DEFAULT_SHORT_TERM_COMPACT_RECENT_ENTRIES = 12
DEFAULT_SHORT_TERM_SUMMARY_MAX_CHARS = 1200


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
        repository: RollingMemoryRepository | None = None,
    ):
        if max_entries <= 0:
            raise ValueError("记忆条数上限必须大于 0")
        if max_chars <= 0:
            raise ValueError("记忆字符上限必须大于 0")

        self.repository = repository or JsonRollingMemoryRepository(file_path)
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

        try:
            self.repository.append_many(normalized_records, trim=self._trim)
        except MemoryRepositoryError as error:
            raise MemoryStoreError(str(error)) from error

    def recent(
        self,
        *,
        limit: int | None = None,
        exclude_message_id: str = "",
        exclude_message_ids: Iterable[str] | None = None,
        allowed_scope_keys: Iterable[str] | None = None,
    ) -> list[dict[str, Any]]:
        try:
            entries = self.repository.list_records()
        except MemoryRepositoryError as error:
            raise MemoryStoreError(str(error)) from error

        normalized_entries = [
            normalized
            for entry in entries
            if isinstance(entry, dict)
            if (normalized := self._normalize_record(entry)) is not None
        ]
        excluded_ids = {
            normalized_id
            for message_id in (exclude_message_ids or [])
            if (normalized_id := str(message_id).strip())
        }
        if exclude_message_id:
            excluded_ids.add(exclude_message_id)
        if excluded_ids:
            normalized_entries = [
                entry
                for entry in normalized_entries
                if entry.get("message_id", "") not in excluded_ids
            ]
        if allowed_scope_keys is not None:
            allowed_scopes = _normalize_scope_key_set(allowed_scope_keys)
            if not allowed_scopes:
                return []
            normalized_entries = [
                entry
                for entry in normalized_entries
                if allowed_scopes.intersection(memory_scope_keys_from_record(entry))
            ]

        if limit is None or limit <= 0:
            return normalized_entries
        return normalized_entries[-limit:]

    def render_recent(
        self,
        *,
        limit: int,
        exclude_message_id: str = "",
        exclude_message_ids: Iterable[str] | None = None,
        allowed_scope_keys: Iterable[str] | None = None,
        max_chars: int | None = None,
    ) -> str:
        return render_memory_records(
            self.recent(
                limit=limit,
                exclude_message_id=exclude_message_id,
                exclude_message_ids=exclude_message_ids,
                allowed_scope_keys=allowed_scope_keys,
            ),
            max_chars=max_chars,
        )

    def _trim(self, entries: list[MemoryRecord]) -> list[MemoryRecord]:
        trimmed = entries[-self.max_entries :]
        while trimmed and _records_char_count(trimmed) > self.max_chars:
            trimmed = trimmed[1:]
        return trimmed

    @staticmethod
    def _normalize_record(record: dict[str, Any]) -> MemoryRecord | None:
        content = str(record.get("content", "")).strip()
        if not content:
            return None
        scope_keys = memory_scope_keys_from_record(record)
        primary_scope = str(record.get("scope_key", "")).strip()
        if not primary_scope and scope_keys:
            primary_scope = scope_keys[0]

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
            "scope_key": primary_scope,
            "scope_keys": list(scope_keys),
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

    def __init__(
        self,
        file_path: str | Path,
        *,
        max_entries: int,
        max_chars: int,
        compact_recent_entries: int = DEFAULT_SHORT_TERM_COMPACT_RECENT_ENTRIES,
        summary_max_chars: int = DEFAULT_SHORT_TERM_SUMMARY_MAX_CHARS,
        repository: RollingMemoryRepository | None = None,
    ):
        super().__init__(
            file_path,
            max_entries=max_entries,
            max_chars=max_chars,
            repository=repository,
        )
        if compact_recent_entries <= 0:
            raise ValueError("短时记忆压缩保留条数必须大于 0")
        if summary_max_chars <= 0:
            raise ValueError("短时记忆摘要字符上限必须大于 0")
        self.compact_recent_entries = compact_recent_entries
        self.summary_max_chars = summary_max_chars

    def append_exchange(
        self,
        context: MessageContext,
        *,
        prompt: str,
        reply: str,
        identity: MemoryIdentity | None = None,
    ) -> None:
        scope_keys = memory_scope_keys_from_context(context)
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
                    "scope_key": _first_scope_key(scope_keys),
                    "scope_keys": list(scope_keys),
                    "message_id": context.message_id,
                    "timestamp": context.timestamp or _now_text(),
                },
            ]
        )

    def render_recent_for_prompt(
        self,
        *,
        limit: int,
        max_chars: int | None = None,
        recent_entries: int = DEFAULT_SHORT_TERM_PROMPT_RECENT_ENTRIES,
        allowed_scope_keys: Iterable[str] | None = None,
    ) -> str:
        """渲染给 prompt 的短时记忆；较早内容先压缩，避免原文反复挤占上下文。"""
        records = self.recent(
            limit=limit,
            allowed_scope_keys=allowed_scope_keys,
        )
        compressed_records = compress_short_term_records(
            records,
            recent_entries=recent_entries,
            max_chars=max_chars,
            summary_max_chars=self.summary_max_chars,
        )
        return render_memory_records(compressed_records, max_chars=max_chars)

    def _trim(self, entries: list[MemoryRecord]) -> list[MemoryRecord]:
        if len(entries) <= self.max_entries and _records_char_count(entries) <= self.max_chars:
            return entries
        if not _records_have_single_primary_scope(entries):
            # 不跨聊天域压缩，避免把不同群聊或私聊合成同一条摘要。
            return super()._trim(entries)

        compressed_entries = compress_short_term_records(
            entries,
            recent_entries=self.compact_recent_entries,
            max_chars=self.max_chars,
            summary_max_chars=self.summary_max_chars,
        )
        return _trim_records_to_limits(
            compressed_entries,
            max_entries=self.max_entries,
            max_chars=self.max_chars,
        )


def build_sensory_memory_store(config: AiConfig) -> SensoryMemoryStore:
    """按配置创建感觉记忆；SQLite 仅在 rolling_memory_backend=sqlite 时启用。"""
    return SensoryMemoryStore(
        config.sensory_memory_path,
        max_entries=config.sensory_memory_max_entries,
        max_chars=config.sensory_memory_max_chars,
        repository=rolling_memory_repository_from_config(
            config,
            layer="sensory",
            file_path=config.sensory_memory_path,
        ),
    )


def build_short_term_memory_store(config: AiConfig) -> ShortTermMemoryStore:
    """按配置创建短时记忆；与感觉记忆共享滚动仓储后端配置。"""
    return ShortTermMemoryStore(
        config.short_term_memory_path,
        max_entries=config.short_term_memory_max_entries,
        max_chars=config.short_term_memory_max_chars,
        compact_recent_entries=config.short_term_memory_compact_recent_entries,
        summary_max_chars=config.short_term_memory_summary_max_chars,
        repository=rolling_memory_repository_from_config(
            config,
            layer="short_term",
            file_path=config.short_term_memory_path,
        ),
    )


def rolling_memory_repository_from_config(
    config: AiConfig,
    *,
    layer: str,
    file_path: str | Path,
) -> RollingMemoryRepository:
    """创建滚动记忆仓储；保留 file_path 以便 JSON 后端继续使用原文件。"""
    if config.rolling_memory_backend == "sqlite":
        return SqliteRollingMemoryRepository(
            LazySqliteMemoryConnectionFactory(
                SqliteMemoryConnectionSettings.from_ai_config(config)
            ),
            layer=layer,
        )
    return JsonRollingMemoryRepository(file_path)


def compress_short_term_records(
    records: list[dict[str, str]],
    *,
    recent_entries: int,
    max_chars: int | None = None,
    summary_max_chars: int = DEFAULT_SHORT_TERM_SUMMARY_MAX_CHARS,
) -> list[dict[str, str]]:
    """压缩短时记忆：旧内容合成摘要，最近内容保留原文。"""
    normalized_records = [
        normalized
        for record in records
        if (normalized := RollingMemoryStore._normalize_record(record)) is not None
    ]
    if not normalized_records:
        return []

    recent_count = min(len(normalized_records), max(0, recent_entries))
    if recent_count <= 0:
        return [_build_short_term_summary_record(normalized_records, summary_max_chars)]
    if len(normalized_records) <= recent_count:
        return _trim_records_to_limits(
            normalized_records,
            max_entries=len(normalized_records),
            max_chars=max_chars,
        )

    older_records = normalized_records[:-recent_count]
    recent_records = normalized_records[-recent_count:]
    summary_record = _build_short_term_summary_record(
        older_records,
        summary_max_chars,
    )
    compressed_records = [summary_record, *recent_records]
    return _trim_records_to_limits(
        compressed_records,
        max_entries=len(compressed_records),
        max_chars=max_chars,
    )


def memory_record_from_context(
    context: MessageContext,
    *,
    role: str,
    content: str | None = None,
    identity: MemoryIdentity | None = None,
) -> dict[str, Any]:
    """把 QQ 消息上下文打包成可存储的记忆记录。"""
    memory_identity = identity or memory_identity_from_context(context)
    scope_keys = memory_scope_keys_from_context(context)
    return {
        "role": role,
        "content": context.clean_content if content is None else content,
        "chat_type": context.chat_type,
        "chat_id": context.chat_id,
        "user_id": context.user_id,
        **memory_identity_to_record(memory_identity),
        "scope_key": scope_keys[0] if scope_keys else "",
        "scope_keys": list(scope_keys),
        "message_id": context.message_id,
        "timestamp": context.timestamp or _now_text(),
    }


def render_memory_records(
    records: list[dict[str, str]],
    *,
    max_chars: int | None = None,
) -> str:
    if max_chars is not None and max_chars <= 0:
        return ""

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
    if max_chars is not None and max_chars > 0:
        return _trim_rendered_lines(lines, max_chars)
    return "\n".join(lines)


def _build_short_term_summary_record(
    records: list[dict[str, str]],
    summary_max_chars: int,
) -> dict[str, str]:
    latest_record = records[-1]
    summary_text = _build_short_term_summary_text(records)
    return {
        "role": SHORT_TERM_SUMMARY_ROLE,
        "content": _trim_line(summary_text, summary_max_chars),
        "chat_type": latest_record.get("chat_type", ""),
        "chat_id": latest_record.get("chat_id", ""),
        "user_id": "",
        "user_ref": "",
        "display_name": "",
        "display_name_source": "summary",
        "chat_ref": latest_record.get("chat_ref", ""),
        "chat_label": latest_record.get("chat_label", ""),
        "scope_key": latest_record.get("scope_key", ""),
        "scope_keys": latest_record.get("scope_keys", []),
        "message_id": f"short-summary:{_stable_hash(summary_text)}",
        "timestamp": latest_record.get("timestamp", "") or _now_text(),
    }


def _build_short_term_summary_text(records: list[dict[str, str]]) -> str:
    lines = _short_term_summary_lines(records)
    return "较早短时记忆摘要：\n" + "\n".join(lines)


def _short_term_summary_lines(records: list[dict[str, str]]) -> list[str]:
    lines = []
    for group in _group_records_by_message_id(records):
        summary_record = next(
            (record for record in group if record.get("role") == SHORT_TERM_SUMMARY_ROLE),
            None,
        )
        if summary_record is not None:
            lines.append(_trim_line(summary_record.get("content", ""), 180))
            continue

        user_record = next((record for record in group if record.get("role") == "user"), None)
        assistant_record = next(
            (record for record in group if record.get("role") == "assistant"),
            None,
        )
        if user_record is not None and assistant_record is not None:
            speaker = _identity_text(user_record)
            user_text = _compact_memory_content(user_record.get("content", ""), 80)
            reply_text = _compact_memory_content(assistant_record.get("content", ""), 110)
            lines.append(f"- {speaker}问：{user_text}；AI答：{reply_text}")
            continue

        record = group[-1]
        speaker = _speaker_text(record)
        content = _compact_memory_content(record.get("content", ""), 150)
        lines.append(f"- {speaker}：{content}")
    return lines


def _group_records_by_message_id(records: list[dict[str, str]]) -> list[list[dict[str, str]]]:
    groups: list[list[dict[str, str]]] = []
    current_key = object()
    for index, record in enumerate(records):
        message_id = record.get("message_id", "").strip()
        key: object = message_id if message_id else f"{index}:{record.get('role', '')}"
        if not groups or key != current_key:
            groups.append([record])
            current_key = key
            continue
        groups[-1].append(record)
    return groups


def _compact_memory_content(content: str, max_chars: int) -> str:
    return _trim_line(" ".join(str(content).split()), max_chars)


def _trim_records_to_limits(
    records: list[dict[str, str]],
    *,
    max_entries: int,
    max_chars: int | None,
) -> list[dict[str, str]]:
    if max_entries <= 0:
        return []

    trimmed = list(records)
    if len(trimmed) > max_entries:
        if trimmed and trimmed[0].get("role") == SHORT_TERM_SUMMARY_ROLE and max_entries > 1:
            trimmed = [trimmed[0], *trimmed[-(max_entries - 1) :]]
        else:
            trimmed = trimmed[-max_entries:]

    if max_chars is None or max_chars <= 0:
        return trimmed

    while trimmed and _records_char_count(trimmed) > max_chars:
        if len(trimmed) == 1:
            trimmed[0] = {
                **trimmed[0],
                "content": _trim_line(trimmed[0].get("content", ""), max_chars),
            }
            break
        if trimmed[0].get("role") == SHORT_TERM_SUMMARY_ROLE:
            # 保留摘要，优先丢弃摘要之后最旧的一条原文记录。
            trimmed.pop(1)
        else:
            trimmed.pop(0)
    return trimmed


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


def memory_scope_keys_from_context(context: MessageContext) -> tuple[str, ...]:
    """返回当前消息可归属的记忆作用域；群聊不会归入用户私聊域。"""
    if context.is_group_chat():
        group_id = context.group_id or context.chat_id
        return _unique_scope_keys(
            [
                group_memory_scope_key(group_id),
                group_user_memory_scope_key(group_id, context.user_id),
            ]
        )
    if context.is_private_chat():
        user_id = context.user_id or context.private_id or context.chat_id
        return _unique_scope_keys([private_user_memory_scope_key(user_id)])
    return ()


def allowed_memory_scope_keys_from_context(context: MessageContext) -> tuple[str, ...]:
    """回复时允许读取的动态记忆作用域。"""
    return memory_scope_keys_from_context(context)


def memory_scope_keys_from_record(record: dict[str, Any]) -> tuple[str, ...]:
    raw_scope_keys = record.get("scope_keys", [])
    candidates: list[str] = []
    if isinstance(raw_scope_keys, str):
        candidates.extend(raw_scope_keys.replace(",", "|").split("|"))
    elif isinstance(raw_scope_keys, list | tuple | set):
        candidates.extend(str(scope_key) for scope_key in raw_scope_keys)

    candidates.append(str(record.get("scope_key", "")).strip())
    candidates.extend(_derived_memory_scope_keys(record))
    return _unique_scope_keys(candidates)


def primary_memory_scope_key_from_record(record: dict[str, Any]) -> str:
    return _first_scope_key(memory_scope_keys_from_record(record))


def private_user_memory_scope_key(user_id: Any) -> str:
    normalized_id = _normalize_scope_id(user_id)
    return f"{PRIVATE_USER_SCOPE_PREFIX}:{normalized_id}" if normalized_id else ""


def group_memory_scope_key(group_id: Any) -> str:
    normalized_id = _normalize_scope_id(group_id)
    return f"{GROUP_SCOPE_PREFIX}:{normalized_id}" if normalized_id else ""


def group_user_memory_scope_key(group_id: Any, user_id: Any) -> str:
    normalized_group_id = _normalize_scope_id(group_id)
    normalized_user_id = _normalize_scope_id(user_id)
    if not normalized_group_id or not normalized_user_id:
        return ""
    return f"{GROUP_USER_SCOPE_PREFIX}:{normalized_group_id}:{normalized_user_id}"


def card_memory_scope_key(card_id: Any) -> str:
    normalized_id = _normalize_scope_id(card_id)
    return f"{CARD_SCOPE_PREFIX}:{normalized_id}" if normalized_id else ""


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
    if role == SHORT_TERM_SUMMARY_ROLE:
        return "短时记忆摘要"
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
    if role in {SHORT_TERM_SUMMARY_ROLE, "memory_summary", "compressed"}:
        return SHORT_TERM_SUMMARY_ROLE
    if role in {"event", "bot_event", "system_event"}:
        return "event"
    return "user"


def _derived_memory_scope_keys(record: dict[str, Any]) -> list[str]:
    chat_type = str(record.get("chat_type", "")).strip()
    chat_id = str(record.get("chat_id", "")).strip()
    user_id = str(record.get("user_id", "")).strip()
    if chat_type == "group":
        return [
            group_memory_scope_key(chat_id),
            group_user_memory_scope_key(chat_id, user_id),
        ]
    if chat_type == "private":
        return [private_user_memory_scope_key(user_id or chat_id)]
    return []


def _normalize_scope_id(value: Any) -> str:
    return str(value).strip()


def _normalize_scope_key_set(scope_keys: Iterable[str]) -> set[str]:
    return {
        normalized_scope
        for scope_key in scope_keys
        if (normalized_scope := str(scope_key).strip())
    }


def _unique_scope_keys(scope_keys: Iterable[str]) -> tuple[str, ...]:
    unique_keys: list[str] = []
    seen_keys: set[str] = set()
    for scope_key in scope_keys:
        normalized_scope = str(scope_key).strip()
        if not normalized_scope or normalized_scope in seen_keys:
            continue
        unique_keys.append(normalized_scope)
        seen_keys.add(normalized_scope)
    return tuple(unique_keys)


def _first_scope_key(scope_keys: Iterable[str]) -> str:
    for scope_key in scope_keys:
        normalized_scope = str(scope_key).strip()
        if normalized_scope:
            return normalized_scope
    return ""


def _records_have_single_primary_scope(records: list[dict[str, Any]]) -> bool:
    scope_keys = {
        primary_scope
        for record in records
        if (primary_scope := primary_memory_scope_key_from_record(record))
    }
    return len(scope_keys) <= 1


def _records_char_count(records: list[dict[str, str]]) -> int:
    return sum(len(record.get("content", "")) for record in records)


def _trim_rendered_lines(lines: list[str], max_chars: int) -> str:
    """按 prompt 预算裁剪渲染文本；优先保留最新的记忆行。"""
    selected_lines: list[str] = []
    total_chars = 0
    for line in reversed(lines):
        separator_chars = 1 if selected_lines else 0
        next_total = total_chars + separator_chars + len(line)
        if next_total <= max_chars:
            selected_lines.append(line)
            total_chars = next_total
            continue

        if not selected_lines:
            selected_lines.append(_trim_line(line, max_chars))
        break
    return "\n".join(reversed(selected_lines))


def _trim_line(line: str, max_chars: int) -> str:
    if max_chars <= 3:
        return line[:max_chars]
    return line[: max_chars - 3].rstrip() + "..."


def _stable_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:8]


def _now_text() -> str:
    return datetime.now().isoformat(timespec="seconds")
