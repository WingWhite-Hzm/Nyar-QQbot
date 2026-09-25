import sqlite3
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from services.dsh_gateway.contracts import DeliveryReceipt, RequestStatus, SubmitRequest
from services.dsh_gateway.runner import RunnerResult
from services.dsh_gateway.service import (
    GatewayService,
    IdempotencyConflictError,
    request_fingerprint,
    session_id_for,
)
from services.dsh_gateway.settings import GatewaySettings
from services.dsh_gateway.storage import (
    DATABASE_SCHEMA_VERSION,
    GatewayStorageError,
    SqliteGatewayStore,
)


class PersistentFakeRunner:
    def __init__(self, response: str = "持久化回复"):
        self.response = response
        self.started = False
        self.calls: list[tuple[str, str]] = []

    @property
    def ready(self) -> bool:
        return self.started

    def start(self) -> None:
        self.started = True

    def run(self, prompt: str, *, session_id: str) -> RunnerResult:
        self.calls.append((prompt, session_id))
        return RunnerResult(text=self.response, finish_reason="completed")

    def cancel_current(self) -> None:
        self.started = False

    def close(self) -> None:
        self.started = False


class DshGatewayStorageTest(unittest.TestCase):
    def setUp(self):
        self.temp_directory = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_directory.name)
        dsh_home = self.root / "dsh-home"
        dsh_home.mkdir()
        patch = self.root / "profile.patch.yml"
        patch.write_text("[]\n", encoding="utf-8")
        self.settings = GatewaySettings(
            auth_token="s" * 32,
            dsh_home=dsh_home,
            workspace_root=self.root / "workspace",
            database_path=self.root / "gateway.sqlite3",
            profile_patch=patch,
            provider="test-provider",
            model="test-model",
            credential_env="TEST_API_KEY",
            credential_value="local",
            runner_retry_seconds=0.01,
        )

    def tearDown(self):
        self.temp_directory.cleanup()

    @staticmethod
    def make_request(**updates) -> SubmitRequest:
        now = datetime.now(timezone.utc)
        payload = {
            "bot_id": "nyar-persist",
            "event_id": "event-persist-001",
            "idempotency_key": "nyar-persist:event-persist-001",
            "scope": {"kind": "group", "scope_id": "private-group-raw-id"},
            "sender": {"sender_id": "user-001", "display_name": "测试者"},
            "source_message_id": "message-persist-001",
            "occurred_at": now - timedelta(seconds=1),
            "deadline_at": now + timedelta(minutes=2),
            "trigger": "group_at",
            "text": "请验证持久化",
        }
        payload.update(updates)
        return SubmitRequest.model_validate(payload)

    @staticmethod
    def wait_for_status(
        service: GatewayService,
        request_id: str,
        expected: RequestStatus,
    ):
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            view = service.get(request_id)
            if view.status == expected:
                return view
            time.sleep(0.01)
        raise AssertionError(f"request did not reach {expected}")

    def test_queued_request_and_idempotency_survive_restart(self):
        request = self.make_request()
        first_service = GatewayService(self.settings, PersistentFakeRunner())
        accepted = first_service.submit(request)

        runner = PersistentFakeRunner()
        restarted = GatewayService(self.settings, runner)
        repeated = restarted.submit(request)
        self.assertEqual(repeated.request_id, accepted.request_id)
        restarted.start()
        try:
            completed = self.wait_for_status(
                restarted,
                accepted.request_id,
                RequestStatus.SUCCEEDED,
            )
            self.assertEqual(completed.action.text, "持久化回复")
            self.assertEqual(len(runner.calls), 1)
        finally:
            restarted.stop()

    def test_legacy_fingerprint_accepts_same_payload_with_new_timestamps(self):
        store = SqliteGatewayStore(self.settings.database_path)
        request = self.make_request()
        now = datetime.now(timezone.utc)
        created = store.create_request(
            request,
            fingerprint="legacy-fingerprint-with-deadline",
            proposed_session_id=session_id_for(request, self.settings.environment),
            environment=self.settings.environment,
            queue_capacity=self.settings.queue_capacity,
            now=now,
        )
        retried_request = request.model_copy(
            update={
                "occurred_at": request.occurred_at + timedelta(seconds=1),
                "deadline_at": request.deadline_at + timedelta(minutes=1),
            }
        )

        repeated = store.create_request(
            retried_request,
            fingerprint=request_fingerprint(retried_request),
            proposed_session_id=session_id_for(
                retried_request,
                self.settings.environment,
            ),
            environment=self.settings.environment,
            queue_capacity=self.settings.queue_capacity,
            now=now + timedelta(seconds=1),
        )

        self.assertEqual(repeated.request_id, created.request_id)
        self.assertEqual(repeated.request.deadline_at, request.deadline_at)

    def test_idempotency_conflict_survives_restart(self):
        first = GatewayService(self.settings, PersistentFakeRunner())
        first.submit(self.make_request())

        restarted = GatewayService(self.settings, PersistentFakeRunner())
        with self.assertRaises(IdempotencyConflictError):
            restarted.submit(self.make_request(text="修改后的内容"))

    def test_running_request_is_failed_not_replayed_after_restart(self):
        request = self.make_request()
        store = SqliteGatewayStore(self.settings.database_path)
        now = datetime.now(timezone.utc)
        created = store.create_request(
            request,
            fingerprint=request_fingerprint(request),
            proposed_session_id=session_id_for(request, self.settings.environment),
            environment=self.settings.environment,
            queue_capacity=self.settings.queue_capacity,
            now=now,
        )
        claimed = store.claim_next(now=now + timedelta(milliseconds=1))
        self.assertEqual(claimed.status, RequestStatus.RUNNING)

        runner = PersistentFakeRunner()
        restarted = GatewayService(self.settings, runner)
        restarted.start()
        try:
            recovered = restarted.get(created.request_id)
            self.assertEqual(recovered.status, RequestStatus.FAILED)
            self.assertEqual(recovered.error.code, "gateway_restarted")
            self.assertTrue(recovered.error.retryable)
            self.assertEqual(runner.calls, [])
        finally:
            restarted.stop()

    def test_completed_action_and_delivery_receipt_survive_restart(self):
        first = GatewayService(self.settings, PersistentFakeRunner())
        first.start()
        try:
            accepted = first.submit(self.make_request())
            completed = self.wait_for_status(first, accepted.request_id, RequestStatus.SUCCEEDED)
        finally:
            first.stop()

        second = GatewayService(self.settings, PersistentFakeRunner())
        restored = second.get(accepted.request_id)
        self.assertEqual(restored.action, completed.action)
        receipt = DeliveryReceipt(
            action_id=restored.action.action_id,
            status="sent",
            recorded_at=datetime.now(timezone.utc),
            platform_message_id="qq-persisted-reply",
        )
        self.assertEqual(second.record_delivery(receipt.action_id, receipt), receipt)

        third = GatewayService(self.settings, PersistentFakeRunner())
        self.assertEqual(third.record_delivery(receipt.action_id, receipt), receipt)

    def test_session_mapping_is_reused_without_raw_scope_in_session_table(self):
        store = SqliteGatewayStore(self.settings.database_path)
        now = datetime.now(timezone.utc)
        first_request = self.make_request()
        second_request = self.make_request(
            event_id="event-persist-002",
            idempotency_key="nyar-persist:event-persist-002",
            source_message_id="message-persist-002",
        )
        first = store.create_request(
            first_request,
            fingerprint=request_fingerprint(first_request),
            proposed_session_id=session_id_for(first_request, self.settings.environment),
            environment=self.settings.environment,
            queue_capacity=2,
            now=now,
        )
        second = store.create_request(
            second_request,
            fingerprint=request_fingerprint(second_request),
            proposed_session_id=session_id_for(second_request, self.settings.environment),
            environment=self.settings.environment,
            queue_capacity=2,
            now=now + timedelta(milliseconds=1),
        )
        self.assertEqual(first.session_id, second.session_id)

        connection = sqlite3.connect(self.settings.database_path)
        try:
            row = connection.execute(
                "SELECT session_id, scope_hash FROM dsh_gateway_sessions"
            ).fetchone()
        finally:
            connection.close()
        self.assertNotIn("private-group-raw-id", row[0])
        self.assertNotEqual(row[1], "private-group-raw-id")
        self.assertEqual(len(row[1]), 64)

    def test_session_reset_rotates_runtime_session_and_survives_restart(self):
        store = SqliteGatewayStore(self.settings.database_path)
        now = datetime.now(timezone.utc)
        first_request = self.make_request()
        first = store.create_request(
            first_request,
            fingerprint=request_fingerprint(first_request),
            proposed_session_id=session_id_for(first_request, self.settings.environment),
            environment=self.settings.environment,
            queue_capacity=3,
            now=now,
        )

        reset = store.reset_session(
            environment=self.settings.environment,
            bot_id=first_request.bot_id,
            scope_kind=first_request.scope.kind,
            scope_id=first_request.scope.scope_id,
            proposed_session_id=session_id_for(
                first_request,
                self.settings.environment,
            ),
            now=now + timedelta(seconds=1),
        )
        second_request = self.make_request(
            event_id="event-persist-002",
            idempotency_key="nyar-persist:event-persist-002",
            source_message_id="message-persist-002",
        )
        reopened = SqliteGatewayStore(self.settings.database_path)
        second = reopened.create_request(
            second_request,
            fingerprint=request_fingerprint(second_request),
            proposed_session_id=session_id_for(second_request, self.settings.environment),
            environment=self.settings.environment,
            queue_capacity=3,
            now=now + timedelta(seconds=2),
        )

        self.assertEqual(reset.generation, 1)
        self.assertEqual(second.session_id, reset.session_id)
        self.assertNotEqual(first.session_id, second.session_id)
        self.assertNotIn(first_request.scope.scope_id, second.session_id)

    def test_durable_queue_claims_requests_in_insertion_order(self):
        store = SqliteGatewayStore(self.settings.database_path)
        now = datetime.now(timezone.utc)
        first_request = self.make_request()
        second_request = self.make_request(
            event_id="event-persist-002",
            idempotency_key="nyar-persist:event-persist-002",
            source_message_id="message-persist-002",
        )
        first = store.create_request(
            first_request,
            fingerprint=request_fingerprint(first_request),
            proposed_session_id=session_id_for(first_request, self.settings.environment),
            environment=self.settings.environment,
            queue_capacity=2,
            now=now,
        )
        store.create_request(
            second_request,
            fingerprint=request_fingerprint(second_request),
            proposed_session_id=session_id_for(second_request, self.settings.environment),
            environment=self.settings.environment,
            queue_capacity=2,
            now=now - timedelta(seconds=1),
        )

        claimed = store.claim_next(now=now + timedelta(milliseconds=1))

        self.assertEqual(claimed.request_id, first.request_id)

    def test_schema_version_is_recorded_and_newer_schema_is_rejected(self):
        store = SqliteGatewayStore(self.settings.database_path)
        store.initialize()
        connection = sqlite3.connect(self.settings.database_path)
        try:
            version = connection.execute("PRAGMA user_version").fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(version, DATABASE_SCHEMA_VERSION)

        newer_path = self.root / "newer.sqlite3"
        connection = sqlite3.connect(newer_path)
        try:
            connection.execute(f"PRAGMA user_version = {DATABASE_SCHEMA_VERSION + 1}")
        finally:
            connection.close()
        with self.assertRaises(GatewayStorageError):
            SqliteGatewayStore(newer_path).initialize()

    def test_version_one_database_migrates_existing_runtime_sessions(self):
        legacy_path = self.root / "legacy.sqlite3"
        connection = sqlite3.connect(legacy_path)
        try:
            connection.executescript(
                """
                CREATE TABLE dsh_gateway_sessions (
                    session_id TEXT PRIMARY KEY,
                    environment TEXT NOT NULL,
                    bot_id TEXT NOT NULL,
                    scope_kind TEXT NOT NULL,
                    scope_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE (environment, bot_id, scope_kind, scope_hash)
                );
                CREATE TABLE dsh_gateway_requests (
                    request_id TEXT PRIMARY KEY,
                    bot_id TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    fingerprint TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    request_json TEXT NOT NULL,
                    deadline_at TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    action_id TEXT UNIQUE,
                    action_json TEXT,
                    error_json TEXT,
                    UNIQUE (bot_id, idempotency_key),
                    FOREIGN KEY (session_id) REFERENCES dsh_gateway_sessions(session_id)
                );
                CREATE TABLE dsh_gateway_deliveries (
                    action_id TEXT PRIMARY KEY,
                    request_id TEXT NOT NULL UNIQUE,
                    receipt_json TEXT NOT NULL,
                    recorded_at TEXT NOT NULL,
                    FOREIGN KEY (request_id) REFERENCES dsh_gateway_requests(request_id)
                );
                PRAGMA user_version = 1;
                """
            )
            now = datetime.now(timezone.utc)
            request = self.make_request()
            session_id = session_id_for(request, self.settings.environment)
            connection.execute(
                "INSERT INTO dsh_gateway_sessions VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    session_id,
                    self.settings.environment,
                    request.bot_id,
                    request.scope.kind,
                    "a" * 64,
                    now.isoformat(),
                    now.isoformat(),
                ),
            )
            connection.execute(
                """
                INSERT INTO dsh_gateway_requests VALUES (
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, NULL
                )
                """,
                (
                    "req_legacy",
                    request.bot_id,
                    request.idempotency_key,
                    request_fingerprint(request),
                    session_id,
                    request.model_dump_json(),
                    request.deadline_at.isoformat(),
                    "queued",
                    now.isoformat(),
                    now.isoformat(),
                ),
            )
            connection.commit()
        finally:
            connection.close()

        store = SqliteGatewayStore(legacy_path)
        store.initialize()

        self.assertEqual(store.get_request("req_legacy").session_id, session_id)
        connection = sqlite3.connect(legacy_path)
        try:
            columns = {
                row[1]
                for row in connection.execute(
                    "PRAGMA table_info(dsh_gateway_requests)"
                )
            }
            generation = connection.execute(
                "SELECT generation FROM dsh_gateway_session_generations"
            ).fetchone()[0]
            version = connection.execute("PRAGMA user_version").fetchone()[0]
        finally:
            connection.close()
        self.assertIn("runtime_session_id", columns)
        self.assertEqual(generation, 0)
        self.assertEqual(version, DATABASE_SCHEMA_VERSION)
