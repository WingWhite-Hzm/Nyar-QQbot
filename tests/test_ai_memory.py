import tempfile
import unittest
from pathlib import Path

from nyar_bot.ai.memory import (
    SensoryMemoryStore,
    ShortTermMemoryStore,
    memory_identity_from_context,
    render_memory_records,
)
from nyar_bot.core.context import MessageContext


def make_context(content: str, message_id: str = "message-1") -> MessageContext:
    return MessageContext(
        chat_type="group",
        event_type="test",
        chat_id="group-1",
        group_id="group-1",
        user_id="user-1",
        content=content,
        clean_content=content,
        message_id=message_id,
        timestamp="2026-07-09T16:00:00",
    )


class AiMemoryTest(unittest.TestCase):
    def setUp(self):
        self.temp_directory = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp_directory.name)

    def tearDown(self):
        self.temp_directory.cleanup()

    def test_sensory_memory_keeps_recent_entries(self):
        store = SensoryMemoryStore(
            self.directory / "sensory.json",
            max_entries=2,
            max_chars=1000,
        )

        store.append_context(make_context("第一条", "m1"))
        store.append_context(make_context("第二条", "m2"))
        store.append_context(make_context("第三条", "m3"))

        entries = store.recent()
        self.assertEqual([entry["content"] for entry in entries], ["第二条", "第三条"])

    def test_sensory_memory_trims_by_character_count(self):
        store = SensoryMemoryStore(
            self.directory / "sensory.json",
            max_entries=5,
            max_chars=6,
        )

        store.append_context(make_context("1234", "m1"))
        store.append_context(make_context("5678", "m2"))

        entries = store.recent()
        self.assertEqual([entry["content"] for entry in entries], ["5678"])

    def test_short_term_memory_records_ai_exchange(self):
        store = ShortTermMemoryStore(
            self.directory / "short.json",
            max_entries=10,
            max_chars=1000,
        )

        store.append_exchange(
            make_context(".ai 你好", "m1"),
            prompt="你好",
            reply="你好，我是本地 AI。",
        )

        entries = store.recent()
        self.assertEqual([entry["role"] for entry in entries], ["user", "assistant"])
        self.assertEqual(entries[0]["content"], "你好")
        self.assertEqual(entries[1]["content"], "你好，我是本地 AI。")

    def test_render_memory_records_can_exclude_current_message(self):
        store = SensoryMemoryStore(
            self.directory / "sensory.json",
            max_entries=5,
            max_chars=1000,
        )
        store.append_context(make_context("旧消息", "old"))
        store.append_context(make_context(".ai 当前问题", "current"))

        rendered = store.render_recent(limit=5, exclude_message_id="current")

        self.assertIn("旧消息", rendered)
        self.assertNotIn("当前问题", rendered)

    def test_render_memory_records_uses_readable_speaker_text(self):
        rendered = render_memory_records(
            [
                {
                    "role": "assistant",
                    "content": "回答",
                    "timestamp": "2026-07-09T16:00:01",
                }
            ]
        )

        self.assertIn("AI：回答", rendered)

    def test_sensory_memory_can_record_command_event(self):
        store = SensoryMemoryStore(
            self.directory / "sensory.json",
            max_entries=5,
            max_chars=1000,
        )
        context = make_context(".r 1d1", "m1")
        identity = memory_identity_from_context(
            context,
            display_name="阿尔文",
            display_name_source="group_nickname",
        )

        store.append_event(
            context,
            "执行 .r，命令结果：1d1=1",
            identity=identity,
        )

        rendered = store.render_recent(limit=5)
        entries = store.recent()
        self.assertEqual(entries[0]["role"], "event")
        self.assertIn("事件（阿尔文（内部用户 U-", rendered)
        self.assertIn("执行 .r，命令结果：1d1=1", rendered)
        self.assertNotIn("user-1", rendered)

    def test_sensory_memory_renders_fallback_name_without_openid(self):
        store = SensoryMemoryStore(
            self.directory / "sensory.json",
            max_entries=5,
            max_chars=1000,
        )

        store.append_context(make_context("普通消息", "m1"))

        rendered = store.render_recent(limit=5)
        self.assertIn("这位用户（内部用户 U-", rendered)
        self.assertNotIn("user-1", rendered)


if __name__ == "__main__":
    unittest.main()
