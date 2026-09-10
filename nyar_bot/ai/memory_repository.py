import hashlib
import json
import re
import sqlite3
import time
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

from nyar_bot.config import AiConfig
from nyar_bot.storage.json_store import JsonStore, StorageError


MemoryRecord = dict[str, Any]
SQLITE_SCHEMA_VERSION = 8
SQLITE_ROLLING_MEMORY_TABLE = "ai_rolling_memory_entries"
SQLITE_LONG_TERM_MEMORY_TABLE = "ai_long_term_memories"
SQLITE_LONG_TERM_ENTRY_TABLE = "ai_long_term_memory_entries"
SQLITE_LONG_TERM_CANDIDATE_TABLE = "ai_long_term_memory_candidates"
SQLITE_MEMORY_SOURCE_TABLE = "ai_memory_sources"
SQLITE_MAINTENANCE_STATE_TABLE = "ai_memory_maintenance_state"
_SQLITE_JOURNAL_MODES = {"DELETE", "TRUNCATE", "PERSIST", "MEMORY", "WAL", "OFF"}
_GLOBAL_SCOPE_KEY = "global"
_PRIVATE_ONLY_VISIBILITY = "private_only"
LONG_TERM_INDEX_STATUS_PENDING = "pending"
LONG_TERM_INDEX_STATUS_INDEXED = "indexed"
LONG_TERM_INDEX_STATUS_FAILED = "failed"
_LONG_TERM_INDEX_STATUSES = {
    LONG_TERM_INDEX_STATUS_PENDING,
    LONG_TERM_INDEX_STATUS_INDEXED,
    LONG_TERM_INDEX_STATUS_FAILED,
}
_LONG_TERM_ENTRY_ID_NAMESPACE = uuid.UUID("ce4e7daf-82d0-5a5a-972b-14dd1f561060")
_LONG_TERM_QUERY_CATEGORY_WORDS: dict[str, tuple[str, ...]] = {
    "group_preference": ("偏好", "喜欢", "讨厌", "习惯", "口味", "倾向"),
    "user_preference": ("偏好", "喜欢", "讨厌", "习惯", "口味", "本人", "我的"),
    "group_setting": ("设定", "约定", "决定", "本群", "团设定", "世界观", "规则"),
    "private_note": ("私聊", "个人", "本人", "我的", "秘密"),
    "long_term_note": ("记住", "以后", "长期", "重要"),
    "bot_setting": ("骰娘", "奈亚子", "机器人", "回复", "风格", "人格"),
}
_LONG_TERM_QUERY_STOP_TERMS = {
    "什么",
    "怎么",
    "如何",
    "一下",
    "这个",
    "那个",
    "有没有",
    "有什",
}


class MemoryRepositoryError(Exception):
    """记忆数据访问层异常；上层负责转换为用户可理解的运行错误。"""


class RollingMemoryRepository(Protocol):
    """滚动记忆仓库接口，后续 SQLite/MySQL 实现需要遵守这个形状。"""

    def append_many(
        self,
        records: Iterable[MemoryRecord],
        *,
        trim: Callable[[list[MemoryRecord]], list[MemoryRecord]],
    ) -> None:
        """写入多条记录，并由调用方提供裁剪策略。"""

    def list_records(self) -> list[MemoryRecord]:
        """按写入顺序返回当前保留的记录。"""

    def replace_records(
        self,
        records: Iterable[MemoryRecord],
        *,
        trim: Callable[[list[MemoryRecord]], list[MemoryRecord]],
    ) -> None:
        """整体替换当前层的滚动记忆；主要用于迁移和维护工具。"""


class LongTermMemoryRepository(Protocol):
    """长时记忆仓库接口；JSON/SQLite 都通过它隔离存储细节。"""

    def get_memory(self, scope_key: str) -> str:
        """读取指定作用域的长时记忆文本。"""

    def set_memory(self, scope_key: str, content: str) -> None:
        """写入指定作用域的长时记忆文本。"""

    def append_memory_entry(self, entry: "LongTermMemoryEntry") -> None:
        """追加一条结构化长时记忆；不覆盖同作用域下的其他条目。"""

    def list_memory_scope_keys(self) -> tuple[str, ...]:
        """列出当前存在正式长时记忆的作用域，用于本地维护工具导航。"""

    def list_memory_entries(self, scope_key: str) -> list["LongTermMemoryEntry"]:
        """列出指定作用域的正式长时记忆条目，包含旧版整段内容兼容结果。"""

    def replace_memory_entries(
        self,
        scope_key: str,
        entries: Iterable["LongTermMemoryEntry"],
    ) -> None:
        """用结构化条目替换指定作用域的正式长时记忆。"""

    def find_memories(
        self,
        *,
        scope_keys: Iterable[str],
        query: str = "",
        limit: int | None = None,
    ) -> list["LongTermMemoryEntry"]:
        """在允许的作用域内检索长时记忆。"""

    def set_memory_index_status(self, entry_id: str, status: str) -> bool:
        """只更新正式长时记忆的派生索引状态。"""


class LongTermMemoryCandidateRepository(Protocol):
    """长时记忆候选仓库；候选需要后续程序规则审核后才写入正式长时记忆。"""

    def append_candidates(
        self,
        candidates: Iterable["LongTermMemoryCandidate"],
    ) -> int:
        """追加候选，返回实际新增条数。"""

    def list_candidates(
        self,
        *,
        status: str | None = "pending",
        limit: int | None = None,
    ) -> list["LongTermMemoryCandidate"]:
        """按写入顺序列出候选；默认只列出待处理候选。"""

    def set_candidate_status(
        self,
        candidate: "LongTermMemoryCandidate",
        status: str,
    ) -> bool:
        """更新候选处理状态；返回是否找到对应候选。"""

    def set_candidate_resolution(
        self,
        candidate: "LongTermMemoryCandidate",
        *,
        status: str,
        target_entry_id: str,
        before_content: str,
        after_content: str,
        resolved_at: str = "",
    ) -> bool:
        """记录受控遗忘/替代的目标、前后内容和执行状态。"""

    def replace_candidates(
        self,
        candidates: Iterable["LongTermMemoryCandidate"],
    ) -> int:
        """整体替换候选池；主要用于 JSON 到 SQLite 迁移。"""


class MaintenanceStateRepository(Protocol):
    """维护进度仓库接口；JSON/SQLite 都按 state_key 存取状态对象。"""

    def load_state(self, state_key: str) -> dict[str, Any]:
        """读取指定维护状态对象。"""

    def save_state(self, state_key: str, state: dict[str, Any]) -> None:
        """保存指定维护状态对象。"""


@dataclass(frozen=True, slots=True)
class LongTermMemoryMigrationResult:
    """长时记忆迁移结果；工具脚本用它给维护者明确反馈。"""

    scanned_count: int
    migrated_count: int
    skipped_count: int


@dataclass(frozen=True, slots=True)
class RollingMemoryMigrationResult:
    """滚动记忆迁移结果。"""

    layer: str
    scanned_count: int
    migrated_count: int
    skipped_count: int


@dataclass(frozen=True, slots=True)
class MaintenanceStateMigrationResult:
    """维护进度迁移结果。"""

    state_key: str
    scanned_count: int
    migrated_count: int
    skipped_count: int


@dataclass(frozen=True, slots=True)
class LongTermCandidateMigrationResult:
    """长时记忆候选迁移结果。"""

    scanned_count: int
    migrated_count: int
    skipped_count: int


@dataclass(frozen=True, slots=True)
class LongTermMemoryEntry:
    """一条可进入 prompt 的长时记忆；后续可扩展为更细粒度的原子记忆。"""

    scope_key: str
    content: str
    entry_id: str = ""
    content_hash: str = ""
    index_status: str = LONG_TERM_INDEX_STATUS_PENDING
    category: str = ""
    tags: tuple[str, ...] = ()
    visibility: str = "local"
    importance: float = 1.0
    confidence: float = 1.0
    polarity: str = "neutral"
    expires_at: str = ""
    supersedes_entry_id: str = ""
    updated_at: str = ""


@dataclass(frozen=True, slots=True)
class LongTermMemoryCandidate:
    """结构化长时记忆写入候选；它不是正式记忆。"""

    scope_key: str
    content: str
    action: str = "add"
    category: str = ""
    tags: tuple[str, ...] = ()
    visibility: str = "local"
    importance: float = 1.0
    confidence: float = 1.0
    polarity: str = "neutral"
    expires_at: str = ""
    supersedes_entry_id: str = ""
    source_type: str = ""
    source_key: str = ""
    source_scope_key: str = ""
    status: str = "pending"
    resolution_target_entry_id: str = ""
    resolution_before_content: str = ""
    resolution_after_content: str = ""
    resolved_at: str = ""
    created_at: str = ""
    updated_at: str = ""


@dataclass(frozen=True, slots=True)
class _LongTermMemorySearchQuery:
    """长时记忆检索用的轻量查询对象，避免在排序时反复解析文本。"""

    raw_text: str
    terms: tuple[str, ...]
    categories: tuple[str, ...]


class JsonRollingMemoryRepository:
    """基于 JSON 文件的滚动记忆仓库，作为迁移 SQLite 前的默认实现。"""

    def __init__(self, file_path: str | Path):
        self.store = JsonStore(file_path)

    def append_many(
        self,
        records: Iterable[MemoryRecord],
        *,
        trim: Callable[[list[MemoryRecord]], list[MemoryRecord]],
    ) -> None:
        with self.store.locked():
            data = self.store.load()
            entries = data.get("entries", [])
            if not isinstance(entries, list):
                raise MemoryRepositoryError(
                    f"记忆文件 entries 必须是列表：{self.store.file_path}"
                )

            entries.extend(dict(record) for record in records)
            data["entries"] = trim(entries)
            self.store.save(data)

    def list_records(self) -> list[MemoryRecord]:
        with self.store.locked():
            data = self.store.load()
            entries = data.get("entries", [])
            if not isinstance(entries, list):
                raise MemoryRepositoryError(
                    f"记忆文件 entries 必须是列表：{self.store.file_path}"
                )
            return [dict(entry) for entry in entries if isinstance(entry, dict)]

    def replace_records(
        self,
        records: Iterable[MemoryRecord],
        *,
        trim: Callable[[list[MemoryRecord]], list[MemoryRecord]],
    ) -> None:
        with self.store.locked():
            self.store.save(
                {
                    "entries": trim([dict(record) for record in records]),
                    "updated_at": _now_text(),
                }
            )


