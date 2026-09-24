import socket
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import tools.run_dsh_stack as stack_module
from tools.run_dsh_stack import (
    DshStackConfig,
    DshStackConfigurationError,
    DshStackRuntimeError,
    DshStackStartupError,
    DshStackSupervisor,
    build_child_environments,
    gateway_endpoint_occupied,
    load_powershell_environment,
    pending_gateway_request_count,
)


class FakeProcess:
    def __init__(self, name, statuses, events):
        self.name = name
        self.statuses = list(statuses)
        self.events = events
        self.returncode = None

    def poll(self):
        if self.statuses:
            self.returncode = self.statuses.pop(0)
        return self.returncode

    def terminate(self):
        self.events.append(f"terminate:{self.name}")
        self.returncode = 0

    def kill(self):
        self.events.append(f"kill:{self.name}")
        self.returncode = -9

    def wait(self, timeout=None):
        self.events.append(f"wait:{self.name}")
        if self.returncode is None:
            self.returncode = 0
        return self.returncode


class FakeClock:
    def __init__(self):
        self.value = 0.0

    def monotonic(self):
        return self.value

    def sleep(self, seconds):
        self.value += seconds


class FakeProcessJob:
    def __init__(self, events, *, assign_error=None):
        self.events = events
        self.assign_error = assign_error

    def assign(self, process):
        self.events.append(f"assign:{process.name}")
        if self.assign_error is not None:
            raise self.assign_error

    def close(self):
        self.events.append("job:close")


