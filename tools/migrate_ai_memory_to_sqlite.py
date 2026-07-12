import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from nyar_bot.ai.maintenance import DEFAULT_MAINTENANCE_STATE_KEY
from nyar_bot.ai.memory_repository import (
    LazySqliteMemoryConnectionFactory,
    MemoryRepositoryError,
    SqliteMemoryConnectionSettings,
    migrate_json_long_term_candidates_to_sqlite,
    migrate_json_long_term_memory_to_sqlite,
    migrate_json_maintenance_state_to_sqlite,
    migrate_json_rolling_memory_to_sqlite,
)
from nyar_bot.config import ConfigError, load_ai_config


def main() -> int:
    args = parse_args()
    try:
        config = load_ai_config(args.config)
        database_path = args.database or Path(config.memory_sqlite_path)
        factory = LazySqliteMemoryConnectionFactory(
            SqliteMemoryConnectionSettings(
                database_path=database_path,
                timeout_seconds=args.timeout or config.memory_sqlite_timeout_seconds,
            )
        )
        results = _run_migration(args, config, factory)
    except (ConfigError, MemoryRepositoryError, ValueError) as error:
        print(f"记忆迁移失败：{error}", file=sys.stderr)
        return 1

    for line in results:
        print(line)
    print(f"目标 SQLite：{database_path}")
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="按 config.json 把 AI 记忆 JSON 文件迁移到 SQLite。"
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("config.json"),
        help="机器人 config.json 路径；工具只读取其中的 ai 配置。",
    )
    parser.add_argument(
        "--database",
        type=Path,
        default=None,
        help="目标 SQLite 数据库路径；默认使用 ai.memory_sqlite_path。",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=None,
        help="SQLite 连接超时时间；默认使用 ai.memory_sqlite_timeout_seconds。",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="覆盖 SQLite 中已有的对应记忆；默认遇到已有目标数据时跳过。",
    )
    parser.add_argument("--skip-rolling", action="store_true", help="跳过感觉/短时记忆。")
    parser.add_argument("--skip-long-term", action="store_true", help="跳过正式长时记忆。")
    parser.add_argument("--skip-candidates", action="store_true", help="跳过长时记忆候选池。")
    parser.add_argument("--skip-state", action="store_true", help="跳过后台维护进度。")
    return parser.parse_args()


def _run_migration(args, config, factory) -> list[str]:
    lines: list[str] = []
    if not args.skip_rolling:
        sensory_result = migrate_json_rolling_memory_to_sqlite(
            config.sensory_memory_path,
            factory,
            layer="sensory",
            max_entries=config.sensory_memory_max_entries,
            max_chars=config.sensory_memory_max_chars,
            overwrite=args.overwrite,
        )
        lines.append(
            _format_layer_result("感觉记忆", sensory_result.scanned_count, sensory_result.migrated_count, sensory_result.skipped_count)
        )
        short_term_result = migrate_json_rolling_memory_to_sqlite(
            config.short_term_memory_path,
            factory,
            layer="short_term",
            max_entries=config.short_term_memory_max_entries,
            max_chars=config.short_term_memory_max_chars,
            overwrite=args.overwrite,
        )
        lines.append(
            _format_layer_result("短时记忆", short_term_result.scanned_count, short_term_result.migrated_count, short_term_result.skipped_count)
        )

    if not args.skip_long_term:
        long_term_result = migrate_json_long_term_memory_to_sqlite(
            config.long_term_memory_path,
            factory,
            overwrite=args.overwrite,
        )
        lines.append(
            _format_layer_result("长时记忆", long_term_result.scanned_count, long_term_result.migrated_count, long_term_result.skipped_count)
        )

    if not args.skip_candidates:
        candidate_result = migrate_json_long_term_candidates_to_sqlite(
            config.long_term_memory_candidate_path,
            factory,
            overwrite=args.overwrite,
        )
        lines.append(
            _format_layer_result("长时记忆候选", candidate_result.scanned_count, candidate_result.migrated_count, candidate_result.skipped_count)
        )

    if not args.skip_state:
        state_result = migrate_json_maintenance_state_to_sqlite(
            config.memory_maintenance_state_path,
            factory,
            state_key=DEFAULT_MAINTENANCE_STATE_KEY,
            overwrite=args.overwrite,
        )
        lines.append(
            _format_layer_result("后台维护进度", state_result.scanned_count, state_result.migrated_count, state_result.skipped_count)
        )
    return lines


def _format_layer_result(
    label: str,
    scanned_count: int,
    migrated_count: int,
    skipped_count: int,
) -> str:
    return (
        f"{label}迁移完成："
        f"扫描 {scanned_count} 条，"
        f"写入 {migrated_count} 条，"
        f"跳过 {skipped_count} 条。"
    )


if __name__ == "__main__":
    raise SystemExit(main())