class JsonLongTermMemoryRepository:
    """基于 JSON 文件的长时记忆仓库。"""

    def __init__(self, file_path: str | Path):
        self.store = JsonStore(file_path)

    def get_memory(self, scope_key: str) -> str:
        memory_data = self.store.load().get(scope_key, {})
        return _long_term_content_from_json_value(memory_data)

    def set_memory(self, scope_key: str, content: str) -> None:
        normalized_scope = str(scope_key).strip()
        if not normalized_scope:
            raise MemoryRepositoryError("JSON 长时记忆作用域不能为空")
        normalized_entry = _normalize_long_term_entry(
            LongTermMemoryEntry(scope_key=normalized_scope, content=content)
        )
        with self.store.locked():
            data = self.store.load()
            data[normalized_scope] = {
                "entries": (
                    [_long_term_entry_to_record(normalized_entry)]
                    if normalized_entry is not None
                    else []
                ),
                "updated_at": _now_text(),
            }
            self.store.save(data)

    def append_memory_entry(self, entry: LongTermMemoryEntry) -> None:
        normalized_entry = _normalize_long_term_entry(entry)
        if normalized_entry is None:
            return

        with self.store.locked():
            data = self.store.load()
            current_entries = _long_term_entries_from_json_value(
                normalized_entry.scope_key,
                data.get(normalized_entry.scope_key, {}),
            )
            if _has_same_long_term_entry(current_entries, normalized_entry):
                return

            current_entries.append(normalized_entry)
            data[normalized_entry.scope_key] = {
                "entries": [
                    _long_term_entry_to_record(current_entry)
                    for current_entry in current_entries
                ],
                "updated_at": _now_text(),
            }
            self.store.save(data)

    def list_memory_scope_keys(self) -> tuple[str, ...]:
        data = self.store.load()
        scope_keys: list[str] = []
        for raw_scope_key, raw_value in data.items():
            scope_key = str(raw_scope_key).strip()
            if not scope_key:
                continue
            if _long_term_entries_from_json_value(scope_key, raw_value):
                scope_keys.append(scope_key)
        return tuple(scope_keys)

    def list_memory_entries(self, scope_key: str) -> list[LongTermMemoryEntry]:
        normalized_scope = str(scope_key).strip()
        if not normalized_scope:
            raise MemoryRepositoryError("JSON 长时记忆作用域不能为空")
        data = self.store.load()
        return _long_term_entries_from_json_value(
            normalized_scope,
            data.get(normalized_scope, {}),
        )

    def replace_memory_entries(
        self,
        scope_key: str,
        entries: Iterable[LongTermMemoryEntry],
    ) -> None:
        normalized_scope = str(scope_key).strip()
        if not normalized_scope:
            raise MemoryRepositoryError("JSON 长时记忆作用域不能为空")
        normalized_entries = _normalize_long_term_entries_for_scope(
            normalized_scope,
            entries,
        )
        with self.store.locked():
            data = self.store.load()
            data[normalized_scope] = {
                "entries": [
                    _long_term_entry_to_record(entry)
                    for entry in normalized_entries
                ],
                "updated_at": _now_text(),
            }
            self.store.save(data)

    def find_memories(
        self,
        *,
        scope_keys: Iterable[str],
        query: str = "",
        limit: int | None = None,
    ) -> list[LongTermMemoryEntry]:
        allowed_scope_keys = _normalize_scope_key_list(scope_keys)
        if not allowed_scope_keys:
            return []

        data = self.store.load()
        entries: list[LongTermMemoryEntry] = []
        for scope_key in allowed_scope_keys:
            entries.extend(
                _long_term_entries_from_json_value(scope_key, data.get(scope_key, {}))
            )
        return _rank_long_term_memory_entries(
            entries,
            scope_keys=allowed_scope_keys,
            query=query,
            limit=limit,
        )

    def set_memory_index_status(self, entry_id: str, status: str) -> bool:
        normalized_id = _normalize_long_term_entry_id(entry_id)
        normalized_status = _normalize_long_term_index_status(status)
        with self.store.locked():
            data = self.store.load()
            for raw_scope_key, raw_value in list(data.items()):
                scope_key = str(raw_scope_key).strip()
                entries = _long_term_entries_from_json_value(scope_key, raw_value)
                for index, entry in enumerate(entries):
                    if entry.entry_id != normalized_id:
                        continue
                    if entry.index_status == normalized_status:
                        return True
                    entries[index] = replace(entry, index_status=normalized_status)
                    updated_at = (
                        str(raw_value.get("updated_at", "")).strip()
                        if isinstance(raw_value, dict)
                        else ""
                    )
                    data[scope_key] = {
                        "entries": [
                            _long_term_entry_to_record(current) for current in entries
                        ],
                        "updated_at": updated_at or _now_text(),
                    }
                    self.store.save(data)
                    return True
        return False


class JsonLongTermMemoryCandidateRepository:
    """基于 JSON 文件的长时记忆候选仓库，便于默认配置下先观察候选质量。"""

    def __init__(self, file_path: str | Path):
        self.store = JsonStore(file_path)

    def append_candidates(
        self,
        candidates: Iterable[LongTermMemoryCandidate],
    ) -> int:
        normalized_candidates = [
            candidate
            for candidate in (_normalize_candidate(candidate) for candidate in candidates)
            if candidate is not None
        ]
        if not normalized_candidates:
            return 0

        with self.store.locked():
            data = self.store.load()
            entries = data.get("candidates", [])
            if not isinstance(entries, list):
                raise MemoryRepositoryError(
                    f"长时记忆候选文件 candidates 必须是列表：{self.store.file_path}"
                )

            existing_keys = {
                _candidate_unique_key(candidate)
                for raw_entry in entries
                if isinstance(raw_entry, dict)
                if (candidate := _candidate_from_record(raw_entry)) is not None
            }
            added_count = 0
            for candidate in normalized_candidates:
                unique_key = _candidate_unique_key(candidate)
                if unique_key in existing_keys:
                    continue
                entries.append(_candidate_to_record(candidate))
                existing_keys.add(unique_key)
                added_count += 1

            data["candidates"] = entries
            self.store.save(data)
            return added_count

    def list_candidates(
        self,
        *,
        status: str | None = "pending",
        limit: int | None = None,
    ) -> list[LongTermMemoryCandidate]:
        data = self.store.load()
        entries = data.get("candidates", [])
        if not isinstance(entries, list):
            raise MemoryRepositoryError(
                f"长时记忆候选文件 candidates 必须是列表：{self.store.file_path}"
            )

        candidates = [
            candidate
            for raw_entry in entries
            if isinstance(raw_entry, dict)
            if (candidate := _candidate_from_record(raw_entry)) is not None
        ]
        if status is not None:
            normalized_status = str(status).strip()
            candidates = [
                candidate
                for candidate in candidates
                if candidate.status == normalized_status
            ]
        if limit is None or limit <= 0:
            return candidates
        return candidates[:limit]

    def set_candidate_status(
        self,
        candidate: LongTermMemoryCandidate,
        status: str,
    ) -> bool:
        normalized_candidate = _normalize_candidate(candidate)
        if normalized_candidate is None:
            return False
        normalized_status = _normalize_candidate_status(status)
        target_key = _candidate_unique_key(normalized_candidate)

        with self.store.locked():
            data = self.store.load()
            entries = data.get("candidates", [])
            if not isinstance(entries, list):
                raise MemoryRepositoryError(
                    f"长时记忆候选文件 candidates 必须是列表：{self.store.file_path}"
                )

            for index, raw_entry in enumerate(entries):
                if not isinstance(raw_entry, dict):
                    continue
                current_candidate = _candidate_from_record(raw_entry)
                if current_candidate is None:
                    continue
                if _candidate_unique_key(current_candidate) != target_key:
                    continue
                entries[index] = _candidate_to_record(
                    _candidate_with_status(current_candidate, normalized_status)
                )
                data["candidates"] = entries
                self.store.save(data)
                return True
        return False

    def set_candidate_resolution(
        self,
        candidate: LongTermMemoryCandidate,
        *,
        status: str,
        target_entry_id: str,
        before_content: str,
        after_content: str,
        resolved_at: str = "",
    ) -> bool:
        normalized_candidate = _normalize_candidate(candidate)
        if normalized_candidate is None:
            return False
        updated_candidate = _candidate_with_resolution(
            normalized_candidate,
            status=status,
            target_entry_id=target_entry_id,
            before_content=before_content,
            after_content=after_content,
            resolved_at=resolved_at,
        )
        target_key = _candidate_unique_key(normalized_candidate)

        with self.store.locked():
            data = self.store.load()
            entries = data.get("candidates", [])
            if not isinstance(entries, list):
                raise MemoryRepositoryError(
                    f"长时记忆候选文件 candidates 必须是列表：{self.store.file_path}"
                )
            for index, raw_entry in enumerate(entries):
                if not isinstance(raw_entry, dict):
                    continue
                current_candidate = _candidate_from_record(raw_entry)
                if current_candidate is None:
                    continue
                if _candidate_unique_key(current_candidate) != target_key:
                    continue
                if current_candidate.status != normalized_candidate.status:
                    return False
                entries[index] = _candidate_to_record(updated_candidate)
                data["candidates"] = entries
                self.store.save(data)
                return True
        return False

    def replace_candidates(
        self,
        candidates: Iterable[LongTermMemoryCandidate],
    ) -> int:
        normalized_candidates = _deduplicate_candidates(
            candidate
            for candidate in (_normalize_candidate(candidate) for candidate in candidates)
            if candidate is not None
        )
        with self.store.locked():
            self.store.save(
                {
                    "candidates": [
                        _candidate_to_record(candidate)
                        for candidate in normalized_candidates
                    ],
                    "updated_at": _now_text(),
                }
            )
        return len(normalized_candidates)


class JsonMaintenanceStateRepository:
    """基于 JSON 文件的维护进度仓库；兼容旧版根对象格式。"""

    def __init__(self, file_path: str | Path):
        self.store = JsonStore(file_path)

    def load_state(self, state_key: str) -> dict[str, Any]:
        del state_key
        try:
            return dict(self.store.load())
        except StorageError as error:
            raise MemoryRepositoryError(
                f"JSON 维护进度读取失败：{self.store.file_path}"
            ) from error

    def save_state(self, state_key: str, state: dict[str, Any]) -> None:
        del state_key
        try:
            self.store.save(dict(state))
        except StorageError as error:
            raise MemoryRepositoryError(
                f"JSON 维护进度写入失败：{self.store.file_path}"
            ) from error


def migrate_json_long_term_memory_to_repository(
    file_path: str | Path,
    target_repository: LongTermMemoryRepository,
    *,
    overwrite: bool = False,
) -> LongTermMemoryMigrationResult:
    """把旧 JSON 长时记忆迁移到目标仓库；默认不覆盖目标已有内容。"""
    try:
        source_data = JsonStore(file_path).load()
    except StorageError as error:
        raise MemoryRepositoryError(f"无法读取 JSON 长时记忆：{file_path}") from error

    migrated_count = 0
    skipped_count = 0
    for raw_scope_key, raw_memory in source_data.items():
        scope_key = str(raw_scope_key).strip()
        entries = _long_term_entries_from_json_value(scope_key, raw_memory)
        if not scope_key or not entries:
            skipped_count += 1
            continue
        if not overwrite and target_repository.get_memory(scope_key):
            skipped_count += 1
            continue

        if overwrite:
            # 先用 set_memory 清空目标作用域，再逐条追加结构化内容。
            target_repository.set_memory(scope_key, "")
        for entry in entries:
            target_repository.append_memory_entry(entry)
        migrated_count += 1

    return LongTermMemoryMigrationResult(
        scanned_count=len(source_data),
        migrated_count=migrated_count,
        skipped_count=skipped_count,
    )


def migrate_json_long_term_memory_to_sqlite(
    file_path: str | Path,
    connection_factory: "LazySqliteMemoryConnectionFactory",
    *,
    overwrite: bool = False,
) -> LongTermMemoryMigrationResult:
    """把 JSON 长时记忆迁移到 SQLite 长时记忆表。"""
    return migrate_json_long_term_memory_to_repository(
        file_path,
        SqliteLongTermMemoryRepository(connection_factory),
        overwrite=overwrite,
    )


