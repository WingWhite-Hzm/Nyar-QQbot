import copy
import json
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient
from pydantic import ValidationError

import test_dsh_gateway_api as api_tests
from nyar_bot.ai.dsh_gateway_client import DshGatewayClient, DshGatewayClientConfig, DshGatewayProtocolError
from nyar_bot.ai.reply_decision import (
    CONTEXT_DECISION_CAPABILITY, MAX_DECISION_JSON_BYTES, CycleDeliveryState, CycleReadState,
    DecisionCycleState, DecisionProtocolError, ReplyDecision, parse_model_decision,
)
from services.dsh_gateway.api import create_app
from services.dsh_gateway.contracts import RequestView, SubmitRequest
from services.dsh_gateway.decision_contracts import DecisionOptions, DecisionOutcome, DecisionRequestView


FIXTURES = Path(__file__).parent / "fixtures" / "dsh_gateway"


def fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def result_payload(case="reply"):
    payload = fixture("decision_reply.json")
    if case != "reply":
        payload.update(fixture("decision_terminal_cases.json")[case])
    return payload


class ModelDecisionTest(unittest.TestCase):
    def test_valid_fixtures_share_bot_and_gateway_validation(self):
        for payload in fixture("model_decisions.json")["valid"]:
            with self.subTest(decision=payload["decision"]):
                decision = parse_model_decision(json.dumps(payload, ensure_ascii=False))
                self.assertEqual(decision.to_payload(), payload)
                self.assertEqual(DecisionOutcome.model_validate(payload).model_dump(), payload)

    def test_bad_fields_empty_reply_and_target_injection_are_errors(self):
        for payload in fixture("model_decisions.json")["invalid"]:
            with self.subTest(payload=payload):
                with self.assertRaises(DecisionProtocolError):
                    parse_model_decision(json.dumps(payload))
                with self.assertRaises(ValidationError):
                    DecisionOutcome.model_validate(payload)

    def test_empty_malformed_duplicate_and_wrapped_output_are_not_silence(self):
        for text in fixture("model_decisions.json")["invalid_raw"]:
            with self.subTest(text=text), self.assertRaisesRegex(DecisionProtocolError, "^invalid structured reply decision$"):
                parse_model_decision(text)

    def test_size_types_unicode_and_error_redaction(self):
        cases = [None, 123, " " * (MAX_DECISION_JSON_BYTES + 1), "\ud800",
                 '[' * 2000 + ']' * 2000, '{"PRIVATE_TEXT": "TOP_SECRET",',
                 json.dumps({"decision": "reply", "reason_code": "direct_question", "reply_text": "\ud800"})]
        for value in cases:
            with self.subTest(value_type=type(value).__name__), self.assertRaises(DecisionProtocolError) as caught:
                parse_model_decision(value)
            self.assertNotIn("PRIVATE_TEXT", str(caught.exception))
            self.assertNotIn("TOP_SECRET", str(caught.exception))
        with self.assertRaises(DecisionProtocolError):
            ReplyDecision("reply", "direct_question", "a" * 12001)
        self.assertEqual(ReplyDecision("reply", "direct_question", "  正文  ").reply_text, "正文")


class DecisionCycleStateTest(unittest.TestCase):
    def test_reply_read_status_does_not_depend_on_delivery_success(self):
        decision = ReplyDecision("reply", "direct_question", "回复")
        state = DecisionCycleState.from_persisted_decision(decision)
        self.assertEqual(state.delivery_state, "pending")
        for status in ("sent", "failed", "expired", "uncertain"):
            with self.subTest(status=status):
                settled = state.after_delivery(status)
                self.assertEqual(settled.read_state, "read")
                self.assertIs(settled.decision, decision)
                self.assertEqual(settled.delivery_state, status)
                self.assertEqual(settled.after_delivery(status), settled)
                with self.assertRaises(DecisionProtocolError):
                    settled.after_delivery("pending")
        with self.assertRaises(DecisionProtocolError):
            state.after_delivery("failed").after_delivery("sent")

    def test_silence_is_read_without_any_delivery(self):
        state = DecisionCycleState.from_persisted_decision(ReplyDecision("silence", "topic_closed", None))
        self.assertEqual(state.read_state, CycleReadState.READ)
        self.assertEqual(state.delivery_state, CycleDeliveryState.NOT_REQUIRED)
        with self.assertRaises(DecisionProtocolError):
            state.after_delivery("sent")

    def test_failure_or_unknown_never_implies_read_or_silence(self):
        for status in ("unread", "failed", "uncertain"):
            state = DecisionCycleState(read_state=status)
            self.assertIsNone(state.decision)
            self.assertNotEqual(state.read_state, "read")
            with self.assertRaises(DecisionProtocolError):
                state.after_delivery("failed")
        for kwargs in ({"read_state": "read"}, {"delivery_state": "sent"},
                       {"decision": ReplyDecision("silence", "topic_closed", None)},
                       {"read_state": "invalid"}, {"delivery_state": True}):
            with self.subTest(kwargs=kwargs), self.assertRaises(DecisionProtocolError):
                DecisionCycleState(**kwargs)


