import subprocess
import sys
import unittest
from unittest.mock import MagicMock, patch

import main as production_main
import tools.run_with_local_llama as local_launcher
from nyar_bot.app import run_bot
from nyar_bot.config import AiConfig, AppConfig
from tools.run_with_local_llama import (
    LocalLlamaConfigurationError,
    prepare_local_llama_config,
)


def make_config(*, backend="dsh", auto_start_server=False, enabled=True):
    return AppConfig(
        appid="appid",
        secret="secret",
        admin_openid="admin",
        qq_http_timeout_seconds=30,
        ai=AiConfig(
            enabled=enabled,
            backend=backend,
            auto_start_server=auto_start_server,
        ),
    )


class FakeClient:
    instances = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.run_calls = []
        self.instances.append(self)

    def run(self, **kwargs):
        self.run_calls.append(kwargs)


class BotEntrypointTest(unittest.TestCase):
    def setUp(self):
        FakeClient.instances.clear()

    def test_run_bot_only_constructs_and_runs_qq_client(self):
        config = make_config()
        intents = object()

        run_bot(
            config,
            client_factory=FakeClient,
            intents_factory=lambda **kwargs: intents,
        )

        client = FakeClient.instances[0]
        self.assertIs(client.kwargs["intents"], intents)
        self.assertEqual(client.kwargs["admin_openid"], "admin")
        self.assertEqual(client.kwargs["timeout"], 30)
        self.assertEqual(client.run_calls, [{"appid": "appid", "secret": "secret"}])

    def test_run_bot_never_creates_model_process_for_any_backend(self):
        for backend in ("dsh", "api", "llama_cpp"):
            with self.subTest(backend=backend), patch.object(
                subprocess,
                "Popen",
            ) as popen:
                run_bot(
                    make_config(backend=backend, auto_start_server=True),
                    client_factory=FakeClient,
                    intents_factory=lambda **kwargs: object(),
                )
                popen.assert_not_called()

    def test_production_main_delegates_without_llama_manager(self):
        config = make_config()
        with (
            patch.object(production_main, "load_config", return_value=config),
            patch.object(production_main, "run_bot") as delegated,
        ):
            production_main.main()

        delegated.assert_called_once_with(config)
        self.assertFalse(hasattr(production_main, "LlamaServerManager"))

    def test_legacy_main_setting_emits_migration_warning(self):
        config = make_config(backend="llama_cpp", auto_start_server=True)

        with self.assertLogs("main", level="WARNING") as logs:
            production_main.warn_legacy_local_model_setting(config)

        self.assertIn("ignored by main.py", "\n".join(logs.output))

    def test_non_llama_backend_does_not_emit_legacy_warning(self):
        with patch.object(production_main._log, "warning") as warning:
            production_main.warn_legacy_local_model_setting(
                make_config(backend="dsh", auto_start_server=True)
            )

        warning.assert_not_called()

    def test_explicit_local_launcher_forces_model_management(self):
        prepared = prepare_local_llama_config(
            make_config(backend="llama_cpp", auto_start_server=False)
        )

        self.assertTrue(prepared.ai.auto_start_server)
        self.assertEqual(prepared.ai.backend, "llama_cpp")

    def test_explicit_local_launcher_rejects_disabled_ai(self):
        with self.assertRaisesRegex(LocalLlamaConfigurationError, "enabled"):
            prepare_local_llama_config(make_config(enabled=False))

    def test_explicit_local_launcher_rejects_non_llama_backend(self):
        with self.assertRaisesRegex(LocalLlamaConfigurationError, "llama_cpp"):
            prepare_local_llama_config(make_config(backend="dsh"))

    def test_explicit_local_launcher_owns_manager_lifecycle(self):
        configured = make_config(backend="llama_cpp", auto_start_server=False)
        manager = MagicMock()
        manager.__enter__.return_value = manager
        with (
            patch.object(local_launcher, "load_config", return_value=configured),
            patch.object(
                local_launcher,
                "LlamaServerManager",
                return_value=manager,
            ) as manager_factory,
            patch.object(local_launcher, "run_bot") as delegated,
            patch.object(sys, "argv", ["run_with_local_llama.py"]),
        ):
            status = local_launcher.main()

        self.assertEqual(status, 0)
        managed_config = manager_factory.call_args.args[0]
        self.assertTrue(managed_config.auto_start_server)
        delegated.assert_called_once()
        manager.__enter__.assert_called_once_with()
        manager.__exit__.assert_called_once()


if __name__ == "__main__":
    unittest.main()
