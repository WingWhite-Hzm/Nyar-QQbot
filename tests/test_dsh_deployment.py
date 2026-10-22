import json
import os
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from nyar_bot.config import AiConfig
from services.dsh_gateway.settings import GatewaySettings
from tools.check_dsh_deployment import (
    DeploymentCheckError,
    probe_gateway_ready,
    validate_deployment,
)


class HealthResponse:
    def __init__(self, payload: bytes, *, status: int = 200):
        self.payload = payload
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, exception_type, exception, traceback):
        return False

    def read(self, _limit: int) -> bytes:
        return self.payload


class DshDeploymentCheckTest(unittest.TestCase):
    def setUp(self):
        self.temp_directory = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_directory.name)
        self.dsh_home = self.root / "dsh-home"
        self.dsh_home.mkdir()
        self.profile_patch = self.root / "profile.patch.yml"
        self.profile_patch.write_text("[]\n", encoding="utf-8")
        self.token = "deployment-token-" + "x" * 32
        self.ai_config = AiConfig(
            enabled=True,
            backend="dsh",
            dsh_gateway_url="http://127.0.0.1:8765",
            dsh_gateway_token_env="DEPLOYMENT_GATEWAY_TOKEN",
            proactive_reply_enabled=False,
            memory_sqlite_path="data/ai_memory/memory.sqlite3",
        )
        self.gateway_settings = GatewaySettings(
            auth_token=self.token,
            dsh_home=self.dsh_home,
            workspace_root=self.root / "gateway-workspace",
            database_path=self.root / "dsh-data" / "gateway.sqlite3",
            profile_patch=self.profile_patch,
            provider="test-provider",
            model="test-model",
            credential_env="TEST_API_KEY",
            credential_value="credential-secret",
            environment="phase1-gray",
        )
        self.environ = {"DEPLOYMENT_GATEWAY_TOKEN": self.token}

    def tearDown(self):
        self.temp_directory.cleanup()

    def validate(self, ai_config=None, gateway_settings=None, **kwargs):
        return validate_deployment(
            ai_config or self.ai_config,
            gateway_settings or self.gateway_settings,
            self.environ,
            project_root=self.root,
            **kwargs,
        )

    def test_valid_gray_configuration_passes_without_exposing_values(self):
        report = self.validate()

        self.assertIn("bot_backend=dsh", report.checks)
        self.assertIn("gateway_token=matched", report.checks)
        self.assertIn("gateway_database=isolated", report.checks)
        self.assertIn("bot_delivery_outbox=isolated", report.checks)
        self.assertNotIn(self.token, repr(report))
        self.assertNotIn(str(self.root), repr(report))

    def test_window_database_cannot_overlap_gateway_database(self):
        config = replace(self.ai_config, window_reply_enabled=True,
                         window_reply_scope_keys=("group:test",),
                         window_reply_store_path=str(self.gateway_settings.database_path))
        with self.assertRaisesRegex(DeploymentCheckError, "window_database_overlaps_existing_storage"):
            self.validate(ai_config=config)

    def test_bot_must_enable_dsh_and_disable_proactive_replies(self):
        config = replace(
            self.ai_config,
            enabled=False,
            backend="api",
            proactive_reply_enabled=True,
        )

        with self.assertRaises(DeploymentCheckError) as raised:
            self.validate(ai_config=config)

        self.assertEqual(
            raised.exception.codes,
            (
                "bot_ai_disabled",
                "proactive_reply_must_be_disabled",
            ),
        )

    def test_gateway_token_and_endpoint_must_match_bot(self):
        config = replace(
            self.ai_config,
            dsh_gateway_url="http://localhost:9876",
        )
        settings = replace(
            self.gateway_settings,
            auth_token="different-token-" + "y" * 32,
        )

        with self.assertRaises(DeploymentCheckError) as raised:
            self.validate(ai_config=config, gateway_settings=settings)

        self.assertEqual(
            raised.exception.codes,
            ("gateway_token_mismatch", "gateway_port_mismatch"),
        )
        self.assertNotIn(settings.auth_token, str(raised.exception))

    def test_debug_requires_explicit_preflight_override(self):
        settings = replace(self.gateway_settings, debug=True)

        with self.assertRaises(DeploymentCheckError) as raised:
            self.validate(gateway_settings=settings)
        self.assertEqual(
            raised.exception.codes,
            ("gateway_debug_must_be_disabled",),
        )

        report = self.validate(gateway_settings=settings, allow_debug=True)
        self.assertIn("gateway_debug=explicitly_allowed", report.checks)

    def test_gateway_database_must_not_reuse_ai_memory_database(self):
        shared_path = self.root / "data" / "ai_memory" / "memory.sqlite3"
        settings = replace(self.gateway_settings, database_path=shared_path)

        with self.assertRaises(DeploymentCheckError) as raised:
            self.validate(gateway_settings=settings)

        self.assertEqual(
            raised.exception.codes,
            ("gateway_database_overlaps_ai_memory",),
        )

    def test_bot_delivery_outbox_must_use_an_isolated_database(self):
        shared_path = self.root / "dsh-data" / "gateway.sqlite3"
        config = replace(
            self.ai_config,
            dsh_delivery_outbox_path=str(shared_path),
        )

        with self.assertRaises(DeploymentCheckError) as raised:
            self.validate(ai_config=config)

        self.assertEqual(
            raised.exception.codes,
            ("gateway_database_overlaps_bot_outbox",),
        )

    def test_enabled_domains_are_unrestricted_unless_count_is_explicit(self):
        chat_state = self.root / "data" / "ai_chat" / "state.json"
        chat_state.parent.mkdir(parents=True)
        chat_state.write_text(
            json.dumps(
                {
                    "domains": {
                        "private:user:SENSITIVE_USER": {"enabled": True},
                        "group:SENSITIVE_GROUP": {"enabled": False},
                    }
                }
            ),
            encoding="utf-8",
        )

        before = chat_state.read_bytes()
        report = self.validate()
        self.assertIn("bot_ai_enabled_domains=1", report.checks)
        self.assertNotIn("SENSITIVE_USER", repr(report))

        for expected in (0, 2):
            with self.subTest(expected=expected), self.assertRaises(DeploymentCheckError) as raised:
                self.validate(allowed_enabled_domains=expected)
            self.assertEqual(raised.exception.codes, ("unexpected_enabled_ai_domains",))
            self.assertNotIn("SENSITIVE_USER", str(raised.exception))

        report = self.validate(allowed_enabled_domains=1)
        self.assertIn("bot_ai_enabled_domains=1", report.checks)
        self.assertEqual(chat_state.read_bytes(), before)

    def test_unrestricted_domains_still_require_readable_state(self):
        chat_state = self.root / self.ai_config.chat_state_path
        chat_state.parent.mkdir(parents=True)
        chat_state.write_text("{invalid", encoding="utf-8")
        with self.assertRaises(DeploymentCheckError) as raised:
            self.validate()
        self.assertEqual(raised.exception.codes, ("bot_chat_state_invalid",))

    def test_script_entrypoint_can_import_project_modules(self):
        project_root = Path(__file__).resolve().parents[1]
        environment = os.environ.copy()
        for name in tuple(environment):
            if name.startswith("NYAR_DSH_") or name == "QWEN_API_KEY":
                environment.pop(name)

        completed = subprocess.run(
            [
                sys.executable,
                str(project_root / "tools" / "check_dsh_deployment.py"),
                "--config",
                str(project_root / "config.example.json"),
            ],
            cwd=project_root,
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            check=False,
        )

        self.assertEqual(completed.returncode, 1)
        self.assertIn("gateway_settings_invalid", completed.stderr)
        self.assertNotIn("ModuleNotFoundError", completed.stderr)

    def test_online_probe_requires_live_and_ready_safe_shapes(self):
        opener = Mock()
        opener.open.side_effect = (
            HealthResponse(b'{"status":"ok"}'),
            HealthResponse(b'{"status":"ready"}'),
        )
        with patch(
            "tools.check_dsh_deployment.urllib.request.build_opener",
            return_value=opener,
        ):
            probe_gateway_ready("http://127.0.0.1:8765")

        self.assertEqual(opener.open.call_count, 2)

        opener = Mock()
        opener.open.side_effect = (
            HealthResponse(b'{"status":"ok"}'),
            HealthResponse(b'{"status":"not_ready"}', status=503),
        )
        with (
            patch(
                "tools.check_dsh_deployment.urllib.request.build_opener",
                return_value=opener,
            ),
            self.assertRaises(DeploymentCheckError) as raised,
        ):
            probe_gateway_ready("http://127.0.0.1:8765")

        self.assertEqual(
            raised.exception.codes,
            ("gateway_health_ready_failed",),
        )


if __name__ == "__main__":
    unittest.main()