class DecisionContractTest(unittest.TestCase):
    def test_reply_silence_and_failures_are_distinct_terminal_results(self):
        for case in ("reply", "silence", "timeout", "invalid_result"):
            with self.subTest(case=case):
                result = DecisionRequestView.model_validate(result_payload(case))
                self.assertEqual(DecisionRequestView.model_validate_json(result.model_dump_json()), result)
                if case == "silence":
                    self.assertIsNone(result.action)
                    self.assertIsNone(result.error)
                elif case in {"timeout", "invalid_result"}:
                    self.assertIsNone(result.decision)
                    self.assertIsNone(result.action)
                    self.assertEqual(result.status, "failed")

    def test_success_cannot_drop_decision_or_smuggle_action_into_silence(self):
        cases = []
        for field in ("decision", "action"):
            payload = result_payload()
            payload[field] = None
            cases.append(payload)
        payload = result_payload("silence")
        payload["action"] = result_payload()["action"]
        cases.append(payload)
        payload = result_payload()
        payload["action"]["text"] = "未获决策授权的正文"
        cases.append(payload)
        payload = result_payload()
        payload["error"] = result_payload("timeout")["error"]
        cases.append(payload)
        for payload in cases:
            with self.subTest(payload=payload), self.assertRaises(ValidationError):
                DecisionRequestView.model_validate(payload)

    def test_pending_failed_cancelled_and_expired_cannot_contain_decisions(self):
        for status in ("queued", "running", "failed", "cancelled", "expired"):
            payload = result_payload()
            payload["status"] = status
            with self.subTest(status=status), self.assertRaises(ValidationError):
                DecisionRequestView.model_validate(payload)
            payload.update(decision=None, action=None)
            if status == "failed":
                payload["error"] = result_payload("timeout")["error"]
            DecisionRequestView.model_validate(payload)

    def test_cycle_and_version_fields_are_required_and_strict(self):
        data = result_payload()
        options = {key: data[key] for key in ("capability", "cycle", "policy")}
        self.assertEqual(DecisionOptions.model_validate(options).cycle.message_count, 2)
        for field in options:
            bad = copy.deepcopy(options)
            del bad[field]
            with self.subTest(missing=field), self.assertRaises(ValidationError):
                DecisionOptions.model_validate(bad)
        for field, value in (("message_count", 0), ("message_count", True), ("state_revision", "1"),
                             ("snapshot_id", "arbitrary"), ("cycle_id", "bad\nid")):
            bad = copy.deepcopy(options)
            bad["cycle"][field] = value
            with self.subTest(field=field, value=value), self.assertRaises(ValidationError):
                DecisionOptions.model_validate(bad)

    def test_legacy_contracts_still_require_reply_and_reject_decision_extension(self):
        data = fixture("request_succeeded.json")
        RequestView.model_validate(data)
        data["action"] = None
        with self.assertRaises(ValidationError):
            RequestView.model_validate(data)
        submission = fixture("submit_request.json")
        original = SubmitRequest.model_validate(submission).model_dump(mode="json")
        self.assertNotIn("decision_options", original)
        submission["decision_options"] = {"capability": CONTEXT_DECISION_CAPABILITY}
        with self.assertRaises(ValidationError):
            SubmitRequest.model_validate(submission)

    def test_live_api_advertises_decisions_but_rejects_unbound_options(self):
        fixture_test = api_tests.DshGatewayApiTest()
        fixture_test.setUp()
        self.addCleanup(fixture_test.tearDown)
        runner = api_tests.ApiFakeRunner()
        with TestClient(create_app(fixture_test.settings, runner=runner)) as client:
            fixture_test.wait_ready(client)
            capabilities = client.get("/v1/capabilities", headers=fixture_test.headers()).json()["capabilities"]
            self.assertIn("window_batch_v1", capabilities)
            self.assertIn(CONTEXT_DECISION_CAPABILITY, capabilities)
            payload = fixture_test.payload()
            data = result_payload()
            payload["decision_options"] = {key: data[key] for key in ("capability", "cycle", "policy")}
            response = client.post("/v1/requests", json=payload, headers=fixture_test.headers())
            self.assertEqual(response.status_code, 422)
            self.assertEqual(response.json()["code"], "invalid_request")
            self.assertEqual(runner.calls, [])


