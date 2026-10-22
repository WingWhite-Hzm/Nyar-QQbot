import asyncio
import json
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import test_bot_message_handling as bot_tests
from nyar_bot.adapters.botpy_compat import install_group_message_parsers
from nyar_bot.ai.chat_service import dsh_error_action
from nyar_bot.ai.chat_state import AiChatStateStore, AiChatTrigger
from nyar_bot.ai.dsh_delivery_outbox import DshDeliveryOutbox, DshDeliveryOutboxError
from nyar_bot.ai.dsh_gateway_client import DshGatewayReply, DshGatewayUnavailableError
from nyar_bot.ai.reply_window import ReplyWindowStore
from nyar_bot.ai.window_replies import WindowReplyService
from nyar_bot.config import AiConfig, ConfigError, load_ai_config
from nyar_bot.core.context import MessageContext
from nyar_bot.core.services import CommandServices
from tools.inspect_reply_windows import inspect_windows


def message(message_id, text="普通消息", scope="group-1", user="user-1"):
    return MessageContext(chat_type="group", event_type="group_message_create",
                          chat_id=scope, group_id=scope, user_id=user,
                          content=text, clean_content=text, message_id=message_id)


class ReplyWindowStoreTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "windows.sqlite3"
        self.store = ReplyWindowStore(self.path)

    def add(self, context, *, urgent=False, now=100, revision=1):
        return self.store.enqueue(context, display_name=context.user_id, revision=revision,
                                  urgent=urgent, now=now, interval=30, lifetime=300)

    def claim(self, scope="group:group-1", now=130, force=False):
        return self.store.claim(scope, revision=1, now=now, interval=30, force=force)

    def test_fixed_clock_batches_all_messages_and_empty_checks_refresh(self):
        self.add(message("m1"))
        self.add(message("m2"), now=125)
        self.assertEqual(self.store.domains()[0][2], 130)
        self.assertIsNone(self.claim(now=129))
        batch = self.claim()
        self.assertEqual([m["message_id"] for m in batch.messages], ["m1", "m2"])
        self.store.finish(batch.batch_id, "sent", now=135)
        self.assertIsNone(self.claim(now=160))
        self.assertEqual(self.store.domains()[0][2], 190)

    def test_scope_isolation_and_persistent_deduplication(self):
        self.add(message("same"))
        self.add(message("same", scope="group-2"))
        self.store = ReplyWindowStore(self.path)
        self.assertFalse(self.add(message("same")))
        self.assertEqual(len(self.claim().messages), 1)
        self.assertEqual(len(self.claim("group:group-2").messages), 1)

    def test_one_claim_per_domain_and_new_messages_survive_settlement(self):
        self.add(message("m1"))
        batch = self.claim()
        self.add(message("m2"), now=131)
        self.assertIsNone(self.claim(now=132, force=True))
        self.store.finish(batch.batch_id, "sent", now=140)
        self.assertEqual(self.store.counts(), {"sent": 1, "pending": 1})

    def test_keyword_is_in_first_batch_even_when_backlog_exceeds_budget(self):
        self.add(message("m1", "a" * 8000))
        self.add(message("m2", "b" * 8000))
        self.add(message("key", "奈亚子你好"), urgent=True)
        first = self.claim(force=True)
        self.assertEqual(first.context.message_id, "key")
        self.assertEqual([m["message_id"] for m in first.messages], ["m1", "key"])
        self.store.finish(first.batch_id, "sent", now=130)
        second = self.claim(now=160)
        self.assertEqual([m["message_id"] for m in second.messages], ["m2"])

    def test_recovery_never_replays_claimed_batches_and_preserves_pending(self):
        self.add(message("m1"))
        first = self.claim()
        self.add(message("m2"), now=135)
        self.store = ReplyWindowStore(self.path)
        self.store.recover(lambda _: None, now=140)
        self.assertEqual(self.store.counts(), {"uncertain": 1, "pending": 1})
        self.assertEqual(self.claim(now=160).context.message_id, "m2")
        self.store.finish(first.batch_id, "sent", now=170)
        self.assertEqual(self.store.counts()["uncertain"], 1)

    def test_recovery_reads_acknowledged_delivery_outcome(self):
        self.add(message("m1"))
        batch = self.claim()
        self.store.bind_action(batch.batch_id, "act_1")
        self.store.recover(lambda action_id: "sent" if action_id == "act_1" else None, now=140)
        self.assertEqual(self.store.counts(), {"sent": 1})

    def test_expiry_and_revision_changes_do_not_requeue_old_messages(self):
        self.add(message("expired"), now=0)
        self.add(message("old_revision"), now=300, revision=2)
        self.assertIsNone(self.claim(now=330))
        self.assertEqual(self.store.counts(), {"expired": 1, "cancelled": 1})

    def test_original_timestamp_limits_expiry_and_refresh_does_not_extend_it(self):
        old = replace(message("old"), timestamp="1970-01-01T00:00:00+00:00")
        self.add(old, now=200)
        self.store.refresh("group:group-1", now=290, interval=30)
        self.assertIsNone(self.claim(now=320))
        self.assertEqual(self.store.counts(), {"expired": 1})

    def test_refuses_foreign_database_and_oversized_single_message(self):
        with self.assertRaises(ValueError):
            self.add(message("huge", "a" * 12001))
        foreign = Path(self.temp.name) / "other.sqlite3"
        with closing(sqlite3.connect(foreign)) as db:
            db.execute("CREATE TABLE business_data (id TEXT)")
            db.commit()
        with self.assertRaises(ValueError):
            ReplyWindowStore(foreign)
        with closing(sqlite3.connect(foreign)) as db:
            self.assertEqual(db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall(),
                             [("business_data",)])

    def test_inspector_is_read_only_and_does_not_expose_identity_or_text(self):
        self.add(message("private-message-id", "秘密正文", user="secret-user"))
        report = inspect_windows(self.path)
        self.assertEqual(report["messages"], {"pending": 1})
        self.assertNotIn("secret-user", json.dumps(report))
        self.assertNotIn("秘密正文", json.dumps(report))
        missing = Path(self.temp.name) / "missing.sqlite3"
        with self.assertRaises(sqlite3.Error):
            inspect_windows(missing)
        self.assertFalse(missing.exists())


class WindowReplyIntegrationTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.now = time.time()
        self.bot = bot_tests.BotMessageHandlingTest().make_client()
        self.state = AiChatStateStore(root / "state.json")
        self.state.set_enabled(message("init"), True)
        self.state.set_enabled(message("init", scope="group-2"), True)
        self.gateway = Mock()
        self.gateway.generate_window_reply = AsyncMock(side_effect=self.reply)
        self.gateway.generate_reply = AsyncMock()
        self.gateway.record_delivery = AsyncMock()
        self.gateway.reset_session = AsyncMock()
        self.api = AsyncMock()
        self.bot.ai_config = AiConfig(
            enabled=True, backend="dsh", window_reply_enabled=True,
            window_reply_scope_keys=("group:group-1", "group:group-2", "private:user:u"),
            window_reply_store_path=str(root / "window.sqlite3"),
            dsh_delivery_outbox_path=str(root / "outbox.sqlite3"),
        )
        self.bot.dsh_delivery_outbox = DshDeliveryOutbox(root / "outbox.sqlite3")
        self.bot.dsh_delivery_outbox.initialize()
        self.bot.command_services = CommandServices(
            message_recorder=self.bot.message_recorder, ai_config=self.bot.ai_config,
            ai_chat_state_store=self.state, ai_chat_trigger=AiChatTrigger(self.state),
            dsh_gateway_client=self.gateway,
            ai_chat_cancel_pending=self.bot._cancel_pending_ai_chat_tasks,
            ai_chat_reset_session=self.bot._reset_dsh_session,
        )
        self.service = WindowReplyService(
            config=self.bot.ai_config, state_store=self.state, gateway=self.gateway,
            outbox=self.bot.dsh_delivery_outbox, send_actions=self.bot._execute_actions,
            record_delivery=self.bot._record_dsh_delivery,
            error_action=lambda error: dsh_error_action(error, self.bot.command_services),
            display_name=lambda ctx: ctx.user_id, clock=lambda: self.now,
        )
        self.bot.window_replies = self.service
        self.addAsyncCleanup(self.service.close)

    async def reply(self, batch):
        return DshGatewayReply("req_" + batch.batch_id, "act_" + batch.batch_id, "合并回复",
                               batch.context.message_id,
                               datetime.fromtimestamp(batch.deadline_at, timezone.utc))

    async def drain(self):
        for _ in range(10):
            if not self.service._tasks:
                return
            await asyncio.gather(*list(self.service._tasks.values()), return_exceptions=True)
            await asyncio.sleep(0)
        self.fail("window tasks did not finish")

    async def offer(self, context):
        await self.bot._handle_message(self.api, context)

    async def test_sdk_group_event_reaches_started_timer_and_sends_one_merged_reply(self):
        generated = asyncio.Event()

        async def observed_reply(batch):
            result = await self.reply(batch)
            generated.set()
            return result

        self.gateway.generate_window_reply.side_effect = observed_reply
        self.bot.api = self.api
        self.bot._connection = SimpleNamespace(
            parser={}, state=SimpleNamespace(robot=SimpleNamespace(name="test")),
        )
        self.bot.ws_dispatch = Mock()
        self.bot._start_dsh_delivery_recovery = Mock()
        install_group_message_parsers(self.bot)
        with patch("nyar_bot.bot._log.info") as log:
            await self.bot.on_ready()
        self.assertIsNotNone(self.service._ticker)
        self.assertIn("event=window_started", str(log.call_args_list))
        self.assertNotIn("group-1", str(log.call_args_list))

        for number, author in enumerate(("alice", "bob", "alice"), 1):
            self.now += 9
            self.bot._connection.parser["group_message_create"]({
                "id": f"event-{number}",
                "d": {"id": f"msg-{number}", "content": f"普通消息 {number}",
                      "group_openid": "group-1", "author": {"member_openid": author}},
            })
            event, sdk_message = self.bot.ws_dispatch.call_args.args
            await getattr(self.bot, "on_" + event)(sdk_message)
        # QQ 重投同一事件不会重复入队，也不会推迟启动时设定的检查时间。
        await self.bot.on_group_message_create(sdk_message)
        self.assertEqual(self.service.store.counts(), {"pending": 3})
        self.gateway.generate_reply.assert_not_awaited()
        self.gateway.generate_window_reply.assert_not_awaited()
        self.api.post_group_message.assert_not_awaited()

        self.now += 3
        # 由 on_ready 启动的真实 ticker 领取，不直接调用内部 tick。
        await asyncio.wait_for(generated.wait(), timeout=2)
        await self.drain()
        self.gateway.generate_window_reply.assert_awaited_once()
        batch = self.gateway.generate_window_reply.call_args.args[0]
        self.assertEqual(batch.scope_key, "group:group-1")
        self.assertEqual([m["message_id"] for m in batch.messages], ["msg-1", "msg-2", "msg-3"])
        self.assertEqual([m["sender"]["sender_id"] for m in batch.messages], ["alice", "bob", "alice"])
        self.api.post_group_message.assert_awaited_once()
        self.assertEqual(self.api.post_group_message.call_args.kwargs["group_openid"], "group-1")
        self.assertEqual(self.api.post_group_message.call_args.kwargs["msg_id"], "msg-3")
        self.api.post_c2c_message.assert_not_awaited()
        self.assertEqual(self.service.store.counts(), {"sent": 3})

    async def test_normal_messages_merge_once_then_empty_window_is_silent(self):
        await self.offer(message("m1", user="alice"))
        self.now += 15
        await self.offer(message("m2", user="bob"))
        self.gateway.generate_window_reply.assert_not_awaited()
        self.now += 15
        await self.service.tick()
        await self.drain()
        batch = self.gateway.generate_window_reply.call_args.args[0]
        self.assertEqual([m["sender"]["sender_id"] for m in batch.messages], ["alice", "bob"])
        self.api.post_group_message.assert_awaited_once()
        self.assertEqual(self.api.post_group_message.call_args.kwargs["msg_id"], "m2")
        self.assertEqual(self.service.store.counts(), {"sent": 2})
        self.now += 30
        await self.service.tick()
        await self.drain()
        self.gateway.generate_window_reply.assert_awaited_once()
        self.assertEqual(self.service.store.domains()[0][2], self.now + 30)

    async def test_keyword_and_timer_race_claim_once(self):
        await self.offer(message("m1"))
        self.now += 30
        await self.service.tick()
        await self.offer(message("key", "奈亚子"))
        await self.drain()
        self.gateway.generate_window_reply.assert_awaited_once()
        self.assertEqual(self.gateway.generate_window_reply.call_args.args[0].context.message_id, "key")
        self.api.post_group_message.assert_awaited_once()

    async def test_messages_during_generation_remain_pending(self):
        started, release = asyncio.Event(), asyncio.Event()

        async def blocked(batch):
            started.set()
            await release.wait()
            return await self.reply(batch)

        self.gateway.generate_window_reply.side_effect = blocked
        await self.offer(message("key", "奈亚子"))
        await started.wait()
        await self.offer(message("later"))
        release.set()
        await self.drain()
        self.assertEqual(self.service.store.counts(), {"sent": 1, "pending": 1})
        self.assertEqual(self.service.store.domains()[0][2], self.now + 30)

    async def test_keyword_arriving_during_generation_runs_next_without_timer(self):
        started, release = asyncio.Event(), asyncio.Event()

        async def blocked(batch):
            started.set()
            await release.wait()
            return await self.reply(batch)

        self.gateway.generate_window_reply.side_effect = blocked
        await self.offer(message("k1", "奈亚子"))
        await started.wait()
        await self.offer(message("k2", "奈亚子再说一句"))
        release.set()
        await self.drain()
        self.assertEqual(self.gateway.generate_window_reply.await_count, 2)
        self.assertEqual(self.service.store.counts(), {"sent": 2})

    async def test_ai_off_cancels_inflight_and_pending(self):
        started = asyncio.Event()

        async def blocked(batch):
            started.set()
            await asyncio.Event().wait()

        self.gateway.generate_window_reply.side_effect = blocked
        await self.offer(message("k", "奈亚子"))
        await started.wait()
        await self.offer(message("pending"))
        await self.offer(message("off", ".ai off"))
        await self.drain()
        self.assertEqual(self.service.store.counts(), {"cancelled": 2})
        self.assertEqual(self.api.post_group_message.await_count, 1)  # 仅开关回执。

    async def test_reset_cancels_pending_without_disabling_domain(self):
        await self.offer(message("pending"))
        await self.offer(message("reset", ".ai reset"))
        self.gateway.reset_session.assert_awaited_once()
        self.assertTrue(self.state.is_enabled(message("probe")))
        self.assertEqual(self.service.store.counts(), {"cancelled": 1})

    async def test_uncertain_send_is_not_retried(self):
        self.api.post_group_message.side_effect = TimeoutError("network outcome unknown")
        await self.offer(message("k", "奈亚子"))
        await self.drain()
        self.assertEqual(self.service.store.counts(), {"uncertain": 1})
        self.now += 31
        await self.service.tick()
        await self.drain()
        self.api.post_group_message.assert_awaited_once()
        self.gateway.generate_window_reply.assert_awaited_once()

    async def test_groups_are_separate_and_bot_and_commands_do_not_enter_window(self):
        await self.offer(message("a", scope="group-1"))
        await self.offer(message("b", scope="group-2"))
        await self.offer(replace(message("bot"), is_from_bot=True))
        await self.offer(message("help", ".help"))
        self.now += 30
        await self.service.tick()
        await self.drain()
        batches = [call.args[0] for call in self.gateway.generate_window_reply.call_args_list]
        self.assertEqual({b.scope_key for b in batches}, {"group:group-1", "group:group-2"})
        self.assertTrue(all(len(b.messages) == 1 for b in batches))
        self.assertEqual(self.service.store.counts(), {"sent": 2})

    async def test_private_messages_are_batched_and_keep_private_delivery_target(self):
        private = MessageContext(chat_type="private", event_type="c2c_message_create",
                                 chat_id="u", private_id="u", user_id="u",
                                 content="你好", clean_content="你好", message_id="p1")
        self.state.set_enabled(private, True)
        await self.offer(private)
        await self.offer(replace(private, message_id="p2"))
        self.api.post_c2c_message.assert_not_awaited()
        self.now += 30
        await self.service.tick()
        await self.drain()
        self.api.post_c2c_message.assert_awaited_once()
        self.assertEqual(self.api.post_c2c_message.call_args.kwargs["openid"], "u")

    async def test_generation_failure_does_not_mark_messages_replied(self):
        self.gateway.generate_window_reply.side_effect = DshGatewayUnavailableError("unavailable")
        await self.offer(message("key", "奈亚子"))
        await self.drain()
        self.assertEqual(self.service.store.counts(), {"failed": 1})
        self.api.post_group_message.assert_awaited_once()  # 一期即时错误提示仍保留。

    async def test_on_reply_starts_clock_before_first_normal_message(self):
        await self.offer(message("on", ".ai on"))
        initial = self.now
        self.now += 29
        await self.offer(message("first"))
        self.assertEqual(self.service.store.domains()[0][2], initial + 30)
        self.now += 1
        await self.service.tick()
        await self.drain()
        self.gateway.generate_window_reply.assert_awaited_once()

    async def test_late_result_after_reset_is_suppressed_even_if_cancellation_is_swallowed(self):
        started = asyncio.Event()

        async def stubborn(batch):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                return await self.reply(batch)

        self.gateway.generate_window_reply.side_effect = stubborn
        await self.offer(message("k", "奈亚子"))
        await started.wait()
        await self.bot._reset_dsh_session(message("reset"))
        await self.drain()
        self.api.post_group_message.assert_not_awaited()
        self.assertNotIn("sent", self.service.store.counts())

    async def test_keyword_waits_until_reset_has_finished(self):
        reset_started, release = asyncio.Event(), asyncio.Event()

        async def reset(context):
            reset_started.set()
            await release.wait()

        self.gateway.reset_session.side_effect = reset
        task = asyncio.create_task(self.bot._reset_dsh_session(message("reset")))
        await reset_started.wait()
        await self.offer(message("k", "奈亚子"))
        await asyncio.sleep(0)
        self.gateway.generate_window_reply.assert_not_awaited()
        release.set()
        await task
        await self.drain()
        self.gateway.generate_window_reply.assert_awaited_once()

    async def test_cancel_during_receipt_preserves_successful_send(self):
        receipt_started = asyncio.Event()

        async def receipt(*args, **kwargs):
            receipt_started.set()
            await asyncio.Event().wait()

        self.gateway.record_delivery.side_effect = receipt
        await self.offer(message("k", "奈亚子"))
        await receipt_started.wait()
        self.service.cancel_scope(message("cancel"))
        await self.drain()
        self.assertEqual(self.service.store.counts(), {"sent": 1})
        self.api.post_group_message.assert_awaited_once()

    async def test_cancel_during_qq_send_records_uncertain_receipt_for_recovery(self):
        sending = asyncio.Event()

        async def blocked_send(**kwargs):
            sending.set()
            await asyncio.Event().wait()

        self.api.post_group_message.side_effect = blocked_send
        await self.offer(message("k", "奈亚子"))
        await sending.wait()
        self.service.cancel_scope(message("cancel"))
        await self.drain()
        self.assertEqual(self.service.store.counts(), {"uncertain": 1})
        receipts = self.bot.dsh_delivery_outbox.pending_receipts()
        self.assertEqual(len(receipts), 1)
        self.assertEqual(receipts[0].status, "uncertain")

    async def test_failed_settlement_backs_off_without_resending_and_other_scope_continues(self):
        with patch.object(self.service.store, "finish", side_effect=sqlite3.OperationalError("secret detail")) as finish:
            await self.offer(message("first", "奈亚子"))
            await self.drain()
            await self.offer(message("next", "奈亚子再说一句"))
            for _ in range(4):
                await self.service.tick()
                await self.drain()
            finish.assert_called_once()
            self.gateway.generate_window_reply.assert_awaited_once()
            self.assertEqual(self.service.store.counts(), {"claimed": 1, "pending": 1})
            self.assertEqual(self.service._actions, {})
            self.assertEqual(self.service._batch_epochs, {})
        await self.offer(message("other", "奈亚子", scope="group-2"))
        await self.drain()
        self.assertEqual(self.gateway.generate_window_reply.await_count, 2)
        self.now += 5
        await self.service.tick()
        await self.drain()
        self.assertEqual(self.service.store.counts(), {"sent": 3})
        self.assertEqual(self.api.post_group_message.await_count, 3)
        batches = [call.args[0] for call in self.gateway.generate_window_reply.call_args_list]
        self.assertEqual([b.context.message_id for b in batches], ["first", "other", "next"])

    async def test_timer_storage_failure_after_send_keeps_sent_receipt(self):
        with patch.object(self.service.store, "touch_domain", side_effect=sqlite3.OperationalError("private detail")):
            await self.offer(message("k", "奈亚子"))
            await self.drain()
        action_id = self.gateway.record_delivery.call_args.args[0]
        self.assertEqual(self.bot.dsh_delivery_outbox.delivery_status(action_id), "sent")
        self.now += 5
        await self.service.tick()
        await self.drain()
        self.assertEqual(self.service.store.counts(), {"sent": 1})
        self.assertEqual(self.service.store.domains()[0][2], self.now + 25)
        self.api.post_group_message.assert_awaited_once()

    async def test_outbox_read_failure_is_reconciled_without_repeating_qq_send(self):
        with patch.object(self.bot.dsh_delivery_outbox, "delivery_status",
                          side_effect=DshDeliveryOutboxError("unavailable")):
            await self.offer(message("k", "奈亚子"))
            await self.drain()
        self.assertEqual(self.service.store.counts(), {"claimed": 1})
        self.now += 5
        await self.service.tick()
        await self.drain()
        self.assertEqual(self.service.store.counts(), {"sent": 1})
        self.api.post_group_message.assert_awaited_once()

    async def test_outbox_write_failure_preserves_actual_success_for_compensation(self):
        with patch.object(self.bot.dsh_delivery_outbox, "mark_receipt",
                          side_effect=DshDeliveryOutboxError("unavailable")):
            await self.offer(message("k", "奈亚子"))
            await self.drain()
        self.assertEqual(self.service.store.counts(), {"claimed": 1})
        self.gateway.record_delivery.assert_awaited_once()
        self.assertEqual(self.gateway.record_delivery.call_args.kwargs["status"], "sent")
        self.now += 5
        await self.service.tick()
        await self.drain()
        self.assertEqual(self.service.store.counts(), {"sent": 1})
        receipt, = self.bot.dsh_delivery_outbox.pending_receipts()
        self.assertEqual(receipt.status, "sent")
        self.assertIsNone(receipt.error_code)
        self.assertEqual(self.service._delivery_results, {})
        self.api.post_group_message.assert_awaited_once()

    async def test_delayed_receipt_does_not_overwrite_newer_reply_clock(self):
        started, release = asyncio.Event(), asyncio.Event()

        async def receipt(*args, **kwargs):
            started.set()
            await release.wait()

        self.gateway.record_delivery.side_effect = receipt
        await self.offer(message("k", "奈亚子"))
        await started.wait()
        self.now += 15
        await self.offer(message("help", ".help"))
        newer_reply_at = self.now
        self.now += 5
        release.set()
        await self.drain()
        self.assertGreaterEqual(self.service.store.domains()[0][2], newer_reply_at + 30)

    async def test_restart_after_failed_settlement_uses_acknowledged_outbox_without_replay(self):
        with patch.object(self.service.store, "finish", side_effect=sqlite3.OperationalError("unavailable")):
            await self.offer(message("k", "奈亚子"))
            await self.drain()
        self.service.store = ReplyWindowStore(self.service.store.path)
        self.service.store.recover(self.bot.dsh_delivery_outbox.delivery_status, now=self.now)
        self.assertEqual(self.service.store.counts(), {"sent": 1})
        self.api.post_group_message.assert_awaited_once()

    async def test_orphan_running_batch_is_recovered_before_next_keyword(self):
        await self.offer(message("orphan"))
        self.service.store.claim("group:group-1", revision=self.state.snapshot(message("x")).revision,
                                 now=self.now, interval=30, force=True)
        await self.offer(message("next", "奈亚子"))
        await self.drain()
        self.assertEqual(self.service.store.counts(), {"uncertain": 1, "sent": 1})
        self.gateway.generate_window_reply.assert_awaited_once()
        self.assertEqual(self.gateway.generate_window_reply.call_args.args[0].context.message_id, "next")

    async def test_done_callback_storage_error_waits_for_timer_retry(self):
        with patch.object(self.service.store, "has_urgent", side_effect=sqlite3.OperationalError("unavailable")):
            await self.offer(message("first", "奈亚子"))
            await self.drain()
            await self.offer(message("next", "奈亚子"))
            await self.drain()
            self.gateway.generate_window_reply.assert_awaited_once()
        self.now += 5
        await self.service.tick()
        await self.drain()
        self.assertEqual(self.service.store.counts(), {"sent": 2})

    async def test_one_domain_state_failure_does_not_block_other_due_domain(self):
        await self.offer(message("a"))
        await self.offer(message("b", scope="group-2"))
        self.now += 30
        snapshot = self.state.snapshot

        def broken(context):
            if context.group_id == "group-1":
                raise OSError("private state path")
            return snapshot(context)

        with patch.object(self.state, "snapshot", side_effect=broken):
            await self.service.tick()
            await self.drain()
        self.gateway.generate_window_reply.assert_awaited_once()
        self.assertEqual(self.gateway.generate_window_reply.call_args.args[0].scope_key, "group:group-2")
        self.now += 5
        await self.service.tick()
        await self.drain()
        self.assertEqual(self.service.store.counts(), {"sent": 2})

    async def test_failed_cancel_write_still_stops_worker_and_blocks_old_pending(self):
        started = asyncio.Event()

        async def stubborn(batch):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                return await self.reply(batch)

        self.gateway.generate_window_reply.side_effect = stubborn
        await self.offer(message("first", "奈亚子"))
        await started.wait()
        await self.offer(message("old_pending"))
        with patch.object(self.service.store, "cancel_pending", side_effect=sqlite3.OperationalError("unavailable")):
            with self.assertRaises(sqlite3.OperationalError):
                self.service.cancel_scope(message("cancel"))
            await self.drain()
        self.api.post_group_message.assert_not_awaited()
        self.now += 5
        await self.service.tick()
        await self.drain()
        self.assertEqual(self.service.store.counts(), {"failed": 1, "cancelled": 1})
        self.gateway.generate_window_reply.assert_awaited_once()

    async def test_start_checks_empty_domains_without_generating_and_close_stops_timer(self):
        self.service.start(self.api)
        timer = self.service._ticker
        self.service.start(self.api)
        self.assertIs(self.service._ticker, timer)
        self.now += 30
        await self.service.tick()
        await self.drain()
        self.gateway.generate_window_reply.assert_not_awaited()
        await self.service.close()
        self.assertTrue(timer.done())

    async def test_scope_not_in_allowlist_keeps_phase_one_path(self):
        outside = message("outside", scope="group-other")
        self.state.set_enabled(outside, True)
        self.assertFalse(await self.service.offer(self.api, outside))
        self.assertEqual(self.service.store.counts(), {})


class WindowConfigTest(unittest.TestCase):
    def test_defaults_do_not_enable_windows_and_example_loads(self):
        self.assertFalse(AiConfig().window_reply_enabled)
        self.assertFalse(load_ai_config(Path(__file__).parents[1] / "config.example.json").window_reply_enabled)

    def test_enable_requires_dsh_explicit_scopes_and_valid_interval(self):
        for overrides in ({}, {"backend": "dsh"},
                          {"backend": "dsh", "window_reply_scope_keys": ("bad",)},
                          {"backend": "dsh", "window_reply_scope_keys": ("group:g",),
                           "window_reply_interval_seconds": 300},
                          {"window_reply_interval_seconds": float("nan")}):
            with self.subTest(overrides=overrides), self.assertRaises(ConfigError):
                AiConfig(window_reply_enabled=True, **overrides)
