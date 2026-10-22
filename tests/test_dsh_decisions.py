import copy
import json
import sqlite3
import unittest
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from fastapi.testclient import TestClient
from pydantic import ValidationError

import test_dsh_gateway_api as api_tests
from test_dsh_windows import payload as window_payload
from nyar_bot.ai.dsh_gateway_client import DshGatewayClient, DshGatewayClientConfig
from nyar_bot.ai.reply_decision import decision_snapshot_id
from services.dsh_gateway.api import create_app
from services.dsh_gateway.contracts import DeliveryReceipt, SubmitRequest
from services.dsh_gateway.decision_contracts import DecisionSubmitRequest
from services.dsh_gateway.runner import RunnerEmptyResponseError, RunnerResult, RunnerTimeoutError
from services.dsh_gateway.service import GatewayService, IdempotencyConflictError
from services.dsh_gateway.storage import GatewayStorageError


REPLY = '{"decision":"reply","reason_code":"direct_question","reply_text":"可以帮你。"}'
SILENCE = '{"decision":"silence","reason_code":"conversation_between_members","reply_text":null}'


def payload(kind="group", cycle_id="cycle-1"):
    data = window_payload()
    if kind == "private":
        data["scope"] = {"kind": "private", "scope_id": data["sender"]["sender_id"]}
        data["window_messages"] = [data["window_messages"][-1]]
    data["idempotency_key"] = f"decision:{kind}:{cycle_id}"
    # Canonicalize optional fields exactly as the wire contract does.
    data = SubmitRequest.model_validate(data).model_dump(mode="json")
    data["decision_options"] = {
        "capability": "context_decision_v1",
        "cycle": {
            "bot_id": data["bot_id"], "scope": data["scope"], "cycle_id": cycle_id,
            "snapshot_id": decision_snapshot_id(bot_id=data["bot_id"], scope=data["scope"],
                state_revision=1, messages=data["window_messages"]),
            "state_revision": 1, "message_count": len(data["window_messages"]),
        },
        "policy": {"policy_version": "private_active_v1" if kind == "private" else "group_restrained_v1",
                   "prompt_version": "decision_prompt_v1"},
    }
    return data


class DecisionRunner(api_tests.ApiFakeRunner):
    def __init__(self, response=REPLY):
        super().__init__()
        self.response = response
        self.decision_calls = []
        self.on_run = None

    def run_decision(self, prompt, *, session_id, system_prompt):
        self.decision_calls.append((prompt, session_id, system_prompt))
        if self.on_run:
            self.on_run()
        if isinstance(self.response, Exception):
            raise self.response
        return RunnerResult(self.response, "completed")


