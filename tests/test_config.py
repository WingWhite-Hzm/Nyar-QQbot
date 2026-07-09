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
        self.assertFalse(config.ai.enabled)
        self.assertEqual(config.ai.base_url, "http://127.0.0.1:8080/v1")
        self.assertEqual(config.ai.model, "qwen3-8b-q4_k_m")
        self.assertEqual(config.ai.system_prompt_path, "resources/prompts/default_system.md")
        self.assertEqual(config.ai.static_memory_path, "resources/prompts/static_memory.md")
        self.assertEqual(
            config.ai.dynamic_memory_path,
            "data/ai_memory/dynamic_memory.json",
        )

    def test_loads_ai_runtime_settings(self):
        self.write_json(
            self.account_path,
            {"appid": "app-1", "secret": "secret-1"},
        )
        self.write_json(
            self.settings_path,
            {
                "admin_openid": "admin-1",
                "ai": {
                    "enabled": True,
                    "base_url": "http://localhost:8081/v1",
                    "model": "custom-model",
                    "timeout_seconds": 60,
                    "temperature": 0.2,
                    "max_tokens": 256,
                    "system_prompt_path": "resources/prompts/custom_system.md",
                    "system_prompt": "测试提示词",
                    "static_memory_path": "resources/prompts/custom_static.md",
                    "dynamic_memory_path": "data/ai_memory/custom.json",
                    "strip_reasoning": False,
                },
            },
        )

        config = load_config(self.account_path, self.settings_path)

        self.assertTrue(config.ai.enabled)
        self.assertEqual(config.ai.base_url, "http://localhost:8081/v1")
        self.assertEqual(config.ai.model, "custom-model")
        self.assertEqual(config.ai.timeout_seconds, 60.0)
        self.assertEqual(config.ai.temperature, 0.2)
        self.assertEqual(config.ai.max_tokens, 256)
        self.assertEqual(config.ai.system_prompt_path, "resources/prompts/custom_system.md")
        self.assertEqual(config.ai.system_prompt, "测试提示词")
        self.assertEqual(config.ai.static_memory_path, "resources/prompts/custom_static.md")
        self.assertEqual(config.ai.dynamic_memory_path, "data/ai_memory/custom.json")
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


if __name__ == "__main__":
    unittest.main()
