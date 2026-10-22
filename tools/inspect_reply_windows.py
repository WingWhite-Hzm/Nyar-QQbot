"""只读查看二期窗口的聚合状态，不输出正文、QQ 身份或本机路径。"""
from __future__ import annotations

import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path


def inspect_windows(path: Path) -> dict:
    uri = path.expanduser().resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        return {
            "domains": db.execute("SELECT COUNT(*) FROM window_domains").fetchone()[0],
            "messages": dict(db.execute("SELECT status, COUNT(*) FROM window_messages GROUP BY status")),
            "batches": dict(db.execute("SELECT status, COUNT(*) FROM window_batches GROUP BY status")),
            "next_check_at": db.execute("SELECT MIN(next_check) FROM window_domains").fetchone()[0],
        }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path,
                        default=Path(__file__).resolve().parents[1] / "data/dsh_bot/reply_windows.sqlite3")
    args = parser.parse_args(argv)
    try:
        report = inspect_windows(args.database)
    except (OSError, sqlite3.Error, ValueError):
        print(json.dumps({"error": "window_store_unavailable"}))
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
