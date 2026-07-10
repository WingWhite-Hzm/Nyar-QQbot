import tempfile
import unittest
from pathlib import Path

from nyar_bot.ai.memory import (
    GLOBAL_MEMORY_KEY,
    SensoryMemoryStore,
    ShortTermMemoryStore,
)
from nyar_bot.ai.prompt_builder import (
    DynamicMemoryStore,
    PromptBuilder,
    StaticPromptStore,
)
from nyar_bot.config import AiConfig


class PromptBuilderTest(unittest.TestCase):
    def setUp(self):
        self.temp_directory = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp_directory.name)
        self.system_prompt_path = self.directory / "system.md"
        self.static_memory_path = self.directory / "static.md"
        self.long_term_memory_path = self.directory / "long_term.json"
        self.sensory_memory_path = self.directory / "sensory.json"
        self.short_term_memory_path = self.directory / "short_term.json"

    def tearDown(self):
        self.temp_directory.cleanup()

    def test_build_messages_joins_all_memory_layers(self):
        self.system_prompt_path.write_text("系统提示词", encoding="utf-8")
        self.static_memory_path.write_text("静态设定", encoding="utf-8")
        config = AiConfig(
            system_prompt_path=str(self.system_prompt_path),
            static_memory_path=str(self.static_memory_path),
            long_term_memory_path=str(self.long_term_memory_path),
            sensory_memory_path=str(self.sensory_memory_path),
            short_term_memory_path=str(self.short_term_memory_path),
        )
        dynamic_store = DynamicMemoryStore(self.long_term_memory_path)
        dynamic_store.set_memory(GLOBAL_MEMORY_KEY, "长期设定")
        sensory_store = SensoryMemoryStore(
            self.sensory_memory_path,
            max_entries=10,
            max_chars=1000,
        )
        sensory_store.append(
            {
                "role": "user",
                "content": "上一条群聊消息",
                "chat_type": "group",
                "user_id": "user-1",
                "message_id": "old-message",
            }
        )
        sensory_store.append(
            {
                "role": "user",
                "content": ".ai 当前问题",
                "chat_type": "group",
                "user_id": "user-1",
                "message_id": "current-message",
            }
        )
        short_term_store = ShortTermMemoryStore(
            self.short_term_memory_path,
            max_entries=10,
            max_chars=1000,
        )
        short_term_store.append(
            {
                "role": "assistant",
                "content": "上一轮 AI 回复",
                "message_id": "ai-message",
            }
        )

        messages = PromptBuilder(
            config,
            dynamic_store=dynamic_store,
            sensory_store=sensory_store,
            short_term_store=short_term_store,
        ).build_messages(
            "你好",
            dynamic_scope_key="group:g1",
            exclude_message_id="current-message",
        )

        self.assertEqual(messages[0].role, "system")
        self.assertIn("系统提示词", messages[0].content)
        self.assertIn("静态记忆：\n静态设定", messages[0].content)
        self.assertIn("长时记忆：\n长期设定", messages[0].content)
        self.assertIn("短时记忆：", messages[0].content)
        self.assertIn("上一轮 AI 回复", messages[0].content)
        self.assertIn("感觉记忆（最近消息）：", messages[0].content)
        self.assertIn("上一条群聊消息", messages[0].content)
        self.assertNotIn(".ai 当前问题", messages[0].content)
        self.assertEqual(messages[1].content, "你好")

    def test_build_messages_deduplicates_ai_command_from_sensory_memory(self):
        config = AiConfig(
            system_prompt_path="",
            system_prompt="system",
            static_memory_path="",
            long_term_memory_path=str(self.long_term_memory_path),
            sensory_memory_path=str(self.sensory_memory_path),
            short_term_memory_path=str(self.short_term_memory_path),
        )
        sensory_store = SensoryMemoryStore(
            self.sensory_memory_path,
            max_entries=10,
            max_chars=1000,
        )
        sensory_store.append(
            {
                "role": "user",
                "content": ".ai old prompt",
                "chat_type": "private",
                "user_id": "user-1",
                "message_id": "ai-old",
            }
        )
        sensory_store.append(
            {
                "role": "user",
                "content": "ordinary message",
                "chat_type": "private",
                "user_id": "user-1",
                "message_id": "normal-old",
            }
        )
        short_term_store = ShortTermMemoryStore(
            self.short_term_memory_path,
            max_entries=10,
            max_chars=1000,
        )
        short_term_store.append(
            {
                "role": "user",
                "content": "old prompt",
                "message_id": "ai-old",
            }
        )
        short_term_store.append(
            {
                "role": "assistant",
                "content": "old reply",
                "message_id": "ai-old",
            }
        )

        messages = PromptBuilder(
            config,
            sensory_store=sensory_store,
            short_term_store=short_term_store,
        ).build_messages("current prompt")

        self.assertIn("old prompt", messages[0].content)
        self.assertIn("old reply", messages[0].content)
        self.assertIn("ordinary message", messages[0].content)
        self.assertNotIn(".ai old prompt", messages[0].content)

    def test_system_prompt_falls_back_to_inline_config(self):
        config = AiConfig(
            system_prompt_path="",
            system_prompt="内联提示词",
            static_memory_path="",
            long_term_memory_path=str(self.long_term_memory_path),
            sensory_memory_path=str(self.sensory_memory_path),
            short_term_memory_path=str(self.short_term_memory_path),
        )

        prompt = StaticPromptStore(config).load_system_prompt()

        self.assertEqual(prompt, "内联提示词")

    def test_missing_static_memory_file_is_ignored(self):
        config = AiConfig(
            system_prompt_path="",
            static_memory_path=str(self.static_memory_path),
            long_term_memory_path=str(self.long_term_memory_path),
            sensory_memory_path=str(self.sensory_memory_path),
            short_term_memory_path=str(self.short_term_memory_path),
        )

        self.assertEqual(StaticPromptStore(config).load_static_memory(), "")

    def test_dynamic_memory_rejects_empty_scope_key(self):
        store = DynamicMemoryStore(self.long_term_memory_path)

        with self.assertRaisesRegex(ValueError, "scope_key"):
            store.set_memory("", "内容")


if __name__ == "__main__":
    unittest.main()
