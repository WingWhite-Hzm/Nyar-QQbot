import argparse
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from nyar_bot.ai.maintenance import DEFAULT_MAINTENANCE_STATE_KEY
from nyar_bot.ai.memory_repository import (
    JsonLongTermMemoryCandidateRepository,
    JsonLongTermMemoryRepository,
    JsonMaintenanceStateRepository,
    JsonRollingMemoryRepository,
    LazySqliteMemoryConnectionFactory,
    LongTermMemoryCandidate,
    LongTermMemoryEntry,
    MemoryRecord,
    MemoryRepositoryError,
    SqliteLongTermMemoryCandidateRepository,
    SqliteLongTermMemoryRepository,
    SqliteMaintenanceStateRepository,
    SqliteMemoryConnectionSettings,
    SqliteRollingMemoryRepository,
    migrate_json_long_term_candidates_to_sqlite,
    migrate_json_long_term_memory_to_sqlite,
    migrate_json_maintenance_state_to_sqlite,
    migrate_json_rolling_memory_to_sqlite,
)
from nyar_bot.config import AiConfig, ConfigError, load_ai_config


@dataclass(frozen=True, slots=True)
class SqliteSwitchValidationItem:
    """单项 SQLite 切换验证结果。"""

    name: str
    ok: bool
    source_count: int
    sqlite_count: int
    detail: str = ""


@dataclass(frozen=True, slots=True)
class SqliteSwitchValidationResult:
    """一次非破坏性 SQLite 主存储切换验证结果。"""

    database_path: Path
    kept_database: bool
    items: tuple[SqliteSwitchValidationItem, ...]

    @property
    def ok(self) -> bool:
        return all(item.ok for item in self.items)


def main() -> int:
    args = parse_args()
    try:
        result = validate_sqlite_switch(
            config_path=args.config,
            database_path=args.database,
            keep_database=args.keep_database,
            overwrite_database=args.overwrite_database,
            use_existing_database=args.use_existing_database,
        )
    except (ConfigError, MemoryRepositoryError, ValueError) as error:
        print(f"SQLite 主存储切换验证失败：{error}", file=sys.stderr)
        return 1

    _print_result(result)
    return 0 if result.ok else 1


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="非破坏性验证 AI 记忆从 JSON 主存储切换到 SQLite 后是否能一致读回。"
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("config.json"),
        help="机器人 config.json 路径；只读取 ai 记忆相关配置。",
    )
    parser.add_argument(
        "--database",
        type=Path,
        default=None,
        help="验证用 SQLite 路径；省略时使用临时数据库并在结束后删除。",
    )
    parser.add_argument(
        "--keep-database",
        action="store_true",
        help="保留临时 SQLite 数据库，便于人工检查。",
    )
    parser.add_argument(
        "--overwrite-database",
        action="store_true",
        help="允许删除并重建 --database 指定的已有文件。",
    )
    parser.add_argument(
        "--use-existing-database",
        action="store_true",
        help="直接验证 --database 指定的已有 SQLite，不迁移、不清库。",
    )
    return parser.parse_args()


def validate_sqlite_switch(
    *,
    config_path: Path = Path("config.json"),
    database_path: Path | None = None,
    keep_database: bool = False,
    overwrite_database: bool = False,
    use_existing_database: bool = False,
) -> SqliteSwitchValidationResult:
    """把当前 JSON 记忆迁移到验证库并比对读回结果；不会修改源 JSON。"""
    config = load_ai_config(config_path)
    if use_existing_database and database_path is None:
        database_path = Path(config.memory_sqlite_path)
    if database_path is not None:
        return _validate_with_database_path(
            config,
            database_path=database_path,
            kept_database=True,
            overwrite_database=overwrite_database,
            migrate=not use_existing_database,
        )

    if keep_database:
        database_path = Path(config.memory_sqlite_path).with_name(
            "memory_switch_validation.sqlite3"
        )
        return _validate_with_database_path(
            config,
            database_path=database_path,
            kept_database=True,
            overwrite_database=True,
            migrate=True,
        )

    with tempfile.TemporaryDirectory(prefix="nyar_sqlite_memory_") as temp_directory:
        return _validate_with_database_path(
            config,
            database_path=Path(temp_directory) / "memory.sqlite3",
            kept_database=False,
            overwrite_database=False,
            migrate=True,
        )