class DecisionClientTest(unittest.TestCase):
    def setUp(self):
        self.client = DshGatewayClient(DshGatewayClientConfig())
        original = result_payload()
        self.expected = dict(request_id=original["request_id"], cycle=original["cycle"], policy=original["policy"],
                             source_message_id=original["action"]["reply_to_message_id"],
                             deadline_at=datetime.fromisoformat(original["action"]["expires_at"]))

    def test_decodes_only_user_reply_text_and_never_creates_reply_for_silence(self):
        serialized = DecisionRequestView.model_validate(result_payload()).model_dump(mode="json")
        reply = self.client.parse_decision_result(serialized, **self.expected)
        self.assertEqual(reply.reply.text, "可以，我来帮你整理。")
        self.assertEqual(reply.cycle_id, self.expected["cycle"]["cycle_id"])
        serialized = DecisionRequestView.model_validate(result_payload("silence")).model_dump(mode="json")
        silent = self.client.parse_decision_result(serialized, **self.expected)
        self.assertIsNone(silent.reply)
        self.assertEqual(silent.decision.decision, "silence")

    def test_rejects_changed_identity_snapshot_versions_anchor_and_deadline(self):
        paths = [("request_id",), ("cycle", "bot_id"), ("cycle", "scope", "scope_id"),
                 ("cycle", "scope", "kind"), ("cycle", "cycle_id"), ("cycle", "snapshot_id"),
                 ("cycle", "state_revision"), ("cycle", "message_count"), ("policy", "policy_version"),
                 ("policy", "prompt_version"), ("action", "reply_to_message_id"), ("action", "text")]
        for path in paths:
            payload = result_payload()
            target = payload
            for part in path[:-1]:
                target = target[part]
            target[path[-1]] = "changed"
            with self.subTest(path=path), self.assertRaises(DshGatewayProtocolError):
                self.client.parse_decision_result(payload, **self.expected)
        payload = result_payload()
        payload["cycle"]["state_revision"] = True
        with self.assertRaises(DshGatewayProtocolError):
            self.client.parse_decision_result(payload, **self.expected)
        payload = result_payload()
        payload["action"]["expires_at"] = (self.expected["deadline_at"] + timedelta(seconds=1)).isoformat()
        with self.assertRaises(DshGatewayProtocolError):
            self.client.parse_decision_result(payload, **self.expected)

    def test_failures_malformed_success_and_silence_actions_are_not_valid_decisions(self):
        payloads = [result_payload("timeout"), result_payload("invalid_result")]
        for field in ("decision", "capability", "action"):
            payload = result_payload()
            del payload[field]
            payloads.append(payload)
        payload = result_payload("silence")
        payload["action"] = result_payload()["action"]
        payloads.append(payload)
        payload = result_payload()
        payload["action"]["target_group_id"] = "other-group"
        payloads.append(payload)
        for payload in payloads:
            with self.subTest(payload=payload), self.assertRaises(DshGatewayProtocolError):
                self.client.parse_decision_result(payload, **self.expected)

    def test_expired_valid_decision_can_still_be_read_during_recovery(self):
        payload = result_payload()
        past = datetime(2000, 1, 1, tzinfo=timezone.utc)
        payload["created_at"] = (past - timedelta(seconds=10)).isoformat()
        payload["updated_at"] = (past - timedelta(seconds=5)).isoformat()
        payload["action"]["expires_at"] = past.isoformat()
        result = self.client.parse_decision_result(payload, **{**self.expected, "deadline_at": past})
        state = DecisionCycleState.from_persisted_decision(result.decision).after_delivery("expired")
        self.assertEqual(state.read_state, "read")
        self.assertEqual(result.reply.expires_at, past)

    def test_bot_types_import_without_gateway_or_third_party_runtime(self):
        result = subprocess.run(
            [sys.executable, "-S", "-c", "import sys; import nyar_bot.ai.dsh_gateway_client; "
             "assert not any(m.startswith(('services.dsh_gateway', 'pydantic', 'deepseek_harness')) for m in sys.modules)"],
            cwd=Path(__file__).resolve().parents[1], capture_output=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))


if __name__ == "__main__":
    unittest.main()
