import tempfile
import threading
import time
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from services.dsh_gateway.contracts import DeliveryReceipt, RequestStatus, SubmitRequest
from services.dsh_gateway.runner import RunnerResult
from services.dsh_gateway.runner import (
    RunnerFailedError,
    RunnerTimeoutError,
    RunnerUnavailableError,
)
from services.dsh_gateway.service import (
    DeliveryConflictError,
    GatewayService,
    IdempotencyConflictError,
    QueueCapacityError,
    session_id_for,
)
from services.dsh_gateway.settings import GatewaySettings


class FakeRunner:
    def __init__(self, *, response: str = "测试回复"):
        self.response = response
        self.started = False
        self.closed = False
        self.cancelled = False
        self.calls: list[tuple[str, str]] = []
        self.block = threading.Event()
        self.block.set()

    @property
    def ready(self) -> bool:
        return self.started and not self.closed

    def start(self) -> None:
        self.started = True
        self.closed = False

    def run(self, prompt: str, *, session_id: str) -> RunnerResult:
        self.calls.append((prompt, session_id))
        self.block.wait(timeout=2)
        return RunnerResult(text=self.response, finish_reason="completed")

    def cancel_current(self) -> None:
        self.cancelled = True
        self.closed = True
        self.block.set()

    def close(self) -> None:
        self.closed = True


class TimeoutRunner(FakeRunner):
    def run(self, prompt: str, *, session_id: str) -> RunnerResult:
        raise RunnerTimeoutError("secret backend timeout detail")


class RetryStartRunner(FakeRunner):
    def __init__(self):
        super().__init__()
        self.start_attempts = 0

    def start(self) -> None:
        self.start_attempts += 1
        if self.start_attempts == 1:
            raise RunnerUnavailableError("not ready")
        super().start()


class RecycledFailedRunner(FakeRunner):
    def __init__(self):
        super().__init__()
        self.start_attempts = 0

    def start(self) -> None:
        self.start_attempts += 1
        if self.start_attempts > 1:
            raise RunnerUnavailableError("replacement runtime is unavailable")
        super().start()

    def run(self, prompt: str, *, session_id: str) -> RunnerResult:
        self.closed = True
        raise RunnerFailedError("runtime was recycled")


