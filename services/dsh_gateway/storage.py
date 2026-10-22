from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterator

from services.dsh_gateway.contracts import (
    DeliveryReceipt,
    ErrorCode,
    ErrorDetail,
    RequestStatus,
    ReplyAction,
    SubmitRequest,
)
from services.dsh_gateway.decision_contracts import DecisionOutcome, DecisionRequestView, DecisionSubmitRequest
from services.dsh_gateway.decision_prompt import DecisionExecution


DATABASE_SCHEMA_VERSION = 3


class GatewayStorageError(RuntimeError):
    """The durable gateway state could not be read or updated safely."""


class RequestNotFoundError(GatewayStorageError):
    pass


class ActionNotFoundError(GatewayStorageError):
    pass


class IdempotencyConflictError(GatewayStorageError):
    pass


class DeliveryConflictError(GatewayStorageError):
    pass


class QueueCapacityError(GatewayStorageError):
    pass


@dataclass(frozen=True, slots=True)
class StoredRequest:
    request_id: str
    request: SubmitRequest
    fingerprint: str
    session_id: str
    status: RequestStatus
    created_at: datetime
    updated_at: datetime
    action: ReplyAction | None = None
    error: ErrorDetail | None = None
    execution: DecisionExecution | None = None
    decision: DecisionOutcome | None = None


@dataclass(frozen=True, slots=True)
class RecoverySummary:
    interrupted: int
    expired: int


@dataclass(frozen=True, slots=True)
class SessionResetState:
    generation: int
    session_id: str


_SCHEMA = """
CREATE TABLE IF NOT EXISTS dsh_gateway_sessions (
    session_id TEXT PRIMARY KEY,
    environment TEXT NOT NULL,
    bot_id TEXT NOT NULL,
    scope_kind TEXT NOT NULL CHECK (scope_kind IN ('private', 'group')),
    scope_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (environment, bot_id, scope_kind, scope_hash)
);

CREATE TABLE IF NOT EXISTS dsh_gateway_session_generations (
    session_id TEXT PRIMARY KEY,
    generation INTEGER NOT NULL CHECK (generation >= 0),
    updated_at TEXT NOT NULL,
    FOREIGN KEY (session_id) REFERENCES dsh_gateway_sessions(session_id)
);

CREATE TABLE IF NOT EXISTS dsh_gateway_requests (
    request_id TEXT PRIMARY KEY,
    bot_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    session_id TEXT NOT NULL,
    runtime_session_id TEXT,
    request_json TEXT NOT NULL,
    deadline_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK (
        status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled', 'expired')
    ),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    action_id TEXT UNIQUE,
    action_json TEXT,
    error_json TEXT,
    UNIQUE (bot_id, idempotency_key),
    FOREIGN KEY (session_id) REFERENCES dsh_gateway_sessions(session_id)
);

CREATE INDEX IF NOT EXISTS idx_dsh_gateway_requests_queue
ON dsh_gateway_requests(status, created_at, request_id);

CREATE TABLE IF NOT EXISTS dsh_gateway_deliveries (
    action_id TEXT PRIMARY KEY,
    request_id TEXT NOT NULL UNIQUE,
    receipt_json TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    FOREIGN KEY (request_id) REFERENCES dsh_gateway_requests(request_id)
);
"""