def _validate_with_database_path(
    config: AiConfig,
    *,
    database_path: Path,
    kept_database: bool,
    overwrite_database: bool,
    migrate: bool,
) -> SqliteSwitchValidationResult:
    database_path = Path(database_path)
    if migrate and database_path.exists():
        if not overwrite_database:
            raise ValueError(
                f"验证数据库已存在，请换路径或添加 --overwrite-database：{database_path}"
            )
        if database_path.is_dir():
            raise ValueError(f"验证数据库路径不能是目录：{database_path}")
        database_path.unlink()
    if not migrate and not database_path.exists():
        raise ValueError(f"待验证 SQLite 数据库不存在：{database_path}")
    if not migrate and database_path.is_dir():
        raise ValueError(f"待验证 SQLite 路径不能是目录：{database_path}")

    factory = LazySqliteMemoryConnectionFactory(
        SqliteMemoryConnectionSettings(
            database_path=database_path,
            timeout_seconds=config.memory_sqlite_timeout_seconds,
        )
    )

    if migrate:
        _migrate_all_json_memory(config, factory)
    items = (
        _validate_rolling_layer(
            "感觉记忆",
            config.sensory_memory_path,
            factory,
            layer="sensory",
            max_entries=config.sensory_memory_max_entries,
            max_chars=config.sensory_memory_max_chars,
        ),
        _validate_rolling_layer(
            "短时记忆",
            config.short_term_memory_path,
            factory,
            layer="short_term",
            max_entries=config.short_term_memory_max_entries,
            max_chars=config.short_term_memory_max_chars,
        ),
        _validate_long_term_memory(config.long_term_memory_path, factory),
        _validate_candidates(config.long_term_memory_candidate_path, factory),
        _validate_maintenance_state(config.memory_maintenance_state_path, factory),
    )
    return SqliteSwitchValidationResult(
        database_path=database_path,
        kept_database=kept_database,
        items=items,
    )


def _migrate_all_json_memory(
    config: AiConfig,
    factory: LazySqliteMemoryConnectionFactory,
) -> None:
    migrate_json_rolling_memory_to_sqlite(
        config.sensory_memory_path,
        factory,
        layer="sensory",
        max_entries=config.sensory_memory_max_entries,
        max_chars=config.sensory_memory_max_chars,
        overwrite=True,
    )
    migrate_json_rolling_memory_to_sqlite(
        config.short_term_memory_path,
        factory,
        layer="short_term",
        max_entries=config.short_term_memory_max_entries,
        max_chars=config.short_term_memory_max_chars,
        overwrite=True,
    )
    migrate_json_long_term_memory_to_sqlite(
        config.long_term_memory_path,
        factory,
        overwrite=True,
    )
    migrate_json_long_term_candidates_to_sqlite(
        config.long_term_memory_candidate_path,
        factory,
        overwrite=True,
    )
    migrate_json_maintenance_state_to_sqlite(
        config.memory_maintenance_state_path,
        factory,
        state_key=DEFAULT_MAINTENANCE_STATE_KEY,
        overwrite=True,
    )


def _validate_rolling_layer(
    name: str,
    file_path: str,
    factory: LazySqliteMemoryConnectionFactory,
    *,
    layer: str,
    max_entries: int,
    max_chars: int,
) -> SqliteSwitchValidationItem:
    source_records = JsonRollingMemoryRepository(file_path).list_records()
    expected_records = [
        _normalize_record_for_compare(record)
        for record in _trim_memory_records(
            source_records,
            max_entries=max_entries,
            max_chars=max_chars,
        )
    ]
    sqlite_records = [
        _normalize_record_for_compare(record)
        for record in SqliteRollingMemoryRepository(
            factory,
            layer=layer,
        ).list_records()
    ]
    return _item_from_comparison(name, expected_records, sqlite_records)


def _validate_long_term_memory(
    file_path: str,
    factory: LazySqliteMemoryConnectionFactory,
) -> SqliteSwitchValidationItem:
    source_repository = JsonLongTermMemoryRepository(file_path)
    sqlite_repository = SqliteLongTermMemoryRepository(factory)
    source_entries = _all_long_term_entries(source_repository)
    sqlite_entries = _all_long_term_entries(sqlite_repository)
    return _item_from_comparison(
        "长时记忆",
        [_entry_signature(entry) for entry in source_entries],
        [_entry_signature(entry) for entry in sqlite_entries],
    )


def _validate_candidates(
    file_path: str,
    factory: LazySqliteMemoryConnectionFactory,
) -> SqliteSwitchValidationItem:
    source_candidates = JsonLongTermMemoryCandidateRepository(file_path).list_candidates(
        status=None
    )
    sqlite_candidates = SqliteLongTermMemoryCandidateRepository(factory).list_candidates(
        status=None
    )
    return _item_from_comparison(
        "长时记忆候选",
        [_candidate_signature(candidate) for candidate in source_candidates],
        [_candidate_signature(candidate) for candidate in sqlite_candidates],
    )


