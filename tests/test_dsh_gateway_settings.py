import tempfile
import unittest
from pathlib import Path

from services.dsh_gateway.settings import GatewaySettings, GatewaySettingsError


class DshGatewaySettingsTest(unittest.TestCase):
    def setUp(self):
        self.temp_directory = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_directory.name)
        self.dsh_home = self.root / "dsh-home"
        self.dsh_home.mkdir()
        self.patch = self.root / "profile.patch.yml"
        self.patch.write_text("[]\n", encoding="utf-8")

    def tearDown(self):
        self.temp_directory.cleanup()

    def valid_env(self):
        return {
            "NYAR_DSH_GATEWAY_TOKEN": "token-" + "x" * 32,
            "NYAR_DSH_HOME": str(self.dsh_home),
            "NYAR_DSH_PATCH": str(self.patch),
            "NYAR_DSH_PROVIDER": "qwen",
            "NYAR_DSH_MODEL": "test-model",
            "NYAR_DSH_CREDENTIAL_ENV": "QWEN_API_KEY",
            "QWEN_API_KEY": "secret-local-value",
        }

    def test_from_env_requires_gateway_token(self):
        values = self.valid_env()
        del values["NYAR_DSH_GATEWAY_TOKEN"]

        with self.assertRaises(GatewaySettingsError):
            GatewaySettings.from_env(values, project_root=self.root)

    def test_from_env_requires_provider_credential(self):
        values = self.valid_env()
        del values["QWEN_API_KEY"]

        with self.assertRaises(GatewaySettingsError):
            GatewaySettings.from_env(values, project_root=self.root)

    def test_secret_values_are_excluded_from_repr(self):
        values = self.valid_env()
        settings = GatewaySettings.from_env(values, project_root=self.root)
        rendered = repr(settings)

        self.assertNotIn(values["NYAR_DSH_GATEWAY_TOKEN"], rendered)
        self.assertNotIn(values["QWEN_API_KEY"], rendered)
        self.assertNotIn(str(self.root), rendered)
        self.assertNotIn(settings.system_prompt, rendered)

    def test_debug_defaults_to_false_and_accepts_explicit_true(self):
        defaults = GatewaySettings.from_env(self.valid_env(), project_root=self.root)
        values = self.valid_env()
        values["NYAR_DSH_DEBUG"] = "true"
        enabled = GatewaySettings.from_env(values, project_root=self.root)

        self.assertFalse(defaults.debug)
        self.assertTrue(enabled.debug)

    def test_debug_rejects_ambiguous_values(self):
        values = self.valid_env()
        values["NYAR_DSH_DEBUG"] = "sometimes"

        with self.assertRaisesRegex(GatewaySettingsError, "NYAR_DSH_DEBUG"):
            GatewaySettings.from_env(values, project_root=self.root)

    def test_instance_id_is_optional_and_must_be_safe(self):
        defaults = GatewaySettings.from_env(self.valid_env(), project_root=self.root)
        self.assertEqual(defaults.instance_id, "")

        values = self.valid_env()
        values["NYAR_DSH_INSTANCE_ID"] = "nyar-supervisor-abc123"
        configured = GatewaySettings.from_env(values, project_root=self.root)
        self.assertEqual(configured.instance_id, "nyar-supervisor-abc123")

        values["NYAR_DSH_INSTANCE_ID"] = "unsafe instance"
        with self.assertRaisesRegex(GatewaySettingsError, "safe identifier"):
            GatewaySettings.from_env(values, project_root=self.root)

    def test_gateway_host_must_remain_on_loopback(self):
        values = self.valid_env()
        values["NYAR_DSH_HOST"] = "0.0.0.0"

        with self.assertRaisesRegex(GatewaySettingsError, "loopback"):
            GatewaySettings.from_env(values, project_root=self.root)

        values["NYAR_DSH_HOST"] = "::1"
        settings = GatewaySettings.from_env(values, project_root=self.root)
        self.assertEqual(settings.host, "::1")

    def test_runtime_workspace_is_created_only_when_prepared(self):
        values = self.valid_env()
        settings = GatewaySettings.from_env(values, project_root=self.root)

        self.assertFalse(settings.workspace_root.exists())
        self.assertFalse(settings.database_path.parent.exists())
        settings.prepare_runtime_directories()
        self.assertTrue(settings.workspace_root.is_dir())
        self.assertTrue(settings.database_path.parent.is_dir())
        self.assertFalse(settings.database_path.exists())

    def test_external_cli_is_optional_validated_and_not_printed(self):
        values = self.valid_env()
        self.assertIsNone(GatewaySettings.from_env(values).dsh_bin)
        binary = self.root / "dsh.cmd"
        binary.write_text("@echo off\n", encoding="utf-8")
        values["NYAR_DSH_BIN"] = str(binary)
        settings = GatewaySettings.from_env(values)
        self.assertEqual(settings.dsh_bin, binary)
        self.assertNotIn(str(binary), repr(settings))
        for path in ("relative/dsh.cmd", str(self.root), str(self.root / "missing.exe")):
            with self.subTest(path=path):
                values["NYAR_DSH_BIN"] = path
                with self.assertRaises(GatewaySettingsError):
                    GatewaySettings.from_env(values)