def migrate_json_rolling_memory_to_sqlite(
    file_path: str | Path,
    connection_factory: "LazySqliteMemoryConnectionFactory",
    *,
    layer: str,
    max_entries: int,
    max_chars: int,
    overwrite: bool = False,
) -> RollingMemoryMigrationResult:
    """把 JSON 感觉/短时滚动记忆迁移到 SQLite 指定 layer。"""
    source_repository = JsonRollingMemoryRepository(file_path)
    target_repository = SqliteRollingMemoryRepository(
        connection_factory,
        layer=layer,
    )
    source_records = source_repository.list_records()
    if not source_records:
        return RollingMemoryMigrationResult(
            layer=layer,
            scanned_count=0,
            migrated_count=0,
            skipped_count=0,
        )

    existing_records = target_repository.list_records()
    if existing_records and not overwrite:
        return RollingMemoryMigrationResult(
            layer=layer,
            scanned_count=len(source_records),
            migrated_count=0,
            skipped_count=len(source_records),
        )

    trim = lambda records: _trim_memory_records(
        records,
        max_entries=max_entries,
        max_chars=max_chars,
    )
    if overwrite:
        target_repository.replace_records(source_records, trim=trim)
    else:
        target_repository.append_many(source_records, trim=trim)
    migrated_count = len(target_repository.list_records())
    return RollingMemoryMigrationResult(
        layer=layer,
        scanned_count=len(source_records),
        migrated_count=migrated_count,
        skipped_count=max(0, len(source_records) - migrated_count),
    )


def migrate_json_long_term_candidates_to_sqlite(
    file_path: str | Path,
    connection_factory: "LazySqliteMemoryConnectionFactory",
    *,
    overwrite: bool = False,
) -> LongTermCandidateMigrationResult:
    """把 JSON 长时记忆候选池迁移到 SQLite。"""
    source_repository = JsonLongTermMemoryCandidateRepository(file_path)
    target_repository = SqliteLongTermMemoryCandidateRepository(connection_factory)
    source_candidates = source_repository.list_candidates(status=None)
    if not source_candidates:
        return LongTermCandidateMigrationResult(0, 0, 0)

    existing_candidates = target_repository.list_candidates(status=None)
    if existing_candidates and not overwrite:
        return LongTermCandidateMigrationResult(
            scanned_count=len(source_candidates),
            migrated_count=0,
            skipped_count=len(source_candidates),
        )

    if overwrite:
        migrated_count = target_repository.replace_candidates(source_candidates)
    else:
        migrated_count = target_repository.append_candidates(source_candidates)
    return LongTermCandidateMigrationResult(
        scanned_count=len(source_candidates),
        migrated_count=migrated_count,
        skipped_count=max(0, len(source_candidates) - migrated_count),
    )


def migrate_json_maintenance_state_to_sqlite(
    file_path: str | Path,
    connection_factory: "LazySqliteMemoryConnectionFactory",
    *,
    state_key: str = "memory_maintenance",
    overwrite: bool = False,
) -> MaintenanceStateMigrationResult:
    """把 JSON 后台维护进度迁移到 SQLite。"""
    source_repository = JsonMaintenanceStateRepository(file_path)
    target_repository = SqliteMaintenanceStateRepository(connection_factory)
    source_state = source_repository.load_state(state_key)
    if not source_state:
        return MaintenanceStateMigrationResult(
            state_key=state_key,
            scanned_count=0,
            migrated_count=0,
            skipped_count=0,
        )

    existing_state = target_repository.load_state(state_key)
    if existing_state and not overwrite:
        return MaintenanceStateMigrationResult(
            state_key=state_key,
            scanned_count=1,
            migrated_count=0,
            skipped_count=1,
        )

    target_repository.save_state(state_key, source_state)
    return MaintenanceStateMigrationResult(
        state_key=state_key,
        scanned_count=1,
        migrated_count=1,
        skipped_count=0,
    )


def initialize_sqlite_memory_schema(connection: sqlite3.Connection) -> None:
    """初始化 AI 记忆 SQLite 表结构；只在调用方显式连接后执行。"""
    # schema 先覆盖计划中的四类数据，实际切换读写时再逐步接入。
    connection.executescript(
        f"""
        CREATE TABLE IF NOT EXISTS ai_memory_schema_version (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            version INTEGER NOT NULL
        );

        CREATE TABLE IF NOT EXISTS {SQLITE_ROLLING_MEMORY_TABLE} (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            layer TEXT NOT NULL,
            position INTEGER NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            chat_type TEXT NOT NULL DEFAULT '',
            chat_id TEXT NOT NULL DEFAULT '',
            user_id TEXT NOT NULL DEFAULT '',
            user_ref TEXT NOT NULL DEFAULT '',
            display_name TEXT NOT NULL DEFAULT '',
            display_name_source TEXT NOT NULL DEFAULT '',
            chat_ref TEXT NOT NULL DEFAULT '',
            chat_label TEXT NOT NULL DEFAULT '',
            scope_key TEXT NOT NULL DEFAULT '',
            scope_keys_json TEXT NOT NULL DEFAULT '[]',
            message_id TEXT NOT NULL DEFAULT '',
            timestamp TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(layer, position)
        );
        CREATE INDEX IF NOT EXISTS idx_ai_rolling_memory_layer_position
            ON {SQLITE_ROLLING_MEMORY_TABLE}(layer, position);
        CREATE INDEX IF NOT EXISTS idx_ai_rolling_memory_scope
            ON {SQLITE_ROLLING_MEMORY_TABLE}(layer, scope_key);
        CREATE INDEX IF NOT EXISTS idx_ai_rolling_memory_message
            ON {SQLITE_ROLLING_MEMORY_TABLE}(layer, message_id);

        CREATE TABLE IF NOT EXISTS {SQLITE_LONG_TERM_MEMORY_TABLE} (
            scope_key TEXT PRIMARY KEY,
            content TEXT NOT NULL,
            category TEXT NOT NULL DEFAULT '',
            tags_json TEXT NOT NULL DEFAULT '[]',
            visibility TEXT NOT NULL DEFAULT 'local',
            importance REAL NOT NULL DEFAULT 1.0,
            confidence REAL NOT NULL DEFAULT 1.0,
            polarity TEXT NOT NULL DEFAULT 'neutral',
            expires_at TEXT NOT NULL DEFAULT '',
            supersedes_entry_id TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS {SQLITE_LONG_TERM_ENTRY_TABLE} (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            entry_id TEXT NOT NULL DEFAULT '',
            scope_key TEXT NOT NULL,
            content TEXT NOT NULL,
            content_hash TEXT NOT NULL DEFAULT '',
            index_status TEXT NOT NULL DEFAULT '{LONG_TERM_INDEX_STATUS_PENDING}',
            category TEXT NOT NULL DEFAULT '',
            tags_json TEXT NOT NULL DEFAULT '[]',
            visibility TEXT NOT NULL DEFAULT 'local',
            importance REAL NOT NULL DEFAULT 1.0,
            confidence REAL NOT NULL DEFAULT 1.0,
            polarity TEXT NOT NULL DEFAULT 'neutral',
            expires_at TEXT NOT NULL DEFAULT '',
            supersedes_entry_id TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(scope_key, content, category)
        );
        CREATE INDEX IF NOT EXISTS idx_ai_long_term_entries_scope
            ON {SQLITE_LONG_TERM_ENTRY_TABLE}(scope_key);

        CREATE TABLE IF NOT EXISTS {SQLITE_LONG_TERM_CANDIDATE_TABLE} (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            scope_key TEXT NOT NULL,
            content TEXT NOT NULL,
            action TEXT NOT NULL DEFAULT 'add',
            category TEXT NOT NULL DEFAULT '',
            tags_json TEXT NOT NULL DEFAULT '[]',
            visibility TEXT NOT NULL DEFAULT 'local',
            importance REAL NOT NULL DEFAULT 1.0,
            confidence REAL NOT NULL DEFAULT 1.0,
            polarity TEXT NOT NULL DEFAULT 'neutral',
            expires_at TEXT NOT NULL DEFAULT '',
            supersedes_entry_id TEXT NOT NULL DEFAULT '',
            source_type TEXT NOT NULL DEFAULT '',
            source_key TEXT NOT NULL DEFAULT '',
            source_scope_key TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'pending',
            resolution_target_entry_id TEXT NOT NULL DEFAULT '',
            resolution_before_content TEXT NOT NULL DEFAULT '',
            resolution_after_content TEXT NOT NULL DEFAULT '',
            resolved_at TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(scope_key, content, source_key)
        );
        CREATE INDEX IF NOT EXISTS idx_ai_long_term_candidates_status
            ON {SQLITE_LONG_TERM_CANDIDATE_TABLE}(status, scope_key);

        CREATE TABLE IF NOT EXISTS {SQLITE_MEMORY_SOURCE_TABLE} (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            target_type TEXT NOT NULL,
            target_key TEXT NOT NULL,
            source_type TEXT NOT NULL,
            source_key TEXT NOT NULL DEFAULT '',
            source_scope_key TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS idx_ai_memory_sources_target
            ON {SQLITE_MEMORY_SOURCE_TABLE}(target_type, target_key);

        CREATE TABLE IF NOT EXISTS {SQLITE_MAINTENANCE_STATE_TABLE} (
            state_key TEXT PRIMARY KEY,
            state_json TEXT NOT NULL,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        """
    )
    connection.execute(
        """
        INSERT INTO ai_memory_schema_version (id, version)
        VALUES (1, ?)
        ON CONFLICT(id) DO UPDATE SET version = excluded.version
        """,
        (SQLITE_SCHEMA_VERSION,),
    )
    _ensure_sqlite_column(
        connection,
        SQLITE_LONG_TERM_MEMORY_TABLE,
        "category",
        "TEXT NOT NULL DEFAULT ''",
    )
    _ensure_sqlite_column(
        connection,
        SQLITE_LONG_TERM_MEMORY_TABLE,
        "tags_json",
        "TEXT NOT NULL DEFAULT '[]'",
    )
    _ensure_sqlite_column(
        connection,
        SQLITE_LONG_TERM_MEMORY_TABLE,
        "visibility",
        "TEXT NOT NULL DEFAULT 'local'",
    )
    _ensure_sqlite_column(
        connection,
        SQLITE_LONG_TERM_MEMORY_TABLE,
        "importance",
        "REAL NOT NULL DEFAULT 1.0",
    )
    _ensure_sqlite_column(
        connection,
        SQLITE_LONG_TERM_ENTRY_TABLE,
        "entry_id",
        "TEXT NOT NULL DEFAULT ''",
    )
    _ensure_sqlite_column(
        connection,
        SQLITE_LONG_TERM_ENTRY_TABLE,
        "content_hash",
        "TEXT NOT NULL DEFAULT ''",
    )
    _ensure_sqlite_column(
        connection,
        SQLITE_LONG_TERM_ENTRY_TABLE,
        "index_status",
        f"TEXT NOT NULL DEFAULT '{LONG_TERM_INDEX_STATUS_PENDING}'",
    )
    for table_name in (
        SQLITE_LONG_TERM_MEMORY_TABLE,
        SQLITE_LONG_TERM_ENTRY_TABLE,
        SQLITE_LONG_TERM_CANDIDATE_TABLE,
    ):
        _ensure_sqlite_column(
            connection,
            table_name,
            "confidence",
            "REAL NOT NULL DEFAULT 1.0",
        )
        _ensure_sqlite_column(
            connection,
            table_name,
            "polarity",
            "TEXT NOT NULL DEFAULT 'neutral'",
        )
        _ensure_sqlite_column(
            connection,
            table_name,
            "expires_at",
            "TEXT NOT NULL DEFAULT ''",
        )
        _ensure_sqlite_column(
            connection,
            table_name,
            "supersedes_entry_id",
            "TEXT NOT NULL DEFAULT ''",
        )
    _ensure_sqlite_column(
        connection,
        SQLITE_LONG_TERM_CANDIDATE_TABLE,
        "action",
        "TEXT NOT NULL DEFAULT 'add'",
    )
    for column_name in (
        "resolution_target_entry_id",
        "resolution_before_content",
        "resolution_after_content",
        "resolved_at",
    ):
        _ensure_sqlite_column(
            connection,
            SQLITE_LONG_TERM_CANDIDATE_TABLE,
            column_name,
            "TEXT NOT NULL DEFAULT ''",
        )
    _backfill_long_term_entry_metadata(connection)
    connection.execute(
        f"""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_ai_long_term_entries_entry_id
        ON {SQLITE_LONG_TERM_ENTRY_TABLE}(entry_id)
        WHERE entry_id != ''
        """
    )
    connection.execute(
        f"""
        CREATE INDEX IF NOT EXISTS idx_ai_long_term_entries_index_status
        ON {SQLITE_LONG_TERM_ENTRY_TABLE}(index_status, scope_key)
        """
    )
    connection.commit()


