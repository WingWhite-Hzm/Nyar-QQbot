import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from nyar_bot.ai.memory import (
    GLOBAL_MEMORY_KEY,
    SensoryMemoryStore,
    ShortTermMemoryStore,
)
from nyar_bot.ai.prompt_builder import (
    DynamicMemoryStore,
    PromptBuildError,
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
            long_term_memory_prompt_chars=6000,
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
            exclude_message_id="current-message",
        )

        self.assertEqual(messages[0].role, "system")
        self.assertIn("系统提示词", messages[0].content)
        self.assertIn("静态记忆：\n静态设定", messages[0].content)
        self.assertIn("长时记忆：\n- 全局：长期设定", messages[0].content)
        self.assertIn("短时记忆：", messages[0].content)
        self.assertIn("上一轮 AI 回复", messages[0].content)
        self.assertIn("感觉记忆（最近消息）：", messages[0].content)
        self.assertIn("上一条群聊消息", messages[0].content)
        self.assertNotIn(".ai 当前问题", messages[0].content)
        self.assertEqual(messages[1].content, "你好")

    def test_default_config_skips_long_term_memory_in_prompt(self):
        config = AiConfig(
            system_prompt_path="",
            system_prompt="system",
            static_memory_path="",
            long_term_memory_path=str(self.long_term_memory_path),
            sensory_memory_path=str(self.sensory_memory_path),
            short_term_memory_path=str(self.short_term_memory_path),
        )
        dynamic_store = DynamicMemoryStore(self.long_term_memory_path)
        dynamic_store.set_memory(GLOBAL_MEMORY_KEY, "暂不进入回复的长期设定")

        messages = PromptBuilder(config, dynamic_store=dynamic_store).build_messages("你好")

        self.assertNotIn("长时记忆：", messages[0].content)
        self.assertNotIn("暂不进入回复的长期设定", messages[0].content)

    def test_build_messages_deduplicates_ai_command_from_sensory_memory(self):
        config = AiConfig(
            system_prompt_path="",
            system_prompt="system",
            static_memory_path="",
            long_term_memory_path=str(self.long_term_memory_path),
            long_term_memory_prompt_chars=6000,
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

    def test_build_messages_reads_long_term_memory_from_allowed_scopes(self):
        config = AiConfig(
            system_prompt_path="",
            system_prompt="system",
            static_memory_path="",
            long_term_memory_path=str(self.long_term_memory_path),
            long_term_memory_prompt_chars=6000,
            sensory_memory_path=str(self.sensory_memory_path),
            short_term_memory_path=str(self.short_term_memory_path),
        )
        dynamic_store = DynamicMemoryStore(self.long_term_memory_path)
        dynamic_store.set_memory(GLOBAL_MEMORY_KEY, "全局骰娘设定")
        dynamic_store.set_memory("group:group-1", "当前群聊长期设定")
        dynamic_store.set_memory("private:user-1", "不应泄漏的私聊记忆")

        messages = PromptBuilder(config, dynamic_store=dynamic_store).build_messages(
            "看看当前设定",
            allowed_scope_keys=("group:group-1",),
        )

        self.assertIn("全局：全局骰娘设定", messages[0].content)
        self.assertIn("当前群聊：当前群聊长期设定", messages[0].content)
        self.assertNotIn("不应泄漏的私聊记忆", messages[0].content)

    def test_build_messages_ranks_long_term_memory_by_query_relevance(self):
        config = AiConfig(
            system_prompt_path="",
            system_prompt="system",
            static_memory_path="",
            long_term_memory_path=str(self.long_term_memory_path),
            long_term_memory_prompt_entries=1,
            long_term_memory_prompt_chars=6000,
            sensory_memory_path=str(self.sensory_memory_path),
            short_term_memory_path=str(self.short_term_memory_path),
        )
        dynamic_store = DynamicMemoryStore(self.long_term_memory_path)
        dynamic_store.set_memory(GLOBAL_MEMORY_KEY, "通用骰娘设定")
        dynamic_store.set_memory("group:group-1", "本群调查员偏好线索整理")

        messages = PromptBuilder(config, dynamic_store=dynamic_store).build_messages(
            "调查员有什么偏好",
            allowed_scope_keys=("group:group-1",),
        )

        self.assertIn("本群调查员偏好线索整理", messages[0].content)
        self.assertNotIn("通用骰娘设定", messages[0].content)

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

    def test_prompt_builder_can_read_long_term_memory_from_sqlite_backend(self):
        sqlite_path = self.directory / "memory.sqlite3"
        config = AiConfig(
            system_prompt_path="",
            system_prompt="系统提示词",
            static_memory_path="",
            long_term_memory_backend="sqlite",
            long_term_memory_path=str(self.long_term_memory_path),
            long_term_memory_prompt_chars=6000,
            memory_sqlite_path=str(sqlite_path),
            sensory_memory_path=str(self.sensory_memory_path),
            short_term_memory_path=str(self.short_term_memory_path),
        )
        DynamicMemoryStore.from_config(config).set_memory(
            GLOBAL_MEMORY_KEY,
            "SQLite 长时设定",
        )

        messages = PromptBuilder(config).build_messages("你好")

        self.assertIn("长时记忆：\n- 全局：SQLite 长时设定", messages[0].content)

    def test_sqlite_long_term_memory_uses_allowed_scopes(self):
        sqlite_path = self.directory / "memory.sqlite3"
        config = AiConfig(
            system_prompt_path="",
            system_prompt="系统提示词",
            static_memory_path="",
            long_term_memory_backend="sqlite",
            long_term_memory_path=str(self.long_term_memory_path),
            long_term_memory_prompt_chars=6000,
            memory_sqlite_path=str(sqlite_path),
            sensory_memory_path=str(self.sensory_memory_path),
            short_term_memory_path=str(self.short_term_memory_path),
        )
        dynamic_store = DynamicMemoryStore.from_config(config)
        dynamic_store.set_memory(GLOBAL_MEMORY_KEY, "SQLite 全局设定")
        dynamic_store.set_memory("group:group-1", "SQLite 群聊设定")
        dynamic_store.set_memory("private:user-1", "SQLite 私聊秘密")

        messages = PromptBuilder(config).build_messages(
            "看看当前设定",
            allowed_scope_keys=("group:group-1",),
        )

        self.assertIn("SQLite 全局设定", messages[0].content)
        self.assertIn("SQLite 群聊设定", messages[0].content)
        self.assertNotIn("SQLite 私聊秘密", messages[0].content)

    def test_hybrid_memory_retriever_requires_all_three_rag_switches(self):
        retriever = object()
        enabled = AiConfig(
            rag_enabled=True,
            rag_memory_enabled=True,
            rag_retrieval_mode="hybrid",
            long_term_memory_path=str(self.long_term_memory_path),
        )
        with patch(
            "nyar_bot.ai.prompt_builder.build_knowledge_retrieval_components",
            return_value=SimpleNamespace(hybrid_retriever=retriever),
        ) as build_components:
            store = DynamicMemoryStore.from_config(enabled)

        self.assertIs(store.hybrid_retriever, retriever)
        build_components.assert_called_once_with(enabled, retrieval_mode="hybrid")

        disabled_configs = (
            AiConfig(
                rag_enabled=False,
                rag_memory_enabled=True,
                rag_retrieval_mode="hybrid",
                long_term_memory_path=str(self.long_term_memory_path),
            ),
            AiConfig(
                rag_enabled=True,
                rag_memory_enabled=False,
                rag_retrieval_mode="hybrid",
                long_term_memory_path=str(self.long_term_memory_path),
            ),
            AiConfig(
                rag_enabled=True,
                rag_memory_enabled=True,
                rag_retrieval_mode="lexical",
                long_term_memory_path=str(self.long_term_memory_path),
            ),
        )
        with patch(
            "nyar_bot.ai.prompt_builder.build_knowledge_retrieval_components"
        ) as build_components:
            for config in disabled_configs:
                with self.subTest(config=config):
                    store = DynamicMemoryStore.from_config(config)
                    self.assertIsNone(store.hybrid_retriever)
        build_components.assert_not_called()

    def test_dynamic_memory_rejects_empty_scope_key(self):
        store = DynamicMemoryStore(self.long_term_memory_path)

        with self.assertRaisesRegex(ValueError, "scope_key"):
            store.set_memory("", "内容")

    def test_fixed_prompt_over_budget_is_rejected_before_model_call(self):
        config = AiConfig(
            ctx_size=128,
            max_tokens=64,
            prompt_context_safety_tokens=32,
            prompt_chars_per_token=1,
            prompt_memory_min_chars=1200,
            system_prompt_path="",
            system_prompt="过长系统提示" * 20,
            static_memory_path="",
            long_term_memory_path=str(self.long_term_memory_path),
            sensory_memory_path=str(self.sensory_memory_path),
            short_term_memory_path=str(self.short_term_memory_path),
        )

        with self.assertRaisesRegex(PromptBuildError, "超过 prompt 上下文预算"):
            PromptBuilder(config).build_messages("当前问题")


if __name__ == "__main__":
    unittest.main()
