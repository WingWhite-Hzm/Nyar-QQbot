"""二期待回复窗口：独立于聊天记忆，保存领取、投递和恢复边界。"""
from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from nyar_bot.ai.chat_state import chat_domain_key
from nyar_bot.core.context import MessageContext


MAX_BATCH_CHARS = 12000
MAX_BATCH_MESSAGES = 50
TERMINAL_STATES = {"sent", "failed", "expired", "cancelled", "uncertain"}


def pack_context(context: MessageContext) -> str:
    # SDK 原始对象、附件和 API 句柄不进入持久库。
    fields = ("chat_type", "event_type", "chat_id", "user_id", "group_id",
              "private_id", "message_id", "message_seq", "timestamp", "is_at")
    data = {name: getattr(context, name) for name in fields}
    data["content"] = data["clean_content"] = context.clean_content.strip()
    return json.dumps(data, ensure_ascii=False)


@dataclass(frozen=True)
class WindowBatch:
    batch_id: str
    scope_key: str
    revision: int
    context: MessageContext
    messages: tuple[dict, ...]
    deadline_at: float
    urgent: bool


class ReplyWindowStore:
    def __init__(self, path: str | Path):
        self.path = Path(path).expanduser().resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as db:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if tables - {"window_domains", "window_batches", "window_messages", "sqlite_sequence",
                         "window_decision_cycles", "window_sent_replies"}:
                raise ValueError("message windows require a dedicated database")
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS window_domains (
                    scope_key TEXT PRIMARY KEY, context_json TEXT NOT NULL,
                    next_check REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS window_batches (
                    batch_id TEXT PRIMARY KEY, scope_key TEXT NOT NULL,
                    status TEXT NOT NULL, action_id TEXT, created_at REAL NOT NULL,
                    updated_at REAL NOT NULL, reason TEXT NOT NULL DEFAULT ''
                );
                CREATE UNIQUE INDEX IF NOT EXISTS window_one_active_batch
                    ON window_batches(scope_key) WHERE status = 'running';
                CREATE TABLE IF NOT EXISTS window_messages (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    scope_key TEXT NOT NULL, message_id TEXT NOT NULL,
                    context_json TEXT NOT NULL, display_name TEXT NOT NULL,
                    revision INTEGER NOT NULL, occurred_at REAL NOT NULL,
                    expires_at REAL NOT NULL, urgent INTEGER NOT NULL,
                    status TEXT NOT NULL, batch_id TEXT,
                    UNIQUE(scope_key, message_id)
                );
                CREATE INDEX IF NOT EXISTS window_pending
                    ON window_messages(scope_key, status, sequence);
                CREATE TABLE IF NOT EXISTS window_decision_cycles (
                    cycle_id TEXT PRIMARY KEY, bot_id TEXT NOT NULL, scope_key TEXT NOT NULL,
                    revision INTEGER NOT NULL, payload_json TEXT NOT NULL, request_id TEXT,
                    decision_json TEXT, read_state TEXT NOT NULL DEFAULT 'unread',
                    delivery_state TEXT NOT NULL DEFAULT 'not_required',
                    created_at REAL NOT NULL, updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS window_sent_replies (
                    action_id TEXT PRIMARY KEY, bot_id TEXT NOT NULL, scope_key TEXT NOT NULL,
                    revision INTEGER NOT NULL, text TEXT NOT NULL, sent_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS window_cycle_scope ON window_decision_cycles(scope_key, read_state, delivery_state);
                CREATE INDEX IF NOT EXISTS window_sent_scope ON window_sent_replies(bot_id, scope_key, revision, sent_at);
            """)

    @contextmanager
    def _connection(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def enqueue(self, context: MessageContext, *, display_name: str, revision: int,
                urgent: bool, now: float, interval: float, lifetime: float) -> bool:
        text = context.clean_content.strip()
        if not text or len(text) > MAX_BATCH_CHARS:
            raise ValueError("window message must contain 1..12000 characters")
        if not context.message_id.strip() or len(context.message_id) > 256:
            raise ValueError("window message ID is missing or too long")
        occurred = now
        if context.timestamp:
            try:
                parsed = datetime.fromisoformat(context.timestamp.replace("Z", "+00:00"))
                if parsed.tzinfo is not None:
                    occurred = min(now, parsed.timestamp())
            except ValueError:
                pass
        scope = chat_domain_key(context)
        packed = pack_context(context)
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            # 普通来信只更新上下文，不推迟既有检查时间。
            db.execute("""INSERT INTO window_domains VALUES (?, ?, ?)
                ON CONFLICT(scope_key) DO UPDATE SET context_json=excluded.context_json""",
                       (scope, packed, now + interval))
            result = db.execute("""INSERT OR IGNORE INTO window_messages
                (scope_key, message_id, context_json, display_name, revision,
                 occurred_at, expires_at, urgent, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (scope, context.message_id, packed, display_name[:128], revision,
                 occurred, occurred + lifetime, int(urgent),
                 "pending" if occurred + lifetime > now else "expired"))
            return result.rowcount == 1

    def domains(self) -> list[tuple[str, MessageContext, float]]:
        with self._connection() as db:
            return [(r["scope_key"], MessageContext(**json.loads(r["context_json"])),
                     r["next_check"]) for r in db.execute("SELECT * FROM window_domains")]

    def touch_domain(self, context: MessageContext, *, now: float, interval: float,
                     reset: bool = False) -> None:
        with self._connection() as db:
            # 即使尚无普通消息，开启回执和空窗口检查也有独立计时基准。
            db.execute("INSERT OR IGNORE INTO window_domains VALUES (?, ?, ?)",
                       (chat_domain_key(context), pack_context(context), now + interval))
            if reset:
                db.execute("UPDATE window_domains SET next_check=? WHERE scope_key=?",
                           (now + interval, chat_domain_key(context)))

    def refresh(self, scope: str, *, now: float, interval: float) -> None:
        with self._connection() as db:
            db.execute("UPDATE window_domains SET next_check=? WHERE scope_key=?",
                       (now + interval, scope))

    def has_urgent(self, scope: str) -> bool:
        with self._connection() as db:
            return db.execute("""SELECT 1 FROM window_messages
                WHERE scope_key=? AND status='pending' AND urgent=1 LIMIT 1""",
                              (scope,)).fetchone() is not None

    def claim(self, scope: str, *, revision: int, now: float, interval: float,
              force: bool = False) -> WindowBatch | None:
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            domain = db.execute("SELECT * FROM window_domains WHERE scope_key=?", (scope,)).fetchone()
            if domain is None or (not force and domain["next_check"] > now):
                return None
            db.execute("UPDATE window_domains SET next_check=? WHERE scope_key=?", (now + interval, scope))
            db.execute("""UPDATE window_messages SET status='cancelled'
                WHERE scope_key=? AND status='pending' AND revision!=?""", (scope, revision))
            db.execute("""UPDATE window_messages SET status='expired'
                WHERE scope_key=? AND status='pending' AND expires_at<=?""", (scope, now))
            if db.execute("SELECT 1 FROM window_batches WHERE scope_key=? AND status='running'", (scope,)).fetchone():
                return None
            # 关键词优先进入本批，避免大量积压把即时回复拖到下一次定时检查。
            urgent = db.execute("""SELECT * FROM window_messages
                WHERE scope_key=? AND status='pending' AND urgent=1 ORDER BY sequence LIMIT 1""", (scope,)).fetchone()
            rows = db.execute("""SELECT * FROM window_messages
                WHERE scope_key=? AND status='pending' ORDER BY sequence LIMIT ?""",
                              (scope, MAX_BATCH_MESSAGES)).fetchall()
            selected = [urgent] if urgent else []
            size = len(json.loads(urgent["context_json"])["clean_content"]) if urgent else 0
            for row in rows:
                if urgent and row["sequence"] == urgent["sequence"]:
                    continue
                length = len(json.loads(row["context_json"])["clean_content"])
                if size + length > MAX_BATCH_CHARS or len(selected) >= MAX_BATCH_MESSAGES:
                    break
                selected.append(row)
                size += length
            if not selected:
                return None
            selected.sort(key=lambda row: row["sequence"])
            anchor = urgent or selected[-1]
            batch_id = f"win_{uuid.uuid4().hex}"
            db.execute("INSERT INTO window_batches VALUES (?, ?, 'running', NULL, ?, ?, '')",
                       (batch_id, scope, now, now))
            db.executemany("UPDATE window_messages SET status='claimed', batch_id=? WHERE sequence=?",
                           [(batch_id, r["sequence"]) for r in selected])
            messages = []
            for row in selected:
                context = MessageContext(**json.loads(row["context_json"]))
                messages.append({
                    "message_id": context.message_id,
                    "sender": {"sender_id": context.user_id or context.private_id or context.chat_id,
                               "display_name": row["display_name"] or None},
                    "occurred_at": datetime.fromtimestamp(row["occurred_at"], timezone.utc).isoformat(),
                    "text": context.clean_content,
                })
            return WindowBatch(batch_id, scope, revision,
                               MessageContext(**json.loads(anchor["context_json"])),
                               tuple(messages), min(r["expires_at"] for r in selected), bool(urgent))

    def bind_action(self, batch_id: str, action_id: str) -> None:
        with self._connection() as db:
            db.execute("UPDATE window_batches SET action_id=? WHERE batch_id=? AND status='running'",
                       (action_id, batch_id))

    def finish(self, batch_id: str, status: str, *, now: float, reason: str = "") -> None:
        if status not in TERMINAL_STATES:
            raise ValueError("invalid window terminal state")
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            updated = db.execute("""UPDATE window_batches SET status=?, updated_at=?, reason=?
                WHERE batch_id=? AND status='running'""", (status, now, reason, batch_id))
            if updated.rowcount:
                db.execute("UPDATE window_messages SET status=? WHERE batch_id=?", (status, batch_id))

    def cancel_pending(self, scope: str) -> None:
        with self._connection() as db:
            db.execute("UPDATE window_messages SET status='cancelled' WHERE scope_key=? AND status='pending'", (scope,))

    def recover(self, outcome: Callable[[str], str | None], *, now: float,
                scope: str | None = None) -> None:
        with self._connection() as db:
            rows = db.execute("""SELECT batch_id, action_id FROM window_batches
                WHERE status='running' AND (? IS NULL OR scope_key=?)
                AND NOT EXISTS (SELECT 1 FROM window_decision_cycles c WHERE c.cycle_id=batch_id)""",
                              (scope, scope)).fetchall()
        for row in rows:
            status = outcome(row["action_id"]) if row["action_id"] else None
            # 无回执的生成/发送中批次不重放；待领取消息仍留在下一轮窗口。
            self.finish(row["batch_id"], status if status in TERMINAL_STATES else "uncertain",
                        now=now, reason="worker_recovered" if scope else "bot_restarted")

    def counts(self) -> dict[str, int]:
        with self._connection() as db:
            return {r["status"]: r["count"] for r in db.execute(
                "SELECT status, COUNT(*) AS count FROM window_messages GROUP BY status")}