@dataclass(frozen=True, slots=True)
class SqliteMemoryConnectionSettings:
    """SQLite 连接参数；仅保存连接信息，不会主动打开数据库。"""

    database_path: str | Path = "data/ai_memory/memory.sqlite3"
    timeout_seconds: float = 5.0
    journal_mode: str = "WAL"
    foreign_keys: bool = True

    @classmethod
    def from_ai_config(cls, config: AiConfig) -> "SqliteMemoryConnectionSettings":
        return cls(
            database_path=config.memory_sqlite_path,
            timeout_seconds=config.memory_sqlite_timeout_seconds,
        )


class LazySqliteMemoryConnectionFactory:
    """SQLite 懒连接工厂；只有显式调用 connect() 时才会创建连接。"""

    def __init__(self, settings: SqliteMemoryConnectionSettings):
        self.settings = settings

    def connect(self) -> sqlite3.Connection:
        database_path = Path(self.settings.database_path)
        database_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            connection = sqlite3.connect(
                database_path,
                timeout=self.settings.timeout_seconds,
            )
            connection.row_factory = sqlite3.Row
            if self.settings.foreign_keys:
                connection.execute("PRAGMA foreign_keys = ON")
            if self.settings.journal_mode:
                journal_mode = _normalize_journal_mode(self.settings.journal_mode)
                connection.execute(f"PRAGMA journal_mode = {journal_mode}")
            return connection
        except sqlite3.Error as error:
            raise MemoryRepositoryError(f"SQLite 连接失败：{database_path}") from error


class SqliteRollingMemoryRepository:
    """基于 SQLite 的滚动记忆仓库；按 layer 隔离感觉记忆和短时记忆。"""

    def __init__(
        self,
        connection_factory: LazySqliteMemoryConnectionFactory,
        *,
        layer: str,
    ):
        self.connection_factory = connection_factory
        self.layer = _normalize_layer(layer)

    def append_many(
        self,
        records: Iterable[MemoryRecord],
        *,
        trim: Callable[[list[MemoryRecord]], list[MemoryRecord]],
    ) -> None:
        new_records = [dict(record) for record in records]
        if not new_records:
            return

        connection = self._connect()
        try:
            entries = self._list_records(connection)
            entries.extend(new_records)
            trimmed_entries = trim(entries)
            with connection:
                # 先保持 JSON 时代的整体裁剪语义，后续数据量变大再改增量裁剪。
                connection.execute(
                    f"DELETE FROM {SQLITE_ROLLING_MEMORY_TABLE} WHERE layer = ?",
                    (self.layer,),
                )
                self._insert_records(connection, trimmed_entries)
        except sqlite3.Error as error:
            raise MemoryRepositoryError(f"SQLite 滚动记忆写入失败：{self.layer}") from error
        finally:
            connection.close()

    def replace_records(
        self,
        records: Iterable[MemoryRecord],
        *,
        trim: Callable[[list[MemoryRecord]], list[MemoryRecord]],
    ) -> None:
        connection = self._connect()
        try:
            trimmed_entries = trim([dict(record) for record in records])
            with connection:
                connection.execute(
                    f"DELETE FROM {SQLITE_ROLLING_MEMORY_TABLE} WHERE layer = ?",
                    (self.layer,),
                )
                self._insert_records(connection, trimmed_entries)
        except sqlite3.Error as error:
            raise MemoryRepositoryError(f"SQLite 滚动记忆替换失败：{self.layer}") from error
        finally:
            connection.close()

    def list_records(self) -> list[MemoryRecord]:
        connection = self._connect()
        try:
            return self._list_records(connection)
        except sqlite3.Error as error:
            raise MemoryRepositoryError(f"SQLite 滚动记忆读取失败：{self.layer}") from error
        finally:
            connection.close()

    def _connect(self) -> sqlite3.Connection:
        connection = self.connection_factory.connect()
        initialize_sqlite_memory_schema(connection)
        return connection

    def _list_records(self, connection: sqlite3.Connection) -> list[MemoryRecord]:
        rows = connection.execute(
            f"""
            SELECT role, content, chat_type, chat_id, user_id, user_ref,
                   display_name, display_name_source, chat_ref, chat_label,
                   scope_key, scope_keys_json, message_id, timestamp
            FROM {SQLITE_ROLLING_MEMORY_TABLE}
            WHERE layer = ?
            ORDER BY position ASC, id ASC
            """,
            (self.layer,),
        ).fetchall()
        return [_row_to_memory_record(row) for row in rows]

    def _insert_records(
        self,
        connection: sqlite3.Connection,
        records: list[MemoryRecord],
    ) -> None:
        connection.executemany(
            f"""
            INSERT INTO {SQLITE_ROLLING_MEMORY_TABLE} (
                layer, position, role, content, chat_type, chat_id, user_id,
                user_ref, display_name, display_name_source, chat_ref, chat_label,
                scope_key, scope_keys_json, message_id, timestamp
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    self.layer,
                    index,
                    _record_text(record, "role"),
                    _record_text(record, "content"),
                    _record_text(record, "chat_type"),
                    _record_text(record, "chat_id"),
                    _record_text(record, "user_id"),
                    _record_text(record, "user_ref"),
                    _record_text(record, "display_name"),
                    _record_text(record, "display_name_source"),
                    _record_text(record, "chat_ref"),
                    _record_text(record, "chat_label"),
                    _record_text(record, "scope_key"),
                    _scope_keys_to_json(record.get("scope_keys", [])),
                    _record_text(record, "message_id"),
                    _record_text(record, "timestamp"),
                )
                for index, record in enumerate(records)
            ],
        )


class SqliteLongTermMemoryRepository:
    """基于 SQLite 的长时记忆仓库，后续可承接从 JSON 迁移来的内容。"""

    def __init__(self, connection_factory: LazySqliteMemoryConnectionFactory):
        self.connection_factory = connection_factory

    def get_memory(self, scope_key: str) -> str:
        normalized_scope = _normalize_scope_key(scope_key)
        connection = self._connect()
        try:
            structured_entries = self._list_entries_for_scope(
                connection,
                normalized_scope,
            )
            if structured_entries:
                return "\n".join(entry.content for entry in structured_entries).strip()

            row = connection.execute(
                f"""
                SELECT content
                FROM {SQLITE_LONG_TERM_MEMORY_TABLE}
                WHERE scope_key = ?
                """,
                (normalized_scope,),
            ).fetchone()
            if row is None:
                return ""
            return str(row["content"]).strip()
        except sqlite3.Error as error:
            raise MemoryRepositoryError(
                f"SQLite 长时记忆读取失败：{normalized_scope}"
            ) from error
        finally:
            connection.close()

    def set_memory(self, scope_key: str, content: str) -> None:
        normalized_scope = _normalize_scope_key(scope_key)
        normalized_entry = _normalize_long_term_entry(
            LongTermMemoryEntry(scope_key=normalized_scope, content=content)
        )
        connection = self._connect()
        try:
            with connection:
                # set_memory 表示维护者手动覆盖整段记忆，因此同步清空结构化条目。
                connection.execute(
                    f"DELETE FROM {SQLITE_LONG_TERM_ENTRY_TABLE} WHERE scope_key = ?",
                    (normalized_scope,),
                )
                if normalized_entry is not None:
                    self._insert_memory_entry(connection, normalized_entry)
                self._refresh_legacy_scope_content(connection, normalized_scope)
        except sqlite3.Error as error:
            raise MemoryRepositoryError(
                f"SQLite 长时记忆写入失败：{normalized_scope}"
            ) from error
        finally:
            connection.close()

    def append_memory_entry(self, entry: LongTermMemoryEntry) -> None:
        normalized_entry = _normalize_long_term_entry(entry)
        if normalized_entry is None:
            return

        connection = self._connect()
        try:
            with connection:
                self._migrate_legacy_scope_to_entries(
                    connection,
                    normalized_entry.scope_key,
                )
                self._insert_memory_entry(connection, normalized_entry)
                self._refresh_legacy_scope_content(
                    connection,
                    normalized_entry.scope_key,
                )
        except sqlite3.Error as error:
            raise MemoryRepositoryError(
                f"SQLite 长时记忆条目追加失败：{normalized_entry.scope_key}"
            ) from error
        finally:
            connection.close()

    def list_memory_scope_keys(self) -> tuple[str, ...]:
        connection = self._connect()
        try:
            structured_rows = connection.execute(
                f"""
                SELECT DISTINCT scope_key
                FROM {SQLITE_LONG_TERM_ENTRY_TABLE}
                WHERE TRIM(content) != ''
                ORDER BY scope_key ASC
                """
            ).fetchall()
            legacy_rows = connection.execute(
                f"""
                SELECT scope_key
                FROM {SQLITE_LONG_TERM_MEMORY_TABLE}
                WHERE TRIM(content) != ''
                ORDER BY scope_key ASC
                """
            ).fetchall()
            return tuple(
                _normalize_scope_key_list(
                    [
                        *(str(row["scope_key"]) for row in structured_rows),
                        *(str(row["scope_key"]) for row in legacy_rows),
                    ]
                )
            )
        except sqlite3.Error as error:
            raise MemoryRepositoryError("SQLite 长时记忆作用域读取失败") from error
        finally:
            connection.close()

    def list_memory_entries(self, scope_key: str) -> list[LongTermMemoryEntry]:
        normalized_scope = _normalize_scope_key(scope_key)
        connection = self._connect()
        try:
            structured_entries = self._list_entries_for_scope(
                connection,
                normalized_scope,
            )
            if structured_entries:
                return structured_entries
            row = connection.execute(
                f"""
                SELECT scope_key, content, category, tags_json, visibility,
                       importance, confidence, polarity, expires_at,
                       supersedes_entry_id, updated_at
                FROM {SQLITE_LONG_TERM_MEMORY_TABLE}
                WHERE scope_key = ?
                """,
                (normalized_scope,),
            ).fetchone()
            if row is None:
                return []
            entry = _row_to_long_term_entry(row)
            return [entry] if entry.content.strip() else []
        except sqlite3.Error as error:
            raise MemoryRepositoryError(
                f"SQLite 长时记忆条目读取失败：{normalized_scope}"
            ) from error
        finally:
            connection.close()

    def replace_memory_entries(
        self,
        scope_key: str,
        entries: Iterable[LongTermMemoryEntry],
    ) -> None:
        normalized_scope = _normalize_scope_key(scope_key)
        normalized_entries = _normalize_long_term_entries_for_scope(
            normalized_scope,
            entries,
        )
        connection = self._connect()
        try:
            with connection:
                connection.execute(
                    f"DELETE FROM {SQLITE_LONG_TERM_ENTRY_TABLE} WHERE scope_key = ?",
                    (normalized_scope,),
                )
                for entry in normalized_entries:
                    self._insert_memory_entry(connection, entry)
                self._refresh_legacy_scope_content(connection, normalized_scope)
        except sqlite3.Error as error:
            raise MemoryRepositoryError(
                f"SQLite 长时记忆条目替换失败：{normalized_scope}"
            ) from error
        finally:
            connection.close()

    def find_memories(
        self,
        *,
        scope_keys: Iterable[str],
        query: str = "",
        limit: int | None = None,
    ) -> list[LongTermMemoryEntry]:
        allowed_scope_keys = _normalize_scope_key_list(scope_keys)
        if not allowed_scope_keys:
            return []

        connection = self._connect()
        try:
            placeholders = ", ".join("?" for _ in allowed_scope_keys)
            structured_rows = connection.execute(
                f"""
                SELECT entry_id, scope_key, content, content_hash, index_status,
                       category, tags_json, visibility, importance, confidence,
                       polarity, expires_at, supersedes_entry_id, updated_at
                FROM {SQLITE_LONG_TERM_ENTRY_TABLE}
                WHERE scope_key IN ({placeholders})
                ORDER BY id ASC
                """,
                tuple(allowed_scope_keys),
            ).fetchall()
            structured_entries = [
                _row_to_long_term_entry(row) for row in structured_rows
            ]
            structured_scope_keys = {entry.scope_key for entry in structured_entries}
            legacy_scope_keys = [
                scope_key
                for scope_key in allowed_scope_keys
                if scope_key not in structured_scope_keys
            ]
            legacy_entries: list[LongTermMemoryEntry] = []
            if legacy_scope_keys:
                legacy_placeholders = ", ".join("?" for _ in legacy_scope_keys)
                legacy_rows = connection.execute(
                    f"""
                    SELECT scope_key, content, category, tags_json, visibility,
                           importance, confidence, polarity, expires_at,
                           supersedes_entry_id, updated_at
                    FROM {SQLITE_LONG_TERM_MEMORY_TABLE}
                    WHERE scope_key IN ({legacy_placeholders})
                    """,
                    tuple(legacy_scope_keys),
                ).fetchall()
                legacy_entries = [
                    _row_to_long_term_entry(row) for row in legacy_rows
                ]
            return _rank_long_term_memory_entries(
                [*structured_entries, *legacy_entries],
                scope_keys=allowed_scope_keys,
                query=query,
                limit=limit,
            )
        except sqlite3.Error as error:
            raise MemoryRepositoryError("SQLite 长时记忆检索失败") from error
        finally:
            connection.close()

    def set_memory_index_status(self, entry_id: str, status: str) -> bool:
        normalized_id = _normalize_long_term_entry_id(entry_id)
        normalized_status = _normalize_long_term_index_status(status)
        connection = self._connect()
        try:
            with connection:
                cursor = connection.execute(
                    f"""
                    UPDATE {SQLITE_LONG_TERM_ENTRY_TABLE}
                    SET index_status = ?
                    WHERE entry_id = ?
                    """,
                    (normalized_status, normalized_id),
                )
                if cursor.rowcount:
                    return True

                # 旧版整段记忆尚未结构化时，先物化为正式条目再记录状态。
                rows = connection.execute(
                    f"""
                    SELECT scope_key, content, category, tags_json, visibility,
                           importance, confidence, polarity, expires_at,
                           supersedes_entry_id, updated_at
                    FROM {SQLITE_LONG_TERM_MEMORY_TABLE}
                    WHERE TRIM(content) != ''
                    """
                ).fetchall()
                for row in rows:
                    entry = _row_to_long_term_entry(row)
                    if entry.entry_id != normalized_id:
                        continue
                    self._insert_memory_entry(
                        connection,
                        replace(entry, index_status=normalized_status),
                    )
                    self._refresh_legacy_scope_content(connection, entry.scope_key)
                    return True
                return False
        except sqlite3.Error as error:
            raise MemoryRepositoryError("SQLite 长时记忆索引状态更新失败") from error
        finally:
            connection.close()

    def _connect(self) -> sqlite3.Connection:
        connection = self.connection_factory.connect()
        initialize_sqlite_memory_schema(connection)
        return connection

    def _list_entries_for_scope(
        self,
        connection: sqlite3.Connection,
        scope_key: str,
    ) -> list[LongTermMemoryEntry]:
        rows = connection.execute(
            f"""
            SELECT entry_id, scope_key, content, content_hash, index_status,
                   category, tags_json, visibility, importance, confidence,
                   polarity, expires_at, supersedes_entry_id, updated_at
            FROM {SQLITE_LONG_TERM_ENTRY_TABLE}
            WHERE scope_key = ?
            ORDER BY id ASC
            """,
            (scope_key,),
        ).fetchall()
        return [_row_to_long_term_entry(row) for row in rows]

    def _migrate_legacy_scope_to_entries(
        self,
        connection: sqlite3.Connection,
        scope_key: str,
    ) -> None:
        existing_entry_count = connection.execute(
            f"""
            SELECT COUNT(*) AS entry_count
            FROM {SQLITE_LONG_TERM_ENTRY_TABLE}
            WHERE scope_key = ?
            """,
            (scope_key,),
        ).fetchone()["entry_count"]
        if existing_entry_count:
            return

        row = connection.execute(
            f"""
            SELECT scope_key, content, category, tags_json, visibility,
                   importance, confidence, polarity, expires_at,
                   supersedes_entry_id, updated_at
            FROM {SQLITE_LONG_TERM_MEMORY_TABLE}
            WHERE scope_key = ?
            """,
            (scope_key,),
        ).fetchone()
        if row is None:
            return
        legacy_entry = _row_to_long_term_entry(row)
        if not legacy_entry.content.strip():
            return
        self._insert_memory_entry(connection, legacy_entry)

    def _insert_memory_entry(
        self,
        connection: sqlite3.Connection,
        entry: LongTermMemoryEntry,
    ) -> None:
        connection.execute(
            f"""
            INSERT OR IGNORE INTO {SQLITE_LONG_TERM_ENTRY_TABLE} (
                entry_id, scope_key, content, content_hash, index_status,
                category, tags_json, visibility, importance, confidence,
                polarity, expires_at, supersedes_entry_id
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                entry.entry_id,
                entry.scope_key,
                entry.content,
                entry.content_hash,
                entry.index_status,
                entry.category,
                _scope_keys_to_json(entry.tags),
                entry.visibility,
                entry.importance,
                entry.confidence,
                entry.polarity,
                entry.expires_at,
                entry.supersedes_entry_id,
            ),
        )

    def _refresh_legacy_scope_content(
        self,
        connection: sqlite3.Connection,
        scope_key: str,
    ) -> None:
        entries = self._list_entries_for_scope(connection, scope_key)
        content = "\n".join(entry.content for entry in entries).strip()
        connection.execute(
            f"""
            INSERT INTO {SQLITE_LONG_TERM_MEMORY_TABLE} (
                scope_key, content, category, tags_json, visibility, importance
            )
            VALUES (?, ?, '', '[]', 'local', 1.0)
            ON CONFLICT(scope_key) DO UPDATE SET
                content = excluded.content,
                updated_at = CURRENT_TIMESTAMP
            """,
            (scope_key, content),
        )


