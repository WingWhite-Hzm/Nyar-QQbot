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


if __name__ == "__main__":
    unittest.main()
