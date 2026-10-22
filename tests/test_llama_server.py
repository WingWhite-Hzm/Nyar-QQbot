import subprocess
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from nyar_bot.ai.llama_cpp_client import LlamaCppChatConfig, LlamaCppError
from nyar_bot.ai.llama_server import (
    LlamaServerError,
    LlamaServerManager,
    build_llama_server_command,
    parse_base_url_host_port,
)
from nyar_bot.config import AiConfig


class FakeClient:
    def __init__(self, result):
        self.result = result

    def list_models(self) -> list[str]:
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class SequenceClientFactory:
    def __init__(self, results):
        self.results = list(results)
        self.configs: list[LlamaCppChatConfig] = []

    def __call__(self, config: LlamaCppChatConfig) -> FakeClient:
        self.configs.append(config)
        if self.results:
            return FakeClient(self.results.pop(0))
        return FakeClient(["test-model"])


class FakeProcess:
    def __init__(self):
        self.returncode = None
        self.terminate_called = False
        self.kill_called = False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminate_called = True

    def kill(self):
        self.kill_called = True
        self.returncode = -9

    def wait(self, timeout=None):
        self.returncode = 0
        return self.returncode


class LlamaServerManagerTest(unittest.TestCase):
    def setUp(self):
        self.temp_directory = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp_directory.name)
        self.server_path = self.directory / "llama-server.exe"
        self.model_path = self.directory / "model.gguf"
        self.log_path = self.directory / "llama-server.log"
        self.server_path.write_text("", encoding="utf-8")
        self.model_path.write_text("", encoding="utf-8")

    def tearDown(self):
        self.temp_directory.cleanup()

    def make_config(self, **overrides) -> AiConfig:
        values = {
            "enabled": True,
            "base_url": "http://127.0.0.1:8080/v1",
            "server_path": str(self.server_path),
            "model_path": str(self.model_path),
            "server_log_path": str(self.log_path),
            "server_startup_timeout_seconds": 3,
            "server_probe_timeout_seconds": 1,
            "auto_start_server": True,
        }
        values.update(overrides)
        return AiConfig(**values)

    def test_disabled_ai_does_not_start_server(self):
        popen_calls = []
        manager = LlamaServerManager(
            self.make_config(enabled=False),
            popen_factory=lambda *args, **kwargs: popen_calls.append(args),
        )

        manager.start_if_enabled()

        self.assertEqual(popen_calls, [])

    def test_interrupt_during_startup_stops_owned_model(self):
        process = FakeProcess()
        manager = LlamaServerManager(
            self.make_config(),
            popen_factory=lambda *args, **kwargs: process,
            client_factory=SequenceClientFactory([LlamaCppError("not ready")]),
        )
        with (
            patch.object(manager, "_wait_until_ready", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            manager.start_if_enabled()
        self.assertTrue(process.terminate_called)
        self.assertIsNone(manager.process)
        self.assertIsNone(manager._log_file)

    def test_auto_start_can_be_disabled(self):
        popen_calls = []
        manager = LlamaServerManager(
            self.make_config(auto_start_server=False),
            popen_factory=lambda *args, **kwargs: popen_calls.append(args),
        )

        manager.start_if_enabled()

        self.assertEqual(popen_calls, [])

    def test_api_backend_never_starts_local_server(self):
        popen_calls = []
        manager = LlamaServerManager(
            self.make_config(backend="api"),
            popen_factory=lambda *args, **kwargs: popen_calls.append(args),
            client_factory=SequenceClientFactory([["remote-model"]]),
        )

        manager.start_if_enabled()

        self.assertEqual(popen_calls, [])
        self.assertFalse(manager.reused_existing_server)

    def test_dsh_backend_never_probes_or_starts_local_server(self):
        popen_calls = []
        client_factory = SequenceClientFactory([["must-not-be-probed"]])
        manager = LlamaServerManager(
            self.make_config(backend="dsh"),
            popen_factory=lambda *args, **kwargs: popen_calls.append(args),
            client_factory=client_factory,
        )

        manager.start_if_enabled()

        self.assertEqual(popen_calls, [])
        self.assertEqual(client_factory.configs, [])
        self.assertFalse(manager.reused_existing_server)

    def test_existing_server_is_reused_without_starting_process(self):
        popen_calls = []
        client_factory = SequenceClientFactory([["already-running"]])
        manager = LlamaServerManager(
            self.make_config(),
            popen_factory=lambda *args, **kwargs: popen_calls.append(args),
            client_factory=client_factory,
        )

        manager.start_if_enabled()
        manager.stop()

        self.assertTrue(manager.reused_existing_server)
        self.assertEqual(popen_calls, [])
        self.assertEqual(client_factory.configs[0].timeout_seconds, 1)

    def test_starts_and_stops_owned_process(self):
        process = FakeProcess()
        popen_calls = []

        def fake_popen(command, **kwargs):
            popen_calls.append((command, kwargs))
            return process

        manager = LlamaServerManager(
            self.make_config(),
            popen_factory=fake_popen,
            client_factory=SequenceClientFactory(
                [LlamaCppError("未启动"), ["qwen3-8b-q4_k_m"]]
            ),
            sleep=lambda seconds: None,
        )

        manager.start_if_enabled()
        manager.stop()

        command, kwargs = popen_calls[0]
        self.assertEqual(command[0], str(self.server_path))
        self.assertIn(str(self.model_path), command)
        self.assertIn("--host", command)
        self.assertIn("127.0.0.1", command)
        self.assertIn("--port", command)
        self.assertIn("8080", command)
        self.assertIs(kwargs["stderr"], subprocess.STDOUT)
        self.assertTrue(process.terminate_called)
        self.assertTrue(self.log_path.exists())

    def test_build_command_uses_custom_base_url_port(self):
        command = build_llama_server_command(
            self.make_config(base_url="http://0.0.0.0:9090/v1")
        )

        self.assertIn("0.0.0.0", command)
        self.assertIn("9090", command)

    def test_missing_model_is_reported_before_process_start(self):
        missing_model = self.directory / "missing.gguf"
        manager = LlamaServerManager(
            self.make_config(model_path=str(missing_model)),
            client_factory=SequenceClientFactory([LlamaCppError("未启动")]),
        )

        with self.assertRaisesRegex(LlamaServerError, "GGUF"):
            manager.start_if_enabled()

    def test_base_url_requires_hostname(self):
        with self.assertRaisesRegex(LlamaServerError, "base_url"):
            parse_base_url_host_port("/v1")


if __name__ == "__main__":
    unittest.main()