class DecisionGatewayTest(unittest.TestCase):
    def setUp(self):
        self.fixture = api_tests.DshGatewayApiTest()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.settings = self.fixture.settings

    def service(self, runner=None, settings=None):
        service = GatewayService(settings or self.settings, runner or DecisionRunner())
        self.addCleanup(service.stop)
        return service

    def execute(self, service, data):
        accepted = service.submit(DecisionSubmitRequest.model_validate(data))
        record = service.store.claim_next(now=datetime.now(timezone.utc))
        self.assertEqual(record.request_id, accepted.request_id)
        service._execute(record)
        return service.get(accepted.request_id)

    def test_api_reply_and_silence_survive_restart_without_regeneration(self):
        records = []
        runner = DecisionRunner()
        with TestClient(create_app(self.settings, runner=runner)) as client:
            self.fixture.wait_ready(client)
            for kind, response in (("private", REPLY), ("group", SILENCE)):
                runner.response = response
                data = payload(kind)
                accepted = client.post("/v1/requests", json=data, headers=self.fixture.headers())
                self.assertEqual(accepted.status_code, 202)
                request_id = accepted.json()["request_id"]
                view = self.fixture.wait_succeeded(client, request_id, self.fixture.headers())
                self.assertEqual(view["decision"], json.loads(response))
                if kind == "group":
                    self.assertIsNone(view["action"])
                    receipt = {"action_id": "no-action", "status": "sent", "recorded_at": datetime.now(timezone.utc).isoformat()}
                    self.assertEqual(client.post("/v1/deliveries/no-action/receipt", json=receipt,
                                                 headers=self.fixture.headers()).status_code, 404)
                bot_client = DshGatewayClient(DshGatewayClientConfig(bot_id=data["bot_id"]))
                parsed = bot_client.parse_decision_result(view, request_id=request_id,
                    cycle=data["decision_options"]["cycle"], policy=data["decision_options"]["policy"],
                    source_message_id=data["source_message_id"], deadline_at=datetime.fromisoformat(data["deadline_at"]))
                self.assertEqual(parsed.decision.decision, json.loads(response)["decision"])
                records.append((data, view))
        replacement = DecisionRunner()
        with TestClient(create_app(self.settings, runner=replacement)) as client:
            self.fixture.wait_ready(client)
            for data, view in records:
                request_id = view["request_id"]
                for _ in range(3):
                    self.assertEqual(client.get(f"/v1/requests/{request_id}", headers=self.fixture.headers()).json(), view)
                    self.assertEqual(client.post("/v1/requests", json=data, headers=self.fixture.headers()).json()["request_id"], request_id)
            self.assertEqual(replacement.decision_calls, [])
        self.assertEqual(len(runner.decision_calls), 2)
        self.assertEqual(runner.calls, [])

    def test_queued_execution_freezes_persona_prompt_policy_and_deadline(self):
        first = self.service(settings=replace(self.settings, system_prompt="original persona"))
        request = DecisionSubmitRequest.model_validate(payload())
        accepted = first.submit(request)
        original = first.store.get_request(accepted.request_id)
        restarted = self.service(settings=replace(self.settings, system_prompt="changed persona"))
        retried = request.model_copy(update={"deadline_at": request.deadline_at + timedelta(days=1)})
        with patch("services.dsh_gateway.service.render_decision_execution", side_effect=AssertionError("must not render again")):
            self.assertEqual(restarted.submit(retried).request_id, accepted.request_id)
            claimed = restarted.store.claim_next(now=datetime.now(timezone.utc))
            restarted._execute(claimed)
        saved = restarted.store.get_request(accepted.request_id)
        self.assertEqual(saved.execution, original.execution)
        self.assertEqual(saved.request.deadline_at, request.deadline_at)
        self.assertEqual(restarted.runner.decision_calls[0],
                         (original.execution.prompt, original.session_id, original.execution.system_prompt))
        self.assertIn("original persona", saved.execution.system_prompt)
        self.assertNotIn("changed persona", saved.execution.system_prompt)

    def test_changed_payload_or_versions_and_cycle_key_cannot_regenerate(self):
        data = payload()
        service = self.service()
        original = DecisionSubmitRequest.model_validate(data)
        service.submit(original)
        variants = []
        for key in ("prompt_version", "policy_version"):
            changed = copy.deepcopy(data)
            changed["decision_options"]["policy"][key] = "new_version"
            variants.append(changed)
        changed = copy.deepcopy(data)
        changed["idempotency_key"] = "a-new-key-for-the-same-cycle"
        variants.append(changed)
        for changed in variants:
            with self.subTest(changed=changed), self.assertRaises(IdempotencyConflictError):
                service.submit(DecisionSubmitRequest.model_validate(changed))
        self.assertEqual(service.runner.decision_calls, [])

    def test_scopes_and_cycles_have_distinct_sessions_and_no_hidden_history(self):
        service = self.service()
        ids = []
        for kind, cycle in (("private", "cycle-1"), ("group", "cycle-1"), ("group", "cycle-2")):
            view = self.execute(service, payload(kind, cycle))
            record = service.store.get_request(view.request_id)
            ids.append(record.session_id)
            self.assertTrue(record.session_id.startswith("nyar-decision-"))
            self.assertEqual(len(service.runner.decision_calls[-1][0].split("可以帮你。")), 1)
        self.assertEqual(len(set(ids)), 3)

    def test_api_rejects_unknown_or_wrong_scope_policy_without_model_call(self):
        runner = DecisionRunner()
        with TestClient(create_app(self.settings, runner=runner)) as client:
            self.fixture.wait_ready(client)
            for key, value in (("prompt_version", "unknown"), ("policy_version", "unknown"),
                               ("policy_version", "private_active_v1")):
                data = payload()
                data["decision_options"]["policy"][key] = value
                result = client.post("/v1/requests", json=data, headers=self.fixture.headers())
                self.assertEqual(result.status_code, 422)
                self.assertEqual(result.json()["code"], "invalid_request")
            self.assertEqual(runner.decision_calls, [])

    def test_binding_rejects_partial_changed_and_keyword_snapshots(self):
        for path, value in ((["trigger"], "window_keyword"), (["decision_options", "cycle", "bot_id"], "other"),
                            (["decision_options", "cycle", "message_count"], 3),
                            (["decision_options", "cycle", "state_revision"], 2),
                            (["decision_options", "cycle", "snapshot_id"], "f" * 64),
                            (["window_messages", 0, "text"], "changed")):
            data = payload()
            target = data
            for part in path[:-1]:
                target = target[part]
            target[path[-1]] = value
            with self.subTest(path=path), self.assertRaises(ValidationError):
                DecisionSubmitRequest.model_validate(data)

    def test_equivalent_timestamp_offsets_have_same_snapshot_digest(self):
        data = payload()
        for message in data["window_messages"]:
            message["occurred_at"] = datetime.fromisoformat(message["occurred_at"]).astimezone(
                timezone(timedelta(hours=8))).isoformat()
        DecisionSubmitRequest.model_validate(data)

    def test_invalid_empty_and_timeout_results_never_become_silence(self):
        for index, (response, code) in enumerate((("SECRET_BAD_OUTPUT", "invalid_decision"),
                ('{"decision":"silence","reply_text":null}', "invalid_decision"),
                (json.dumps({"decision": "reply", "reason_code": "direct_question", "reply_text": "\ud800"}), "invalid_decision"),
                (RunnerEmptyResponseError("SECRET_EMPTY"), "empty_response"),
                (RunnerTimeoutError("SECRET_TIMEOUT"), "timeout"))):
            with self.subTest(code=code):
                service = self.service(DecisionRunner(response))
                view = self.execute(service, payload(cycle_id=f"failure-{index}"))
                self.assertEqual(view.status, "failed")
                self.assertEqual(view.error.code, code)
                self.assertIsNone(view.decision)
                self.assertIsNone(view.action)
                self.assertNotIn("SECRET", view.model_dump_json())
                self.assertEqual(self.service().get(view.request_id), view)

    def test_interrupted_running_request_is_failed_after_restart_without_replay(self):
        service = self.service()
        request = DecisionSubmitRequest.model_validate(payload())
        accepted = service.submit(request)
        service.store.claim_next(now=datetime.now(timezone.utc))
        restarted = self.service()
        restarted.start()
        view = restarted.get(accepted.request_id)
        self.assertEqual(view.error.code, "gateway_restarted")
        self.assertIsNone(view.decision)
        self.assertEqual(restarted.submit(request).request_id, accepted.request_id)
        self.assertEqual(restarted.runner.decision_calls, [])

    def test_cancel_and_reset_suppress_late_results(self):
        for index, action in enumerate(("cancel", "reset")):
            service = self.service()
            request = DecisionSubmitRequest.model_validate(payload(cycle_id=f"late-{index}"))
            accepted = service.submit(request)
            record = service.store.claim_next(now=datetime.now(timezone.utc))
            if action == "cancel":
                service.cancel(accepted.request_id)
            else:
                from services.dsh_gateway.contracts import SessionResetRequest
                service.reset_session(SessionResetRequest(bot_id=request.bot_id, scope=request.scope))
            service._execute(record)
            view = service.get(accepted.request_id)
            self.assertEqual(view.status, "cancelled")
            self.assertIsNone(view.decision)
            self.assertIsNone(view.action)

    def test_late_valid_decision_is_retained_with_original_expired_delivery_deadline(self):
        for index, response in enumerate((REPLY, SILENCE)):
            service = self.service(DecisionRunner(response))
            data = payload(cycle_id=f"expiry-{index}")
            data["deadline_at"] = (datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat()
            request = DecisionSubmitRequest.model_validate(data)
            accepted = service.submit(request)
            record = service.store.claim_next(now=datetime.now(timezone.utc))
            future = request.deadline_at + timedelta(seconds=1)
            with patch("services.dsh_gateway.service.utc_now", return_value=future):
                service._execute(record)
            view = service.get(accepted.request_id)
            self.assertEqual(view.status, "succeeded")
            self.assertIsNotNone(view.decision)
            if view.action:
                self.assertEqual(view.action.expires_at, request.deadline_at)
                self.assertLess(view.action.expires_at, view.updated_at)

    def test_persistence_failure_cannot_publish_an_unstored_decision(self):
        service = self.service()
        data = payload()
        with patch.object(service.store, "finish_success", side_effect=GatewayStorageError("disk failed")):
            view = self.execute(service, data)
        self.assertEqual(view.status, "running")
        self.assertIsNone(view.decision)
        restarted = self.service()
        restarted.start()
        self.assertEqual(restarted.get(view.request_id).error.code, "gateway_restarted")
        self.assertEqual(restarted.runner.decision_calls, [])

    def test_schema_two_upgrade_retains_legacy_reply_and_delivery(self):
        service = self.service()
        legacy = SubmitRequest.model_validate(window_payload())
        accepted = service.submit(legacy)
        service._execute(service.store.claim_next(now=datetime.now(timezone.utc)))
        view = service.get(accepted.request_id)
        receipt = DeliveryReceipt(action_id=view.action.action_id, status="sent", recorded_at=datetime.now(timezone.utc))
        service.record_delivery(receipt.action_id, receipt)
        with closing(sqlite3.connect(self.settings.database_path)) as db, db:
            db.execute("DROP INDEX idx_dsh_gateway_decision_cycle")
            for column in ("execution_json", "decision_json", "cycle_key"):
                db.execute(f"ALTER TABLE dsh_gateway_requests DROP COLUMN {column}")
            db.execute("PRAGMA user_version = 2")
        restarted = self.service()
        self.assertEqual(restarted.get(accepted.request_id), view)
        self.assertEqual(restarted.record_delivery(receipt.action_id, receipt), receipt)
        decision = self.execute(restarted, payload())
        self.assertEqual(decision.status, "succeeded")
        with closing(sqlite3.connect(self.settings.database_path)) as db, db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 3)

    def test_corrupt_execution_snapshot_is_not_regenerated(self):
        service = self.service()
        accepted = service.submit(DecisionSubmitRequest.model_validate(payload()))
        with closing(sqlite3.connect(self.settings.database_path)) as db, db:
            raw = db.execute("SELECT execution_json FROM dsh_gateway_requests").fetchone()[0]
            corrupt = json.loads(raw)
            corrupt["system_prompt"] = "changed after acceptance"
            db.execute("UPDATE dsh_gateway_requests SET execution_json = ?", (json.dumps(corrupt),))
        with self.assertRaises(GatewayStorageError):
            service.get(accepted.request_id)
        self.assertEqual(service.runner.decision_calls, [])

    def test_smoke_probe_exercises_protocol_and_restarts_without_model_replay(self):
        from tools.probe_dsh_reply_decision import run_probe

        class ProbeRunner(DecisionRunner):
            def run_decision(self, prompt, **kwargs):
                self.response = SILENCE if "小乙" in prompt else REPLY
                return super().run_decision(prompt, **kwargs)

        runners = []

        def factory():
            runner = ProbeRunner()
            runners.append(runner)
            return runner

        with patch("builtins.print"):
            report = run_probe(self.settings, runner_factory=factory)
        self.assertEqual([case["decision"] for case in report["cases"]], ["reply", "silence", "reply"])
        self.assertEqual(len(runners[0].decision_calls), 3)
        self.assertEqual(runners[1].decision_calls, [])
        self.assertNotIn("可以帮你", json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    unittest.main()
