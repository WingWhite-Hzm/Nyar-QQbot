import io
import subprocess
import tempfile
import unittest
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from nyar_bot.config import AiConfig
from tools import run_dsh_stack as stack


class StartupTest(unittest.TestCase):
    def setUp(self):
        self.args = stack.create_parser(entrypoint=True).parse_args([])

    def test_local_model_is_opt_in(self):
        with patch.object(stack, "load_ai_config") as load:
            self.assertIsNone(stack.prepare_local_model(self.args))
        load.assert_not_called()

    def test_local_model_overrides_stale_path_only_in_memory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            model, server = root / "local.gguf", root / "server.exe"
            model.touch()
            server.touch()
            ai = AiConfig(enabled=True, backend="dsh", server_path=str(server))
            self.args.local_model = model
            with patch.object(stack, "load_ai_config", return_value=ai):
                local = stack.prepare_local_model(self.args)
            self.assertEqual(local.model_path, str(model))
            self.assertTrue(local.auto_start_server)
            self.assertEqual(local.backend, "llama_cpp")
            self.assertEqual(ai.backend, "dsh")
            self.assertNotEqual(ai.model_path, local.model_path)

    def test_local_model_rejects_remote_endpoint_and_missing_files(self):
        self.args.local_model = Path("missing.gguf")
        for url in ("https://example.org/v1", "http://127.0.0.1:8080/v1"):
            with (
                self.subTest(url=url),
                patch.object(stack, "load_ai_config", return_value=AiConfig(base_url=url)),
                self.assertRaises(stack.DshStackConfigurationError),
            ):
                stack.prepare_local_model(self.args)

    def test_main_defaults_reuse_but_legacy_launcher_does_not(self):
        self.assertTrue(self.args.reuse_gateway)
        self.assertFalse(stack.create_parser().parse_args([]).reuse_gateway)
        self.assertFalse(stack.create_parser(entrypoint=True).parse_args(
            ["--no-reuse-gateway"],
        ).reuse_gateway)

    def test_project_venv_is_preferred(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "project"
            executable = "Scripts/python.exe" if stack.os.name == "nt" else "bin/python"
            for base in (root, root.parent):
                path = base / ".venv-dsh" / executable
                path.parent.mkdir(parents=True)
                path.touch()
            self.assertEqual(stack._default_gateway_python(root), root / ".venv-dsh" / executable)

    def test_check_only_runs_preflight_without_launching_services(self):
        self.args.check_only = True
        config = MagicMock()
        with (
            patch.object(stack, "build_stack_config", return_value=config),
            patch.object(stack, "check_runtime") as check,
            patch.object(stack, "LlamaServerManager") as model,
            patch.object(stack, "DshStackSupervisor") as supervisor,
        ):
            self.assertEqual(stack.run_stack(self.args), 0)
        check.assert_called_once_with(config)
        model.assert_not_called()
        supervisor.assert_not_called()

    def test_runtime_failure_does_not_start_model_or_bot(self):
        with (
            patch.object(stack, "build_stack_config", return_value=MagicMock()),
            patch.object(stack, "check_runtime", side_effect=stack.DshStackStartupError("failed")),
            patch.object(stack, "LlamaServerManager") as model,
            patch.object(stack, "DshStackSupervisor") as supervisor,
        ):
            self.assertEqual(stack.run_stack(self.args), 1)
        model.assert_not_called()
        supervisor.assert_not_called()

    def test_local_model_brackets_supervisor_and_is_closed_on_interrupt(self):
        events = []
        manager = MagicMock()
        manager.__enter__.side_effect = lambda: events.append("model-start")
        manager.__exit__.side_effect = lambda *args: events.append("model-stop")
        supervisor = MagicMock()

        def interrupt():
            events.append("stack")
            raise KeyboardInterrupt

        supervisor.run.side_effect = interrupt
        with (
            patch.object(stack, "build_stack_config", return_value=MagicMock()),
            patch.object(stack, "prepare_local_model", return_value=AiConfig()),
            patch.object(stack, "check_runtime"),
            patch.object(stack, "LlamaServerManager", return_value=manager),
            patch.object(stack, "DshStackSupervisor", return_value=supervisor),
        ):
            self.assertEqual(stack.run_stack(self.args), 130)
        self.assertEqual(events, ["model-start", "stack", "model-stop"])

    def test_default_stack_never_constructs_llama_manager(self):
        with (
            patch.object(stack, "build_stack_config", return_value=MagicMock()),
            patch.object(stack, "check_runtime"),
            patch.object(stack, "LlamaServerManager") as model,
            patch.object(stack, "DshStackSupervisor") as supervisor,
        ):
            supervisor.return_value.run.return_value = 0
            self.assertEqual(stack.run_stack(self.args), 0)
        model.assert_not_called()

    def test_runtime_check_uses_gateway_interpreter_and_effective_profile(self):
        config = SimpleNamespace(
            gateway_command=("gateway-python", "-m", "services.dsh_gateway"),
            project_root=Path("/project"),
            gateway_environment={"MODEL_KEY": "secret"},
        )
        settings = SimpleNamespace(dsh_home=Path("/home"), profile_patch=Path("/patch"),
                                   dsh_bin=Path("/dsh"))
        with (
            patch.object(stack.GatewaySettings, "from_env", return_value=settings),
            patch.object(stack.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run,
        ):
            stack.check_runtime(config)
        command = run.call_args.args[0]
        self.assertEqual(command[0], "gateway-python")
        self.assertIn("--dsh-home", command)
        self.assertIn("--patch", command)
        self.assertIn("--dsh-bin", command)
        self.assertEqual(run.call_args.kwargs["env"], config.gateway_environment)

    def test_runtime_check_does_not_expose_child_output(self):
        config = MagicMock()
        config.gateway_command = ["python"]
        for result in (
            SimpleNamespace(returncode=1, stdout=b"secret", stderr=b"secret"),
            subprocess.TimeoutExpired("secret", 90),
        ):
            with (
                self.subTest(result=type(result).__name__),
                patch.object(stack.GatewaySettings, "from_env", return_value=MagicMock()),
                patch.object(stack.subprocess, "run") as run,
            ):
                if isinstance(result, Exception):
                    run.side_effect = result
                else:
                    run.return_value = result
                with self.assertRaises(stack.DshStackStartupError) as error:
                    stack.check_runtime(config)
                self.assertNotIn("secret", str(error.exception))

    def test_external_gateway_authentication_is_read_only_and_strict(self):
        for code, body, succeeds in (
            (404, b'{"code":"not_found"}', True),
            (401, b'{"code":"unauthorized"}', False),
            (404, b'{"detail":"Not Found"}', False),
            (404, b'[]', False),
            (503, b'{"code":"not_ready"}', False),
        ):
            with self.subTest(code=code, body=body):
                opener = MagicMock()
                opener.open.side_effect = urllib.error.HTTPError(
                    "http://127.0.0.1", code, "", {}, io.BytesIO(body),
                )
                with (
                    patch.object(stack, "probe_gateway_ready"),
                    patch.object(stack.urllib.request, "build_opener", return_value=opener),
                ):
                    if succeeds:
                        stack.verify_existing_gateway("http://127.0.0.1:8765", "token")
                    else:
                        with self.assertRaises(stack.DshStackStartupError):
                            stack.verify_existing_gateway("http://127.0.0.1:8765", "token")
                request = opener.open.call_args.args[0]
                self.assertEqual(request.get_method(), "GET")
                self.assertIsNone(request.data)

    def test_build_passes_config_and_account_to_non_recursive_bot_child(self):
        self.args.allow_enabled_domains = 3
        settings = SimpleNamespace(
            port=8765, instance_id="instance", shutdown_timeout_seconds=10,
            database_path=Path("/database"),
        )
        ai = AiConfig(enabled=True, backend="dsh")
        with (
            patch.object(stack, "load_ai_config", return_value=ai),
            patch.object(stack, "load_powershell_environment", return_value={}),
            patch.object(stack, "build_child_environments", return_value=({}, {})),
            patch.object(stack.GatewaySettings, "from_env", return_value=settings),
            patch.object(stack, "validate_deployment") as validate,
            patch.object(Path, "is_file", return_value=True),
        ):
            config = stack.build_stack_config(self.args)
        self.assertIn("--bot-only", config.bot_command)
        self.assertIn(str(self.args.config.resolve()), config.bot_command)
        self.assertIn(str(self.args.account.resolve()), config.bot_command)
        self.assertTrue(config.reuse_existing_gateway)
        self.assertEqual(validate.call_args.kwargs["allowed_enabled_domains"], 3)


if __name__ == "__main__":
    unittest.main()
