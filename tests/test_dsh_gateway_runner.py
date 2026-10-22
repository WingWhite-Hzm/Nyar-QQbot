import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from deepseek_harness.errors import JsonRpcError, TransportClosedError

from services.dsh_gateway.runner import (
    DshSdkRunner,
    RunnerFailedError,
    RunnerTimeoutError,
    RunnerUnavailableError,
    normalize_reply,
)
from services.dsh_gateway.settings import GatewaySettings


class FakeSession:
    def __init__(self, harness, session_id):
        self.harness = harness
        self.id = session_id
        self.open_calls = 0
        self.run_error = None
        self.finish_reason = "completed"

    def get_working_directory(self):
        self.open_calls += 1
        if self.harness.open_error:
            raise self.harness.open_error
        if self.id in self.harness.history:
            raise JsonRpcError(-32603, f'session "{self.id}" already exists')
        self.harness.history[self.id] = []
        return "/workspace"

    def run(self, prompt):
        if self.run_error:
            raise self.run_error
        self.harness.history[self.id].append(prompt)
        return SimpleNamespace(
            final_response="|".join(self.harness.history[self.id]),
            finish_reason=self.finish_reason,
        )


class FakeHarness:
    def __init__(self, history):
        self.history = history
        self.start_session = Mock(side_effect=lambda sid: FakeSession(self, sid))
        self.resume_session = Mock(side_effect=lambda sid: FakeSession(self, sid))
        self.start = Mock()
        self.close = Mock()
        self.open_error = None


class DshSessionRecoveryTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.settings = GatewaySettings(
            auth_token="t" * 32,
            dsh_home=root,
            workspace_root=root / "workspace",
            database_path=root / "gateway.sqlite3",
            profile_patch=root / "test.patch.yml",
            provider="test",
            model="test",
            credential_env="TEST_API_KEY",
            credential_value="SECRET_CREDENTIAL",
        )
        self.history = {}
        self.harnesses = []

        def create(**kwargs):
            harness = FakeHarness(self.history)
            self.harnesses.append(harness)
            return harness

        factory = patch("services.dsh_gateway.runner.DeepSeekHarness", side_effect=create)
        self.factory = factory.start()
        self.addCleanup(factory.stop)
        self.runner = DshSdkRunner(self.settings)
        self.addCleanup(self.runner.close)

    def test_continuous_turns_use_one_handle_and_same_session_id(self):
        self.runner.run("first", session_id="private-a")
        result = self.runner.run("second", session_id="private-a")
        self.assertEqual(result.text, "first|second")
        harness = self.harnesses[0]
        harness.start_session.assert_called_once_with("private-a")
        harness.resume_session.assert_not_called()
        self.assertEqual(self.runner._sessions["private-a"].open_calls, 1)

    def test_decisions_use_frozen_system_prompt_and_preserve_json_text(self):
        self.runner.run("legacy-first", session_id="private-a")
        raw = '{"decision":"reply","reason_code":"helpful_contribution","reply_text":"literal <think>x</think>"}'
        result = self.runner.run_decision(raw, session_id="decision-a", system_prompt="frozen instructions")
        self.assertEqual(result.text, raw)
        self.assertEqual(self.factory.call_args.kwargs["env"]["DSH_SYSTEM_PROMPT"], "frozen instructions")
        self.assertNotIn("decision-a", self.runner._sessions)
        self.runner.run_decision("second", session_id="decision-b", system_prompt="frozen instructions")
        self.assertEqual(self.factory.call_count, 2)
        self.assertEqual(self.runner.run("legacy-next", session_id="private-a").text, "legacy-first|legacy-next")
        self.assertEqual(self.factory.call_args.kwargs["env"]["DSH_SYSTEM_PROMPT"], self.settings.system_prompt)

    def test_decision_session_is_never_resumed_or_resubmitted(self):
        self.runner.run_decision("one", session_id="decision-a", system_prompt="frozen")
        with self.assertRaises(RunnerFailedError):
            self.runner.run_decision("two", session_id="decision-a", system_prompt="frozen")
        self.assertEqual(self.history["decision-a"], ["one"])
        self.harnesses[0].resume_session.assert_not_called()

    def test_external_cli_is_forwarded_through_public_sdk_option(self):
        binary = self.settings.dsh_home / "dsh.cmd"
        self.runner.settings = replace(self.settings, dsh_bin=binary)
        self.runner.start()
        self.assertEqual(self.factory.call_args.kwargs["dsh_bin"], str(binary))
        self.assertNotIn("_launch_args", self.factory.call_args.kwargs)

    def test_recycle_restores_history_without_changing_id_or_replaying_prompt(self):
        self.runner.run("first", session_id="private-a")
        old = self.runner._sessions["private-a"]
        self.runner.cancel_current()
        self.assertFalse(self.runner.ready)
        with self.assertLogs("services.dsh_gateway.runner", level="INFO") as logs:
            result = self.runner.run("second", session_id="private-a")
        self.runner.run("third", session_id="private-a")
        self.assertEqual(result.text, "first|second")
        self.assertEqual(self.history, {"private-a": ["first", "second", "third"]})
        self.assertIsNot(old, self.runner._sessions["private-a"])
        self.harnesses[1].resume_session.assert_called_once_with("private-a")
        self.assertIn("mode=resumed", " ".join(logs.output))
        self.assertNotIn("private-a", " ".join(logs.output))

    def test_new_runner_restores_interleaved_scopes_independently(self):
        for sid in ("private-a", "group-a", "group-b"):
            self.runner.run(sid + "-first", session_id=sid)
        self.runner.close()
        replacement = DshSdkRunner(self.settings)
        self.addCleanup(replacement.close)
        for sid in ("group-b", "private-a", "group-a", "private-a"):
            result = replacement.run(sid + "-next", session_id=sid)
            self.assertTrue(result.text.startswith(sid + "-first|"))
            self.assertTrue(all(part.startswith(sid) for part in result.text.split("|")))
        self.assertEqual(set(self.history), {"private-a", "group-a", "group-b"})
        self.assertEqual(self.harnesses[1].resume_session.call_count, 3)

    def test_only_exact_creation_conflict_can_trigger_resume(self):
        for error in (
            JsonRpcError(-32603, 'session "another-scope" already exists'),
            JsonRpcError(-1, 'session "private-a" already exists'),
            JsonRpcError(-32603, "SECRET_OTHER_FAILURE"),
        ):
            with self.subTest(error=error):
                self.runner.start()
                harness = self.harnesses[-1]
                harness.open_error = error
                with self.assertRaises(RunnerFailedError):
                    self.runner.run("never submitted", session_id="private-a")
                harness.resume_session.assert_not_called()
                self.assertEqual(self.history, {})
                self.assertFalse(self.runner.ready)

    def test_failed_resume_does_not_replace_or_erase_session_and_redacts_details(self):
        self.history["private-a"] = ["first"]
        self.runner.start()
        harness = self.harnesses[0]
        harness.resume_session.side_effect = JsonRpcError(-32603, "SECRET_RESTORE_FAILURE")
        with self.assertLogs("services.dsh_gateway.runner", level="WARNING") as logs:
            with self.assertRaises(RunnerFailedError):
                self.runner.run("not submitted", session_id="private-a")
        self.assertEqual(self.history, {"private-a": ["first"]})
        harness.start_session.assert_called_once_with("private-a")
        harness.resume_session.assert_called_once_with("private-a")
        output = " ".join(logs.output)
        self.assertIn("reason=resume_failed", output)
        for private in ("SECRET", "private-a", "not submitted"):
            self.assertNotIn(private, output)

    def test_prompt_error_is_never_retried_as_a_session_open(self):
        self.runner.run("first", session_id="private-a")
        self.runner._sessions["private-a"].run_error = JsonRpcError(
            -32603, 'session "private-a" already exists'
        )
        with self.assertRaises(RunnerFailedError):
            self.runner.run("second", session_id="private-a")
        self.harnesses[0].resume_session.assert_not_called()
        self.assertEqual(self.history["private-a"], ["first"])

    def test_old_sdk_is_rejected_before_starting_runtime(self):
        old = FakeHarness(self.history)
        old.resume_session = None
        self.factory.side_effect = None
        self.factory.return_value = old
        with self.assertLogs("services.dsh_gateway.runner", level="ERROR") as logs:
            with self.assertRaises(RunnerUnavailableError):
                self.runner.start()
        self.assertIn("reason=session_resume_missing", " ".join(logs.output))
        old.start.assert_not_called()
        self.assertFalse(self.runner.ready)

    def test_transport_failures_clear_cached_handles(self):
        for error, expected in (
            (TimeoutError(), RunnerTimeoutError),
            (TransportClosedError(), RunnerUnavailableError),
            (OSError(), RunnerUnavailableError),
        ):
            with self.subTest(error=error):
                self.runner.run("accepted", session_id="private-a")
                self.runner._sessions["private-a"].run_error = error
                with self.assertRaises(expected):
                    self.runner.run("failed", session_id="private-a")
                self.assertEqual(self.runner._sessions, {})
                self.assertFalse(self.runner.ready)
        self.assertEqual(self.history["private-a"], ["accepted"] * 3)

    def test_noncompleted_turn_keeps_same_live_session_for_next_turn(self):
        self.runner.run("first", session_id="private-a")
        session = self.runner._sessions["private-a"]
        session.finish_reason = "max-tokens"
        with self.assertLogs("services.dsh_gateway.runner", level="WARNING") as logs:
            with self.assertRaises(RunnerFailedError):
                self.runner.run("second", session_id="private-a")
        self.assertIn("reason=max-tokens", " ".join(logs.output))
        session.finish_reason = "completed"
        result = self.runner.run("third", session_id="private-a")
        self.assertEqual(result.text, "first|second|third")
        self.assertIs(self.runner._sessions["private-a"], session)
        self.assertEqual(len(self.harnesses), 1)


class DshGatewayRunnerTest(unittest.TestCase):
    def test_normalize_reply_removes_multiline_reasoning_block(self):
        reply = "<think>\ninternal reasoning\n</think>\n\n最终回复"

        self.assertEqual(normalize_reply(reply), "最终回复")

    def test_normalize_reply_removes_multiple_reasoning_blocks(self):
        reply = "<think>first</think>正文<think>second</think>"

        self.assertEqual(normalize_reply(reply), "正文")

    def test_normalize_reply_keeps_normal_text(self):
        self.assertEqual(normalize_reply("  普通回复  "), "普通回复")

    def test_normalize_reply_can_produce_empty_text_for_rejection(self):
        self.assertEqual(normalize_reply("<think>only reasoning</think>"), "")
