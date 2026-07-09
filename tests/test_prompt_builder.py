import tempfile
import unittest
from pathlib import Path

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
        self.dynamic_memory_path = self.directory / "dynamic.json"

    def tearDown(self):
        self.temp_directory.cleanup()

    def test_build_messages_joins_prompt_static_and_dynamic_memory(self):
        self.system_prompt_path.write_text("系统提示词", encoding="utf-8")
        self.static_memory_path.write_text("静态设定", encoding="utf-8")
        config = AiConfig(
            system_prompt_path=str(self.system_prompt_path),
            static_memory_path=str(self.static_memory_path),
            dynamic_memory_path=str(self.dynamic_memory_path),
        )
        dynamic_store = DynamicMemoryStore(self.dynamic_memory_path)
        dynamic_store.set_memory("group:g1", "动态摘要")

        messages = PromptBuilder(config, dynamic_store=dynamic_store).build_messages(
            "你好",
            dynamic_scope_key="group:g1",
        )

        self.assertEqual(messages[0].role, "system")
        self.assertIn("系统提示词", messages[0].content)
        self.assertIn("静态记忆：\n静态设定", messages[0].content)
        self.assertIn("动态记忆：\n动态摘要", messages[0].content)
        self.assertEqual(messages[1].content, "你好")

    def test_system_prompt_falls_back_to_inline_config(self):
        config = AiConfig(
            system_prompt_path="",
            system_prompt="内联提示词",
            static_memory_path="",
            dynamic_memory_path=str(self.dynamic_memory_path),
        )

        prompt = StaticPromptStore(config).load_system_prompt()

        self.assertEqual(prompt, "内联提示词")

    def test_missing_static_memory_file_is_ignored(self):
        config = AiConfig(
            system_prompt_path="",
            static_memory_path=str(self.static_memory_path),
            dynamic_memory_path=str(self.dynamic_memory_path),
        )

        self.assertEqual(StaticPromptStore(config).load_static_memory(), "")

    def test_dynamic_memory_rejects_empty_scope_key(self):
        store = DynamicMemoryStore(self.dynamic_memory_path)

        with self.assertRaisesRegex(ValueError, "scope_key"):
            store.set_memory("", "内容")


if __name__ == "__main__":
    unittest.main()