class SqliteLongTermMemoryCandidateRepository:
    """基于 SQLite 的长时记忆候选仓库。"""

    def __init__(self, connection_factory: LazySqliteMemoryConnectionFactory):
        self.connection_factory = connection_factory

    def append_candidates(
        self,
        candidates: Iterable[LongTermMemoryCandidate],
    ) -> int:
        normalized_candidates = [
            candidate
            for candidate in (_normalize_candidate(candidate) for candidate in candidates)
            if candidate is not None
        ]
        if not normalized_candidates:
            return 0

        connection = self._connect()
        try:
            with connection:
                cursor = connection.executemany(
                    f"""
                    INSERT OR IGNORE INTO {SQLITE_LONG_TERM_CANDIDATE_TABLE} (
                        scope_key, content, action, category, tags_json, visibility,
                        importance, confidence, polarity, expires_at,
                        supersedes_entry_id, source_type, source_key,
                        source_scope_key, status, resolution_target_entry_id,
                        resolution_before_content, resolution_after_content,
                        resolved_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            candidate.scope_key,
                            candidate.content,
                            candidate.action,
                            candidate.category,
                            _scope_keys_to_json(candidate.tags),
                            candidate.visibility,
                            candidate.importance,
                            candidate.confidence,
                            candidate.polarity,
                            candidate.expires_at,
                            candidate.supersedes_entry_id,
                            candidate.source_type,
                            candidate.source_key,
                            candidate.source_scope_key,
                            candidate.status,
                            candidate.resolution_target_entry_id,
                            candidate.resolution_before_content,
                            candidate.resolution_after_content,
                            candidate.resolved_at,
                        )
                        for candidate in normalized_candidates
                    ],
                )
            return cursor.rowcount if cursor.rowcount >= 0 else 0
        except sqlite3.Error as error:
            raise MemoryRepositoryError("SQLite 长时记忆候选写入失败") from error
        finally:
            connection.close()

    def list_candidates(
        self,
        *,
        status: str | None = "pending",
        limit: int | None = None,
    ) -> list[LongTermMemoryCandidate]:
        connection = self._connect()
        try:
            parameters: list[Any] = []
            where_clause = ""
            if status is not None:
                where_clause = "WHERE status = ?"
                parameters.append(str(status).strip())
            limit_clause = ""
            if limit is not None and limit > 0:
                limit_clause = "LIMIT ?"
                parameters.append(int(limit))
            rows = connection.execute(
                f"""
                SELECT scope_key, content, action, category, tags_json, visibility,
                       importance, confidence, polarity, expires_at,
                       supersedes_entry_id, source_type, source_key,
                       source_scope_key, status, resolution_target_entry_id,
                       resolution_before_content, resolution_after_content,
                       resolved_at, created_at, updated_at
                FROM {SQLITE_LONG_TERM_CANDIDATE_TABLE}
                {where_clause}
                ORDER BY id ASC
                {limit_clause}
                """,
                tuple(parameters),
            ).fetchall()
            return [_row_to_candidate(row) for row in rows]
        except sqlite3.Error as error:
            raise MemoryRepositoryError("SQLite 长时记忆候选读取失败") from error
        finally:
            connection.close()

    def set_candidate_status(
        self,
        candidate: LongTermMemoryCandidate,
        status: str,
    ) -> bool:
        normalized_candidate = _normalize_candidate(candidate)
        if normalized_candidate is None:
            return False
        normalized_status = _normalize_candidate_status(status)

        connection = self._connect()
        try:
            with connection:
                cursor = connection.execute(
                    f"""
                    UPDATE {SQLITE_LONG_TERM_CANDIDATE_TABLE}
                    SET status = ?, updated_at = CURRENT_TIMESTAMP
                    WHERE scope_key = ? AND content = ? AND source_key = ?
                      AND status = ?
                    """,
                    (
                        normalized_status,
                        normalized_candidate.scope_key,
                        normalized_candidate.content,
                        normalized_candidate.source_key,
                        normalized_candidate.status,
                    ),
                )
            return cursor.rowcount > 0
        except sqlite3.Error as error:
            raise MemoryRepositoryError("SQLite 长时记忆候选状态更新失败") from error
        finally:
            connection.close()

    def set_candidate_resolution(
        self,
        candidate: LongTermMemoryCandidate,
        *,
        status: str,
        target_entry_id: str,
        before_content: str,
        after_content: str,
        resolved_at: str = "",
    ) -> bool:
        normalized_candidate = _normalize_candidate(candidate)
        if normalized_candidate is None:
            return False
        updated_candidate = _candidate_with_resolution(
            normalized_candidate,
            status=status,
            target_entry_id=target_entry_id,
            before_content=before_content,
            after_content=after_content,
            resolved_at=resolved_at,
        )

        connection = self._connect()
        try:
            with connection:
                cursor = connection.execute(
                    f"""
                    UPDATE {SQLITE_LONG_TERM_CANDIDATE_TABLE}
                    SET status = ?, resolution_target_entry_id = ?,
                        resolution_before_content = ?, resolution_after_content = ?,
                        resolved_at = ?, updated_at = CURRENT_TIMESTAMP
                    WHERE scope_key = ? AND content = ? AND source_key = ?
                      AND status = ?
                    """,
                    (
                        updated_candidate.status,
                        updated_candidate.resolution_target_entry_id,
                        updated_candidate.resolution_before_content,
                        updated_candidate.resolution_after_content,
                        updated_candidate.resolved_at,
                        normalized_candidate.scope_key,
                        normalized_candidate.content,
                        normalized_candidate.source_key,
                        normalized_candidate.status,
                    ),
                )
            return cursor.rowcount > 0
        except sqlite3.Error as error:
            raise MemoryRepositoryError("SQLite 长时记忆候选处理记录写入失败") from error
        finally:
            connection.close()

    def replace_candidates(
        self,
        candidates: Iterable[LongTermMemoryCandidate],
    ) -> int:
        normalized_candidates = _deduplicate_candidates(
            candidate
            for candidate in (_normalize_candidate(candidate) for candidate in candidates)
            if candidate is not None
        )
        connection = self._connect()
        try:
            with connection:
                connection.execute(f"DELETE FROM {SQLITE_LONG_TERM_CANDIDATE_TABLE}")
                if not normalized_candidates:
                    return 0
                cursor = connection.executemany(
                    f"""
                    INSERT INTO {SQLITE_LONG_TERM_CANDIDATE_TABLE} (
                        scope_key, content, action, category, tags_json, visibility, importance,
                        confidence, polarity, expires_at, supersedes_entry_id,
                        source_type, source_key, source_scope_key, status,
                        resolution_target_entry_id, resolution_before_content,
                        resolution_after_content, resolved_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            candidate.scope_key,
                            candidate.content,
                            candidate.action,
                            candidate.category,
                            _scope_keys_to_json(candidate.tags),
                            candidate.visibility,
                            candidate.importance,
                            candidate.confidence,
                            candidate.polarity,
                            candidate.expires_at,
                            candidate.supersedes_entry_id,
                            candidate.source_type,
                            candidate.source_key,
                            candidate.source_scope_key,
                            candidate.status,
                            candidate.resolution_target_entry_id,
                            candidate.resolution_before_content,
                            candidate.resolution_after_content,
                            candidate.resolved_at,
                        )
                        for candidate in normalized_candidates
                    ],
                )
            return cursor.rowcount if cursor.rowcount >= 0 else len(normalized_candidates)
        except sqlite3.Error as error:
            raise MemoryRepositoryError("SQLite 长时记忆候选替换失败") from error
        finally:
            connection.close()

    def _connect(self) -> sqlite3.Connection:
        connection = self.connection_factory.connect()
        initialize_sqlite_memory_schema(connection)
        return connection