def _model_json(model: SubmitRequest | ReplyAction | ErrorDetail | DeliveryReceipt | DecisionExecution | DecisionOutcome) -> str:
    return json.dumps(
        model.model_dump(mode="json"),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _timestamp(value: datetime) -> str:
    return value.isoformat()


def _runtime_session_id(mapping_session_id: str, generation: int) -> str:
    if generation <= 0:
        return mapping_session_id
    prefix, separator, _digest = mapping_session_id.rpartition("-")
    stable_prefix = prefix if separator else mapping_session_id
    digest = hashlib.sha256(
        f"{mapping_session_id}\x1f{generation}".encode("utf-8")
    ).hexdigest()[:32]
    return f"{stable_prefix}-{digest}"


def _same_idempotency_payload(left: SubmitRequest, right: SubmitRequest) -> bool:
    ignored_fields = {"occurred_at", "deadline_at"}
    return left.model_dump(mode="json", exclude=ignored_fields) == right.model_dump(
        mode="json",
        exclude=ignored_fields,
    )


def _same_delivery_outcome(left: DeliveryReceipt, right: DeliveryReceipt) -> bool:
    return left.model_dump(mode="json", exclude={"recorded_at"}) == right.model_dump(
        mode="json",
        exclude={"recorded_at"},
    )


class SqliteGatewayStore:
    """SQLite data-access boundary for gateway-owned operational state."""

    def __init__(self, database_path: str | Path, *, busy_timeout_seconds: float = 5.0):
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
                version = int(connection.execute("PRAGMA user_version").fetchone()[0])
                if version > DATABASE_SCHEMA_VERSION:
                    raise GatewayStorageError(
                        "gateway database schema is newer than this service"
                    )
                connection.executescript(_SCHEMA)
                connection.execute("BEGIN IMMEDIATE")
                self._migrate_schema(connection, version)
                if version < DATABASE_SCHEMA_VERSION:
                    connection.execute(f"PRAGMA user_version = {DATABASE_SCHEMA_VERSION}")
                connection.commit()
            except GatewayStorageError:
                raise
            except (OSError, sqlite3.Error) as error:
                raise GatewayStorageError("failed to initialize gateway database") from error
            finally:
                if connection is not None:
                    connection.close()
            self._initialized = True

    def _migrate_schema(self, connection: sqlite3.Connection, version: int) -> None:
        if version >= DATABASE_SCHEMA_VERSION:
            return
        request_columns = {
            str(row["name"])
            for row in connection.execute(
                "PRAGMA table_info(dsh_gateway_requests)"
            ).fetchall()
        }
        if "runtime_session_id" not in request_columns:
            connection.execute(
                "ALTER TABLE dsh_gateway_requests ADD COLUMN runtime_session_id TEXT"
            )
        connection.execute(
            """
            UPDATE dsh_gateway_requests
            SET runtime_session_id = session_id
            WHERE runtime_session_id IS NULL
            """
        )
        connection.execute(
            """
            INSERT OR IGNORE INTO dsh_gateway_session_generations (
                session_id, generation, updated_at
            )
            SELECT session_id, 0, updated_at FROM dsh_gateway_sessions
            """
        )
        for column in ("execution_json", "decision_json", "cycle_key"):
            if column not in request_columns:
                connection.execute(f"ALTER TABLE dsh_gateway_requests ADD COLUMN {column} TEXT")
        connection.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_dsh_gateway_decision_cycle "
            "ON dsh_gateway_requests(cycle_key) WHERE cycle_key IS NOT NULL"
        )

    def close(self) -> None:
        # Connections are intentionally operation-scoped so API and worker threads
        # never share sqlite3 connection state.
        return

    def healthy(self) -> bool:
        try:
            with self._read_connection() as connection:
                connection.execute("SELECT 1").fetchone()
            return True
        except GatewayStorageError:
            return False

    def create_request(
        self,
        request: SubmitRequest,
        *,
        fingerprint: str,
        proposed_session_id: str,
        environment: str,
        queue_capacity: int,
        now: datetime,
        execution_factory: Callable[[], DecisionExecution] | None = None,
    ) -> StoredRequest:
        cycle_key = None
        if isinstance(request, DecisionSubmitRequest):
            cycle = request.decision_options.cycle
            cycle_key = hashlib.sha256(json.dumps(
                [request.bot_id, request.scope.kind, request.scope.scope_id, cycle.cycle_id],
                ensure_ascii=False, separators=(",", ":"),
            ).encode("utf-8")).hexdigest()
        with self._transaction() as connection:
            existing = connection.execute(
                """
                SELECT * FROM dsh_gateway_requests
                WHERE (bot_id = ? AND idempotency_key = ?) OR cycle_key = ?
                """,
                (request.bot_id, request.idempotency_key, cycle_key),
            ).fetchone()
            if existing is not None:
                record = self._record_from_row(existing)
                if (
                    record.fingerprint != fingerprint
                    and not _same_idempotency_payload(record.request, request)
                ):
                    raise IdempotencyConflictError("idempotency key payload mismatch")
                return record

            status = (
                RequestStatus.EXPIRED
                if request.deadline_at <= now
                else RequestStatus.QUEUED
            )
            if status == RequestStatus.QUEUED:
                queued_count = int(
                    connection.execute(
                        """
                        SELECT COUNT(*) FROM dsh_gateway_requests
                        WHERE status = 'queued'
                        """
                    ).fetchone()[0]
                )
                if queued_count >= queue_capacity:
                    raise QueueCapacityError("DSH request queue is full")

            execution = None
            if isinstance(request, DecisionSubmitRequest):
                if execution_factory is None:
                    raise GatewayStorageError("decision request requires a frozen execution")
                execution = execution_factory()
                if execution.policy != request.decision_options.policy:
                    raise GatewayStorageError("execution policy mismatch")

            mapping_session_id, runtime_session_id = self._get_or_create_session(
                connection,
                request,
                environment=environment,
                proposed_session_id=proposed_session_id,
                now=now,
            )
            request_id = f"req_{uuid.uuid4().hex}"
            if execution is not None:
                # Decision artifacts must never become implicit conversation history.
                runtime_session_id = f"nyar-decision-{uuid.uuid4().hex}"
            connection.execute(
                """
                INSERT INTO dsh_gateway_requests (
                    request_id, bot_id, idempotency_key, fingerprint, session_id,
                    runtime_session_id,
                    request_json, deadline_at, status, created_at, updated_at,
                    execution_json, cycle_key
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    request_id,
                    request.bot_id,
                    request.idempotency_key,
                    fingerprint,
                    mapping_session_id,
                    runtime_session_id,
                    _model_json(request),
                    _timestamp(request.deadline_at),
                    status.value,
                    _timestamp(now),
                    _timestamp(now),
                    _model_json(execution) if execution else None,
                    cycle_key,
                ),
            )
            return StoredRequest(
                request_id=request_id,
                request=request,
                fingerprint=fingerprint,
                session_id=runtime_session_id,
                status=status,
                created_at=now,
                updated_at=now,
                execution=execution,
            )

    def get_request(self, request_id: str) -> StoredRequest:
        with self._read_connection() as connection:
            row = connection.execute(
                "SELECT * FROM dsh_gateway_requests WHERE request_id = ?",
                (request_id,),
            ).fetchone()
        if row is None:
            raise RequestNotFoundError(request_id)
        return self._record_from_row(row)

    def cancel_request(self, request_id: str, *, now: datetime) -> tuple[StoredRequest, bool]:
        with self._transaction() as connection:
            row = connection.execute(
                "SELECT * FROM dsh_gateway_requests WHERE request_id = ?",
                (request_id,),
            ).fetchone()
            if row is None:
                raise RequestNotFoundError(request_id)
            record = self._record_from_row(row)
            transition_at = max(now, datetime.now(timezone.utc), record.updated_at)
            cancel_running = record.status == RequestStatus.RUNNING
            if record.status in {RequestStatus.QUEUED, RequestStatus.RUNNING}:
                connection.execute(
                    """
                    UPDATE dsh_gateway_requests
                    SET status = 'cancelled', updated_at = ?, action_id = NULL,
                        action_json = NULL, error_json = NULL
                    WHERE request_id = ?
                    """,
                    (_timestamp(transition_at), request_id),
                )
                record = replace(
                    record,
                    status=RequestStatus.CANCELLED,
                    updated_at=transition_at,
                )
            return record, cancel_running

    def claim_next(self, *, now: datetime) -> StoredRequest | None:
        with self._transaction() as connection:
            transition_at = max(now, datetime.now(timezone.utc))
            connection.execute(
                """
                UPDATE dsh_gateway_requests
                SET status = 'expired', updated_at = ?, action_id = NULL,
                    action_json = NULL, error_json = NULL
                WHERE status = 'queued' AND deadline_at <= ?
                """,
                (_timestamp(transition_at), _timestamp(transition_at)),
            )
            row = connection.execute(
                """
                SELECT * FROM dsh_gateway_requests
                WHERE status = 'queued'
                ORDER BY rowid
                LIMIT 1
                """
            ).fetchone()
            if row is None:
                return None
            claimed = self._record_from_row(row)
            transition_at = max(transition_at, claimed.updated_at)
            connection.execute(
                """
                UPDATE dsh_gateway_requests
                SET status = 'running', updated_at = ?
                WHERE request_id = ? AND status = 'queued'
                """,
                (_timestamp(transition_at), row["request_id"]),
            )
            return replace(
                claimed,
                status=RequestStatus.RUNNING,
                updated_at=transition_at,
            )

    def finish_success(
        self,
        request_id: str,
        action: ReplyAction | None,
        *,
        now: datetime,
        decision: DecisionOutcome | None = None,
    ) -> StoredRequest:
        with self._transaction() as connection:
            row = connection.execute(
                "SELECT * FROM dsh_gateway_requests WHERE request_id = ?",
                (request_id,),
            ).fetchone()
            if row is None:
                raise RequestNotFoundError(request_id)
            record = self._record_from_row(row)
            if record.status != RequestStatus.RUNNING:
                return record
            if isinstance(record.request, DecisionSubmitRequest):
                options = record.request.decision_options
                DecisionRequestView(
                    capability=options.capability, request_id=request_id,
                    status=RequestStatus.SUCCEEDED, created_at=record.created_at,
                    updated_at=max(now, record.updated_at), cycle=options.cycle,
                    policy=options.policy, decision=decision, action=action,
                )
            elif action is None or decision is not None:
                raise GatewayStorageError("invalid legacy success state")
            transition_at = max(now, datetime.now(timezone.utc), record.updated_at)
            if decision is None and record.request.deadline_at <= transition_at:
                connection.execute(
                    """
                    UPDATE dsh_gateway_requests
                    SET status = 'expired', updated_at = ?
                    WHERE request_id = ? AND status = 'running'
                    """,
                    (_timestamp(transition_at), request_id),
                )
                return replace(
                    record,
                    status=RequestStatus.EXPIRED,
                    updated_at=transition_at,
                )
            connection.execute(
                """
                UPDATE dsh_gateway_requests
                SET status = 'succeeded', updated_at = ?, action_id = ?,
                    action_json = ?, error_json = NULL, decision_json = ?
                WHERE request_id = ? AND status = 'running'
                """,
                (
                    _timestamp(transition_at),
                    action.action_id if action else None,
                    _model_json(action) if action else None,
                    _model_json(decision) if decision else None,
                    request_id,
                ),
            )
            return replace(
                record,
                status=RequestStatus.SUCCEEDED,
                updated_at=transition_at,
                action=action,
                decision=decision,
            )

    def finish_failure(
        self,
        request_id: str,
        error: ErrorDetail,
        *,
        now: datetime,
    ) -> StoredRequest:
        with self._transaction() as connection:
            row = connection.execute(
                "SELECT * FROM dsh_gateway_requests WHERE request_id = ?",
                (request_id,),
            ).fetchone()
            if row is None:
                raise RequestNotFoundError(request_id)
            record = self._record_from_row(row)
            if record.status != RequestStatus.RUNNING:
                return record
            transition_at = max(now, datetime.now(timezone.utc), record.updated_at)
            connection.execute(
                """
                UPDATE dsh_gateway_requests
                SET status = 'failed', updated_at = ?, action_id = NULL,
                    action_json = NULL, error_json = ?
                WHERE request_id = ? AND status = 'running'
                """,
                (_timestamp(transition_at), _model_json(error), request_id),
            )
            return replace(
                record,
                status=RequestStatus.FAILED,
                updated_at=transition_at,
                error=error,
            )

    def record_delivery(
        self,
        action_id: str,
        receipt: DeliveryReceipt,
    ) -> DeliveryReceipt:
        if action_id != receipt.action_id:
            raise DeliveryConflictError("receipt action id does not match path")
        with self._transaction() as connection:
            request_row = connection.execute(
                """
                SELECT request_id FROM dsh_gateway_requests
                WHERE action_id = ? AND status = 'succeeded'
                """,
                (action_id,),
            ).fetchone()
            if request_row is None:
                raise ActionNotFoundError(action_id)
            existing = connection.execute(
                """
                SELECT receipt_json FROM dsh_gateway_deliveries
                WHERE action_id = ?
                """,
                (action_id,),
            ).fetchone()
            if existing is not None:
                stored = DeliveryReceipt.model_validate_json(existing["receipt_json"])
                if not _same_delivery_outcome(stored, receipt):
                    raise DeliveryConflictError("delivery receipt already recorded")
                return stored
            connection.execute(
                """
                INSERT INTO dsh_gateway_deliveries (
                    action_id, request_id, receipt_json, recorded_at
                ) VALUES (?, ?, ?, ?)
                """,
                (
                    action_id,
                    request_row["request_id"],
                    _model_json(receipt),
                    _timestamp(receipt.recorded_at),
                ),
            )
            return receipt

    def recover_incomplete(self, *, now: datetime) -> RecoverySummary:
        transition_at = max(now, datetime.now(timezone.utc))
        transition_timestamp = _timestamp(transition_at)
        interrupted_error = ErrorDetail(
            code=ErrorCode.GATEWAY_RESTARTED,
            message="AI request was interrupted by a gateway restart",
            retryable=True,
        )
        with self._transaction() as connection:
            interrupted = connection.execute(
                """
                UPDATE dsh_gateway_requests
                SET status = 'failed',
                    updated_at = CASE WHEN updated_at > ? THEN updated_at ELSE ? END,
                    action_id = NULL,
                    action_json = NULL, error_json = ?
                WHERE status = 'running'
                """,
                (
                    transition_timestamp,
                    transition_timestamp,
                    _model_json(interrupted_error),
                ),
            ).rowcount
            expired = connection.execute(
                """
                UPDATE dsh_gateway_requests
                SET status = 'expired',
                    updated_at = CASE WHEN updated_at > ? THEN updated_at ELSE ? END,
                    action_id = NULL,
                    action_json = NULL, error_json = NULL
                WHERE status = 'queued' AND deadline_at <= ?
                """,
                (transition_timestamp, transition_timestamp, transition_timestamp),
            ).rowcount
        return RecoverySummary(interrupted=interrupted, expired=expired)

    def reset_session(
        self,
        *,
        environment: str,
        bot_id: str,
        scope_kind: str,
        scope_id: str,
        proposed_session_id: str,
        now: datetime,
    ) -> SessionResetState:
        scope_hash = hashlib.sha256(scope_id.encode("utf-8")).hexdigest()
        timestamp = _timestamp(now)
        with self._transaction() as connection:
            row = connection.execute(
                """
                SELECT session_id FROM dsh_gateway_sessions
                WHERE environment = ? AND bot_id = ? AND scope_kind = ?
                    AND scope_hash = ?
                """,
                (environment, bot_id, scope_kind, scope_hash),
            ).fetchone()
            if row is None:
                mapping_session_id = proposed_session_id
                connection.execute(
                    """
                    INSERT INTO dsh_gateway_sessions (
                        session_id, environment, bot_id, scope_kind, scope_hash,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        mapping_session_id,
                        environment,
                        bot_id,
                        scope_kind,
                        scope_hash,
                        timestamp,
                        timestamp,
                    ),
                )
                current_generation = 0
            else:
                mapping_session_id = str(row["session_id"])
                generation_row = connection.execute(
                    """
                    SELECT generation FROM dsh_gateway_session_generations
                    WHERE session_id = ?
                    """,
                    (mapping_session_id,),
                ).fetchone()
                current_generation = (
                    int(generation_row["generation"])
                    if generation_row is not None
                    else 0
                )
            generation = current_generation + 1
            connection.execute(
                """
                INSERT INTO dsh_gateway_session_generations (
                    session_id, generation, updated_at
                ) VALUES (?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    generation = excluded.generation,
                    updated_at = excluded.updated_at
                """,
                (mapping_session_id, generation, timestamp),
            )
            connection.execute(
                """
                UPDATE dsh_gateway_sessions SET updated_at = ?
                WHERE session_id = ?
                """,
                (timestamp, mapping_session_id),
            )
            # Explicit context decisions cannot outlive a reset of their scope.
            # Legacy requests retain their existing cancellation contract.
            connection.execute(
                """
                UPDATE dsh_gateway_requests
                SET status = 'cancelled', updated_at = MAX(updated_at, ?)
                WHERE session_id = ? AND execution_json IS NOT NULL
                    AND status IN ('queued', 'running')
                """,
                (timestamp, mapping_session_id),
            )
        return SessionResetState(
            generation=generation,
            session_id=_runtime_session_id(mapping_session_id, generation),
        )

    def _get_or_create_session(
        self,
        connection: sqlite3.Connection,
        request: SubmitRequest,
        *,
        environment: str,
        proposed_session_id: str,
        now: datetime,
    ) -> tuple[str, str]:
        scope_hash = hashlib.sha256(request.scope.scope_id.encode("utf-8")).hexdigest()
        row = connection.execute(
            """
            SELECT session_id FROM dsh_gateway_sessions
            WHERE environment = ? AND bot_id = ? AND scope_kind = ? AND scope_hash = ?
            """,
            (environment, request.bot_id, request.scope.kind, scope_hash),
        ).fetchone()
        if row is not None:
            connection.execute(
                """
                UPDATE dsh_gateway_sessions
                SET updated_at = CASE WHEN updated_at > ? THEN updated_at ELSE ? END
                WHERE session_id = ?
                """,
                (_timestamp(now), _timestamp(now), row["session_id"]),
            )
            mapping_session_id = str(row["session_id"])
            generation_row = connection.execute(
                """
                SELECT generation FROM dsh_gateway_session_generations
                WHERE session_id = ?
                """,
                (mapping_session_id,),
            ).fetchone()
            generation = (
                int(generation_row["generation"])
                if generation_row is not None
                else 0
            )
            if generation_row is None:
                connection.execute(
                    """
                    INSERT INTO dsh_gateway_session_generations (
                        session_id, generation, updated_at
                    ) VALUES (?, 0, ?)
                    """,
                    (mapping_session_id, _timestamp(now)),
                )
            return mapping_session_id, _runtime_session_id(
                mapping_session_id,
                generation,
            )
        connection.execute(
            """
            INSERT INTO dsh_gateway_sessions (
                session_id, environment, bot_id, scope_kind, scope_hash,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                proposed_session_id,
                environment,
                request.bot_id,
                request.scope.kind,
                scope_hash,
                _timestamp(now),
                _timestamp(now),
            ),
        )
        connection.execute(
            """
            INSERT INTO dsh_gateway_session_generations (
                session_id, generation, updated_at
            ) VALUES (?, 0, ?)
            """,
            (proposed_session_id, _timestamp(now)),
        )
        return proposed_session_id, proposed_session_id

    def _record_from_row(self, row: sqlite3.Row) -> StoredRequest:
        try:
            payload = json.loads(row["request_json"])
            request = (DecisionSubmitRequest.model_validate(payload)
                       if "decision_options" in payload else SubmitRequest.model_validate(payload))
            execution = (DecisionExecution.model_validate_json(row["execution_json"])
                         if row["execution_json"] is not None else None)
            decision = (DecisionOutcome.model_validate_json(row["decision_json"])
                        if row["decision_json"] is not None else None)
            if isinstance(request, DecisionSubmitRequest):
                if execution is None or execution.policy != request.decision_options.policy:
                    raise ValueError("missing or inconsistent execution snapshot")
            elif execution is not None or decision is not None:
                raise ValueError("legacy request cannot contain a decision")
            action = (
                ReplyAction.model_validate_json(row["action_json"])
                if row["action_json"] is not None
                else None
            )
            error = (
                ErrorDetail.model_validate_json(row["error_json"])
                if row["error_json"] is not None
                else None
            )
            record = StoredRequest(
                request_id=str(row["request_id"]),
                request=request,
                fingerprint=str(row["fingerprint"]),
                session_id=str(row["runtime_session_id"] or row["session_id"]),
                status=RequestStatus(row["status"]),
                created_at=datetime.fromisoformat(row["created_at"]),
                updated_at=datetime.fromisoformat(row["updated_at"]),
                action=action,
                error=error,
                execution=execution,
                decision=decision,
            )
            if isinstance(request, DecisionSubmitRequest):
                options = request.decision_options
                DecisionRequestView(
                    capability=options.capability, request_id=record.request_id,
                    status=record.status, created_at=record.created_at, updated_at=record.updated_at,
                    cycle=options.cycle, policy=options.policy, decision=decision, action=action, error=error,
                )
            return record
        except (KeyError, TypeError, ValueError) as error:
            raise GatewayStorageError("gateway database contains invalid request state") from error

    def _open(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            self.database_path,
            timeout=self.busy_timeout_seconds,
            isolation_level=None,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute(
            f"PRAGMA busy_timeout = {max(1, int(self.busy_timeout_seconds * 1000))}"
        )
        connection.execute("PRAGMA synchronous = NORMAL")
        return connection

    @contextmanager
    def _read_connection(self) -> Iterator[sqlite3.Connection]:
        self.initialize()
        connection: sqlite3.Connection | None = None
        try:
            connection = self._open()
            yield connection
        except GatewayStorageError:
            raise
        except sqlite3.Error as error:
            raise GatewayStorageError("failed to read gateway database") from error
        finally:
            if connection is not None:
                connection.close()

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        self.initialize()
        connection: sqlite3.Connection | None = None
        try:
            connection = self._open()
            connection.execute("BEGIN IMMEDIATE")
            yield connection
            connection.commit()
        except GatewayStorageError:
            if connection is not None:
                connection.rollback()
            raise
        except sqlite3.Error as error:
            if connection is not None:
                connection.rollback()
            raise GatewayStorageError("failed to update gateway database") from error
        except Exception:
            if connection is not None:
                connection.rollback()
            raise
        finally:
            if connection is not None:
                connection.close()