class DshGatewayServiceTest(unittest.TestCase):
    def setUp(self):
        self.temp_directory = tempfile.TemporaryDirectory()
        root = Path(self.temp_directory.name)
        dsh_home = root / "dsh-home"
        dsh_home.mkdir()
        patch = root / "profile.patch.yml"
        patch.write_text("[]\n", encoding="utf-8")
        self.settings = GatewaySettings(
            auth_token="t" * 32,
            dsh_home=dsh_home,
            workspace_root=root / "workspace",
            database_path=root / "gateway.sqlite3",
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
            "bot_id": "nyar-test",
            "event_id": "event-001",
            "idempotency_key": "nyar-test:event-001",
            "scope": {"kind": "group", "scope_id": "group-001"},
            "sender": {"sender_id": "user-001", "display_name": "测试者"},
            "source_message_id": "message-001",
            "occurred_at": now - timedelta(seconds=1),
            "deadline_at": now + timedelta(minutes=2),
            "trigger": "group_at",
            "text": "你好",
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

    def test_worker_reuses_runner_and_returns_reply_for_original_message(self):
        runner = FakeRunner(response="安全回复")
        service = GatewayService(self.settings, runner)
        service.start()
        try:
            first = service.submit(self.make_request())
            second_request = self.make_request(
                event_id="event-002",
                idempotency_key="nyar-test:event-002",
                source_message_id="message-002",
            )
            second = service.submit(second_request)
            first_view = self.wait_for_status(service, first.request_id, RequestStatus.SUCCEEDED)
            second_view = self.wait_for_status(service, second.request_id, RequestStatus.SUCCEEDED)

            self.assertEqual(first_view.action.text, "安全回复")
            self.assertEqual(first_view.action.reply_to_message_id, "message-001")
            self.assertEqual(second_view.action.reply_to_message_id, "message-002")
            self.assertEqual(len(runner.calls), 2)
            self.assertEqual(runner.calls[0][1], runner.calls[1][1])
        finally:
            service.stop()

    def test_worker_retries_runner_initialization(self):
        runner = RetryStartRunner()
        service = GatewayService(self.settings, runner)
        service.start()
        try:
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline and not service.ready:
                time.sleep(0.01)
            self.assertTrue(service.ready)
            self.assertGreaterEqual(runner.start_attempts, 2)
        finally:
            service.stop()

    def test_runner_timeout_becomes_safe_failed_request(self):
        service = GatewayService(self.settings, TimeoutRunner())
        service.start()
        try:
            accepted = service.submit(self.make_request())
            failed = self.wait_for_status(service, accepted.request_id, RequestStatus.FAILED)
            self.assertEqual(failed.error.code, "timeout")
            self.assertTrue(failed.error.retryable)
            self.assertNotIn("secret backend", failed.error.message.lower())
        finally:
            service.stop()

    def test_readiness_reflects_runner_recycling_after_failure(self):
        runner = RecycledFailedRunner()
        service = GatewayService(self.settings, runner)
        service.start()
        try:
            accepted = service.submit(self.make_request())
            self.wait_for_status(service, accepted.request_id, RequestStatus.FAILED)
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline and runner.start_attempts < 2:
                time.sleep(0.01)
            self.assertFalse(service.ready)
            self.assertGreaterEqual(runner.start_attempts, 2)
        finally:
            service.stop()

    def test_cancelling_running_request_discards_late_result(self):
        runner = FakeRunner()
        runner.block.clear()
        service = GatewayService(self.settings, runner)
        service.start()
        try:
            accepted = service.submit(self.make_request())
            self.wait_for_status(service, accepted.request_id, RequestStatus.RUNNING)
            cancelled = service.cancel(accepted.request_id)
            self.assertEqual(cancelled.status, RequestStatus.CANCELLED)
            runner.block.set()
            time.sleep(0.05)
            self.assertEqual(service.get(accepted.request_id).status, RequestStatus.CANCELLED)
            self.assertTrue(runner.cancelled)
        finally:
            service.stop()

    def test_session_id_is_stable_per_scope_and_hides_raw_scope(self):
        request = self.make_request()
        same = session_id_for(request, "development")
        other = session_id_for(
            self.make_request(scope={"kind": "private", "scope_id": "user-001"}),
            "development",
        )

        self.assertEqual(same, session_id_for(request, "development"))
        self.assertNotEqual(same, other)
        self.assertNotIn("group-001", same)

    def test_restart_preserves_scope_ids_including_after_explicit_reset(self):
        from services.dsh_gateway.contracts import SessionResetRequest

        scopes = (
            {"kind": "private", "scope_id": "scope-a"},
            {"kind": "group", "scope_id": "scope-a"},
            {"kind": "group", "scope_id": "scope-b"},
        )
        ids = {}
        for epoch in range(2):
            runner = FakeRunner()
            service = GatewayService(self.settings, runner)
            service.start()
            try:
                if epoch == 0:
                    service.reset_session(SessionResetRequest(
                        bot_id="nyar-test", scope=scopes[0],
                    ))
                for index, scope in enumerate((*scopes, *reversed(scopes))):
                    event = f"epoch-{epoch}-event-{index}"
                    accepted = service.submit(self.make_request(
                        event_id=event, idempotency_key=event,
                        source_message_id=event, scope=scope,
                    ))
                    self.wait_for_status(service, accepted.request_id, RequestStatus.SUCCEEDED)
                    key = (scope["kind"], scope["scope_id"])
                    sid = runner.calls[-1][1]
                    if key in ids:
                        self.assertEqual(ids[key], sid)
                    ids[key] = sid
                self.assertEqual(len(set(ids.values())), 3)
            finally:
                service.stop()

    def test_same_idempotency_key_returns_original_request(self):
        runner = FakeRunner()
        service = GatewayService(self.settings, runner)
        request = self.make_request()
        first = service.submit(request)
        repeated = service.submit(request)

        self.assertEqual(first.request_id, repeated.request_id)

    def test_same_idempotency_key_ignores_retry_timestamps(self):
        service = GatewayService(self.settings, FakeRunner())
        request = self.make_request()
        first = service.submit(request)
        repeated = service.submit(
            request.model_copy(
                update={
                    "occurred_at": request.occurred_at + timedelta(seconds=1),
                    "deadline_at": request.deadline_at + timedelta(minutes=1),
                }
            )
        )

        self.assertEqual(first.request_id, repeated.request_id)

    def test_idempotency_key_rejects_changed_payload(self):
        service = GatewayService(self.settings, FakeRunner())
        service.submit(self.make_request())

        with self.assertRaises(IdempotencyConflictError):
            service.submit(self.make_request(text="不同内容"))

    def test_queue_capacity_is_enforced_before_record_creation(self):
        settings = replace(self.settings, queue_capacity=1)
        service = GatewayService(settings, FakeRunner())
        service.submit(self.make_request())

        with self.assertRaises(QueueCapacityError):
            service.submit(
                self.make_request(
                    event_id="event-002",
                    idempotency_key="nyar-test:event-002",
                )
            )

    def test_expired_request_is_recorded_without_runner_call(self):
        runner = FakeRunner()
        service = GatewayService(self.settings, runner)
        now = datetime.now(timezone.utc)
        accepted = service.submit(
            self.make_request(
                occurred_at=now - timedelta(minutes=2),
                deadline_at=now - timedelta(minutes=1),
            )
        )

        self.assertEqual(accepted.status, RequestStatus.EXPIRED)
        self.assertEqual(runner.calls, [])

    def test_delivery_receipt_is_idempotent_but_conflicts_are_rejected(self):
        service = GatewayService(self.settings, FakeRunner())
        service.start()
        try:
            accepted = service.submit(self.make_request())
            view = self.wait_for_status(service, accepted.request_id, RequestStatus.SUCCEEDED)
            receipt = DeliveryReceipt(
                action_id=view.action.action_id,
                status="sent",
                recorded_at=datetime.now(timezone.utc),
                platform_message_id="qq-reply-001",
            )
            self.assertEqual(service.record_delivery(view.action.action_id, receipt), receipt)
            self.assertEqual(service.record_delivery(view.action.action_id, receipt), receipt)
            retried = receipt.model_copy(
                update={"recorded_at": receipt.recorded_at + timedelta(seconds=1)}
            )
            self.assertEqual(
                service.record_delivery(view.action.action_id, retried),
                receipt,
            )

            changed = receipt.model_copy(update={"platform_message_id": "qq-reply-002"})
            with self.assertRaises(DeliveryConflictError):
                service.record_delivery(view.action.action_id, changed)
        finally:
            service.stop()