class SqliteMaintenanceStateRepository:
    """基于 SQLite 的维护进度仓库。"""

    def __init__(self, connection_factory: LazySqliteMemoryConnectionFactory):
        self.connection_factory = connection_factory

    def load_state(self, state_key: str) -> dict[str, Any]:
        normalized_key = _normalize_state_key(state_key)
        connection = self._connect()
        try:
            row = connection.execute(
                f"""
                SELECT state_json
                FROM {SQLITE_MAINTENANCE_STATE_TABLE}
                WHERE state_key = ?
                """,
                (normalized_key,),
            ).fetchone()
            if row is None:
                return {}
            try:
                state = json.loads(str(row["state_json"]))
            except json.JSONDecodeError:
                return {}
            return state if isinstance(state, dict) else {}
        except sqlite3.Error as error:
            raise MemoryRepositoryError(f"SQLite 维护进度读取失败：{normalized_key}") from error
        finally:
            connection.close()

    def save_state(self, state_key: str, state: dict[str, Any]) -> None:
        normalized_key = _normalize_state_key(state_key)
        connection = self._connect()
        try:
            with connection:
                connection.execute(
                    f"""
                    INSERT INTO {SQLITE_MAINTENANCE_STATE_TABLE} (
                        state_key, state_json
                    )
                    VALUES (?, ?)
                    ON CONFLICT(state_key) DO UPDATE SET
                        state_json = excluded.state_json,
                        updated_at = CURRENT_TIMESTAMP
                    """,
                    (
                        normalized_key,
                        json.dumps(dict(state), ensure_ascii=False),
                    ),
                )
        except sqlite3.Error as error:
            raise MemoryRepositoryError(f"SQLite 维护进度写入失败：{normalized_key}") from error
        finally:
            connection.close()

    def _connect(self) -> sqlite3.Connection:
        connection = self.connection_factory.connect()
        initialize_sqlite_memory_schema(connection)
        return connection


def _normalize_layer(layer: str) -> str:
    normalized_layer = str(layer).strip()
    if not normalized_layer:
        raise ValueError("SQLite 记忆层名称不能为空")
    return normalized_layer


def _normalize_state_key(state_key: str) -> str:
    normalized_key = str(state_key).strip()
    if not normalized_key:
        raise MemoryRepositoryError("维护进度 state_key 不能为空")
    return normalized_key


def _normalize_scope_key(scope_key: str) -> str:
    normalized_scope = str(scope_key).strip()
    if not normalized_scope:
        raise MemoryRepositoryError("SQLite 长时记忆作用域不能为空")
    return normalized_scope


def _normalize_scope_key_list(scope_keys: Iterable[str]) -> tuple[str, ...]:
    normalized_scope_keys: list[str] = []
    seen_scope_keys: set[str] = set()
    for scope_key in scope_keys:
        normalized_scope = str(scope_key).strip()
        if not normalized_scope or normalized_scope in seen_scope_keys:
            continue
        normalized_scope_keys.append(normalized_scope)
        seen_scope_keys.add(normalized_scope)
    return tuple(normalized_scope_keys)


def _normalize_journal_mode(journal_mode: str) -> str:
    normalized_mode = str(journal_mode).strip().upper()
    if normalized_mode not in _SQLITE_JOURNAL_MODES:
        raise MemoryRepositoryError(f"不支持的 SQLite journal_mode：{journal_mode}")
    return normalized_mode


def _row_to_memory_record(row: sqlite3.Row) -> MemoryRecord:
    return {
        "role": str(row["role"]),
        "content": str(row["content"]),
        "chat_type": str(row["chat_type"]),
        "chat_id": str(row["chat_id"]),
        "user_id": str(row["user_id"]),
        "user_ref": str(row["user_ref"]),
        "display_name": str(row["display_name"]),
        "display_name_source": str(row["display_name_source"]),
        "chat_ref": str(row["chat_ref"]),
        "chat_label": str(row["chat_label"]),
        "scope_key": str(row["scope_key"]),
        "scope_keys": _scope_keys_from_json(str(row["scope_keys_json"])),
        "message_id": str(row["message_id"]),
        "timestamp": str(row["timestamp"]),
    }


def _row_to_long_term_entry(row: sqlite3.Row) -> LongTermMemoryEntry:
    row_keys = set(row.keys())
    scope_key = str(row["scope_key"])
    content = str(row["content"]).strip()
    category = str(row["category"]).strip()
    return LongTermMemoryEntry(
        scope_key=scope_key,
        content=content,
        entry_id=(
            str(row["entry_id"]).strip()
            if "entry_id" in row_keys and str(row["entry_id"]).strip()
            else _stable_long_term_entry_id(scope_key, content, category)
        ),
        content_hash=(
            str(row["content_hash"]).strip()
            if "content_hash" in row_keys and str(row["content_hash"]).strip()
            else _long_term_content_hash(content)
        ),
        index_status=(
            _normalize_long_term_index_status(row["index_status"])
            if "index_status" in row_keys
            else LONG_TERM_INDEX_STATUS_PENDING
        ),
        category=category,
        tags=tuple(_scope_keys_from_json(str(row["tags_json"]))),
        visibility=str(row["visibility"]).strip() or "local",
        importance=_normalize_importance(row["importance"]),
        confidence=(
            _normalize_confidence(row["confidence"])
            if "confidence" in row_keys
            else 1.0
        ),
        polarity=(
            _normalize_polarity(row["polarity"])
            if "polarity" in row_keys
            else "neutral"
        ),
        expires_at=(
            _normalize_optional_timestamp(row["expires_at"])
            if "expires_at" in row_keys
            else ""
        ),
        supersedes_entry_id=(
            str(row["supersedes_entry_id"]).strip()
            if "supersedes_entry_id" in row_keys
            else ""
        ),
        updated_at=str(row["updated_at"]).strip(),
    )


def _normalize_long_term_entry(
    entry: LongTermMemoryEntry,
) -> LongTermMemoryEntry | None:
    scope_key = str(entry.scope_key).strip()
    content = str(entry.content).strip()
    if not scope_key or not content:
        return None
    return LongTermMemoryEntry(
        scope_key=scope_key,
        content=content,
        entry_id=(
            _normalize_long_term_entry_id(entry.entry_id)
            if str(entry.entry_id).strip()
            else _stable_long_term_entry_id(
                scope_key,
                content,
                str(entry.category).strip(),
            )
        ),
        content_hash=_long_term_content_hash(content),
        index_status=_normalized_index_status_for_content(entry, content),
        category=str(entry.category).strip(),
        tags=tuple(_normalize_tag_list(entry.tags)),
        visibility=str(entry.visibility).strip() or "local",
        importance=_normalize_importance(entry.importance),
        confidence=_normalize_confidence(entry.confidence),
        polarity=_normalize_polarity(entry.polarity),
        expires_at=_normalize_optional_timestamp(entry.expires_at),
        supersedes_entry_id=str(entry.supersedes_entry_id).strip(),
        updated_at=str(entry.updated_at).strip() or _now_text(),
    )


def _normalize_long_term_entries_for_scope(
    scope_key: str,
    entries: Iterable[LongTermMemoryEntry],
) -> list[LongTermMemoryEntry]:
    normalized_entries: list[LongTermMemoryEntry] = []
    for entry in entries:
        scope_changed = str(entry.scope_key).strip() != scope_key
        scoped_entry = LongTermMemoryEntry(
            scope_key=scope_key,
            content=entry.content,
            entry_id=entry.entry_id,
            content_hash=entry.content_hash,
            index_status=(
                LONG_TERM_INDEX_STATUS_PENDING
                if scope_changed
                else entry.index_status
            ),
            category=entry.category,
            tags=entry.tags,
            visibility=entry.visibility,
            importance=entry.importance,
            confidence=entry.confidence,
            polarity=entry.polarity,
            expires_at=entry.expires_at,
            supersedes_entry_id=entry.supersedes_entry_id,
            updated_at=entry.updated_at,
        )
        normalized_entry = _normalize_long_term_entry(scoped_entry)
        if normalized_entry is not None:
            normalized_entries.append(normalized_entry)
    return normalized_entries