def _validate_maintenance_state(
    file_path: str,
    factory: LazySqliteMemoryConnectionFactory,
) -> SqliteSwitchValidationItem:
    source_state = JsonMaintenanceStateRepository(file_path).load_state(
        DEFAULT_MAINTENANCE_STATE_KEY
    )
    sqlite_state = SqliteMaintenanceStateRepository(factory).load_state(
        DEFAULT_MAINTENANCE_STATE_KEY
    )
    return _item_from_comparison(
        "维护进度",
        [_normalize_json_value(source_state)],
        [_normalize_json_value(sqlite_state)],
    )


def _all_long_term_entries(repository) -> list[LongTermMemoryEntry]:
    entries: list[LongTermMemoryEntry] = []
    for scope_key in repository.list_memory_scope_keys():
        entries.extend(repository.list_memory_entries(scope_key))
    return entries


def _item_from_comparison(
    name: str,
    expected: list[Any],
    actual: list[Any],
) -> SqliteSwitchValidationItem:
    ok = expected == actual
    detail = "" if ok else _difference_detail(expected, actual)
    return SqliteSwitchValidationItem(
        name=name,
        ok=ok,
        source_count=len(expected),
        sqlite_count=len(actual),
        detail=detail,
    )


def _difference_detail(expected: list[Any], actual: list[Any]) -> str:
    if len(expected) != len(actual):
        return f"数量不一致：source={len(expected)} sqlite={len(actual)}"
    for index, (expected_item, actual_item) in enumerate(zip(expected, actual), start=1):
        if expected_item != actual_item:
            return f"第 {index} 条不一致"
    return "内容不一致"


def _trim_memory_records(
    records: list[MemoryRecord],
    *,
    max_entries: int,
    max_chars: int,
) -> list[MemoryRecord]:
    trimmed = records[-max_entries:]
    while trimmed and sum(len(str(record.get("content", ""))) for record in trimmed) > max_chars:
        trimmed = trimmed[1:]
    return trimmed


def _normalize_record_for_compare(record: MemoryRecord) -> dict[str, Any]:
    return {
        "role": _text(record, "role"),
        "content": _text(record, "content"),
        "chat_type": _text(record, "chat_type"),
        "chat_id": _text(record, "chat_id"),
        "user_id": _text(record, "user_id"),
        "user_ref": _text(record, "user_ref"),
        "display_name": _text(record, "display_name"),
        "display_name_source": _text(record, "display_name_source"),
        "chat_ref": _text(record, "chat_ref"),
        "chat_label": _text(record, "chat_label"),
        "scope_key": _text(record, "scope_key"),
        "scope_keys": _text_list(record.get("scope_keys", [])),
        "message_id": _text(record, "message_id"),
        "timestamp": _text(record, "timestamp"),
    }


def _entry_signature(entry: LongTermMemoryEntry) -> tuple:
    return (
        entry.entry_id,
        entry.scope_key,
        entry.content,
        entry.content_hash,
        entry.index_status,
        entry.category,
        tuple(entry.tags),
        entry.visibility,
        float(entry.importance),
        float(entry.confidence),
        entry.polarity,
        entry.expires_at,
        entry.supersedes_entry_id,
    )


def _candidate_signature(candidate: LongTermMemoryCandidate) -> tuple:
    return (
        candidate.scope_key,
        candidate.content,
        candidate.action,
        candidate.category,
        tuple(candidate.tags),
        candidate.visibility,
        float(candidate.importance),
        float(candidate.confidence),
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


def _normalize_json_value(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            str(key): _normalize_json_value(value[key])
            for key in sorted(value.keys(), key=str)
        }
    if isinstance(value, list):
        return [_normalize_json_value(item) for item in value]
    return value


def _text(record: dict[str, Any], key: str) -> str:
    return str(record.get(key, "")).strip()


def _text_list(value: Any) -> list[str]:
    if isinstance(value, str):
        values = value.replace(",", "|").split("|")
    elif isinstance(value, list | tuple | set):
        values = value
    else:
        values = []
    return [text for item in values if (text := str(item).strip())]


def _print_result(result: SqliteSwitchValidationResult) -> None:
    print(
        "SQLite 主存储切换验证："
        f"{'通过' if result.ok else '失败'}"
    )
    print(f"验证数据库：{result.database_path}")
    if not result.kept_database:
        print("验证数据库为临时文件，进程结束后已清理。")
    for item in result.items:
        status = "OK" if item.ok else "FAIL"
        line = (
            f"- {status} {item.name}："
            f"source={item.source_count} sqlite={item.sqlite_count}"
        )
        if item.detail:
            line += f"；{item.detail}"
        print(line)


if __name__ == "__main__":
    raise SystemExit(main())