class DshStackEnvironmentTest(unittest.TestCase):
    def test_detects_an_occupied_gateway_endpoint(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            port = listener.getsockname()[1]

            self.assertTrue(
                gateway_endpoint_occupied(f"http://127.0.0.1:{port}")
            )

    def test_reads_literal_powershell_environment_without_executing_it(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "gateway-env.ps1"
            path.write_text(
                '\ufeff# local only\n$env:NYAR_DSH_PROVIDER = "qwen"\n'
                "$env:QWEN_API_KEY = 'secret-$value' # literal\n",
                encoding="utf-8",
            )

            values = load_powershell_environment(path)

        self.assertEqual(
            values,
            {
                "NYAR_DSH_PROVIDER": "qwen",
                "QWEN_API_KEY": "secret-$value",
            },
        )

    def test_rejects_non_literal_powershell_statements(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "gateway-env.ps1"
            path.write_text(
                "$generated = [Guid]::NewGuid()\n",
                encoding="utf-8",
            )

            with self.assertRaisesRegex(
                DshStackConfigurationError,
                "unsupported environment assignment",
            ):
                load_powershell_environment(path)

    def test_model_credential_is_removed_from_bot_environment(self):
        gateway, bot = build_child_environments(
            {
                "PATH": "runtime",
                "QWEN_API_KEY": "parent-secret",
                "NYAR_DSH_MODEL": "parent-model",
            },
            {
                "NYAR_DSH_GATEWAY_TOKEN": "a" * 32,
                "NYAR_DSH_CREDENTIAL_ENV": "QWEN_API_KEY",
                "QWEN_API_KEY": "gateway-secret",
                "SECONDARY_MODEL_KEY": "secondary-secret",
                "NYAR_DSH_MODEL": "provider-model",
            },
            {"NYAR_DSH_GATEWAY_TOKEN": "a" * 32},
        )

        self.assertEqual(gateway["QWEN_API_KEY"], "gateway-secret")
        self.assertEqual(gateway["NYAR_DSH_MODEL"], "provider-model")
        self.assertNotIn("QWEN_API_KEY", bot)
        self.assertNotIn("SECONDARY_MODEL_KEY", bot)
        self.assertNotIn("NYAR_DSH_MODEL", bot)
        self.assertEqual(bot["NYAR_DSH_GATEWAY_TOKEN"], "a" * 32)
        self.assertEqual(bot["PATH"], "runtime")

    def test_rejects_mismatched_gateway_tokens(self):
        with self.assertRaisesRegex(DshStackConfigurationError, "do not match"):
            build_child_environments(
                {},
                {
                    "NYAR_DSH_GATEWAY_TOKEN": "a" * 32,
                    "QWEN_API_KEY": "gateway-secret",
                },
                {"NYAR_DSH_GATEWAY_TOKEN": "b" * 32},
            )

    def test_rejects_model_credential_in_bot_overrides(self):
        with self.assertRaisesRegex(
            DshStackConfigurationError,
            "must not contain",
        ):
            build_child_environments(
                {},
                {
                    "NYAR_DSH_GATEWAY_TOKEN": "a" * 32,
                    "NYAR_DSH_CREDENTIAL_ENV": "MODEL_KEY",
                    "MODEL_KEY": "gateway-secret",
                },
                {"MODEL_KEY": "leaked-secret"},
            )

    def test_pending_request_count_is_read_only_and_aggregate(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            database = Path(temporary_directory) / "gateway.sqlite3"
            with closing(sqlite3.connect(database)) as connection:
                connection.execute(
                    "CREATE TABLE dsh_gateway_requests (status TEXT NOT NULL)"
                )
                connection.executemany(
                    "INSERT INTO dsh_gateway_requests VALUES (?)",
                    [("queued",), ("running",), ("succeeded",)],
                )
                connection.commit()

            count = pending_gateway_request_count(database)

        self.assertEqual(count, 2)


class DshStackSupervisorTest(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary_directory.name)
        self.events = []

    def tearDown(self):
        self.temporary_directory.cleanup()

    def make_config(self, **overrides):
        values = {
            "project_root": self.root,
            "gateway_command": ("gateway-python", "-m", "services.dsh_gateway"),
            "bot_command": ("bot-python", "main.py"),
            "gateway_environment": {"ROLE": "gateway"},
            "bot_environment": {"ROLE": "bot"},
            "gateway_base_url": "http://127.0.0.1:8765",
            "gateway_database_path": self.root / "gateway.sqlite3",
            "gateway_log_path": self.root / "logs" / "gateway.log",
            "bot_log_path": self.root / "logs" / "bot.log",
            "gateway_instance_id": "",
            "startup_timeout_seconds": 1.0,
            "shutdown_timeout_seconds": 1.0,
            "poll_interval_seconds": 0.1,
            "gateway_restart_limit": 1,
            "gateway_restart_backoff_seconds": 0.1,
            "drain_timeout_seconds": 0,
        }
        values.update(overrides)
        return DshStackConfig(**values)

    def popen_factory(self, processes):
        queue = list(processes)

        def create(command, **kwargs):
            process = queue.pop(0)
            self.events.append(f"start:{process.name}")
            self.events.append(f"role:{kwargs['env']['ROLE']}")
            return process

        return create

    def test_gateway_becomes_ready_before_bot_starts(self):
        gateway = FakeProcess("gateway", [None, None], self.events)
        bot = FakeProcess("bot", [0], self.events)

        def ready_probe(_url, _timeout):
            self.events.append("gateway:ready")
            return "expected-instance"

        supervisor = DshStackSupervisor(
            self.make_config(gateway_instance_id="expected-instance"),
            popen_factory=self.popen_factory([gateway, bot]),
            ready_probe=ready_probe,
        )

        status = supervisor.run()

        self.assertEqual(status, 0)
        self.assertLess(
            self.events.index("gateway:ready"),
            self.events.index("start:bot"),
        )
        self.assertIn("terminate:gateway", self.events)

    def test_occupied_gateway_endpoint_prevents_any_child_start(self):
        supervisor = DshStackSupervisor(
            self.make_config(),
            popen_factory=self.popen_factory([]),
            endpoint_occupied=lambda _url: True,
        )

        with self.assertRaisesRegex(DshStackStartupError, "already occupied"):
            supervisor.run()

        self.assertFalse(any(event.startswith("start:") for event in self.events))

    def test_readiness_from_another_gateway_never_starts_bot(self):
        gateway = FakeProcess("gateway", [None, None], self.events)
        supervisor = DshStackSupervisor(
            self.make_config(gateway_instance_id="expected-instance"),
            popen_factory=self.popen_factory([gateway]),
            ready_probe=lambda _url, _timeout: "old-instance",
        )

        with self.assertRaisesRegex(DshStackStartupError, "another process"):
            supervisor.run()

        self.assertNotIn("start:bot", self.events)
        self.assertIn("terminate:gateway", self.events)

    def test_readiness_timeout_never_starts_bot_and_stops_gateway(self):
        gateway = FakeProcess("gateway", [None] * 20, self.events)
        clock = FakeClock()
        pending_calls = []
        supervisor = DshStackSupervisor(
            self.make_config(
                startup_timeout_seconds=0.2,
                drain_timeout_seconds=1.0,
            ),
            popen_factory=self.popen_factory([gateway]),
            ready_probe=lambda _url, _timeout: (_ for _ in ()).throw(
                DshStackStartupError("not ready")
            ),
            pending_counter=lambda path: pending_calls.append(path),
            monotonic=clock.monotonic,
            sleep=clock.sleep,
        )

        with self.assertRaisesRegex(DshStackStartupError, "timed out"):
            supervisor.run()

        self.assertNotIn("start:bot", self.events)
        self.assertIn("terminate:gateway", self.events)
        self.assertEqual(pending_calls, [])

    def test_gateway_is_restarted_without_restarting_bot(self):
        gateway_one = FakeProcess("gateway-1", [None, 1], self.events)
        bot = FakeProcess("bot", [None, 0], self.events)
        gateway_two = FakeProcess("gateway-2", [None, None], self.events)
        supervisor = DshStackSupervisor(
            self.make_config(),
            popen_factory=self.popen_factory([gateway_one, bot, gateway_two]),
            ready_probe=lambda _url, _timeout: None,
            sleep=lambda _seconds: None,
        )

        status = supervisor.run()

        self.assertEqual(status, 0)
        self.assertEqual(self.events.count("start:bot"), 1)
        self.assertEqual(self.events.count("start:gateway-2"), 1)
        self.assertIn("terminate:gateway-2", self.events)

    def test_gateway_restart_limit_stops_the_stack(self):
        gateway = FakeProcess("gateway", [None, 1], self.events)
        bot = FakeProcess("bot", [None, None], self.events)
        supervisor = DshStackSupervisor(
            self.make_config(gateway_restart_limit=0),
            popen_factory=self.popen_factory([gateway, bot]),
            ready_probe=lambda _url, _timeout: None,
            sleep=lambda _seconds: None,
        )

        with self.assertRaisesRegex(DshStackRuntimeError, "restart limit"):
            supervisor.run()

        self.assertIn("terminate:bot", self.events)
        self.assertEqual(self.events.count("start:gateway"), 1)

    def test_interrupt_stops_bot_before_gateway(self):
        gateway = FakeProcess("gateway", [None, None, None], self.events)
        bot = FakeProcess("bot", [None, None], self.events)

        def interrupt(_seconds):
            raise KeyboardInterrupt

        supervisor = DshStackSupervisor(
            self.make_config(),
            popen_factory=self.popen_factory([gateway, bot]),
            ready_probe=lambda _url, _timeout: None,
            sleep=interrupt,
        )

        with self.assertRaises(KeyboardInterrupt):
            supervisor.run()

        self.assertLess(
            self.events.index("terminate:bot"),
            self.events.index("terminate:gateway"),
        )

    def test_forced_shutdown_kills_child_after_timeout(self):
        class StubbornProcess(FakeProcess):
            def terminate(self):
                self.events.append(f"terminate:{self.name}")

            def wait(self, timeout=None):
                self.events.append(f"wait:{self.name}")
                if not self.returncode:
                    raise subprocess.TimeoutExpired(self.name, timeout)
                return self.returncode

        process = StubbornProcess("gateway", [None], self.events)
        supervisor = DshStackSupervisor(
            self.make_config(),
            popen_factory=self.popen_factory([]),
        )

        supervisor._stop_process(process)

        self.assertEqual(
            self.events,
            ["terminate:gateway", "wait:gateway", "kill:gateway", "wait:gateway"],
        )

    def test_windows_shutdown_uses_control_break_before_force(self):
        class BreakAwareProcess(FakeProcess):
            def send_signal(self, sent_signal):
                self.events.append(f"signal:{sent_signal}")
                self.returncode = 0

        process = BreakAwareProcess("gateway", [None], self.events)
        supervisor = DshStackSupervisor(
            self.make_config(),
            popen_factory=self.popen_factory([]),
        )

        with (
            patch.object(stack_module.os, "name", "nt"),
            patch.object(stack_module.signal, "CTRL_BREAK_EVENT", 21, create=True),
        ):
            supervisor._stop_process(process)

        self.assertEqual(self.events, ["signal:21", "wait:gateway"])

    def test_children_are_assigned_to_process_job_and_job_closes_last(self):
        gateway = FakeProcess("gateway", [None, None], self.events)
        bot = FakeProcess("bot", [0], self.events)
        process_job = FakeProcessJob(self.events)
        supervisor = DshStackSupervisor(
            self.make_config(),
            popen_factory=self.popen_factory([gateway, bot]),
            ready_probe=lambda _url, _timeout: None,
            process_job=process_job,
        )

        supervisor.run()

        self.assertIn("assign:gateway", self.events)
        self.assertIn("assign:bot", self.events)
        self.assertGreater(
            self.events.index("job:close"),
            self.events.index("terminate:gateway"),
        )

    def test_containment_failure_kills_uncontained_child(self):
        gateway = FakeProcess("gateway", [None], self.events)
        process_job = FakeProcessJob(
            self.events,
            assign_error=stack_module.ProcessContainmentError("denied"),
        )
        supervisor = DshStackSupervisor(
            self.make_config(),
            popen_factory=self.popen_factory([gateway]),
            process_job=process_job,
        )

        with self.assertRaisesRegex(DshStackStartupError, "containment"):
            supervisor.run()

        self.assertIn("kill:gateway", self.events)
        self.assertIn("job:close", self.events)

    def test_shutdown_waits_for_pending_gateway_requests(self):
        gateway = FakeProcess("gateway", [None, None, None, None], self.events)
        bot = FakeProcess("bot", [0], self.events)
        pending = [2, 1, 0]
        clock = FakeClock()

        def pending_counter(_path):
            count = pending.pop(0)
            self.events.append(f"pending:{count}")
            return count

        supervisor = DshStackSupervisor(
            self.make_config(drain_timeout_seconds=1.0),
            popen_factory=self.popen_factory([gateway, bot]),
            ready_probe=lambda _url, _timeout: None,
            pending_counter=pending_counter,
            monotonic=clock.monotonic,
            sleep=clock.sleep,
        )

        supervisor.run()

        self.assertEqual(
            [event for event in self.events if event.startswith("pending:")],
            ["pending:2", "pending:1", "pending:0"],
        )
        self.assertLess(
            self.events.index("pending:0"),
            self.events.index("terminate:gateway"),
        )

    def test_drain_timeout_still_stops_gateway(self):
        gateway = FakeProcess("gateway", [None] * 20, self.events)
        bot = FakeProcess("bot", [0], self.events)
        clock = FakeClock()
        supervisor = DshStackSupervisor(
            self.make_config(drain_timeout_seconds=0.2),
            popen_factory=self.popen_factory([gateway, bot]),
            ready_probe=lambda _url, _timeout: None,
            pending_counter=lambda _path: 1,
            monotonic=clock.monotonic,
            sleep=clock.sleep,
        )

        supervisor.run()

        self.assertGreaterEqual(clock.value, 0.2)
        self.assertIn("terminate:gateway", self.events)


if __name__ == "__main__":
    unittest.main()
