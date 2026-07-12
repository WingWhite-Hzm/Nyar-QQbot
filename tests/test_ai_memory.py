import tempfile
import unittest
from pathlib import Path

from nyar_bot.ai.memory import (
    SensoryMemoryStore,
    ShortTermMemoryStore,
    allowed_memory_scope_keys_from_context,
    build_sensory_memory_store,
    build_short_term_memory_store,
    memory_identity_from_context,
    render_memory_records,
)
from nyar_bot.config import AiConfig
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


def make_private_context(content: str, message_id: str = "message-1") -> MessageContext:
    return MessageContext(
        chat_type="private",
        event_type="test",
        chat_id="user-1",
        private_id="user-1",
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

    def test_recent_can_exclude_multiple_message_ids(self):
        store = SensoryMemoryStore(
            self.directory / "sensory.json",
            max_entries=5,
            max_chars=1000,
        )

        store.append_context(make_context("old ai command", "m1"))
        store.append_context(make_context("normal message", "m2"))

        entries = store.recent(exclude_message_ids={"m1"})

        self.assertEqual([entry["content"] for entry in entries], ["normal message"])

    def test_recent_filters_by_allowed_scope(self):
        store = SensoryMemoryStore(
            self.directory / "sensory.json",
            max_entries=10,
            max_chars=1000,
        )
        group_context = make_context("群聊内容", "group-message")
        private_context = make_private_context("私聊内容", "private-message")
        store.append_context(group_context)
        store.append_context(private_context)

        private_entries = store.recent(
            allowed_scope_keys=allowed_memory_scope_keys_from_context(private_context)
        )

        self.assertEqual([entry["content"] for entry in private_entries], ["私聊内容"])
        self.assertIn("private:user:user-1", private_entries[0]["scope_keys"])
        self.assertNotIn("群聊内容", render_memory_records(private_entries))

    def test_render_memory_records_respects_prompt_char_budget(self):
        rendered = render_memory_records(
            [
                {"role": "user", "content": "old memory", "message_id": "m1"},
                {"role": "user", "content": "latest memory", "message_id": "m2"},
            ],
            max_chars=45,
        )

        self.assertNotIn("old memory", rendered)
        self.assertIn("latest memory", rendered)

    def test_render_memory_records_returns_empty_when_budget_is_zero(self):
        rendered = render_memory_records(
            [{"role": "user", "content": "memory", "message_id": "m1"}],
            max_chars=0,
        )

        self.assertEqual(rendered, "")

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

    def test_short_term_memory_compacts_old_entries_before_trimming(self):
        store = ShortTermMemoryStore(
            self.directory / "short.json",
            max_entries=4,
            max_chars=1000,
            compact_recent_entries=2,
            summary_max_chars=300,
        )

        store.append_exchange(make_context(".ai first", "m1"), prompt="first prompt", reply="first reply")
        store.append_exchange(make_context(".ai second", "m2"), prompt="second prompt", reply="second reply")
        store.append_exchange(make_context(".ai third", "m3"), prompt="third prompt", reply="third reply")

        entries = store.recent()
        self.assertLessEqual(len(entries), 4)
        self.assertEqual(entries[0]["role"], "summary")
        self.assertIn("first prompt", entries[0]["content"])
        self.assertIn("second prompt", entries[0]["content"])
        self.assertEqual(entries[-2]["content"], "third prompt")
        self.assertEqual(entries[-1]["content"], "third reply")

    def test_short_term_memory_prompt_render_compresses_older_context(self):
        store = ShortTermMemoryStore(
            self.directory / "short.json",
            max_entries=10,
            max_chars=2000,
            summary_max_chars=240,
        )

        store.append_exchange(make_context(".ai first", "m1"), prompt="first prompt", reply="first reply")
        store.append_exchange(make_context(".ai second", "m2"), prompt="second prompt", reply="second reply")
        store.append_exchange(make_context(".ai third", "m3"), prompt="third prompt", reply="third reply")

        rendered = store.render_recent_for_prompt(
            limit=10,
            max_chars=500,
            recent_entries=2,
        )

        self.assertIn("短时记忆摘要", rendered)
        self.assertIn("first prompt", rendered)
        self.assertIn("second prompt", rendered)
        self.assertIn("third prompt", rendered)
        self.assertIn("third reply", rendered)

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

    def test_sensory_memory_can_use_sqlite_backend_from_config(self):
        config = AiConfig(
            rolling_memory_backend="sqlite",
            memory_sqlite_path=str(self.directory / "memory.sqlite3"),
            sensory_memory_path=str(self.directory / "unused_sensory.json"),
            short_term_memory_path=str(self.directory / "unused_short.json"),
        )
        store = build_sensory_memory_store(config)

        store.append_context(make_context("SQLite 感觉记忆", "sqlite-sensory"))
        entries = store.recent()

        self.assertEqual(entries[0]["content"], "SQLite 感觉记忆")
        self.assertFalse((self.directory / "unused_sensory.json").exists())

    def test_short_term_memory_can_use_sqlite_backend_from_config(self):
        config = AiConfig(
            rolling_memory_backend="sqlite",
            memory_sqlite_path=str(self.directory / "memory.sqlite3"),
            sensory_memory_path=str(self.directory / "unused_sensory.json"),
            short_term_memory_path=str(self.directory / "unused_short.json"),
        )
        store = build_short_term_memory_store(config)

        store.append_exchange(
            make_context(".ai sqlite", "sqlite-short"),
            prompt="sqlite prompt",
            reply="sqlite reply",
        )
        entries = store.recent()

        self.assertEqual([entry["content"] for entry in entries], ["sqlite prompt", "sqlite reply"])
        self.assertFalse((self.directory / "unused_short.json").exists())


if __name__ == "__main__":
    unittest.main()