def _long_term_entry_to_record(entry: LongTermMemoryEntry) -> dict[str, Any]:
    return {
        "entry_id": entry.entry_id,
        "content": entry.content,
        "content_hash": entry.content_hash,
        "index_status": entry.index_status,
        "category": entry.category,
        "tags": list(entry.tags),
        "visibility": entry.visibility,
        "importance": entry.importance,
        "confidence": entry.confidence,
        "polarity": entry.polarity,
        "expires_at": entry.expires_at,
        "supersedes_entry_id": entry.supersedes_entry_id,
        "updated_at": entry.updated_at,
    }


def _has_same_long_term_entry(
    entries: list[LongTermMemoryEntry],
    target_entry: LongTermMemoryEntry,
) -> bool:
    target_key = _long_term_entry_unique_key(target_entry)
    return any(_long_term_entry_unique_key(entry) == target_key for entry in entries)


def _long_term_entry_unique_key(entry: LongTermMemoryEntry) -> tuple[str, str, str]:
    return (
        entry.scope_key,
        re.sub(r"\s+", "", entry.content).casefold(),
        entry.category,
    )


def _record_text(record: MemoryRecord, key: str) -> str:
    return str(record.get(key, "")).strip()


def _trim_memory_records(
    records: list[MemoryRecord],
    *,
    max_entries: int,
    max_chars: int,
) -> list[MemoryRecord]:
    if max_entries <= 0:
        raise MemoryRepositoryError("滚动记忆迁移 max_entries 必须大于 0")
    if max_chars <= 0:
        raise MemoryRepositoryError("滚动记忆迁移 max_chars 必须大于 0")
    trimmed = records[-max_entries:]
    while trimmed and _memory_records_char_count(trimmed) > max_chars:
        trimmed = trimmed[1:]
    return trimmed


def _memory_records_char_count(records: list[MemoryRecord]) -> int:
    return sum(len(str(record.get("content", ""))) for record in records)


def _candidate_to_record(candidate: LongTermMemoryCandidate) -> dict[str, Any]:
    return {
        "scope_key": candidate.scope_key,
        "content": candidate.content,
        "action": candidate.action,
        "category": candidate.category,
        "tags": list(candidate.tags),
        "visibility": candidate.visibility,
        "importance": candidate.importance,
        "confidence": candidate.confidence,
        "polarity": candidate.polarity,
        "expires_at": candidate.expires_at,
        "supersedes_entry_id": candidate.supersedes_entry_id,
        "source_type": candidate.source_type,
        "source_key": candidate.source_key,
        "source_scope_key": candidate.source_scope_key,
        "status": candidate.status,
        "resolution_target_entry_id": candidate.resolution_target_entry_id,
        "resolution_before_content": candidate.resolution_before_content,
        "resolution_after_content": candidate.resolution_after_content,
        "resolved_at": candidate.resolved_at,
        "created_at": candidate.created_at,
        "updated_at": candidate.updated_at,
    }


def _deduplicate_candidates(
    candidates: Iterable[LongTermMemoryCandidate],
) -> list[LongTermMemoryCandidate]:
    normalized_candidates: list[LongTermMemoryCandidate] = []
    seen_keys: set[tuple[str, str, str]] = set()
    for candidate in candidates:
        key = _candidate_unique_key(candidate)
        if key in seen_keys:
            continue
        normalized_candidates.append(candidate)
        seen_keys.add(key)
    return normalized_candidates


def _candidate_from_record(record: dict[str, Any]) -> LongTermMemoryCandidate | None:
    return _normalize_candidate(
        LongTermMemoryCandidate(
            scope_key=str(record.get("scope_key", "")).strip(),
            content=str(record.get("content", "")).strip(),
            action=str(record.get("action", "add")).strip() or "add",
            category=str(record.get("category", "")).strip(),
            tags=tuple(_normalize_tag_list(record.get("tags", []))),
            visibility=str(record.get("visibility", "local")).strip() or "local",
            importance=_normalize_importance(record.get("importance", 1.0)),
            confidence=_normalize_confidence(record.get("confidence", 1.0)),
            polarity=_normalize_polarity(record.get("polarity", "neutral")),
            expires_at=_normalize_optional_timestamp(record.get("expires_at", "")),
            supersedes_entry_id=str(
                record.get("supersedes_entry_id", "")
            ).strip(),
            source_type=str(record.get("source_type", "")).strip(),
            source_key=str(record.get("source_key", "")).strip(),
            source_scope_key=str(record.get("source_scope_key", "")).strip(),
            status=str(record.get("status", "pending")).strip() or "pending",
            resolution_target_entry_id=str(
                record.get("resolution_target_entry_id", "")
            ).strip(),
            resolution_before_content=str(
                record.get("resolution_before_content", "")
            ).strip(),
            resolution_after_content=str(
                record.get("resolution_after_content", "")
            ).strip(),
            resolved_at=str(record.get("resolved_at", "")).strip(),
            created_at=str(record.get("created_at", "")).strip(),
            updated_at=str(record.get("updated_at", "")).strip(),
        )
    )


def _row_to_candidate(row: sqlite3.Row) -> LongTermMemoryCandidate:
    return LongTermMemoryCandidate(
        scope_key=str(row["scope_key"]),
        content=str(row["content"]).strip(),
        action=str(row["action"]).strip() or "add",
        category=str(row["category"]).strip(),
        tags=tuple(_scope_keys_from_json(str(row["tags_json"]))),
        visibility=str(row["visibility"]).strip() or "local",
        importance=_normalize_importance(row["importance"]),
        confidence=_normalize_confidence(row["confidence"]),
        polarity=_normalize_polarity(row["polarity"]),
        expires_at=_normalize_optional_timestamp(row["expires_at"]),
        supersedes_entry_id=str(row["supersedes_entry_id"]).strip(),
        source_type=str(row["source_type"]).strip(),
        source_key=str(row["source_key"]).strip(),
        source_scope_key=str(row["source_scope_key"]).strip(),
        status=str(row["status"]).strip() or "pending",
        resolution_target_entry_id=str(row["resolution_target_entry_id"]).strip(),
        resolution_before_content=str(row["resolution_before_content"]).strip(),
        resolution_after_content=str(row["resolution_after_content"]).strip(),
        resolved_at=str(row["resolved_at"]).strip(),
        created_at=str(row["created_at"]).strip(),
        updated_at=str(row["updated_at"]).strip(),
    )


def _normalize_candidate(
    candidate: LongTermMemoryCandidate,
) -> LongTermMemoryCandidate | None:
    scope_key = str(candidate.scope_key).strip()
    content = str(candidate.content).strip()
    action = str(candidate.action).strip() or "add"
    if not scope_key or not content or action not in {
        "add",
        "forget_request",
        "supersede",
    }:
        return None
    return LongTermMemoryCandidate(
        scope_key=scope_key,
        content=content,
        action=action,
        category=str(candidate.category).strip(),
        tags=tuple(_normalize_tag_list(candidate.tags)),
        visibility=str(candidate.visibility).strip() or "local",
        importance=_normalize_importance(candidate.importance),
        confidence=_normalize_confidence(candidate.confidence),
        polarity=_normalize_polarity(candidate.polarity),
        expires_at=_normalize_optional_timestamp(candidate.expires_at),
        supersedes_entry_id=str(candidate.supersedes_entry_id).strip(),
        source_type=str(candidate.source_type).strip(),
        source_key=str(candidate.source_key).strip(),
        source_scope_key=str(candidate.source_scope_key).strip(),
        status=str(candidate.status).strip() or "pending",
        resolution_target_entry_id=str(candidate.resolution_target_entry_id).strip(),
        resolution_before_content=str(candidate.resolution_before_content).strip(),
        resolution_after_content=str(candidate.resolution_after_content).strip(),
        resolved_at=str(candidate.resolved_at).strip(),
        created_at=str(candidate.created_at).strip(),
        updated_at=str(candidate.updated_at).strip(),
    )


def _normalize_candidate_status(status: str) -> str:
    normalized_status = str(status).strip()
    if not normalized_status:
        raise MemoryRepositoryError("长时记忆候选状态不能为空")
    return normalized_status


def _candidate_with_status(
    candidate: LongTermMemoryCandidate,
    status: str,
) -> LongTermMemoryCandidate:
    # JSON 候选没有数据库触发器，这里由仓储层补更新时间。
    return LongTermMemoryCandidate(
        scope_key=candidate.scope_key,
        content=candidate.content,
        action=candidate.action,
        category=candidate.category,
        tags=candidate.tags,
        visibility=candidate.visibility,
        importance=candidate.importance,
        confidence=candidate.confidence,
        polarity=candidate.polarity,
        expires_at=candidate.expires_at,
        supersedes_entry_id=candidate.supersedes_entry_id,
        source_type=candidate.source_type,
        source_key=candidate.source_key,
        source_scope_key=candidate.source_scope_key,
        status=status,
        resolution_target_entry_id=candidate.resolution_target_entry_id,
        resolution_before_content=candidate.resolution_before_content,
        resolution_after_content=candidate.resolution_after_content,
        resolved_at=candidate.resolved_at,
        created_at=candidate.created_at,
        updated_at=_now_text(),
    )


def _candidate_with_resolution(
    candidate: LongTermMemoryCandidate,
    *,
    status: str,
    target_entry_id: str,
    before_content: str,
    after_content: str,
    resolved_at: str,
) -> LongTermMemoryCandidate:
    return replace(
        candidate,
        status=_normalize_candidate_status(status),
        resolution_target_entry_id=str(target_entry_id).strip(),
        resolution_before_content=str(before_content).strip(),
        resolution_after_content=str(after_content).strip(),
        resolved_at=str(resolved_at).strip(),
        updated_at=_now_text(),
    )


def _candidate_unique_key(candidate: LongTermMemoryCandidate) -> tuple[str, str, str]:
    return (candidate.scope_key, candidate.content, candidate.source_key)


def _now_text() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _scope_keys_to_json(scope_keys: Any) -> str:
    if isinstance(scope_keys, str):
        normalized_keys = [
            scope_key.strip()
            for scope_key in scope_keys.replace(",", "|").split("|")
            if scope_key.strip()
        ]
    elif isinstance(scope_keys, list | tuple | set):
        normalized_keys = [
            str(scope_key).strip()
            for scope_key in scope_keys
            if str(scope_key).strip()
        ]
    else:
        normalized_keys = []
    return json.dumps(normalized_keys, ensure_ascii=False)


def _scope_keys_from_json(value: str) -> list[str]:
    try:
        scope_keys = json.loads(value)
    except json.JSONDecodeError:
        return []
    if not isinstance(scope_keys, list):
        return []
    return [str(scope_key).strip() for scope_key in scope_keys if str(scope_key).strip()]


def _long_term_content_from_json_value(value: Any) -> str:
    if isinstance(value, dict):
        if isinstance(value.get("entries"), list):
            entry_lines = [
                str(entry.get("content", "")).strip()
                for entry in value["entries"]
                if isinstance(entry, dict) and str(entry.get("content", "")).strip()
            ]
            return "\n".join(entry_lines).strip()
        return str(value.get("content", "")).strip()
    if isinstance(value, str):
        return value.strip()
    return ""


def _long_term_entries_from_json_value(
    scope_key: str,
    value: Any,
) -> list[LongTermMemoryEntry]:
    if isinstance(value, dict) and isinstance(value.get("entries"), list):
        entries: list[LongTermMemoryEntry] = []
        for raw_entry in value["entries"]:
            if not isinstance(raw_entry, dict):
                continue
            entry = _long_term_entry_from_mapping(
                scope_key,
                raw_entry,
                fallback_updated_at=str(value.get("updated_at", "")).strip(),
            )
            if entry is not None:
                entries.append(entry)
        return entries

    entry = _long_term_entry_from_mapping(scope_key, value)
    return [entry] if entry is not None else []


