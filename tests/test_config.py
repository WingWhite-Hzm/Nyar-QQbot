import json
import tempfile
import unittest
from pathlib import Path

from nyar_bot.config import ConfigError, load_ai_config, load_config


class ConfigTest(unittest.TestCase):
    def setUp(self):
        self.temp_directory = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp_directory.name)
        self.account_path = self.directory / "account.json"
        self.settings_path = self.directory / "config.json"

    def tearDown(self):
        self.temp_directory.cleanup()

    def write_json(self, path: Path, data) -> None:
        path.write_text(
            json.dumps(data, ensure_ascii=False),
            encoding="utf-8",
        )

    def test_loads_account_and_runtime_settings(self):
        self.write_json(
            self.account_path,
            {"appid": "app-1", "secret": "secret-1"},
        )
        self.write_json(
            self.settings_path,
            {"admin_openid": "admin-1", "future_ai_setting": True},
        )

        config = load_config(self.account_path, self.settings_path)

        self.assertEqual(config.appid, "app-1")
        self.assertEqual(config.secret, "secret-1")
        self.assertEqual(config.admin_openid, "admin-1")
        self.assertEqual(config.qq_http_timeout_seconds, 30)
        self.assertFalse(config.ai.enabled)
        self.assertEqual(config.ai.backend, "llama_cpp")
        self.assertEqual(config.ai.dsh_gateway_url, "http://127.0.0.1:8765")
        self.assertEqual(config.ai.dsh_gateway_token_env, "NYAR_DSH_GATEWAY_TOKEN")
        self.assertEqual(config.ai.dsh_bot_id, "nyar-qqbot")
        self.assertEqual(config.ai.dsh_poll_interval_seconds, 0.25)
        self.assertEqual(config.ai.dsh_http_timeout_seconds, 10.0)
        self.assertEqual(
            config.ai.dsh_delivery_outbox_path,
            "data/dsh_bot/delivery.sqlite3",
        )
        self.assertEqual(config.ai.dsh_delivery_retry_seconds, 5.0)
        self.assertEqual(config.ai.base_url, "http://127.0.0.1:8080/v1")
        self.assertEqual(config.ai.model, "qwen3-8b-q4_k_m")
        self.assertEqual(config.ai.api_key, "")
        self.assertEqual(config.ai.api_key_env, "")
        self.assertEqual(config.ai.api_key_header, "Authorization")
        self.assertEqual(config.ai.api_key_prefix, "Bearer")
        self.assertTrue(config.ai.check_models)
        self.assertEqual(config.ai.timeout_seconds, 300.0)
        self.assertEqual(config.ai.temperature, 0.7)
        self.assertEqual(config.ai.max_tokens, 512)
        self.assertEqual(config.ai.top_p, 0.95)
        self.assertEqual(config.ai.top_k, 40)
        self.assertEqual(config.ai.min_p, 0.05)
        self.assertEqual(config.ai.repeat_penalty, 1.05)
        self.assertFalse(config.ai.auto_start_server)
        self.assertEqual(config.ai.prompt_context_safety_tokens, 768)
        self.assertEqual(config.ai.prompt_chars_per_token, 2)
        self.assertEqual(config.ai.prompt_memory_min_chars, 1200)
        self.assertEqual(config.ai.server_path, "llama.cpp/llama-server.exe")
        self.assertEqual(
            config.ai.model_path,
            "E:/Model/Qwen3-8B-GGUF/Qwen3-8B-Q4_K_M.gguf",
        )
        self.assertEqual(config.ai.ctx_size, 4096)
        self.assertEqual(config.ai.gpu_layers, 99)
        self.assertEqual(config.ai.reasoning, "off")
        self.assertEqual(config.ai.reasoning_format, "none")
        self.assertEqual(config.ai.server_startup_timeout_seconds, 180.0)
        self.assertEqual(config.ai.server_probe_timeout_seconds, 2.0)
        self.assertEqual(config.ai.server_log_path, "data/logs/llama-server.log")
        self.assertEqual(config.ai.system_prompt_path, "resources/prompts/default_system.md")
        self.assertEqual(config.ai.static_memory_path, "resources/prompts/static_memory.md")
        self.assertEqual(config.ai.chat_state_path, "data/ai_chat/state.json")
        self.assertEqual(config.ai.trigger_keywords, ("奈亚子",))
        self.assertTrue(config.ai.proactive_reply_enabled)
        self.assertEqual(config.ai.proactive_reply_interval_seconds, 300.0)
        self.assertIn("最近群聊", config.ai.proactive_reply_prompt)
        self.assertEqual(config.ai.sensory_memory_path, "data/ai_memory/sensory_memory.json")
        self.assertEqual(config.ai.sensory_memory_max_entries, 120)
        self.assertEqual(config.ai.sensory_memory_max_chars, 20000)
        self.assertEqual(config.ai.sensory_memory_prompt_entries, 30)
        self.assertTrue(config.ai.memory_collect_only_when_chat_enabled)
        self.assertEqual(config.ai.short_term_memory_path, "data/ai_memory/short_term_memory.json")
        self.assertEqual(config.ai.short_term_memory_max_entries, 80)
        self.assertEqual(config.ai.short_term_memory_max_chars, 16000)
        self.assertEqual(config.ai.short_term_memory_prompt_entries, 24)
        self.assertEqual(config.ai.short_term_memory_prompt_recent_entries, 4)
        self.assertEqual(config.ai.short_term_memory_compact_recent_entries, 12)
        self.assertEqual(config.ai.short_term_memory_summary_max_chars, 1200)
        self.assertEqual(config.ai.rolling_memory_backend, "json")
        self.assertEqual(config.ai.long_term_memory_backend, "json")
        self.assertEqual(
            config.ai.long_term_memory_path,
            "data/ai_memory/long_term_memory.json",
        )
        self.assertEqual(config.ai.long_term_memory_prompt_entries, 6)
        self.assertEqual(config.ai.long_term_memory_prompt_chars, 0)
        self.assertTrue(config.ai.long_term_memory_candidate_enabled)
        self.assertEqual(
            config.ai.long_term_memory_candidate_path,
            "data/ai_memory/long_term_candidates.json",
        )
        self.assertFalse(config.ai.long_term_memory_auto_review_enabled)
        self.assertEqual(config.ai.long_term_memory_review_batch_entries, 20)
        self.assertFalse(config.ai.long_term_memory_compaction_enabled)
        self.assertEqual(config.ai.long_term_memory_compaction_max_entries_per_scope, 80)
        self.assertEqual(config.ai.long_term_memory_compaction_max_chars_per_scope, 12000)
        self.assertEqual(config.ai.long_term_memory_compaction_batch_scopes, 8)
        self.assertEqual(config.ai.memory_sqlite_path, "data/ai_memory/memory.sqlite3")
        self.assertEqual(config.ai.memory_sqlite_timeout_seconds, 5.0)
        self.assertFalse(config.ai.rag_enabled)
        self.assertFalse(config.ai.rag_allow_external_api)
        self.assertFalse(config.ai.rag_proactive_enabled)
        self.assertEqual(config.ai.rag_activation_mode, "off")
        self.assertEqual(config.ai.rag_shadow_log_path, "data/logs/rag-shadow.jsonl")
        self.assertEqual(config.ai.rag_retrieval_mode, "lexical")
        self.assertFalse(config.ai.rag_memory_enabled)
        self.assertEqual(config.ai.rag_index_path, "data/ai_retrieval/index.sqlite3")
        self.assertEqual(config.ai.rag_sqlite_timeout_seconds, 5.0)
        self.assertEqual(config.ai.rag_embedding_model, "BAAI/bge-small-zh-v1.5")
        self.assertEqual(config.ai.rag_embedding_dimension, 512)
        self.assertEqual(
            config.ai.rag_embedding_cache_path,
            "data/ai_retrieval/model_cache",
        )
        self.assertTrue(config.ai.rag_embedding_local_files_only)
        self.assertEqual(config.ai.rag_embedding_threads, 2)
        self.assertEqual(config.ai.rag_embedding_batch_size, 32)
        self.assertEqual(config.ai.rag_rrf_k, 60)
        self.assertEqual(config.ai.rag_vector_max_distance, 0.55)
        self.assertEqual(config.ai.rag_prompt_entries, 4)
        self.assertEqual(config.ai.rag_prompt_chars, 0)
        self.assertEqual(config.ai.rag_max_file_bytes, 20 * 1024 * 1024)
        self.assertEqual(config.ai.rag_max_document_chars, 2_000_000)
        self.assertEqual(config.ai.rag_max_pdf_pages, 300)
        self.assertEqual(config.ai.rag_max_pdf_stream_bytes, 16 * 1024 * 1024)
        self.assertEqual(config.ai.rag_chunk_chars, 1200)
        self.assertEqual(config.ai.rag_chunk_overlap_chars, 150)
        self.assertTrue(config.ai.memory_maintenance_enabled)
        self.assertEqual(config.ai.memory_maintenance_state_backend, "json")
        self.assertEqual(
            config.ai.memory_maintenance_state_path,
            "data/ai_memory/maintenance_state.json",
        )
        self.assertEqual(config.ai.memory_maintenance_interval_seconds, 120.0)
        self.assertEqual(config.ai.memory_maintenance_idle_seconds, 60.0)
        self.assertEqual(config.ai.memory_maintenance_batch_entries, 30)
        self.assertEqual(config.ai.memory_maintenance_min_entries, 3)
        self.assertFalse(config.ai.memory_model_extraction_enabled)
        self.assertEqual(
            config.ai.memory_model_extraction_prompt_path,
            "resources/prompts/memory_extraction.md",
        )
        self.assertEqual(config.ai.memory_model_extraction_prompt_chars, 6000)
        self.assertEqual(config.ai.memory_model_extraction_max_candidates, 8)
        self.assertEqual(config.ai.memory_model_extraction_temperature, 0.1)
        self.assertEqual(config.ai.memory_model_extraction_max_tokens, 700)

    def test_loads_ai_runtime_settings(self):
        self.write_json(
            self.account_path,
            {"appid": "app-1", "secret": "secret-1"},
        )
        self.write_json(
            self.settings_path,
            {
                "admin_openid": "admin-1",
                "qq_http_timeout_seconds": 45,
                "ai": {
                    "enabled": True,
                    "backend": "api",
                    "base_url": "http://localhost:8081/v1",
                    "model": "custom-model",
                    "api_key": "secret-key",
                    "api_key_env": "NYAR_MODEL_API_KEY",
                    "api_key_header": "X-API-Key",
                    "api_key_prefix": "",
                    "check_models": False,
                    "timeout_seconds": 60,
                    "temperature": 0.2,
                    "max_tokens": 256,
                    "top_p": 0.8,
                    "top_k": 32,
                    "min_p": 0.02,
                    "repeat_penalty": 1.08,
                    "prompt_context_safety_tokens": 512,
                    "prompt_chars_per_token": 3,
                    "prompt_memory_min_chars": 900,
                    "auto_start_server": False,
                    "server_path": "custom/llama-server.exe",
                    "model_path": "models/custom.gguf",
                    "ctx_size": 8192,
                    "gpu_layers": 35,
                    "reasoning": "auto",
                    "reasoning_format": "deepseek",
                    "server_startup_timeout_seconds": 90,
                    "server_probe_timeout_seconds": 1,
                    "server_log_path": "logs/llama.log",
                    "system_prompt_path": "resources/prompts/custom_system.md",
                    "system_prompt": "测试提示词",
                    "static_memory_path": "resources/prompts/custom_static.md",
                    "chat_state_path": "data/ai_chat/custom_state.json",
                    "trigger_keywords": ["奈亚子", "nyar"],
                    "proactive_reply_enabled": False,
                    "proactive_reply_interval_seconds": 30,
                    "proactive_reply_prompt": "主动接话测试",
                    "sensory_memory_path": "data/ai_memory/custom_sensory.json",
                    "sensory_memory_max_entries": 20,
                    "sensory_memory_max_chars": 2000,
                    "sensory_memory_prompt_entries": 8,
                    "memory_collect_only_when_chat_enabled": False,
                    "short_term_memory_path": "data/ai_memory/custom_short.json",
                    "short_term_memory_max_entries": 12,
                    "short_term_memory_max_chars": 3000,
                    "short_term_memory_prompt_entries": 6,
                    "short_term_memory_prompt_recent_entries": 2,
                    "short_term_memory_compact_recent_entries": 4,
                    "short_term_memory_summary_max_chars": 500,
                    "rolling_memory_backend": "sqlite",
                    "long_term_memory_backend": "sqlite",
                    "long_term_memory_path": "data/ai_memory/custom_long.json",
                    "long_term_memory_prompt_entries": 3,
                    "long_term_memory_prompt_chars": 1500,
                    "long_term_memory_candidate_enabled": False,
                    "long_term_memory_candidate_path": "data/ai_memory/custom_candidates.json",
                    "long_term_memory_auto_review_enabled": False,
                    "long_term_memory_review_batch_entries": 7,
                    "long_term_memory_compaction_enabled": True,
                    "long_term_memory_compaction_max_entries_per_scope": 12,
                    "long_term_memory_compaction_max_chars_per_scope": 2400,
                    "long_term_memory_compaction_batch_scopes": 3,
                    "memory_sqlite_path": "data/ai_memory/custom_memory.sqlite3",
                    "memory_sqlite_timeout_seconds": 3,
                    "rag_enabled": True,
                    "rag_allow_external_api": True,
                    "rag_proactive_enabled": True,
                    "rag_activation_mode": "auto",
                    "rag_shadow_log_path": "data/logs/custom-rag-shadow.jsonl",
                    "rag_retrieval_mode": "hybrid",
                    "rag_memory_enabled": True,
                    "rag_index_path": "data/ai_retrieval/custom.sqlite3",
                    "rag_sqlite_timeout_seconds": 2,
                    "rag_embedding_model": "custom/embedding-model",
                    "rag_embedding_dimension": 384,
                    "rag_embedding_cache_path": "data/ai_retrieval/custom_cache",
                    "rag_embedding_local_files_only": False,
                    "rag_embedding_threads": 4,
                    "rag_embedding_batch_size": 16,
                    "rag_rrf_k": 42,
                    "rag_vector_max_distance": 0.42,
                    "rag_prompt_entries": 7,
                    "rag_prompt_chars": 1800,
                    "rag_max_file_bytes": 4096,
                    "rag_max_document_chars": 8192,
                    "rag_max_pdf_pages": 12,
                    "rag_max_pdf_stream_bytes": 16384,
                    "rag_chunk_chars": 512,
                    "rag_chunk_overlap_chars": 64,
                    "memory_maintenance_enabled": False,
                    "memory_maintenance_state_backend": "sqlite",
                    "memory_maintenance_state_path": "data/ai_memory/custom_state.json",
                    "memory_maintenance_interval_seconds": 30,
                    "memory_maintenance_idle_seconds": 10,
                    "memory_maintenance_batch_entries": 5,
                    "memory_maintenance_min_entries": 2,
                    "memory_model_extraction_enabled": True,
                    "memory_model_extraction_prompt_path": "resources/prompts/custom_memory_extraction.md",
                    "memory_model_extraction_prompt_chars": 1200,
                    "memory_model_extraction_max_candidates": 4,
                    "memory_model_extraction_temperature": 0.3,
                    "memory_model_extraction_max_tokens": 456,
                    "strip_reasoning": False,
                },
            },
        )

        config = load_config(self.account_path, self.settings_path)

        self.assertTrue(config.ai.enabled)
        self.assertEqual(config.qq_http_timeout_seconds, 45)
        self.assertEqual(config.ai.backend, "api")
        self.assertEqual(config.ai.base_url, "http://localhost:8081/v1")
        self.assertEqual(config.ai.model, "custom-model")
        self.assertEqual(config.ai.api_key, "secret-key")
        self.assertEqual(config.ai.api_key_env, "NYAR_MODEL_API_KEY")
        self.assertEqual(config.ai.api_key_header, "X-API-Key")
        self.assertEqual(config.ai.api_key_prefix, "")
        self.assertFalse(config.ai.check_models)
        self.assertEqual(config.ai.timeout_seconds, 60.0)
        self.assertEqual(config.ai.temperature, 0.2)
        self.assertEqual(config.ai.max_tokens, 256)
        self.assertEqual(config.ai.top_p, 0.8)
        self.assertEqual(config.ai.top_k, 32)
        self.assertEqual(config.ai.min_p, 0.02)
        self.assertEqual(config.ai.repeat_penalty, 1.08)
        self.assertEqual(config.ai.prompt_context_safety_tokens, 512)
        self.assertEqual(config.ai.prompt_chars_per_token, 3)
        self.assertEqual(config.ai.prompt_memory_min_chars, 900)
        self.assertFalse(config.ai.auto_start_server)
        self.assertEqual(config.ai.server_path, "custom/llama-server.exe")
        self.assertEqual(config.ai.model_path, "models/custom.gguf")
        self.assertEqual(config.ai.ctx_size, 8192)
        self.assertEqual(config.ai.gpu_layers, 35)
        self.assertEqual(config.ai.reasoning, "auto")
        self.assertEqual(config.ai.reasoning_format, "deepseek")
        self.assertEqual(config.ai.server_startup_timeout_seconds, 90.0)
        self.assertEqual(config.ai.server_probe_timeout_seconds, 1.0)
        self.assertEqual(config.ai.server_log_path, "logs/llama.log")
        self.assertEqual(config.ai.system_prompt_path, "resources/prompts/custom_system.md")
        self.assertEqual(config.ai.system_prompt, "测试提示词")
        self.assertEqual(config.ai.static_memory_path, "resources/prompts/custom_static.md")
        self.assertEqual(config.ai.chat_state_path, "data/ai_chat/custom_state.json")
        self.assertEqual(config.ai.trigger_keywords, ("奈亚子", "nyar"))
        self.assertFalse(config.ai.proactive_reply_enabled)
        self.assertEqual(config.ai.proactive_reply_interval_seconds, 30.0)
        self.assertEqual(config.ai.proactive_reply_prompt, "主动接话测试")
        self.assertEqual(config.ai.sensory_memory_path, "data/ai_memory/custom_sensory.json")
        self.assertEqual(config.ai.sensory_memory_max_entries, 20)
        self.assertEqual(config.ai.sensory_memory_max_chars, 2000)
        self.assertEqual(config.ai.sensory_memory_prompt_entries, 8)
        self.assertFalse(config.ai.memory_collect_only_when_chat_enabled)
        self.assertEqual(config.ai.short_term_memory_path, "data/ai_memory/custom_short.json")
        self.assertEqual(config.ai.short_term_memory_max_entries, 12)
        self.assertEqual(config.ai.short_term_memory_max_chars, 3000)
        self.assertEqual(config.ai.short_term_memory_prompt_entries, 6)
        self.assertEqual(config.ai.short_term_memory_prompt_recent_entries, 2)
        self.assertEqual(config.ai.short_term_memory_compact_recent_entries, 4)
        self.assertEqual(config.ai.short_term_memory_summary_max_chars, 500)
        self.assertEqual(config.ai.rolling_memory_backend, "sqlite")
        self.assertEqual(config.ai.long_term_memory_backend, "sqlite")
        self.assertEqual(config.ai.long_term_memory_path, "data/ai_memory/custom_long.json")
        self.assertEqual(config.ai.long_term_memory_prompt_entries, 3)
        self.assertEqual(config.ai.long_term_memory_prompt_chars, 1500)
        self.assertFalse(config.ai.long_term_memory_candidate_enabled)
        self.assertEqual(
            config.ai.long_term_memory_candidate_path,
            "data/ai_memory/custom_candidates.json",
        )
        self.assertFalse(config.ai.long_term_memory_auto_review_enabled)
        self.assertEqual(config.ai.long_term_memory_review_batch_entries, 7)
        self.assertTrue(config.ai.long_term_memory_compaction_enabled)
        self.assertEqual(config.ai.long_term_memory_compaction_max_entries_per_scope, 12)
        self.assertEqual(config.ai.long_term_memory_compaction_max_chars_per_scope, 2400)
        self.assertEqual(config.ai.long_term_memory_compaction_batch_scopes, 3)
        self.assertEqual(config.ai.memory_sqlite_path, "data/ai_memory/custom_memory.sqlite3")
        self.assertEqual(config.ai.memory_sqlite_timeout_seconds, 3.0)
        self.assertTrue(config.ai.rag_enabled)
        self.assertTrue(config.ai.rag_allow_external_api)
        self.assertTrue(config.ai.rag_proactive_enabled)
        self.assertEqual(config.ai.rag_activation_mode, "auto")
        self.assertEqual(
            config.ai.rag_shadow_log_path,
            "data/logs/custom-rag-shadow.jsonl",
        )
        self.assertEqual(config.ai.rag_retrieval_mode, "hybrid")
        self.assertTrue(config.ai.rag_memory_enabled)
        self.assertEqual(config.ai.rag_index_path, "data/ai_retrieval/custom.sqlite3")
        self.assertEqual(config.ai.rag_sqlite_timeout_seconds, 2.0)
        self.assertEqual(config.ai.rag_embedding_model, "custom/embedding-model")
        self.assertEqual(config.ai.rag_embedding_dimension, 384)
        self.assertEqual(
            config.ai.rag_embedding_cache_path,
            "data/ai_retrieval/custom_cache",
        )
        self.assertFalse(config.ai.rag_embedding_local_files_only)
        self.assertEqual(config.ai.rag_embedding_threads, 4)
        self.assertEqual(config.ai.rag_embedding_batch_size, 16)
        self.assertEqual(config.ai.rag_rrf_k, 42)
        self.assertEqual(config.ai.rag_vector_max_distance, 0.42)
        self.assertEqual(config.ai.rag_prompt_entries, 7)
        self.assertEqual(config.ai.rag_prompt_chars, 1800)
        self.assertEqual(config.ai.rag_max_file_bytes, 4096)
        self.assertEqual(config.ai.rag_max_document_chars, 8192)
        self.assertEqual(config.ai.rag_max_pdf_pages, 12)
        self.assertEqual(config.ai.rag_max_pdf_stream_bytes, 16384)
        self.assertEqual(config.ai.rag_chunk_chars, 512)
        self.assertEqual(config.ai.rag_chunk_overlap_chars, 64)
        self.assertFalse(config.ai.memory_maintenance_enabled)
        self.assertEqual(config.ai.memory_maintenance_state_backend, "sqlite")
        self.assertEqual(
            config.ai.memory_maintenance_state_path,
            "data/ai_memory/custom_state.json",
        )
        self.assertEqual(config.ai.memory_maintenance_interval_seconds, 30.0)
        self.assertEqual(config.ai.memory_maintenance_idle_seconds, 10.0)
        self.assertEqual(config.ai.memory_maintenance_batch_entries, 5)
        self.assertEqual(config.ai.memory_maintenance_min_entries, 2)
        self.assertTrue(config.ai.memory_model_extraction_enabled)
        self.assertEqual(
            config.ai.memory_model_extraction_prompt_path,
            "resources/prompts/custom_memory_extraction.md",
        )
        self.assertEqual(config.ai.memory_model_extraction_prompt_chars, 1200)
        self.assertEqual(config.ai.memory_model_extraction_max_candidates, 4)
        self.assertEqual(config.ai.memory_model_extraction_temperature, 0.3)
        self.assertEqual(config.ai.memory_model_extraction_max_tokens, 456)
        self.assertFalse(config.ai.strip_reasoning)

    def test_load_ai_config_does_not_require_account_file(self):
        self.write_json(
            self.settings_path,
            {
                "admin_openid": "admin-1",
                "ai": {
                    "enabled": True,
                    "long_term_memory_backend": "sqlite",
                },
            },
        )

        ai_config = load_ai_config(self.settings_path)

        self.assertTrue(ai_config.enabled)
        self.assertEqual(ai_config.long_term_memory_backend, "sqlite")

    def test_api_backend_defaults_omit_llama_specific_sampling_parameters(self):
        self.write_json(
            self.settings_path,
            {
                "admin_openid": "admin-1",
                "ai": {
                    "enabled": True,
                    "backend": "api",
                },
            },
        )

        ai_config = load_ai_config(self.settings_path)

        self.assertEqual(ai_config.top_p, 0.95)
        self.assertIsNone(ai_config.top_k)
        self.assertIsNone(ai_config.min_p)
        self.assertIsNone(ai_config.repeat_penalty)

    def test_loads_dsh_gateway_client_settings(self):
        self.write_json(
            self.settings_path,
            {
                "admin_openid": "admin-1",
                "ai": {
                    "enabled": True,
                    "backend": "dsh",
                    "dsh_gateway_url": "http://localhost:9876",
                    "dsh_gateway_token_env": "TEST_GATEWAY_TOKEN",
                    "dsh_bot_id": "nyar-test",
                    "dsh_poll_interval_seconds": 0.1,
                    "dsh_http_timeout_seconds": 3,
                    "dsh_delivery_outbox_path": "data/test/delivery.sqlite3",
                    "dsh_delivery_retry_seconds": 2,
                },
            },
        )

        ai_config = load_ai_config(self.settings_path)

        self.assertEqual(ai_config.backend, "dsh")
        self.assertEqual(ai_config.dsh_gateway_url, "http://localhost:9876")
        self.assertEqual(ai_config.dsh_gateway_token_env, "TEST_GATEWAY_TOKEN")
        self.assertEqual(ai_config.dsh_bot_id, "nyar-test")
        self.assertEqual(ai_config.dsh_poll_interval_seconds, 0.1)
        self.assertEqual(ai_config.dsh_http_timeout_seconds, 3.0)
        self.assertEqual(
            ai_config.dsh_delivery_outbox_path,
            "data/test/delivery.sqlite3",
        )
        self.assertEqual(ai_config.dsh_delivery_retry_seconds, 2.0)
        self.assertIsNone(ai_config.top_k)
        self.assertIsNone(ai_config.min_p)
        self.assertIsNone(ai_config.repeat_penalty)

    def test_nullable_sampling_parameters_can_be_disabled(self):
        self.write_json(
            self.settings_path,
            {
                "admin_openid": "admin-1",
                "ai": {
                    "top_p": None,
                    "top_k": None,
                    "min_p": None,
                    "repeat_penalty": None,
                },
            },
        )

        ai_config = load_ai_config(self.settings_path)

        self.assertIsNone(ai_config.top_p)
        self.assertIsNone(ai_config.top_k)
        self.assertIsNone(ai_config.min_p)
        self.assertIsNone(ai_config.repeat_penalty)

    def test_rejects_missing_admin_openid(self):
        self.write_json(
            self.account_path,
            {"appid": "app-1", "secret": "secret-1"},
        )
        self.write_json(self.settings_path, {})

        with self.assertRaisesRegex(ConfigError, "admin_openid"):
            load_config(self.account_path, self.settings_path)

    def test_rejects_non_object_json(self):
        self.write_json(self.account_path, [])
        self.write_json(self.settings_path, {"admin_openid": "admin-1"})

        with self.assertRaisesRegex(ConfigError, "根对象必须是字典"):
            load_config(self.account_path, self.settings_path)

    def test_rejects_invalid_ai_config_object(self):
        self.write_json(
            self.account_path,
            {"appid": "app-1", "secret": "secret-1"},
        )
        self.write_json(
            self.settings_path,
            {"admin_openid": "admin-1", "ai": []},
        )

        with self.assertRaisesRegex(ConfigError, "ai"):
            load_config(self.account_path, self.settings_path)

    def test_rejects_invalid_ai_temperature(self):
        self.write_json(
            self.account_path,
            {"appid": "app-1", "secret": "secret-1"},
        )
        self.write_json(
            self.settings_path,
            {"admin_openid": "admin-1", "ai": {"temperature": 3}},
        )

        with self.assertRaisesRegex(ConfigError, "temperature"):
            load_config(self.account_path, self.settings_path)

    def test_rejects_invalid_ai_sampling_parameters(self):
        invalid_cases = [
            ("top_p", 1.5),
            ("top_k", -1),
            ("min_p", -0.1),
            ("repeat_penalty", 0),
        ]
        for field_name, value in invalid_cases:
            with self.subTest(field_name=field_name):
                self.write_json(
                    self.account_path,
                    {"appid": "app-1", "secret": "secret-1"},
                )
                self.write_json(
                    self.settings_path,
                    {"admin_openid": "admin-1", "ai": {field_name: value}},
                )

                with self.assertRaisesRegex(ConfigError, field_name):
                    load_config(self.account_path, self.settings_path)

    def test_rejects_invalid_ai_reasoning(self):
        self.write_json(
            self.account_path,
            {"appid": "app-1", "secret": "secret-1"},
        )
        self.write_json(
            self.settings_path,
            {"admin_openid": "admin-1", "ai": {"reasoning": "maybe"}},
        )

        with self.assertRaisesRegex(ConfigError, "reasoning"):
            load_config(self.account_path, self.settings_path)

    def test_rejects_invalid_ai_backend(self):
        self.write_json(
            self.account_path,
            {"appid": "app-1", "secret": "secret-1"},
        )
        self.write_json(
            self.settings_path,
            {"admin_openid": "admin-1", "ai": {"backend": "unknown"}},
        )

        with self.assertRaisesRegex(ConfigError, "backend"):
            load_config(self.account_path, self.settings_path)

    def test_rejects_invalid_long_term_memory_backend(self):
        self.write_json(
            self.account_path,
            {"appid": "app-1", "secret": "secret-1"},
        )
        self.write_json(
            self.settings_path,
            {
                "admin_openid": "admin-1",
                "ai": {"long_term_memory_backend": "unknown"},
            },
        )

        with self.assertRaisesRegex(ConfigError, "long_term_memory_backend"):
            load_config(self.account_path, self.settings_path)

    def test_rejects_invalid_rolling_memory_backend(self):
        self.write_json(
            self.account_path,
            {"appid": "app-1", "secret": "secret-1"},
        )
        self.write_json(
            self.settings_path,
            {
                "admin_openid": "admin-1",
                "ai": {"rolling_memory_backend": "unknown"},
            },
        )

        with self.assertRaisesRegex(ConfigError, "rolling_memory_backend"):
            load_config(self.account_path, self.settings_path)

    def test_rejects_invalid_rag_retrieval_mode(self):
        self.write_json(
            self.account_path,
            {"appid": "app-1", "secret": "secret-1"},
        )
        self.write_json(
            self.settings_path,
            {"admin_openid": "admin-1", "ai": {"rag_retrieval_mode": "ann"}},
        )

        with self.assertRaisesRegex(ConfigError, "rag_retrieval_mode"):
            load_config(self.account_path, self.settings_path)

    def test_rejects_invalid_memory_maintenance_state_backend(self):
        self.write_json(
            self.account_path,
            {"appid": "app-1", "secret": "secret-1"},
        )
        self.write_json(
            self.settings_path,
            {
                "admin_openid": "admin-1",
                "ai": {"memory_maintenance_state_backend": "unknown"},
            },
        )

        with self.assertRaisesRegex(ConfigError, "memory_maintenance_state_backend"):
            load_config(self.account_path, self.settings_path)

    def test_rejects_invalid_ai_trigger_keywords(self):
        self.write_json(
            self.account_path,
            {"appid": "app-1", "secret": "secret-1"},
        )
        self.write_json(
            self.settings_path,
            {"admin_openid": "admin-1", "ai": {"trigger_keywords": [""]}},
        )

        with self.assertRaisesRegex(ConfigError, "trigger_keywords"):
            load_config(self.account_path, self.settings_path)


if __name__ == "__main__":
    unittest.main()
