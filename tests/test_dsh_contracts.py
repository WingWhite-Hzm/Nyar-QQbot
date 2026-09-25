import importlib.util
import json
import unittest
from datetime import datetime, timezone
from pathlib import Path


PYDANTIC_AVAILABLE = importlib.util.find_spec("pydantic") is not None

if PYDANTIC_AVAILABLE:
    from pydantic import ValidationError

    from services.dsh_gateway.contracts import (
        DeliveryReceipt,
        RequestStatus,
        RequestView,
        SessionResetRequest,
        SubmitRequest,
    )


FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "dsh_gateway"


@unittest.skipUnless(PYDANTIC_AVAILABLE, "DSH gateway contracts require requirements-dsh.txt")
class DshGatewayContractTest(unittest.TestCase):
    def load_fixture(self, name: str) -> dict:
        return json.loads((FIXTURE_ROOT / name).read_text(encoding="utf-8"))

    def test_submit_request_fixture_is_strict_and_normalizes_timestamps(self):
        request = SubmitRequest.model_validate(self.load_fixture("submit_request.json"))

        self.assertEqual(request.scope.kind, "group")
        self.assertEqual(request.trigger, "group_at")
        self.assertEqual(request.occurred_at.tzinfo, timezone.utc)
        self.assertEqual(request.deadline_at.tzinfo, timezone.utc)

    def test_submit_request_rejects_unknown_fields(self):
        payload = self.load_fixture("submit_request.json")
        payload["target_group_id"] = "model-selected-target"

        with self.assertRaises(ValidationError):
            SubmitRequest.model_validate(payload)

    def test_submit_request_requires_deadline_after_message(self):
        payload = self.load_fixture("submit_request.json")
        payload["deadline_at"] = payload["occurred_at"]

        with self.assertRaises(ValidationError):
            SubmitRequest.model_validate(payload)

    def test_succeeded_request_requires_reply_action(self):
        payload = self.load_fixture("request_succeeded.json")
        request = RequestView.model_validate(payload)

        self.assertEqual(request.status, RequestStatus.SUCCEEDED)
        self.assertEqual(request.action.reply_to_message_id, "qq-message-001")

        del payload["action"]
        with self.assertRaises(ValidationError):
            RequestView.model_validate(payload)

    def test_non_terminal_request_cannot_smuggle_reply_action(self):
        payload = self.load_fixture("request_succeeded.json")
        payload["status"] = "running"

        with self.assertRaises(ValidationError):
            RequestView.model_validate(payload)

    def test_failed_request_requires_safe_error_object(self):
        payload = {
            "request_id": "request-002",
            "status": "failed",
            "created_at": datetime(2026, 9, 19, tzinfo=timezone.utc),
            "updated_at": datetime(2026, 9, 19, 0, 0, 1, tzinfo=timezone.utc),
            "error": {
                "code": "dsh_unavailable",
                "message": "AI service is unavailable",
                "retryable": True,
            },
        }

        request = RequestView.model_validate(payload)
        self.assertTrue(request.error.retryable)

    def test_delivery_receipt_fixture_forbids_error_on_success(self):
        payload = self.load_fixture("delivery_receipt.json")
        receipt = DeliveryReceipt.model_validate(payload)
        self.assertEqual(receipt.status, "sent")

        payload["error_code"] = "transport_error"
        with self.assertRaises(ValidationError):
            DeliveryReceipt.model_validate(payload)

    def test_failed_delivery_requires_error_code(self):
        payload = self.load_fixture("delivery_receipt.json")
        payload["status"] = "failed"
        payload["platform_message_id"] = None

        with self.assertRaises(ValidationError):
            DeliveryReceipt.model_validate(payload)

    def test_delivery_error_code_rejects_log_injection_characters(self):
        payload = self.load_fixture("delivery_receipt.json")
        payload.update(
            {
                "status": "uncertain",
                "platform_message_id": None,
                "error_code": "network_error\nforged_log_entry",
                "error_message": "safe detail",
            }
        )

        with self.assertRaises(ValidationError):
            DeliveryReceipt.model_validate(payload)

    def test_session_reset_contract_is_scope_bound_and_strict(self):
        payload = {
            "bot_id": "nyar-test",
            "scope": {"kind": "group", "scope_id": "group-001"},
        }

        request = SessionResetRequest.model_validate(payload)
        self.assertEqual(request.scope.kind, "group")

        payload["all_scopes"] = True
        with self.assertRaises(ValidationError):
            SessionResetRequest.model_validate(payload)
