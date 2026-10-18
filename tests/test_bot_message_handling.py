import asyncio
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, Mock, patch

from nyar_bot.adapters.qq_message import TextSendError
from nyar_bot.ai.chat_state import AiChatStateStore, AiChatTrigger
from nyar_bot.ai.dsh_gateway_client import DshGatewayReply
from nyar_bot.ai.dsh_delivery_outbox import DshDeliveryOutbox
from nyar_bot.ai.proactive import AiProactiveGroupTracker
from nyar_bot.bot import NyarClient, build_command_event_summary
from nyar_bot.config import AiConfig
from nyar_bot.core.action import Action
from nyar_bot.core.context import MessageContext
from nyar_bot.core.deduplicator import MessageDeduplicator
from nyar_bot.core.services import CommandServices


def make_group_context(
    message_id: str,
    is_from_bot: bool = False,
    content: str = "普通消息",
    is_at: bool = False,
) -> MessageContext:
    return MessageContext(
        chat_type="group",
        event_type="group_at_message_create" if is_at else "group_message_create",
        chat_id="group-1",
        group_id="group-1",
        user_id="member-1",
        content=content,
        clean_content=content,
        message_id=message_id,
        is_from_bot=is_from_bot,
        is_at=is_at,
    )


class BotMessageHandlingTest(unittest.IsolatedAsyncioTestCase):
    def make_client(self) -> NyarClient:
        # 绕过 SDK 网络初始化，只测试项目自己的消息过滤链路。
        client = object.__new__(NyarClient)
        client.message_recorder = Mock()
        client.message_recorder.replay_store = Mock()
        client.message_recorder.replay_store.is_enabled.return_value = False
        client.message_recorder.get_character_card_display_name.return_value = "用户"
        client.message_recorder.get_reply_display_name.return_value = "用户"
        client.message_recorder.get_display_name_info.return_value = {
            "display_name": "测试昵称",
            "display_name_source": "group_nickname",
        }
        client.ai_config = AiConfig()
        client.deduplicator = MessageDeduplicator()
        client.command_services = CommandServices(client.message_recorder)
        client.ai_sensory_memory = None
        client.ai_proactive_group_tracker = None
        client.ai_group_apis = {}
        client.ai_memory_maintenance = None
        client.ai_memory_maintenance_task = None
        client.ai_proactive_reply_task = None
        client._dsh_ai_tasks = {}
        client.dsh_delivery_outbox = None
        client.dsh_delivery_retry_task = None
        client._dsh_delivery_flush_lock = None
        client._dsh_delivery_recovery_completed = False
        return client

    async def test_bot_message_is_ignored(self):
        client = self.make_client()
        api = AsyncMock()

        await client._handle_message(
            api,
            make_group_context("message-1", is_from_bot=True),
        )

        client.message_recorder.record.assert_not_called()
        api.post_group_message.assert_not_awaited()

    async def test_same_message_is_recorded_only_once(self):
        client = self.make_client()
        api = AsyncMock()
        context = make_group_context("message-1", content=".help")

        await client._handle_message(api, context)
        await client._handle_message(api, context)

        client.message_recorder.record.assert_called_once_with(context)

    async def test_successful_bot_reply_is_recorded_in_current_replay_domain(self):
        client = self.make_client()
        api = AsyncMock()
        context = make_group_context("message-1", content="你好", is_at=True)

        with patch(
            "nyar_bot.bot.dispatch_message_async",
            new=AsyncMock(return_value=[Action.reply_text("奈亚子的回答")]),
        ):
            await client._handle_message(api, context)

        reply_context, content = (
            client.message_recorder.record_replay_reply.call_args.args
        )
        self.assertEqual(content, "奈亚子的回答")
        self.assertEqual(reply_context.chat_type, "group")
        self.assertEqual(reply_context.chat_id, "group-1")
        self.assertEqual(reply_context.group_id, "group-1")

    async def test_group_full_message_without_enabled_feature_is_ignored_before_writes(self):
        client = self.make_client()
        client.ai_sensory_memory = Mock()
        api = AsyncMock()
        context = make_group_context("message-1", content="只是路过聊天")

        with patch("nyar_bot.bot.dispatch_message_async", new=AsyncMock()) as dispatch:
            await client._handle_message(api, context)

        client.message_recorder.record.assert_not_called()
        client.ai_sensory_memory.append_context.assert_not_called()
        dispatch.assert_not_awaited()
        api.post_group_message.assert_not_awaited()

    async def test_message_is_recorded_to_ai_sensory_memory(self):
        client = self.make_client()
        with tempfile.TemporaryDirectory() as temp_directory:
            state_store = AiChatStateStore(Path(temp_directory) / "state.json")
            context = make_group_context("message-1")
            state_store.set_enabled(context, True)
            client.command_services = CommandServices(
                message_recorder=client.message_recorder,
                ai_config=AiConfig(enabled=True),
                ai_chat_state_store=state_store,
            )
            client.ai_sensory_memory = Mock()
            client.ai_memory_maintenance = Mock()
            api = AsyncMock()

            await client._handle_message(api, context)

            client.ai_memory_maintenance.mark_activity.assert_called_once_with()
            client.ai_sensory_memory.append_context.assert_called_once_with(
                context,
                identity=ANY,
            )

    async def test_replay_enabled_group_full_message_records_without_ai_sensory_memory(self):
        client = self.make_client()
        client.message_recorder.replay_store.is_enabled.return_value = True
        client.ai_sensory_memory = Mock()
        api = AsyncMock()
        context = make_group_context("message-1", content="回放需要记录")

        await client._handle_message(api, context)

        client.message_recorder.record.assert_called_once_with(context)
        client.ai_sensory_memory.append_context.assert_not_called()

    async def test_memory_maintenance_task_starts_once(self):
        client = self.make_client()
        started = asyncio.Event()
        release = asyncio.Event()

        async def run_forever():
            started.set()
            await release.wait()

        client.ai_memory_maintenance = Mock()
        client.ai_memory_maintenance.run_forever = run_forever

        client._start_memory_maintenance()
        client._start_memory_maintenance()
        await started.wait()

        task = client.ai_memory_maintenance_task
        self.assertIsNotNone(task)
        self.assertFalse(task.done())

        release.set()
        await task

    async def test_ai_command_is_not_recorded_to_sensory_memory(self):
        client = self.make_client()
        client.ai_sensory_memory = Mock()
        api = AsyncMock()
        context = make_group_context("message-1", content=".ai hello")

        await client._handle_message(api, context)

        client.ai_sensory_memory.append_context.assert_not_called()
        client.ai_sensory_memory.append_event.assert_not_called()

    async def test_ai_command_updates_chat_state(self):
        client = self.make_client()
        with tempfile.TemporaryDirectory() as temp_directory:
            state_store = AiChatStateStore(Path(temp_directory) / "state.json")
            client.command_services = CommandServices(
                message_recorder=client.message_recorder,
                ai_config=AiConfig(enabled=True),
                ai_chat_state_store=state_store,
            )
            client.ai_sensory_memory = Mock()
            api = AsyncMock()
            context = make_group_context("message-1", content=".ai on")

            await client._handle_message(api, context)

            self.assertTrue(state_store.is_enabled(context))
            api.post_group_message.assert_awaited_once()
            self.assertIn(
                "已开启",
                api.post_group_message.await_args.kwargs["content"],
            )
            client.ai_sensory_memory.append_context.assert_not_called()
            client.ai_sensory_memory.append_event.assert_not_called()

    async def test_group_keyword_triggers_ai_reply_when_chat_enabled(self):
        class FakeRuntime:
            def __init__(self):
                self.prompt = ""

            async def chat_async(
                self,
                context,
                prompt,
                *,
                allow_file_rag=True,
                rag_request_kind="automatic",
            ):
                self.prompt = prompt
                return SimpleNamespace(reply="关键词触发回复")

        client = self.make_client()
        with tempfile.TemporaryDirectory() as temp_directory:
            state_store = AiChatStateStore(Path(temp_directory) / "state.json")
            runtime = FakeRuntime()
            context = make_group_context("message-1", content="奈亚子在吗")
            state_store.set_enabled(context, True)
            client.command_services = CommandServices(
                message_recorder=client.message_recorder,
                ai_config=AiConfig(enabled=True),
                ai_runtime=runtime,
                ai_chat_state_store=state_store,
                ai_chat_trigger=AiChatTrigger(state_store, keywords=("奈亚子",)),
            )
            client.ai_sensory_memory = Mock()
            api = AsyncMock()

            await client._handle_message(api, context)

            self.assertEqual(runtime.prompt, "奈亚子在吗")
            api.post_group_message.assert_awaited_once()
            self.assertEqual(
                api.post_group_message.await_args.kwargs["content"],
                "关键词触发回复",
            )
            client.ai_sensory_memory.append_context.assert_called_once_with(
                context,
                identity=ANY,
            )
            client.ai_sensory_memory.append_event.assert_not_called()

    async def test_group_at_non_command_triggers_ai_reply_after_ai_enabled(self):
        class FakeRuntime:
            def __init__(self):
                self.prompt = ""

            async def chat_async(
                self,
                context,
                prompt,
                *,
                allow_file_rag=True,
                rag_request_kind="automatic",
            ):
                self.prompt = prompt
                return SimpleNamespace(reply="AT 触发回复")

        client = self.make_client()
        with tempfile.TemporaryDirectory() as temp_directory:
            state_store = AiChatStateStore(Path(temp_directory) / "state.json")
            runtime = FakeRuntime()
            client.command_services = CommandServices(
                message_recorder=client.message_recorder,
                ai_config=AiConfig(enabled=True),
                ai_runtime=runtime,
                ai_chat_state_store=state_store,
                ai_chat_trigger=AiChatTrigger(state_store, keywords=("奈亚子",)),
            )
            client.ai_sensory_memory = Mock()
            api = AsyncMock()

            enable_context = make_group_context("message-1", content=".ai on")
            await client._handle_message(api, enable_context)
            self.assertTrue(state_store.is_enabled(enable_context))

            api.reset_mock()
            client.ai_sensory_memory.reset_mock()
            at_context = make_group_context(
                "message-2",
                content="在吗",
                is_at=True,
            )

            await client._handle_message(api, at_context)

            self.assertEqual(runtime.prompt, "在吗")
            api.post_group_message.assert_awaited_once()
            self.assertEqual(
                api.post_group_message.await_args.kwargs["content"],
                "AT 触发回复",
            )
            client.ai_sensory_memory.append_context.assert_called_once_with(
                at_context,
                identity=ANY,
            )
            client.ai_sensory_memory.append_event.assert_not_called()

    async def test_dsh_reply_is_sent_to_original_message_and_receipted(self):
        client = self.make_client()
        with tempfile.TemporaryDirectory() as temp_directory:
            state_store = AiChatStateStore(Path(temp_directory) / "state.json")
            context = make_group_context(
                "message-dsh-1",
                content="奈亚子在吗",
                is_at=True,
            )
            state_store.set_enabled(context, True)
            gateway = Mock()
            gateway.generate_reply = AsyncMock(
                return_value=DshGatewayReply(
                    request_id="req_001",
                    action_id="act_001",
                    text="DSH 生成回复",
                    reply_to_message_id=context.message_id,
                    expires_at=datetime.now(timezone.utc) + timedelta(minutes=1),
                )
            )
            gateway.record_delivery = AsyncMock()
            client.ai_config = AiConfig(enabled=True, backend="dsh")
            client.command_services = CommandServices(
                message_recorder=client.message_recorder,
                ai_config=client.ai_config,
                ai_chat_state_store=state_store,
                ai_chat_trigger=AiChatTrigger(state_store, keywords=("奈亚子",)),
                dsh_gateway_client=gateway,
            )
            client.ai_sensory_memory = Mock()
            api = AsyncMock()

            await client._handle_message(api, context)

        api.post_group_message.assert_awaited_once_with(
            group_openid="group-1",
            msg_type=0,
            content="DSH 生成回复",
            msg_id="message-dsh-1",
            msg_seq=1,
        )
        gateway.record_delivery.assert_awaited_once_with(
            "act_001",
            status="sent",
            error_code=None,
            error_message=None,
        )
        client.message_recorder.get_display_name_info.assert_called_once_with(context)

    async def test_dsh_reply_is_suppressed_after_chat_state_changes(self):
        client = self.make_client()
        with tempfile.TemporaryDirectory() as temp_directory:
            state_store = AiChatStateStore(Path(temp_directory) / "state.json")
            context = make_group_context(
                "message-dsh-state-change",
                content="奈亚子在吗",
            )
            state_store.set_enabled(context, True)
            generation_started = asyncio.Event()
            release_generation = asyncio.Event()

            async def generate_reply(*_args, **_kwargs):
                generation_started.set()
                await release_generation.wait()
                return DshGatewayReply(
                    request_id="req_state_change",
                    action_id="act_state_change",
                    text="不应发送的旧回复",
                    reply_to_message_id=context.message_id,
                    expires_at=datetime.now(timezone.utc) + timedelta(minutes=1),
                )

            gateway = Mock()
            gateway.generate_reply = AsyncMock(side_effect=generate_reply)
            gateway.record_delivery = AsyncMock()
            client.ai_config = AiConfig(enabled=True, backend="dsh")
            client.command_services = CommandServices(
                message_recorder=client.message_recorder,
                ai_config=client.ai_config,
                ai_chat_state_store=state_store,
                ai_chat_trigger=AiChatTrigger(state_store, keywords=("奈亚子",)),
                dsh_gateway_client=gateway,
            )
            api = AsyncMock()

            pending = asyncio.create_task(client._handle_message(api, context))
            await asyncio.wait_for(generation_started.wait(), timeout=1)
            state_store.set_enabled(context, False)
            state_store.set_enabled(context, True)
            release_generation.set()
            await asyncio.wait_for(pending, timeout=1)

        api.post_group_message.assert_not_awaited()
        gateway.record_delivery.assert_awaited_once_with(
            "act_state_change",
            status="failed",
            error_code="chat_state_changed",
            error_message="AI chat state changed before delivery",
        )

    async def test_dsh_expired_reply_is_suppressed_and_receipted(self):
        client = self.make_client()
        with tempfile.TemporaryDirectory() as temp_directory:
            state_store = AiChatStateStore(Path(temp_directory) / "state.json")
            context = make_group_context(
                "message-dsh-expired",
                content="奈亚子在吗",
            )
            state_store.set_enabled(context, True)
            gateway = Mock()
            gateway.generate_reply = AsyncMock(
                return_value=DshGatewayReply(
                    request_id="req_expired",
                    action_id="act_expired",
                    text="不应发送的过期回复",
                    reply_to_message_id=context.message_id,
                    expires_at=datetime.now(timezone.utc) - timedelta(seconds=1),
                )
            )
            gateway.record_delivery = AsyncMock()
            client.ai_config = AiConfig(enabled=True, backend="dsh")
            client.command_services = CommandServices(
                message_recorder=client.message_recorder,
                ai_config=client.ai_config,
                ai_chat_state_store=state_store,
                ai_chat_trigger=AiChatTrigger(state_store, keywords=("奈亚子",)),
                dsh_gateway_client=gateway,
            )
            api = AsyncMock()

            await client._handle_message(api, context)

        api.post_group_message.assert_not_awaited()
        gateway.record_delivery.assert_awaited_once_with(
            "act_expired",
            status="expired",
            error_code="action_expired",
            error_message="DSH reply expired before QQ delivery",
        )

    async def test_ai_off_cancels_pending_dsh_reply(self):
        client = self.make_client()
        with tempfile.TemporaryDirectory() as temp_directory:
            state_store = AiChatStateStore(Path(temp_directory) / "state.json")
            context = make_group_context(
                "message-dsh-cancel",
                content="奈亚子在吗",
            )
            state_store.set_enabled(context, True)
            generation_started = asyncio.Event()

            async def generate_reply(*_args, **_kwargs):
                generation_started.set()
                await asyncio.Event().wait()

            gateway = Mock()
            gateway.generate_reply = AsyncMock(side_effect=generate_reply)
            gateway.record_delivery = AsyncMock()
            client.ai_config = AiConfig(enabled=True, backend="dsh")
            client.command_services = CommandServices(
                message_recorder=client.message_recorder,
                ai_config=client.ai_config,
                ai_chat_state_store=state_store,
                ai_chat_trigger=AiChatTrigger(state_store, keywords=("奈亚子",)),
                ai_chat_cancel_pending=client._cancel_pending_ai_chat_tasks,
                dsh_gateway_client=gateway,
            )
            api = AsyncMock()

            pending = asyncio.create_task(client._handle_message(api, context))
            await asyncio.wait_for(generation_started.wait(), timeout=1)
            await client._handle_message(
                api,
                make_group_context("message-ai-off", content=".ai off"),
            )
            with self.assertRaises(asyncio.CancelledError):
                await pending

        self.assertFalse(state_store.is_enabled(context))
        self.assertEqual(api.post_group_message.await_count, 1)
        self.assertIn("已关闭", api.post_group_message.await_args.kwargs["content"])
        gateway.record_delivery.assert_not_awaited()

    async def test_dsh_send_failure_records_uncertain_delivery(self):
        client = self.make_client()
        gateway = Mock()
        gateway.record_delivery = AsyncMock()
        client.command_services.dsh_gateway_client = gateway
        api = AsyncMock()
        api.post_group_message.return_value = None
        action = Action.reply_text("DSH 回复", delivery_action_id="act_001")

        with self.assertRaises(TextSendError):
            await client._execute_actions(
                api,
                make_group_context("message-dsh-1", is_at=True),
                [action],
            )

        gateway.record_delivery.assert_awaited_once_with(
            "act_001",
            status="uncertain",
            error_code="qq_TextSendError",
            error_message="QQ delivery outcome is uncertain",
        )

    async def test_dsh_receipt_failure_is_persisted_and_retried(self):
        client = self.make_client()
        with tempfile.TemporaryDirectory() as temp_directory:
            outbox = DshDeliveryOutbox(Path(temp_directory) / "delivery.sqlite3")
            outbox.initialize()
            client.dsh_delivery_outbox = outbox
            gateway = Mock()
            gateway.record_delivery = AsyncMock(
                side_effect=[RuntimeError("gateway unavailable"), None]
            )
            client.command_services.dsh_gateway_client = gateway
            api = AsyncMock()
            action = Action.reply_text("DSH 回复", delivery_action_id="act_retry")

            await client._execute_actions(
                api,
                make_group_context("message-dsh-retry", is_at=True),
                [action],
            )

            self.assertEqual(len(outbox.pending_receipts()), 1)
            await client._flush_dsh_delivery_outbox()
            self.assertEqual(outbox.pending_receipts(), [])

        self.assertEqual(gateway.record_delivery.await_count, 2)
        for recorded in gateway.record_delivery.await_args_list:
            self.assertEqual(recorded.args, ("act_retry",))
            self.assertEqual(recorded.kwargs["status"], "sent")

    async def test_tracked_dsh_action_is_not_sent_twice(self):
        client = self.make_client()
        with tempfile.TemporaryDirectory() as temp_directory:
            outbox = DshDeliveryOutbox(Path(temp_directory) / "delivery.sqlite3")
            outbox.initialize()
            outbox.stage("act_duplicate")
            client.dsh_delivery_outbox = outbox
            gateway = Mock()
            gateway.record_delivery = AsyncMock()
            client.command_services.dsh_gateway_client = gateway
            api = AsyncMock()

            await client._execute_actions(
                api,
                make_group_context("message-dsh-duplicate", is_at=True),
                [
                    Action.reply_text(
                        "不应重复发送",
                        delivery_action_id="act_duplicate",
                    )
                ],
            )

        api.post_group_message.assert_not_awaited()
        gateway.record_delivery.assert_not_awaited()

    async def test_acknowledged_dsh_action_is_not_resent_after_bot_restart(self):
        with tempfile.TemporaryDirectory() as temp_directory:
            database = Path(temp_directory) / "delivery.sqlite3"
            gateway = Mock()
            gateway.record_delivery = AsyncMock()
            api = AsyncMock()
            context = make_group_context("message-acknowledged", is_at=True)
            action = Action.reply_text("只发送一次", delivery_action_id="act_ack")
            for _ in range(2):
                client = self.make_client()
                client.dsh_delivery_outbox = DshDeliveryOutbox(database)
                client.dsh_delivery_outbox.initialize()
                client.dsh_delivery_outbox.recover_pending()
                client.command_services.dsh_gateway_client = gateway
                await client._execute_actions(api, context, [action])
                await client._execute_actions(api, context, [action])
                self.assertEqual(client.dsh_delivery_outbox.pending_receipts(), [])

        api.post_group_message.assert_awaited_once()
        gateway.record_delivery.assert_awaited_once_with(
            "act_ack", status="sent", error_code=None, error_message=None
        )

    async def test_dsh_expiry_during_staging_records_expired_receipt(self):
        with tempfile.TemporaryDirectory() as temp_directory:
            client = self.make_client()
            outbox = DshDeliveryOutbox(Path(temp_directory) / "delivery.sqlite3")
            outbox.initialize()
            client.dsh_delivery_outbox = outbox
            gateway = Mock()
            gateway.record_delivery = AsyncMock()
            client.command_services.dsh_gateway_client = gateway
            api = AsyncMock()
            now = datetime(2026, 10, 18, tzinfo=timezone.utc)
            expires_at = now + timedelta(seconds=1)
            action = Action.reply_text(
                "过期回复", delivery_action_id="act_stage_expired", expires_at=expires_at
            )
            original_stage = outbox.stage
            with patch("nyar_bot.adapters.qq_message.datetime") as clock:
                clock.now.return_value = now

                def slow_stage(action_id):
                    staged = original_stage(action_id)
                    clock.now.return_value = expires_at
                    return staged

                with patch.object(outbox, "stage", side_effect=slow_stage):
                    await client._execute_actions(
                        api, make_group_context("message-stage-expired"), [action]
                    )

            self.assertEqual(outbox.pending_receipts(), [])
            self.assertFalse(outbox.stage("act_stage_expired"))
            self.assertEqual(outbox.recover_pending(), 0)

        api.post_group_message.assert_not_awaited()
        client.message_recorder.record_replay_reply.assert_not_called()
        gateway.record_delivery.assert_awaited_once_with(
            "act_stage_expired", status="expired", error_code="action_expired",
            error_message="DSH reply expired before QQ delivery",
        )

    async def test_dsh_session_reset_cancels_generation_before_gateway_reset(self):
        client = self.make_client()
        client.ai_config = AiConfig(enabled=True, backend="dsh")
        client._cancel_pending_ai_chat_tasks = Mock()
        gateway = Mock()
        gateway.reset_session = AsyncMock(return_value=1)
        client.command_services.dsh_gateway_client = gateway
        context = make_group_context("message-reset", content=".ai reset")

        await client._reset_dsh_session(context)

        client._cancel_pending_ai_chat_tasks.assert_called_once_with(context)
        gateway.reset_session.assert_awaited_once_with(context)

    def test_dsh_backend_disables_proactive_group_tracker(self):
        client = self.make_client()
        client.ai_config = AiConfig(
            enabled=True,
            backend="dsh",
            proactive_reply_enabled=True,
        )

        self.assertIsNone(client._build_ai_proactive_group_tracker())

    async def test_proactive_reply_runs_once_only_after_new_group_message(self):
        class FakeRuntime:
            def __init__(self):
                self.prompts: list[str] = []
                self.allow_file_rag_values: list[bool] = []
                self.rag_request_kinds: list[str] = []

            async def chat_async(
                self,
                context,
                prompt,
                *,
                allow_file_rag=True,
                rag_request_kind="automatic",
            ):
                self.prompts.append(prompt)
                self.allow_file_rag_values.append(allow_file_rag)
                self.rag_request_kinds.append(rag_request_kind)
                return SimpleNamespace(reply="主动回复")

        client = self.make_client()
        with tempfile.TemporaryDirectory() as temp_directory:
            state_store = AiChatStateStore(Path(temp_directory) / "state.json")
            runtime = FakeRuntime()
            context = make_group_context("message-1", content="今天聊点什么")
            state_store.set_enabled(context, True)
            client.ai_config = AiConfig(
                enabled=True,
                proactive_reply_interval_seconds=300,
                proactive_reply_prompt="主动接话提示",
            )
            client.ai_proactive_group_tracker = AiProactiveGroupTracker()
            client.ai_group_apis = {}
            client.command_services = CommandServices(
                message_recorder=client.message_recorder,
                ai_config=client.ai_config,
                ai_runtime=runtime,
                ai_chat_state_store=state_store,
            )
            client.ai_sensory_memory = Mock()
            api = AsyncMock()

            await client._handle_message(api, context)
            api.post_group_message.assert_not_awaited()

            await client._run_ai_proactive_reply_once()

            api.post_group_message.assert_awaited_once()
            self.assertEqual(
                api.post_group_message.await_args.kwargs["content"],
                "主动回复",
            )
            self.assertNotIn("msg_id", api.post_group_message.await_args.kwargs)
            self.assertEqual(runtime.prompts, ["主动接话提示"])
            self.assertEqual(runtime.allow_file_rag_values, [False])
            self.assertEqual(runtime.rag_request_kinds, ["proactive"])
            reply_context, content = (
                client.message_recorder.record_replay_reply.call_args.args
            )
            self.assertEqual(content, "主动回复")
            self.assertEqual(reply_context.group_id, "group-1")

            await client._run_ai_proactive_reply_once()

            api.post_group_message.assert_awaited_once()

    async def test_proactive_reply_skips_group_without_new_message(self):
        client = self.make_client()
        with tempfile.TemporaryDirectory() as temp_directory:
            state_store = AiChatStateStore(Path(temp_directory) / "state.json")
            context = make_group_context("message-1", content="安静")
            state_store.set_enabled(context, True)
            client.ai_config = AiConfig(enabled=True)
            client.ai_proactive_group_tracker = AiProactiveGroupTracker()
            client.ai_group_apis = {"group-1": AsyncMock()}
            client.command_services = CommandServices(
                message_recorder=client.message_recorder,
                ai_config=client.ai_config,
                ai_chat_state_store=state_store,
            )

            await client._run_ai_proactive_reply_once()

            client.ai_group_apis["group-1"].post_group_message.assert_not_awaited()

    async def test_proactive_reply_does_not_use_messages_seen_while_ai_off(self):
        client = self.make_client()
        with tempfile.TemporaryDirectory() as temp_directory:
            state_store = AiChatStateStore(Path(temp_directory) / "state.json")
            client.ai_config = AiConfig(enabled=True)
            client.ai_proactive_group_tracker = AiProactiveGroupTracker()
            client.ai_group_apis = {}
            client.command_services = CommandServices(
                message_recorder=client.message_recorder,
                ai_config=client.ai_config,
                ai_chat_state_store=state_store,
            )
            client.ai_sensory_memory = Mock()
            api = AsyncMock()
            context = make_group_context("message-1", content="AI 还没开启")

            await client._handle_message(api, context)
            state_store.set_enabled(context, True)
            await client._run_ai_proactive_reply_once()

            api.post_group_message.assert_not_awaited()

    async def test_command_result_memory_depends_on_ai_chat_enabled(self):
        client = self.make_client()
        client.ai_sensory_memory = Mock()
        api = AsyncMock()
        context = make_group_context("message-1", content=".r 1d1")

        await client._handle_message(api, context)

        client.ai_sensory_memory.append_context.assert_not_called()
        client.ai_sensory_memory.append_event.assert_not_called()

        client = self.make_client()
        with tempfile.TemporaryDirectory() as temp_directory:
            state_store = AiChatStateStore(Path(temp_directory) / "state.json")
            context = make_group_context("message-2", content=".r 1d1")
            state_store.set_enabled(context, True)
            client.command_services = CommandServices(
                message_recorder=client.message_recorder,
                ai_config=AiConfig(enabled=True),
                ai_chat_state_store=state_store,
            )
            client.ai_sensory_memory = Mock()
            api = AsyncMock()

            await client._handle_message(api, context)

        client.ai_sensory_memory.append_context.assert_called_once_with(
            context,
            identity=ANY,
        )
        event_context, event_content = client.ai_sensory_memory.append_event.call_args.args
        self.assertIs(event_context, context)
        self.assertIn("执行 .r", event_content)
        self.assertIn("命令结果", event_content)
        self.assertIn("1d1", event_content)

    async def test_help_result_is_not_recorded_as_ai_sensory_event(self):
        client = self.make_client()
        with tempfile.TemporaryDirectory() as temp_directory:
            state_store = AiChatStateStore(Path(temp_directory) / "state.json")
            context = make_group_context("message-1", content=".help")
            state_store.set_enabled(context, True)
            client.command_services = CommandServices(
                message_recorder=client.message_recorder,
                ai_config=AiConfig(enabled=True),
                ai_chat_state_store=state_store,
            )
            client.ai_sensory_memory = Mock()
            api = AsyncMock()

            await client._handle_message(api, context)

            client.ai_sensory_memory.append_context.assert_called_once_with(
                context,
                identity=ANY,
            )
            client.ai_sensory_memory.append_event.assert_not_called()

    async def test_image_upload_failure_replies_with_template(self):
        client = self.make_client()
        client.command_services.reply_templates.templates["system.image_failed"] = (
            "IMAGE FAILED: {error_type}"
        )
        api = AsyncMock()
        api.post_group_file.return_value = None
        context = make_group_context("message-1", content=".pic")

        with patch(
            "nyar_bot.bot.dispatch_message_async",
            new=AsyncMock(
                return_value=[
                    Action.send_image("随机图片：", "https://example.com/a.jpg")
                ]
            ),
        ):
            await client._handle_message(api, context)

        api.post_group_message.assert_awaited_once_with(
            group_openid="group-1",
            msg_type=0,
            content="IMAGE FAILED: ImageUploadError",
            msg_id="message-1",
            msg_seq=1,
        )

    async def test_record_failure_replies_instead_of_escaping(self):
        client = self.make_client()
        client.message_recorder.record.side_effect = RuntimeError("storage failed")
        api = AsyncMock()

        await client._handle_message(api, make_group_context("message-1", content=".r 1d1"))

        self.assertEqual(
            api.post_group_message.await_args.kwargs["content"],
            "消息记录失败，请稍后重试。",
        )

    async def test_dispatch_failure_replies_instead_of_escaping(self):
        client = self.make_client()
        api = AsyncMock()

        with patch(
            "nyar_bot.bot.dispatch_message_async",
            new=AsyncMock(side_effect=RuntimeError("dispatch failed")),
        ):
            await client._handle_message(api, make_group_context("message-1", content=".r 1d1"))

        self.assertEqual(
            api.post_group_message.await_args.kwargs["content"],
            "消息处理失败，请稍后重试。",
        )

    async def test_action_failure_attempts_a_fallback_reply(self):
        client = self.make_client()
        api = AsyncMock()
        api.post_group_message.side_effect = [
            None,
            {"id": "fallback-message"},
        ]

        with patch(
            "nyar_bot.bot.dispatch_message_async",
            new=AsyncMock(return_value=[Action.reply_text("正常回复")]),
        ):
            await client._handle_message(api, make_group_context("message-1", content=".r 1d1"))

        self.assertEqual(api.post_group_message.await_count, 2)
        self.assertEqual(
            api.post_group_message.await_args_list[1].kwargs["content"],
            "回复发送失败，请稍后重试。",
        )

    async def test_fallback_send_failure_is_swallowed_after_logging(self):
        client = self.make_client()
        api = AsyncMock()
        api.post_group_message.side_effect = RuntimeError("network unavailable")

        with patch(
            "nyar_bot.bot.dispatch_message_async",
            new=AsyncMock(return_value=[Action.reply_text("正常回复")]),
        ):
            await client._handle_message(api, make_group_context("message-1", content=".r 1d1"))

        self.assertEqual(api.post_group_message.await_count, 2)

    def test_command_event_summary_ignores_active_send_text(self):
        context = make_group_context("message-1", content=".rh 1d1")

        summary = build_command_event_summary(
            context,
            [
                Action.send_text("private", "member-1", "私密暗骰结果：1"),
                Action.reply_text("暗骰已私聊发送"),
            ],
        )

        self.assertIn("暗骰已私聊发送", summary)
        self.assertNotIn("私密暗骰结果", summary)


if __name__ == "__main__":
    unittest.main()