def _long_term_entry_from_mapping(
    scope_key: str,
    value: Any,
    *,
    fallback_updated_at: str = "",
) -> LongTermMemoryEntry | None:
    content = _long_term_content_from_json_value(value)
    if not content:
        return None
    if not isinstance(value, dict):
        return LongTermMemoryEntry(scope_key=scope_key, content=content)
    computed_hash = _long_term_content_hash(content)
    stored_hash = str(value.get("content_hash", "")).strip()
    index_status = _normalize_long_term_index_status(
        value.get("index_status", LONG_TERM_INDEX_STATUS_PENDING)
    )
    if stored_hash != computed_hash:
        index_status = LONG_TERM_INDEX_STATUS_PENDING
    return LongTermMemoryEntry(
        scope_key=scope_key,
        content=content,
        entry_id=(
            str(value.get("entry_id", "")).strip()
            or _stable_long_term_entry_id(
                scope_key,
                content,
                str(value.get("category", "")).strip(),
            )
        ),
        content_hash=computed_hash,
        index_status=index_status,
        category=str(value.get("category", "")).strip(),
        tags=tuple(_normalize_tag_list(value.get("tags", []))),
        visibility=str(value.get("visibility", "local")).strip() or "local",
        importance=_normalize_importance(value.get("importance", 1.0)),
        confidence=_normalize_confidence(value.get("confidence", 1.0)),
        polarity=_normalize_polarity(value.get("polarity", "neutral")),
        expires_at=_normalize_optional_timestamp(value.get("expires_at", "")),
        supersedes_entry_id=str(value.get("supersedes_entry_id", "")).strip(),
        updated_at=str(value.get("updated_at", "")).strip() or fallback_updated_at,
    )


def _rank_long_term_memory_entries(
    entries: list[LongTermMemoryEntry],
    *,
    scope_keys: tuple[str, ...],
    query: str,
    limit: int | None,
) -> list[LongTermMemoryEntry]:
    scope_order = {scope_key: index for index, scope_key in enumerate(scope_keys)}
    search_query = _build_long_term_search_query(query)
    ranked_entries = sorted(
        [
            entry
            for entry in entries
            if entry.content.strip()
            if _is_long_term_entry_visible(entry)
            if not _is_long_term_entry_expired(entry)
        ],
        key=lambda entry: (
            _long_term_relevance_score(entry, search_query),
            _long_term_scope_priority(entry.scope_key, scope_order),
            entry.updated_at,
        ),
        reverse=True,
    )
    if limit is None or limit <= 0:
        return ranked_entries
    return ranked_entries[:limit]


def _long_term_relevance_score(
    entry: LongTermMemoryEntry,
    search_query: _LongTermMemorySearchQuery,
) -> float:
    score = min(max(0.0, entry.importance), 5.0)
    if not search_query.terms and not search_query.categories:
        return score * max(0.1, entry.confidence)

    content_text = entry.content.lower()
    category_text = entry.category.lower()
    tag_texts = tuple(tag.lower() for tag in entry.tags)
    metadata_text = f"{category_text} {' '.join(tag_texts)}".strip()

    if entry.category and entry.category in search_query.categories:
        score += 4.0

    normalized_query_text = search_query.raw_text.lower().strip()
    if normalized_query_text and normalized_query_text in content_text:
        score += 3.0

    for term in search_query.terms:
        if not term:
            continue
        if term == category_text or term in category_text:
            score += 2.5
        for tag_text in tag_texts:
            if term == tag_text:
                score += 3.5
            elif term in tag_text or tag_text in term:
                score += 2.0
        if term in content_text:
            score += 1.5 if len(term) > 2 else 1.0
        if term in metadata_text and term not in content_text:
            score += 0.5
    return score * max(0.1, entry.confidence)


def _build_long_term_search_query(text: str) -> _LongTermMemorySearchQuery:
    raw_text = str(text).strip()
    terms = _extract_relevance_terms(raw_text)
    categories = _infer_long_term_categories(raw_text, terms)
    return _LongTermMemorySearchQuery(
        raw_text=raw_text,
        terms=terms,
        categories=categories,
    )


def _extract_relevance_terms(text: str) -> tuple[str, ...]:
    normalized_text = text.lower()
    terms: set[str] = set(re.findall(r"[a-z0-9_]{2,}", normalized_text))
    for block in re.findall(r"[\u4e00-\u9fff]{2,}", normalized_text):
        terms.add(block)
        if len(block) > 2:
            terms.update(block[index : index + 2] for index in range(len(block) - 1))
            if len(block) > 3:
                terms.update(
                    block[index : index + 3] for index in range(len(block) - 2)
                )
    filtered_terms = {
        term
        for term in terms
        if term not in _LONG_TERM_QUERY_STOP_TERMS
        if not term.isdigit()
    }
    return tuple(sorted(filtered_terms, key=lambda term: (len(term), term), reverse=True))


def _infer_long_term_categories(
    raw_text: str,
    terms: tuple[str, ...],
) -> tuple[str, ...]:
    search_text = raw_text.lower()
    category_scores: dict[str, int] = {}
    for category, words in _LONG_TERM_QUERY_CATEGORY_WORDS.items():
        score = 0
        for word in words:
            normalized_word = word.lower()
            if normalized_word in search_text or normalized_word in terms:
                score += 1
        if score > 0:
            category_scores[category] = score
    return tuple(
        category
        for category, _score in sorted(
            category_scores.items(),
            key=lambda item: (item[1], item[0]),
            reverse=True,
        )
    )


def _is_long_term_entry_visible(entry: LongTermMemoryEntry) -> bool:
    visibility = entry.visibility.strip()
    if visibility != _PRIVATE_ONLY_VISIBILITY:
        return True
    # private_only 只允许私聊用户作用域，防止手工数据误放到群作用域后被读取。
    return entry.scope_key.startswith("private:user:")


def _is_long_term_entry_expired(entry: LongTermMemoryEntry) -> bool:
    expires_at = _parse_optional_timestamp(entry.expires_at)
    if expires_at is None:
        return False
    return expires_at <= datetime.now(timezone.utc)


def _long_term_scope_priority(
    scope_key: str,
    scope_order: dict[str, int],
) -> float:
    if scope_key == _GLOBAL_SCOPE_KEY:
        return 0.0
    if scope_key not in scope_order:
        return -1.0
    # 当前聊天域比 global 更贴近上下文；同域内保持调用方给出的顺序。
    return 1.0 + (len(scope_order) - scope_order[scope_key]) / 100.0


def _normalize_tag_list(value: Any) -> list[str]:
    if isinstance(value, str):
        raw_tags = value.replace(",", "|").split("|")
    elif isinstance(value, list | tuple | set):
        raw_tags = value
    else:
        raw_tags = []
    return [str(tag).strip() for tag in raw_tags if str(tag).strip()]


def _normalize_importance(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return 1.0
    return max(0.0, float(value))


def _normalize_confidence(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return 1.0
    return min(1.0, max(0.0, float(value)))


def _normalize_polarity(value: Any) -> str:
    normalized = str(value).strip().lower()
    if normalized not in {"neutral", "positive", "negative"}:
        return "neutral"
    return normalized


def _parse_optional_timestamp(value: Any) -> datetime | None:
    normalized = str(value).strip()
    if not normalized:
        return None
    if normalized.endswith("Z"):
        normalized = f"{normalized[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _normalize_optional_timestamp(value: Any) -> str:
    parsed = _parse_optional_timestamp(value)
    if parsed is None:
        return ""
    return parsed.replace(microsecond=0).isoformat()


def _stable_long_term_entry_id(scope_key: str, content: str, category: str) -> str:
    """为旧数据生成可重复 UUID；一旦写入仓库后便作为持久主键保存。"""
    payload = "\0".join(
        [
            str(scope_key).strip(),
            re.sub(r"\s+", " ", str(content).strip()).casefold(),
            str(category).strip(),
        ]
    )
    return str(uuid.uuid5(_LONG_TERM_ENTRY_ID_NAMESPACE, payload))


def _normalize_long_term_entry_id(value: Any) -> str:
    try:
        return str(uuid.UUID(str(value).strip()))
    except (ValueError, AttributeError, TypeError) as error:
        raise MemoryRepositoryError("长时记忆 entry_id 必须是有效 UUID") from error


def _long_term_content_hash(content: str) -> str:
    return hashlib.sha256(str(content).strip().encode("utf-8")).hexdigest()


def _normalize_long_term_index_status(value: Any) -> str:
    normalized_status = str(value).strip().lower()
    if normalized_status not in _LONG_TERM_INDEX_STATUSES:
        return LONG_TERM_INDEX_STATUS_PENDING
    return normalized_status


def _normalized_index_status_for_content(
    entry: LongTermMemoryEntry,
    normalized_content: str,
) -> str:
    computed_hash = _long_term_content_hash(normalized_content)
    stored_hash = str(entry.content_hash).strip()
    if stored_hash != computed_hash:
        return LONG_TERM_INDEX_STATUS_PENDING
    return _normalize_long_term_index_status(entry.index_status)


def _backfill_long_term_entry_metadata(connection: sqlite3.Connection) -> None:
    """为 v5 之前的结构化长时记忆补齐稳定主键和派生索引状态。"""
    rows = connection.execute(
        f"""
        SELECT id, entry_id, scope_key, content, content_hash, index_status, category
        FROM {SQLITE_LONG_TERM_ENTRY_TABLE}
        ORDER BY id ASC
        """
    ).fetchall()
    used_entry_ids: set[str] = set()
    for row in rows:
        row_id = int(row["id"])
        stored_entry_id = str(row["entry_id"]).strip()
        stored_hash = str(row["content_hash"]).strip()
        stored_index_status = str(row["index_status"]).strip()
        entry_id = stored_entry_id
        if entry_id:
            try:
                entry_id = _normalize_long_term_entry_id(entry_id)
            except MemoryRepositoryError:
                entry_id = ""
        if not entry_id or entry_id in used_entry_ids:
            entry_id = _stable_long_term_entry_id(
                str(row["scope_key"]),
                str(row["content"]),
                str(row["category"]),
            )
            if entry_id in used_entry_ids:
                entry_id = str(
                    uuid.uuid5(_LONG_TERM_ENTRY_ID_NAMESPACE, f"{entry_id}\0{row_id}")
                )
        used_entry_ids.add(entry_id)
        content_hash = _long_term_content_hash(str(row["content"]))
        index_status = _normalize_long_term_index_status(stored_index_status)
        if stored_hash != content_hash:
            index_status = LONG_TERM_INDEX_STATUS_PENDING
        if (
            stored_entry_id == entry_id
            and stored_hash == content_hash
            and stored_index_status == index_status
        ):
            continue
        connection.execute(
            f"""
            UPDATE {SQLITE_LONG_TERM_ENTRY_TABLE}
            SET entry_id = ?, content_hash = ?, index_status = ?
            WHERE id = ?
            """,
            (
                entry_id,
                content_hash,
                index_status,
                row_id,
            ),
        )


def _ensure_sqlite_column(
    connection: sqlite3.Connection,
    table_name: str,
    column_name: str,
    column_definition: str,
) -> None:
    columns = {
        str(row["name"])
        for row in connection.execute(f"PRAGMA table_info({table_name})").fetchall()
    }
    if column_name in columns:
        return
    connection.execute(
        f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_definition}"
    )
