import tempfile
import unittest
from pathlib import Path

from nyar_bot.ai.maintenance import (
    MemoryMaintenanceService,
    MemoryMaintenanceStateStore,
)
from nyar_bot.ai.memory import SensoryMemoryStore, ShortTermMemoryStore
from nyar_bot.core.context import MessageContext


def make_context(content: str, message_id: str) -> MessageContext:
    return MessageContext(
        chat_type="group",
        event_type="test",
        chat_id="group-1",
        group_id="group-1",
        user_id="user-1",
        content=content,
        clean_content=content,
        message_id=message_id,
        timestamp=f"2026-07-10T12:00:0{message_id[-1]}",
    )


class MemoryMaintenanceServiceTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp_directory = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp_directory.name)
        self.sensory_store = SensoryMemoryStore(
            self.directory / "sensory.json",
            max_entries=20,
            max_chars=4000,
        )
        self.short_term_store = ShortTermMemoryStore(
            self.directory / "short.json",
            max_entries=20,
            max_chars=4000,
        )
        self.state_store = MemoryMaintenanceStateStore(
            self.directory / "maintenance_state.json",
        )

    def tearDown(self):
        self.temp_directory.cleanup()

    def make_service(self, **overrides) -> MemoryMaintenanceService:
        values = {
            "sensory_store": self.sensory_store,
            "short_term_store": self.short_term_store,
            "state_store": self.state_store,
            "interval_seconds": 1,
            "idle_seconds": 0,
            "batch_entries": 10,
            "min_entries": 2,
            "summary_max_chars": 600,
        }
        values.update(overrides)
        return MemoryMaintenanceService(**values)

    def test_run_once_summarizes_new_sensory_memory(self):
        self.sensory_store.append_context(make_context("first sensory", "m1"))
        self.sensory_store.append_context(make_context("second sensory", "m2"))
        service = self.make_service()

        result = service.run_once()

        self.assertTrue(result.summary_written)
        self.assertEqual(result.processed_count, 2)
        entries = self.short_term_store.recent()
        self.assertEqual(entries[0]["role"], "summary")
        self.assertIn("后台整理的感觉记忆摘要", entries[0]["content"])
        self.assertIn("first sensory", entries[0]["content"])
        self.assertIn("second sensory", entries[0]["content"])

    def test_run_once_uses_checkpoint_to_avoid_duplicate_summary(self):
        self.sensory_store.append_context(make_context("first sensory", "m1"))
        self.sensory_store.append_context(make_context("second sensory", "m2"))
        service = self.make_service()

        first_result = service.run_once()
        second_result = service.run_once()

        self.assertTrue(first_result.summary_written)
        self.assertFalse(second_result.summary_written)
        self.assertEqual(len(self.short_term_store.recent()), 1)

    async def test_run_once_if_idle_skips_when_recently_active(self):
        self.sensory_store.append_context(make_context("first sensory", "m1"))
        self.sensory_store.append_context(make_context("second sensory", "m2"))
        service = self.make_service(idle_seconds=3600)
        service.mark_activity()

        result = await service.run_once_if_idle()

        self.assertFalse(result.summary_written)
        self.assertEqual(self.short_term_store.recent(), [])


if __name__ == "__main__":
    unittest.main()
