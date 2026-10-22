from __future__ import annotations

import re
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path


_ACTION_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_TERMINAL_STATUSES = {"sent", "failed", "expired", "uncertain"}
_SCHEMA = """
CREATE TABLE IF NOT EXISTS dsh_delivery_outbox (
    action_id TEXT PRIMARY KEY,
    status TEXT NOT NULL CHECK (
        status IN ('pending', 'sent', 'failed', 'expired', 'uncertain')
    ),
    error_code TEXT,
    error_message TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    acknowledged_at TEXT
);
"""


class DshDeliveryOutboxError(RuntimeError):
    """Bot 端 DSH 投递状态无法安全读写。"""


class DshDeliveryOutcomeConflictError(DshDeliveryOutboxError):
    """同一动作已有不同的终态结果。"""


@dataclass(frozen=True, slots=True)
class PendingDeliveryReceipt:
    action_id: str
    status: str
    error_code: str | None
    error_message: str | None


class DshDeliveryOutbox:
    """持久化 QQ 投递边界与待补偿回执，不保存消息或身份正文。"""

    def __init__(
        self,
        database_path: str | Path,
        *,
        busy_timeout_seconds: float = 5.0,
    ):
        self.database_path = Path(database_path).expanduser().resolve()
        self.busy_timeout_seconds = busy_timeout_seconds
        self._initialized = False
        self._initialize_lock = threading.Lock()

    def initialize(self) -> None:
        if self._initialized:
            return
        with self._initialize_lock:
            if self._initialized:
                return
            connection: sqlite3.Connection | None = None
            try:
                self.database_path.parent.mkdir(parents=True, exist_ok=True)
                connection = self._open()
                connection.execute("PRAGMA journal_mode = WAL")
                connection.executescript(_SCHEMA)
                connection.execute("BEGIN IMMEDIATE")
                columns = {
                    row["name"]
                    for row in connection.execute("PRAGMA table_info(dsh_delivery_outbox)")
                }
                # 旧库仍有的记录都需要补偿回执；新增列默认 NULL，不改变原终态。
                if "acknowledged_at" not in columns:
                    connection.execute(
                        "ALTER TABLE dsh_delivery_outbox ADD COLUMN acknowledged_at TEXT"
                    )
                # 历史去重记录会持续保留，补偿扫描仅索引尚未确认的终态。
                connection.execute(
                    """
                    CREATE INDEX IF NOT EXISTS dsh_delivery_unacknowledged
                    ON dsh_delivery_outbox (updated_at, action_id)
                    WHERE acknowledged_at IS NULL AND status != 'pending'
                    """
                )
                connection.commit()
            except (OSError, sqlite3.Error) as error:
                raise DshDeliveryOutboxError(
                    "failed to initialize DSH delivery outbox"
                ) from error
            finally:
                if connection is not None:
                    connection.close()
            self._initialized = True

    def stage(self, action_id: str, *, now: datetime | None = None) -> bool:
        """在 QQ API 调用前持久化动作；已存在时拒绝重复发送。"""
        normalized_id = self._validate_action_id(action_id)
        timestamp = self._timestamp(now)
        try:
            with self._transaction() as connection:
                existing = connection.execute(
                    "SELECT 1 FROM dsh_delivery_outbox WHERE action_id = ?",
                    (normalized_id,),
                ).fetchone()
                if existing is not None:
                    return False
                connection.execute(
                    """
                    INSERT INTO dsh_delivery_outbox (
                        action_id, status, error_code, error_message,
                        created_at, updated_at
                    ) VALUES (?, 'pending', NULL, NULL, ?, ?)
                    """,
                    (normalized_id, timestamp, timestamp),
                )
            return True
        except sqlite3.Error as error:
            raise DshDeliveryOutboxError("failed to stage DSH delivery") from error

    def mark_receipt(
        self,
        action_id: str,
        *,
        status: str,
        error_code: str | None = None,
        error_message: str | None = None,
        now: datetime | None = None,
    ) -> None:
        normalized_id = self._validate_action_id(action_id)
        normalized_status = str(status).strip()
        if normalized_status not in _TERMINAL_STATUSES:
            raise DshDeliveryOutboxError("invalid DSH delivery status")
        normalized_error_code = str(error_code).strip() if error_code else None
        normalized_error_message = (
            str(error_message).strip() if error_message else None
        )
        if normalized_status == "sent":
            if normalized_error_code is not None or normalized_error_message is not None:
                raise DshDeliveryOutboxError("sent DSH delivery cannot contain errors")
        elif normalized_error_code is None:
            raise DshDeliveryOutboxError(
                "non-sent DSH delivery requires an error code"
            )

        timestamp = self._timestamp(now)
        try:
            with self._transaction() as connection:
                existing = connection.execute(
                    """
                    SELECT status, error_code, error_message
                    FROM dsh_delivery_outbox WHERE action_id = ?
                    """,
                    (normalized_id,),
                ).fetchone()
                if existing is None:
                    connection.execute(
                        """
                        INSERT INTO dsh_delivery_outbox (
                            action_id, status, error_code, error_message,
                            created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            normalized_id,
                            normalized_status,
                            normalized_error_code,
                            normalized_error_message,
                            timestamp,
                            timestamp,
                        ),
                    )
                    return
                existing_outcome = (
                    str(existing["status"]),
                    existing["error_code"],
                    existing["error_message"],
                )
                desired_outcome = (
                    normalized_status,
                    normalized_error_code,
                    normalized_error_message,
                )
                if existing["status"] != "pending":
                    if existing_outcome != desired_outcome:
                        raise DshDeliveryOutcomeConflictError(
                            "DSH delivery outcome is already terminal"
                        )
                    return
                connection.execute(
                    """
                    UPDATE dsh_delivery_outbox
                    SET status = ?, error_code = ?, error_message = ?, updated_at = ?
                    WHERE action_id = ? AND status = 'pending'
                    """,
                    (
                        normalized_status,
                        normalized_error_code,
                        normalized_error_message,
                        timestamp,
                        normalized_id,
                    ),
                )
        except DshDeliveryOutboxError:
            raise
        except sqlite3.Error as error:
            raise DshDeliveryOutboxError("failed to store DSH receipt") from error

    def recover_pending(self, *, now: datetime | None = None) -> int:
        """重启后将结果不明的已预备动作收敛为 uncertain。"""
        timestamp = self._timestamp(now)
        try:
            with self._transaction() as connection:
                return connection.execute(
                    """
                    UPDATE dsh_delivery_outbox
                    SET status = 'uncertain',
                        error_code = 'bot_restarted',
                        error_message = 'QQ delivery outcome is unknown after bot restart',
                        updated_at = ?
                    WHERE status = 'pending'
                    """,
                    (timestamp,),
                ).rowcount
        except sqlite3.Error as error:
            raise DshDeliveryOutboxError("failed to recover DSH deliveries") from error

    def pending_receipts(self, *, limit: int = 100) -> list[PendingDeliveryReceipt]:
        if limit <= 0:
            raise DshDeliveryOutboxError("receipt limit must be positive")
        try:
            with self._read_connection() as connection:
                rows = connection.execute(
                    """
                    SELECT action_id, status, error_code, error_message
                    FROM dsh_delivery_outbox
                    WHERE acknowledged_at IS NULL AND status != 'pending'
                    ORDER BY updated_at, action_id
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
        except sqlite3.Error as error:
            raise DshDeliveryOutboxError("failed to read DSH receipts") from error
        return [
            PendingDeliveryReceipt(
                action_id=str(row["action_id"]),
                status=str(row["status"]),
                error_code=row["error_code"],
                error_message=row["error_message"],
            )
            for row in rows
        ]

    def delivery_status(self, action_id: str) -> str | None:
        """窗口恢复时也可读取已确认终态，不依赖待补偿列表。"""
        normalized = self._validate_action_id(action_id)
        try:
            with self._read_connection() as connection:
                row = connection.execute(
                    "SELECT status FROM dsh_delivery_outbox WHERE action_id=?", (normalized,)
                ).fetchone()
                return str(row["status"]) if row else None
        except sqlite3.Error as error:
            raise DshDeliveryOutboxError("failed to read DSH delivery status") from error

    def acknowledge(self, action_id: str) -> None:
        """停止回执补偿但保留终态，防止同一动作在确认或重启后再次发送。"""
        normalized_id = self._validate_action_id(action_id)
        try:
            with self._transaction() as connection:
                connection.execute(
                    """
                    UPDATE dsh_delivery_outbox SET acknowledged_at = ?
                    WHERE action_id = ? AND status != 'pending'
                        AND acknowledged_at IS NULL
                    """,
                    (self._timestamp(None), normalized_id),
                )
        except sqlite3.Error as error:
            raise DshDeliveryOutboxError("failed to acknowledge DSH receipt") from error

    def _open(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            self.database_path,
            timeout=self.busy_timeout_seconds,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        timeout_milliseconds = int(self.busy_timeout_seconds * 1000)
        connection.execute(f"PRAGMA busy_timeout = {timeout_milliseconds}")
        return connection

    def _transaction(self):
        return _SqliteTransaction(self._open())

    def _read_connection(self):
        return _SqliteReadConnection(self._open())

    def _validate_action_id(self, action_id: str) -> str:
        normalized = str(action_id).strip()
        if not _ACTION_ID_PATTERN.fullmatch(normalized):
            raise DshDeliveryOutboxError("invalid DSH action ID")
        return normalized

    def _timestamp(self, value: datetime | None) -> str:
        timestamp = value or datetime.now(timezone.utc)
        if timestamp.tzinfo is None or timestamp.utcoffset() is None:
            raise DshDeliveryOutboxError("DSH outbox timestamp requires a timezone")
        return timestamp.astimezone(timezone.utc).isoformat()


class _SqliteTransaction:
    def __init__(self, connection: sqlite3.Connection):
        self.connection = connection

    def __enter__(self) -> sqlite3.Connection:
        self.connection.execute("BEGIN IMMEDIATE")
        return self.connection

    def __exit__(self, exception_type, exception, traceback) -> bool:
        try:
            if exception_type is None:
                self.connection.commit()
            else:
                self.connection.rollback()
        finally:
            self.connection.close()
        return False


class _SqliteReadConnection:
    def __init__(self, connection: sqlite3.Connection):
        self.connection = connection

    def __enter__(self) -> sqlite3.Connection:
        return self.connection

    def __exit__(self, exception_type, exception, traceback) -> bool:
        self.connection.close()
        return False
