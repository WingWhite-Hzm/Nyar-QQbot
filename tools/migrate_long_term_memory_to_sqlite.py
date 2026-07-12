import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from nyar_bot.ai.memory_repository import (
    LazySqliteMemoryConnectionFactory,
    MemoryRepositoryError,
    SqliteMemoryConnectionSettings,
    migrate_json_long_term_memory_to_sqlite,
)


def main() -> int:
    args = parse_args()
    settings = SqliteMemoryConnectionSettings(
        database_path=args.database,
        timeout_seconds=args.timeout,
    )

    try:
        result = migrate_json_long_term_memory_to_sqlite(
            args.source,
            LazySqliteMemoryConnectionFactory(settings),
            overwrite=args.overwrite,
        )
    except MemoryRepositoryError as error:
        print(f"迁移失败：{error}", file=sys.stderr)
        return 1

    print(
        "长时记忆迁移完成："
        f"扫描 {result.scanned_count} 条，"
        f"写入 {result.migrated_count} 条，"
        f"跳过 {result.skipped_count} 条。"
    )
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="把 JSON 长时记忆迁移到 SQLite。")
    parser.add_argument(
        "--source",
        type=Path,
        default=Path("data/ai_memory/long_term_memory.json"),
        help="旧 JSON 长时记忆文件路径。",
    )
    parser.add_argument(
        "--database",
        type=Path,
        default=Path("data/ai_memory/memory.sqlite3"),
        help="目标 SQLite 数据库路径。",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=5.0,
        help="SQLite 连接超时时间，单位秒。",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="覆盖 SQLite 中已有的同作用域长时记忆；默认保留已有内容。",
    )
    return parser.parse_args()


if __name__ == "__main__":
    raise SystemExit(main())
