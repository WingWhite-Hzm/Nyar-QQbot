import tempfile
import time
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock

from services.dsh_gateway.contracts import DeliveryReceipt, RequestStatus, SubmitRequest
from services.dsh_gateway.runner import (
    RunnerEmptyResponseError,
    RunnerFailedError,
    RunnerResult,
    RunnerTimeoutError,
    RunnerUnavailableError,
)
from services.dsh_gateway.service import GatewayService
from services.dsh_gateway.settings import GatewaySettings
from services.dsh_gateway.storage import GatewayStorageError


SECRET_MARKERS = (
    "SENSITIVE_MESSAGE_BODY",
    "SENSITIVE_SCOPE_ID",
    "SENSITIVE_SENDER_ID",
    "SENSITIVE_DISPLAY_NAME",
    "SENSITIVE_EVENT_ID",
    "SENSITIVE_SOURCE_MESSAGE_ID",
    "SENSITIVE_EXCEPTION_DETAIL",
    "SENSITIVE_DELIVERY_DETAIL",
    "SENSITIVE_PLATFORM_MESSAGE_ID",
    "SENSITIVE_GATEWAY_TOKEN",
    "SENSITIVE_PROVIDER_CREDENTIAL",
    "SENSITIVE_SYSTEM_PROMPT",
)


class DiagnosticRunner:
    def __init__(self, *, error: Exception | None = None, response: str = "安全回复"):
        self.error = error
        self.response = response
        self.started = False
        self.cancelled = False

    @property
    def ready(self) -> bool:
        return self.started

    def start(self) -> None:
        self.started = True

    def run(self, prompt: str, *, session_id: str) -> RunnerResult:
        if self.error is not None:
            raise self.error
        return RunnerResult(text=self.response, finish_reason="completed")

    def cancel_current(self) -> None:
        self.cancelled = True
        self.started = False

    def close(self) -> None:
        self.started = False


