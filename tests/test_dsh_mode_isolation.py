import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from nyar_bot.bot import NyarClient
from nyar_bot.config import AiConfig
from nyar_bot.core.action import Action
from nyar_bot.core.context import MessageContext


def make_context() -> MessageContext:
    return MessageContext(
        chat_type="group",
        event_type="group_at_message_create",
        chat_id="group-1",
        group_id="group-1",
        user_id="user-1",
        content="奈亚子在吗",
        clean_content="奈亚子在吗",
        message_id="message-1",
        is_at=True,
    )


class DshModeIsolationTest(unittest.TestCase):
    def test_client_initialization_skips_all_legacy_ai_components(self):
        with tempfile.TemporaryDirectory() as temp_directory:
            root = Path(temp_directory)
            config = AiConfig(
                enabled=True,
                backend="dsh",
                chat_state_path=str(root / "chat-state.json"),
                sensory_memory_path=str(root / "sensory.json"),
                short_term_memory_path=str(root / "short-term.json"),
                long_term_memory_path=str(root / "long-term.json"),
                long_term_memory_candidate_path=str(root / "candidates.json"),
                memory_maintenance_state_path=str(root / "maintenance.json"),
                memory_maintenance_enabled=True,
                proactive_reply_enabled=True,
            )
            with (
                patch("nyar_bot.bot.botpy.Client.__init__", return_value=None),
                patch("nyar_bot.bot.RLock") as lock_factory,
                patch("nyar_bot.bot.build_sensory_memory_store") as sensory_builder,
                patch("nyar_bot.bot.build_short_term_memory_store") as short_builder,
                patch("nyar_bot.bot.AiRuntime") as runtime_factory,
                patch("nyar_bot.bot.AiTaskManager") as task_manager_factory,
                patch("nyar_bot.bot.MemoryMaintenanceService") as maintenance_factory,
            ):
                client = NyarClient(
                    intents=Mock(),
                    admin_openid="admin-1",
                    ai_config=config,
                    message_recorder=Mock(),
                    deduplicator=Mock(),
                )

            lock_factory.assert_not_called()
            sensory_builder.assert_not_called()
            short_builder.assert_not_called()
            runtime_factory.assert_not_called()
            task_manager_factory.assert_not_called()
            maintenance_factory.assert_not_called()
            self.assertIsNone(client.ai_task_lock)
            self.assertIsNone(client.ai_sensory_memory)
            self.assertIsNone(client.ai_short_term_memory)
            self.assertIsNone(client.command_services.ai_runtime)
            self.assertIsNone(client.command_services.ai_task_manager)
            self.assertIsNone(client.ai_memory_maintenance)
            self.assertIsNone(client.ai_proactive_group_tracker)
            self.assertIsNotNone(client.command_services.ai_chat_state_store)
            self.assertIsNotNone(client.command_services.ai_chat_trigger)
            self.assertIsNotNone(client.command_services.dsh_gateway_client)
            self.assertEqual(list(root.iterdir()), [])

    def test_dsh_mode_defensively_blocks_legacy_tasks_and_memory_writes(self):
        client = object.__new__(NyarClient)
        client.ai_config = AiConfig(
            enabled=True,
            backend="dsh",
            memory_collect_only_when_chat_enabled=False,
        )
        client.ai_sensory_memory = Mock()
        client.ai_memory_maintenance = Mock()
        client.ai_memory_maintenance_task = None
        client.ai_proactive_group_tracker = Mock()
        client.ai_proactive_reply_task = None
        client.ai_group_apis = {}
        context = make_context()

        client._start_memory_maintenance()
        client._start_ai_proactive_replies()
        client._mark_memory_activity()
        client._remember_group_api(Mock(), context)
        client._record_ai_sensory_memory(context, Mock())
        client._record_ai_command_event_memory(
            context,
            [Action.reply_text("不应写入旧记忆")],
            Mock(),
        )

        self.assertIsNone(client.ai_memory_maintenance_task)
        self.assertIsNone(client.ai_proactive_reply_task)
        client.ai_memory_maintenance.mark_activity.assert_not_called()
        client.ai_sensory_memory.append_context.assert_not_called()
        client.ai_sensory_memory.append_event.assert_not_called()
        self.assertEqual(client.ai_group_apis, {})
        self.assertFalse(client._should_collect_ai_memory(context))


if __name__ == "__main__":
    unittest.main()
