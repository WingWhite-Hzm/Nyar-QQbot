import asyncio
import copy
import json
import tempfile
import time
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

import test_reply_windows as window_tests
from nyar_bot.ai.decision_window import DecisionWindowStore, split_messages
from nyar_bot.ai.dsh_gateway_client import DshGatewayClient, DshGatewayClientConfig, DshGatewayProtocolError
from nyar_bot.ai.reply_window import ReplyWindowStore
from nyar_bot.config import AiConfig, ConfigError, load_ai_config
from services.dsh_gateway.decision_contracts import DecisionSubmitRequest
from services.dsh_gateway.decision_prompt import render_decision_execution


def result(payload, request_id="req_cycle", *, silence=True):
    options = payload["decision_options"]
    now = datetime.now(timezone.utc).isoformat()
    return {"protocol_version": "1.0", "capability": "context_decision_v1", "request_id": request_id,
            "status": "succeeded", "created_at": now, "updated_at": now,
            "cycle": options["cycle"], "policy": options["policy"], "error": None,
            "decision": {"decision": "silence" if silence else "reply",
                         "reason_code": "topic_closed" if silence else "direct_question",
                         "reply_text": None if silence else "已确认的回复正文"},
            "action": None if silence else {"action_id": "act_" + request_id, "kind": "reply", "text": "已确认的回复正文",
                "reply_to_message_id": payload["source_message_id"], "expires_at": payload["deadline_at"]}}


class CompleteCycleStoreTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "windows.sqlite3"
        self.store = DecisionWindowStore(self.path)
        self.now = time.time()

    def add(self, index, *, text="普通内容", scope="group-1", revision=1):
        self.store.enqueue(window_tests.message(f"m{index}", text=text, scope=scope), display_name="用户",
            revision=revision, urgent=False, now=self.now, interval=30, lifetime=300)

    def claim(self, *, revision=1):
        return self.store.claim_cycle("group:group-1", bot_id="bot", revision=revision, now=self.now + 30,
            interval=30, policy_version="group_restrained_v1")

    def test_freezes_all_messages_segments_limits_and_excludes_new_arrivals(self):
        for i in range(63):
            self.add(i)
        cycle = self.claim()
        self.assertEqual(len(cycle.batch.messages), 63)
        self.assertEqual([len(g["messages"]) for g in cycle.payload["read_segments"]], [50])
        self.assertEqual(len(cycle.payload["window_messages"]), 13)
        request = DecisionSubmitRequest.model_validate(cycle.payload)
        execution = render_decision_execution(request, "persona")
        self.assertEqual(len(execution.reading_prompts), 2)
        self.assertIn('"message_id": "m0"', execution.reading_prompts[0])
        self.assertIn('"message_id": "m62"', execution.reading_prompts[-1])
        self.add(64)
        self.assertEqual(self.store.get_cycle(cycle.batch.batch_id).payload, cycle.payload)
        self.assertEqual(self.store.counts(), {"claimed": 63, "pending": 1})
        self.assertIsNone(self.claim())

    def test_character_budget_preserves_every_message(self):
        for i in range(13):
            self.add(i, text="甲" * 2001)
        cycle = self.claim()
        request = DecisionSubmitRequest.model_validate(cycle.payload)
        groups = [segment.messages for segment in request.read_segments] + [request.window_messages]
        self.assertEqual([len(g) for g in groups], [5, 5, 3])
        self.assertEqual(len(request.cycle_messages()), 13)

    def test_read_survives_failed_delivery_and_rollback_does_not_replay(self):
        self.add(1)
        cycle = self.claim()
        self.store.bind_request(cycle.batch.batch_id, "req_cycle")
        view = result(cycle.payload, silence=False)
        self.store.settle_read(cycle.batch.batch_id, view, now=self.now + 31)
        self.assertTrue(self.store.begin_delivery(cycle.batch.batch_id, now=self.now + 31))
        self.store.finish_delivery(cycle.batch.batch_id, "failed", now=self.now + 32)
        restored = DecisionWindowStore(self.path).get_cycle(cycle.batch.batch_id)
        self.assertEqual((restored.read_state, restored.delivery_state), ("read", "failed"))
        self.assertEqual(self.store.counts(), {"read": 1})
        legacy = ReplyWindowStore(self.path)
        self.assertIsNone(legacy.claim("group:group-1", revision=1, now=self.now + 100, interval=30))

    def test_silence_is_read_and_has_no_delivery_or_bot_history(self):
        self.add(1)
        cycle = self.claim()
        self.store.bind_request(cycle.batch.batch_id, "req_cycle")
        self.store.settle_read(cycle.batch.batch_id, result(cycle.payload), now=self.now + 31)
        self.assertIsNone(self.store.active_cycle("group:group-1"))
        self.assertFalse(self.store.begin_delivery(cycle.batch.batch_id, now=self.now + 31))
        self.now += 61
        self.add(2)
        later = self.claim()
        self.assertEqual([e["role"] for e in later.payload["history"]], ["user"])

    def test_history_is_scoped_revision_bounded_and_only_contains_confirmed_bot_text(self):
        self.add(0, scope="other", text="OTHER_GROUP_SECRET")
        self.add(1, revision=0, text="OLD_REVISION_SECRET")
        self.add(2)
        self.store.record_sent(bot_id="bot", scope="group:other", revision=1, action_id="other", text="OTHER_REPLY", now=self.now)
        self.store.record_sent(bot_id="bot", scope="group:group-1", revision=1, action_id="sent", text="SENT_BODY", now=self.now)
        first = self.claim()
        self.store.bind_request(first.batch.batch_id, "req_cycle")
        self.store.settle_read(first.batch.batch_id, result(first.payload, silence=False), now=self.now + 31)
        self.store.finish_delivery(first.batch.batch_id, "failed", now=self.now + 32)
        self.now += 61
        self.add(3)
        later = self.claim()
        serialized = json.dumps(later.payload["history"], ensure_ascii=False)
        self.assertIn("SENT_BODY", serialized)
        for excluded in ("OTHER_", "OLD_REVISION", "已确认的回复正文"):
            self.assertNotIn(excluded, serialized)

    def test_forged_decision_or_history_cannot_settle_read(self):
        self.add(1)
        cycle = self.claim()
        self.store.bind_request(cycle.batch.batch_id, "req_cycle")
        view = result(cycle.payload)
        view["cycle"] = {**view["cycle"], "snapshot_id": "0" * 64}
        with self.assertRaises(DshGatewayProtocolError):
            self.store.settle_read(cycle.batch.batch_id, view, now=self.now + 31)
        self.assertEqual(self.store.counts(), {"claimed": 1})

    def test_cancel_preserves_read_but_cancels_unread_and_pending_delivery(self):
        self.add(1)
        cycle = self.claim()
        self.store.bind_request(cycle.batch.batch_id, "req_cycle")
        self.store.settle_read(cycle.batch.batch_id, result(cycle.payload, silence=False), now=self.now + 31)
        self.store.cancel_cycles("group:group-1", now=self.now + 32)
        self.assertEqual(self.store.get_cycle(cycle.batch.batch_id).read_state, "read")
        self.assertEqual(self.store.get_cycle(cycle.batch.batch_id).delivery_state, "failed")


class DecisionWindowIntegrationTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.f = window_tests.WindowReplyIntegrationTest()
        await self.f.asyncSetUp()
        self.addCleanup(self.f.temp.cleanup)
        self.addAsyncCleanup(self.f.service.close)
        config = replace(self.f.bot.ai_config, context_decision_enabled=True, context_decision_scope_keys=("group:group-1",))
        self.f.bot.ai_config = self.f.service.config = self.f.bot.command_services.ai_config = config
        self.payloads = []
        self.views = {}
        self.silence = True

        async def submit(payload):
            DecisionSubmitRequest.model_validate(payload)
            if payload not in self.payloads:
                self.payloads.append(copy.deepcopy(payload))
            request_id = f"req_{self.payloads.index(payload)}"
            self.views.setdefault(request_id, result(payload, request_id, silence=self.silence))
            return request_id

        async def poll(payload, request_id):
            return self.views[request_id]

        self.f.gateway.submit_decision = AsyncMock(side_effect=submit)
        self.f.gateway.poll_decision = AsyncMock(side_effect=poll)

    async def tick(self):
        self.f.now += 31
        await self.f.service.tick()
        await self.f.drain()

    async def test_silence_reads_all_and_empty_ticks_never_generate_or_send(self):
        for i in range(62):
            await self.f.offer(window_tests.message(f"m{i}"))
        await self.tick()
        self.assertEqual(self.f.service.store.counts(), {"read": 62})
        self.f.api.post_group_message.assert_not_awaited()
        self.f.gateway.generate_window_reply.assert_not_awaited()
        await self.tick()
        self.f.gateway.submit_decision.assert_awaited_once()

    async def test_send_failure_keeps_read_and_does_not_regenerate(self):
        self.silence = False
        self.f.api.post_group_message.side_effect = OSError("network failed")
        await self.f.offer(window_tests.message("one"))
        await self.tick()
        self.assertEqual(self.f.service.store.counts(), {"read": 1})
        await self.tick()
        self.f.gateway.submit_decision.assert_awaited_once()
        self.f.api.post_group_message.assert_awaited_once()

    async def test_read_write_failure_queries_original_request_before_any_send(self):
        self.silence = False
        await self.f.offer(window_tests.message("one"))
        with patch.object(self.f.service.store, "settle_read", side_effect=OSError("disk failed")):
            await self.tick()
        self.f.api.post_group_message.assert_not_awaited()
        await self.tick()
        self.f.gateway.submit_decision.assert_awaited_once()
        self.assertEqual(self.f.gateway.poll_decision.await_count, 2)
        self.f.api.post_group_message.assert_awaited_once()
        self.assertEqual(self.f.service.store.counts(), {"read": 1})

    async def test_lost_acceptance_recovers_by_identical_idempotent_submission(self):
        await self.f.offer(window_tests.message("one"))
        with patch.object(self.f.service.store, "bind_request", side_effect=OSError("disk failed")):
            await self.tick()
        await self.tick()
        self.assertEqual(self.f.gateway.submit_decision.await_count, 2)
        self.assertEqual(len(self.payloads), 1)
        self.assertEqual(self.f.service.store.counts(), {"read": 1})

    async def test_crash_after_claiming_send_does_not_resend_on_recovery(self):
        self.silence = False
        await self.f.offer(window_tests.message("one"))
        original = self.f.service.store.begin_delivery

        def crash(*args, **kwargs):
            original(*args, **kwargs)
            raise OSError("crash before API")

        with patch.object(self.f.service.store, "begin_delivery", side_effect=crash):
            await self.tick()
        await self.tick()
        self.f.api.post_group_message.assert_not_awaited()
        self.f.gateway.submit_decision.assert_awaited_once()
        self.assertEqual(self.f.service.store.counts(), {"read": 1})

    async def test_new_arrival_joins_next_cycle_and_keyword_keeps_legacy_path(self):
        arrived = False
        original = self.f.gateway.poll_decision.side_effect

        async def poll(payload, request_id):
            nonlocal arrived
            if not arrived:
                arrived = True
                await self.f.offer(window_tests.message("later"))
            return await original(payload, request_id)

        self.f.gateway.poll_decision.side_effect = poll
        await self.f.offer(window_tests.message("first"))
        await self.tick()
        self.assertEqual(self.f.service.store.counts(), {"read": 1, "pending": 1})
        await self.tick()
        self.assertEqual(self.f.service.store.counts(), {"read": 2})
        await self.f.offer(window_tests.message("urgent", text="奈亚子帮忙"))
        await self.f.drain()
        self.f.gateway.generate_window_reply.assert_awaited_once()

    async def test_disable_after_gateway_result_cannot_send_or_reopen_read(self):
        self.silence = False
        original = self.f.gateway.poll_decision.side_effect

        async def poll(payload, request_id):
            view = await original(payload, request_id)
            self.f.state.set_enabled(window_tests.message("state"), False)
            return view

        self.f.gateway.poll_decision.side_effect = poll
        await self.f.offer(window_tests.message("one"))
        await self.tick()
        self.f.api.post_group_message.assert_not_awaited()
        self.assertEqual(self.f.service.store.counts(), {"cancelled": 1})

    async def test_transport_failure_then_restart_queries_saved_request(self):
        await self.f.offer(window_tests.message("one"))
        original = self.f.gateway.poll_decision.side_effect
        self.f.gateway.poll_decision.side_effect = OSError("lost response")
        await self.tick()
        self.f.service.store = DecisionWindowStore(self.f.service.store.path)
        self.f.service.store.recover(lambda _: None, now=self.f.now)
        self.f.gateway.poll_decision.side_effect = original
        await self.tick()
        self.f.gateway.submit_decision.assert_awaited_once()
        self.assertEqual(self.f.service.store.counts(), {"read": 1})


class DecisionConfigurationTest(unittest.TestCase):
    def test_defaults_off_and_requires_explicit_subset(self):
        self.assertFalse(AiConfig().context_decision_enabled)
        self.assertFalse(load_ai_config(Path(__file__).parents[1] / "config.example.json").context_decision_enabled)
        for updates in ({}, {"window_reply_enabled": True, "backend": "dsh", "window_reply_scope_keys": ("group:a",)},
                        {"window_reply_enabled": True, "backend": "dsh", "window_reply_scope_keys": ("group:a",),
                         "context_decision_scope_keys": ("group:b",)}):
            with self.subTest(updates=updates), self.assertRaises(ConfigError):
                AiConfig(context_decision_enabled=True, **updates)


if __name__ == "__main__":
    unittest.main()