class DshGatewayDiagnosticsTest(unittest.TestCase):
    def setUp(self):
        self.temp_directory = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_directory.name)
        dsh_home = self.root / "dsh-home"
        dsh_home.mkdir()
        profile_patch = self.root / "profile.patch.yml"
        profile_patch.write_text("[]\n", encoding="utf-8")
        self.settings = GatewaySettings(
            auth_token="SENSITIVE_GATEWAY_TOKEN" + "x" * 32,
            dsh_home=dsh_home,
            workspace_root=self.root / "workspace",
            database_path=self.root / "gateway.sqlite3",
            profile_patch=profile_patch,
            provider="test-provider",
            model="test-model",
            credential_env="TEST_API_KEY",
            credential_value="SENSITIVE_PROVIDER_CREDENTIAL",
            system_prompt="SENSITIVE_SYSTEM_PROMPT",
            environment="diagnostic-test",
            debug=True,
            runner_retry_seconds=0.01,
        )

    def tearDown(self):
        self.temp_directory.cleanup()

    @staticmethod
    def make_request(*, suffix: str = "001") -> SubmitRequest:
        now = datetime.now(timezone.utc)
        return SubmitRequest.model_validate(
            {
                "bot_id": "nyar-diagnostic",
                "event_id": f"SENSITIVE_EVENT_ID-{suffix}",
                "idempotency_key": f"nyar-diagnostic:{suffix}",
                "scope": {"kind": "group", "scope_id": "SENSITIVE_SCOPE_ID"},
                "sender": {
                    "sender_id": "SENSITIVE_SENDER_ID",
                    "display_name": "SENSITIVE_DISPLAY_NAME",
                },
                "source_message_id": f"SENSITIVE_SOURCE_MESSAGE_ID-{suffix}",
                "occurred_at": now - timedelta(seconds=1),
                "deadline_at": now + timedelta(minutes=2),
                "trigger": "group_at",
                "text": "SENSITIVE_MESSAGE_BODY",
            }
        )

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

    def assert_logs_are_redacted(self, output: str) -> None:
        for marker in SECRET_MARKERS:
            self.assertNotIn(marker, output)
        self.assertNotIn(str(self.root), output)

    def test_failure_matrix_maps_errors_and_logs_only_safe_metadata(self):
        cases = (
            (RunnerTimeoutError, "timeout", True, False),
            (RunnerUnavailableError, "dsh_unavailable", True, False),
            (RunnerEmptyResponseError, "empty_response", False, False),
            (RunnerFailedError, "dsh_failed", False, False),
            (RuntimeError, "internal_error", False, True),
        )
        for index, (error_type, error_code, retryable, cancelled) in enumerate(cases):
            with self.subTest(error_code=error_code):
                settings = replace(
                    self.settings,
                    database_path=self.root / f"gateway-{index}.sqlite3",
                )
                runner = DiagnosticRunner(
                    error=error_type("SENSITIVE_EXCEPTION_DETAIL")
                )
                service = GatewayService(settings, runner)
                with self.assertLogs("services.dsh_gateway.service", level="DEBUG") as logs:
                    service.start()
                    try:
                        accepted = service.submit(
                            self.make_request(suffix=f"failure-{index}")
                        )
                        failed = self.wait_for_status(
                            service,
                            accepted.request_id,
                            RequestStatus.FAILED,
                        )
                        cancelled_before_stop = runner.cancelled
                    finally:
                        service.stop()

                output = "\n".join(logs.output)
                self.assertEqual(failed.error.code, error_code)
                self.assertEqual(failed.error.retryable, retryable)
                self.assertEqual(cancelled_before_stop, cancelled)
                self.assertIn("event=dsh_request_accepted", output)
                self.assertIn("event=dsh_request_debug", output)
                self.assertIn("event=dsh_request_started", output)
                self.assertIn("event=dsh_request_finished", output)
                self.assertIn(f"error_code={error_code}", output)
                self.assertIn("duration_ms=", output)
                self.assert_logs_are_redacted(output)

    def test_success_and_delivery_logs_exclude_reply_and_receipt_details(self):
        runner = DiagnosticRunner(response="SENSITIVE_MESSAGE_BODY generated reply")
        service = GatewayService(self.settings, runner)
        with self.assertLogs("services.dsh_gateway.service", level="DEBUG") as logs:
            service.start()
            try:
                accepted = service.submit(self.make_request(suffix="success"))
                succeeded = self.wait_for_status(
                    service,
                    accepted.request_id,
                    RequestStatus.SUCCEEDED,
                )
                receipt = DeliveryReceipt(
                    action_id=succeeded.action.action_id,
                    status="uncertain",
                    recorded_at=datetime.now(timezone.utc),
                    platform_message_id="SENSITIVE_PLATFORM_MESSAGE_ID",
                    error_code="qq_NetworkError",
                    error_message="SENSITIVE_DELIVERY_DETAIL",
                )
                service.record_delivery(receipt.action_id, receipt)
            finally:
                service.stop()

        output = "\n".join(logs.output)
        self.assertIn("status=succeeded", output)
        self.assertIn("event=dsh_delivery_recorded", output)
        self.assertIn("error_code=qq_NetworkError", output)
        self.assert_logs_are_redacted(output)

    def test_storage_start_failure_hides_underlying_path_and_exception(self):
        store = Mock()
        store.initialize.side_effect = OSError(
            f"SENSITIVE_EXCEPTION_DETAIL at {self.root}"
        )
        service = GatewayService(self.settings, DiagnosticRunner(), store=store)

        with (
            self.assertLogs("services.dsh_gateway.service", level="ERROR") as logs,
            self.assertRaisesRegex(
                GatewayStorageError,
                "gateway storage initialization failed",
            ),
        ):
            service.start()

        output = "\n".join(logs.output)
        self.assertIn("event=dsh_gateway_start_failed", output)
        self.assert_logs_are_redacted(output)

    def test_debug_false_keeps_lifecycle_logs_but_omits_extra_metadata(self):
        settings = replace(
            self.settings,
            debug=False,
            database_path=self.root / "gateway-no-debug.sqlite3",
        )
        service = GatewayService(settings, DiagnosticRunner())
        with self.assertLogs("services.dsh_gateway.service", level="INFO") as logs:
            service.start()
            try:
                accepted = service.submit(self.make_request(suffix="no-debug"))
                self.wait_for_status(
                    service,
                    accepted.request_id,
                    RequestStatus.SUCCEEDED,
                )
            finally:
                service.stop()

        output = "\n".join(logs.output)
        self.assertIn("event=dsh_request_accepted", output)
        self.assertIn("event=dsh_request_finished", output)
        self.assertNotIn("event=dsh_request_debug", output)
        self.assertNotIn("text_chars=", output)
        self.assert_logs_are_redacted(output)


if __name__ == "__main__":
    unittest.main()
