import json
import tempfile
import unittest
from pathlib import Path

from nyar_bot.config import ConfigError, load_config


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
        self.assertEqual(config.ai.base_url, "http://127.0.0.1:8080/v1")
        self.assertEqual(config.ai.model, "qwen3-8b-q4_k_m")
        self.assertEqual(config.ai.api_key, "")
        self.assertEqual(config.ai.api_key_env, "")
        self.assertEqual(config.ai.api_key_header, "Authorization")
        self.assertEqual(config.ai.api_key_prefix, "Bearer")
        self.assertTrue(config.ai.check_models)
        self.assertEqual(config.ai.timeout_seconds, 300.0)
        self.assertTrue(config.ai.auto_start_server)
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
        self.assertEqual(config.ai.short_term_memory_path, "data/ai_memory/short_term_memory.json")
        self.assertEqual(config.ai.short_term_memory_max_entries, 80)
        self.assertEqual(config.ai.short_term_memory_max_chars, 16000)
        self.assertEqual(config.ai.short_term_memory_prompt_entries, 24)
        self.assertEqual(config.ai.short_term_memory_prompt_recent_entries, 4)
        self.assertEqual(config.ai.short_term_memory_compact_recent_entries, 12)
        self.assertEqual(config.ai.short_term_memory_summary_max_chars, 1200)
        self.assertEqual(
            config.ai.long_term_memory_path,
            "data/ai_memory/long_term_memory.json",
        )
        self.assertEqual(config.ai.long_term_memory_prompt_chars, 6000)
        self.assertTrue(config.ai.memory_maintenance_enabled)
        self.assertEqual(
            config.ai.memory_maintenance_state_path,
            "data/ai_memory/maintenance_state.json",
        )
        self.assertEqual(config.ai.memory_maintenance_interval_seconds, 120.0)
        self.assertEqual(config.ai.memory_maintenance_idle_seconds, 60.0)
        self.assertEqual(config.ai.memory_maintenance_batch_entries, 30)
        self.assertEqual(config.ai.memory_maintenance_min_entries, 3)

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
                    "short_term_memory_path": "data/ai_memory/custom_short.json",
                    "short_term_memory_max_entries": 12,
                    "short_term_memory_max_chars": 3000,
                    "short_term_memory_prompt_entries": 6,
                    "short_term_memory_prompt_recent_entries": 2,
                    "short_term_memory_compact_recent_entries": 4,
                    "short_term_memory_summary_max_chars": 500,
                    "long_term_memory_path": "data/ai_memory/custom_long.json",
                    "long_term_memory_prompt_chars": 1500,
                    "memory_maintenance_enabled": False,
                    "memory_maintenance_state_path": "data/ai_memory/custom_state.json",
                    "memory_maintenance_interval_seconds": 30,
                    "memory_maintenance_idle_seconds": 10,
                    "memory_maintenance_batch_entries": 5,
                    "memory_maintenance_min_entries": 2,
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
        self.assertEqual(config.ai.short_term_memory_path, "data/ai_memory/custom_short.json")
        self.assertEqual(config.ai.short_term_memory_max_entries, 12)
        self.assertEqual(config.ai.short_term_memory_max_chars, 3000)
        self.assertEqual(config.ai.short_term_memory_prompt_entries, 6)
        self.assertEqual(config.ai.short_term_memory_prompt_recent_entries, 2)
        self.assertEqual(config.ai.short_term_memory_compact_recent_entries, 4)
        self.assertEqual(config.ai.short_term_memory_summary_max_chars, 500)
        self.assertEqual(config.ai.long_term_memory_path, "data/ai_memory/custom_long.json")
        self.assertEqual(config.ai.long_term_memory_prompt_chars, 1500)
        self.assertFalse(config.ai.memory_maintenance_enabled)
        self.assertEqual(
            config.ai.memory_maintenance_state_path,
            "data/ai_memory/custom_state.json",
        )
        self.assertEqual(config.ai.memory_maintenance_interval_seconds, 30.0)
        self.assertEqual(config.ai.memory_maintenance_idle_seconds, 10.0)
        self.assertEqual(config.ai.memory_maintenance_batch_entries, 5)
        self.assertEqual(config.ai.memory_maintenance_min_entries, 2)
        self.assertFalse(config.ai.strip_reasoning)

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
