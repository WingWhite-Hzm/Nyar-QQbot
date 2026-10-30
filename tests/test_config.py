import json
import tempfile
import unittest
from pathlib import Path
from nyar_bot.config import ConfigError, load_config


class ConfigTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.account = self.root / "account.json"
        self.settings = self.root / "config.json"
        self.account.write_text(json.dumps({"appid": "app", "secret": "secret"}))
        self.settings.write_text(json.dumps({"admin_openid": "admin"}))

    def test_minimal_config(self):
        config = load_config(self.account, self.settings)
        self.assertEqual((config.appid, config.admin_openid, config.qq_http_timeout_seconds),
                         ("app", "admin", 30))
        self.assertFalse(hasattr(config, "ai"))

    def test_old_ai_settings_are_ignored_without_mutation_or_secret_logging(self):
        for ai in ({"enabled": True, "api_key": "SENSITIVE", "backend": "invalid"},
                   "SENSITIVE", None, ["SENSITIVE"]):
            with self.subTest(ai_type=type(ai).__name__):
                self.settings.write_text(json.dumps({"admin_openid": "admin", "ai": ai}))
                before = self.settings.read_bytes()
                with self.assertLogs("nyar_bot.config", level="WARNING") as logs:
                    self.assertEqual(load_config(self.account, self.settings).admin_openid, "admin")
                self.assertNotIn("SENSITIVE", str(logs.output))
                self.assertEqual(self.settings.read_bytes(), before)

    def test_required_fields_and_types(self):
        for field in ("appid", "secret"):
            for value in (None, "", "  ", 42, True):
                with self.subTest(field=field, value=value):
                    self.account.write_text(json.dumps({"appid": "app", "secret": "s", field: value}))
                    with self.assertRaises(ConfigError): load_config(self.account, self.settings)

    def test_admin_and_timeout_validation(self):
        for settings in ({}, {"admin_openid": 1}, {"admin_openid": " "},
                         *({"admin_openid": "a", "qq_http_timeout_seconds": x}
                           for x in (0, -1, True, "30", 0.5, None))):
            with self.subTest(settings=settings):
                self.settings.write_text(json.dumps(settings))
                with self.assertRaises(ConfigError): load_config(self.account, self.settings)
        self.settings.write_text(json.dumps({"admin_openid": "a", "qq_http_timeout_seconds": 60}))
        self.assertEqual(load_config(self.account, self.settings).qq_http_timeout_seconds, 60)

    def test_invalid_or_missing_files(self):
        for content in ("{", "[]", "null"):
            self.settings.write_text(content)
            with self.assertRaises(ConfigError): load_config(self.account, self.settings)
        with self.assertRaises(ConfigError): load_config(self.root / "missing", self.settings)
