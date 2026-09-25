import tempfile
import time
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock

from fastapi.testclient import TestClient

from services.dsh_gateway.api import create_app
from services.dsh_gateway.runner import RunnerResult
from services.dsh_gateway.settings import GatewaySettings


class ApiFakeRunner:
    def __init__(self):
        self.started = False
        self.closed = False
        self.calls: list[str] = []

    @property
    def ready(self) -> bool:
        return self.started and not self.closed

    def start(self) -> None:
        self.started = True
        self.closed = False

    def run(self, prompt: str, *, session_id: str) -> RunnerResult:
        self.calls.append(session_id)
        return RunnerResult(text="API 测试回复", finish_reason="completed")

    def cancel_current(self) -> None:
        self.closed = True

    def close(self) -> None:
        self.closed = True


class DshGatewayApiTest(unittest.TestCase):
    def setUp(self):
        self.temp_directory = tempfile.TemporaryDirectory()
        root = Path(self.temp_directory.name)
        dsh_home = root / "dsh-home"
        dsh_home.mkdir()
        patch = root / "profile.patch.yml"
        patch.write_text("[]\n", encoding="utf-8")
        self.token = "api-test-token-" + "x" * 32
        self.settings = GatewaySettings(
            auth_token=self.token,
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

    def headers(self):
        return {"Authorization": f"Bearer {self.token}"}

    @staticmethod
    def payload():
        now = datetime.now(timezone.utc)
        return {
            "bot_id": "nyar-test",
            "event_id": "event-api-001",
            "idempotency_key": "nyar-test:event-api-001",
            "scope": {"kind": "private", "scope_id": "user-001"},
            "sender": {"sender_id": "user-001", "display_name": "测试者"},
            "source_message_id": "message-api-001",
            "occurred_at": (now - timedelta(seconds=1)).isoformat(),
            "deadline_at": (now + timedelta(minutes=2)).isoformat(),
            "trigger": "private_message",
            "text": "你好",
        }

    @staticmethod
    def wait_ready(client: TestClient):
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            response = client.get("/health/ready")
            if response.status_code == 200:
                return
            time.sleep(0.01)
        raise AssertionError("gateway did not become ready")

    @staticmethod
    def wait_succeeded(client: TestClient, request_id: str, headers: dict[str, str]):
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            response = client.get(f"/v1/requests/{request_id}", headers=headers)
            if response.json().get("status") == "succeeded":
                return response.json()
            time.sleep(0.01)
        raise AssertionError("gateway request did not succeed")

    def test_health_endpoints_do_not_expose_configuration(self):
        with TestClient(create_app(self.settings, runner=ApiFakeRunner())) as client:
            self.assertEqual(client.get("/health/live").json(), {"status": "ok"})
            self.wait_ready(client)
            self.assertEqual(client.get("/health/ready").json(), {"status": "ready"})

    def test_ready_endpoint_exposes_only_supervisor_instance_identity(self):
        settings = replace(self.settings, instance_id="nyar-supervisor-test")
        with TestClient(create_app(settings, runner=ApiFakeRunner())) as client:
            self.wait_ready(client)
            self.assertEqual(
                client.get("/health/ready").json(),
                {"status": "ready", "instance_id": "nyar-supervisor-test"},
            )

    def test_protected_endpoint_requires_constant_shape_bearer_auth(self):
        with TestClient(create_app(self.settings, runner=ApiFakeRunner())) as client:
            self.wait_ready(client)
            missing = client.post("/v1/requests", json=self.payload())
            invalid = client.post(
                "/v1/requests",
                json=self.payload(),
                headers={"Authorization": "Bearer wrong"},
            )

            self.assertEqual(missing.status_code, 401)
            self.assertEqual(invalid.status_code, 401)
            self.assertEqual(missing.json()["code"], "unauthorized")
            self.assertEqual(invalid.json()["code"], "unauthorized")

    def test_submit_query_and_delivery_receipt_flow(self):
        with TestClient(create_app(self.settings, runner=ApiFakeRunner())) as client:
            self.wait_ready(client)
            accepted = client.post(
                "/v1/requests",
                json=self.payload(),
                headers=self.headers(),
            )
            self.assertEqual(accepted.status_code, 202)
            request_id = accepted.json()["request_id"]
            completed = self.wait_succeeded(client, request_id, self.headers())

            self.assertEqual(completed["action"]["reply_to_message_id"], "message-api-001")
            action_id = completed["action"]["action_id"]
            receipt = {
                "action_id": action_id,
                "status": "sent",
                "recorded_at": datetime.now(timezone.utc).isoformat(),
                "platform_message_id": "qq-reply-api-001",
                "error_code": None,
                "error_message": None,
            }
            recorded = client.post(
                f"/v1/deliveries/{action_id}/receipt",
                json=receipt,
                headers=self.headers(),
            )
            self.assertEqual(recorded.status_code, 200)
            self.assertEqual(recorded.json()["status"], "sent")

    def test_idempotency_conflict_returns_safe_error(self):
        with TestClient(create_app(self.settings, runner=ApiFakeRunner())) as client:
            self.wait_ready(client)
            first = client.post("/v1/requests", json=self.payload(), headers=self.headers())
            changed = self.payload()
            changed["text"] = "不同内容"
            conflict = client.post("/v1/requests", json=changed, headers=self.headers())

            self.assertEqual(first.status_code, 202)
            self.assertEqual(conflict.status_code, 409)
            self.assertEqual(conflict.json()["code"], "idempotency_conflict")

    def test_reset_rotates_only_the_requested_scope_session(self):
        runner = ApiFakeRunner()
        with TestClient(create_app(self.settings, runner=runner)) as client:
            self.wait_ready(client)
            first_payload = self.payload()
            first = client.post(
                "/v1/requests",
                json=first_payload,
                headers=self.headers(),
            )
            self.wait_succeeded(client, first.json()["request_id"], self.headers())

            reset = client.post(
                "/v1/sessions/reset",
                json={
                    "bot_id": first_payload["bot_id"],
                    "scope": first_payload["scope"],
                },
                headers=self.headers(),
            )

            second_payload = self.payload()
            second_payload.update(
                {
                    "event_id": "event-api-002",
                    "idempotency_key": "nyar-test:event-api-002",
                    "source_message_id": "message-api-002",
                }
            )
            second = client.post(
                "/v1/requests",
                json=second_payload,
                headers=self.headers(),
            )
            self.wait_succeeded(client, second.json()["request_id"], self.headers())

        self.assertEqual(reset.status_code, 200)
        self.assertEqual(reset.json()["generation"], 1)
        self.assertEqual(len(runner.calls), 2)
        self.assertNotEqual(runner.calls[0], runner.calls[1])

    def test_validation_error_does_not_echo_message_content(self):
        with TestClient(create_app(self.settings, runner=ApiFakeRunner())) as client:
            self.wait_ready(client)
            payload = self.payload()
            payload["text"] = "sensitive-message"
            payload["unexpected"] = "must-not-be-echoed"
            response = client.post("/v1/requests", json=payload, headers=self.headers())

            self.assertEqual(response.status_code, 422)
            self.assertEqual(response.json()["code"], "invalid_request")
            self.assertNotIn("sensitive-message", response.text)
            self.assertNotIn("must-not-be-echoed", response.text)

    def test_unhandled_error_returns_safe_response_and_redacted_log(self):
        app = create_app(self.settings, runner=ApiFakeRunner())
        with TestClient(app) as client:
            self.wait_ready(client)
            app.state.gateway_service.submit = Mock(
                side_effect=RuntimeError("sensitive-internal-exception")
            )
            with self.assertLogs("services.dsh_gateway.api", level="ERROR") as logs:
                response = client.post(
                    "/v1/requests",
                    json=self.payload(),
                    headers=self.headers(),
                )

        output = "\n".join(logs.output)
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json()["code"], "internal_error")
        self.assertNotIn("sensitive-internal-exception", response.text)
        self.assertNotIn("sensitive-internal-exception", output)
        self.assertIn("event=dsh_http_unhandled", output)

    def test_openapi_contains_all_phase_one_routes(self):
        app = create_app(self.settings, runner=ApiFakeRunner())
        paths = app.openapi()["paths"]

        self.assertIn("/health/live", paths)
        self.assertIn("/health/ready", paths)
        self.assertIn("/v1/requests", paths)
        self.assertIn("/v1/requests/{request_id}", paths)
        self.assertIn("/v1/requests/{request_id}/cancel", paths)
        self.assertIn("/v1/sessions/reset", paths)
        self.assertIn("/v1/deliveries/{action_id}/receipt", paths)
