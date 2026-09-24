import argparse
import unittest

from services.dsh_gateway.runner import RunnerResult
from tools.probe_dsh_context_window import (
    ContextProbeError,
    ContextWindowProbe,
    build_filler,
    parse_case_turns,
)


class RememberingRunner:
    def __init__(self, *, fail_recall=False):
        self.fail_recall = fail_recall
        self.calls = []
        self.markers = {}

    @property
    def ready(self):
        return True

    def start(self):
        return None

    def run(self, prompt, *, session_id):
        self.calls.append((session_id, prompt))
        if "请记住编号" in prompt:
            marker = prompt.split("请记住编号 ", 1)[1].split("，", 1)[0]
            self.markers[session_id] = marker
            return RunnerResult(text="CONTEXT_READY", finish_reason="completed")
        if "CONTEXT_ACK_" in prompt:
            expected = prompt.split("只回复 ", 1)[1].split("。", 1)[0]
            return RunnerResult(text=expected, finish_reason="completed")
        if self.fail_recall:
            return RunnerResult(
                text="private model response that must not enter the error",
                finish_reason="completed",
            )
        return RunnerResult(
            text=self.markers[session_id],
            finish_reason="completed",
        )

    def cancel_current(self):
        return None

    def close(self):
        return None


class DshContextWindowProbeTest(unittest.TestCase):
    def test_case_turns_are_normalized_and_bounded(self):
        self.assertEqual(parse_case_turns("10, 2,6,2"), (2, 6, 10))
        with self.assertRaises(argparse.ArgumentTypeError):
            parse_case_turns("0,2")
        with self.assertRaises(argparse.ArgumentTypeError):
            parse_case_turns("many")

    def test_filler_is_deterministic_and_exact_length(self):
        first = build_filler(10, 3, 600)
        second = build_filler(10, 3, 600)

        self.assertEqual(first, second)
        self.assertEqual(len(first), 600)
        self.assertNotEqual(first, build_filler(10, 4, 600))

    def test_each_case_uses_an_independent_session_and_reports_safe_metrics(self):
        runner = RememberingRunner()
        sessions = iter(("session-two", "session-six"))
        markers = iter(("NYAR_CONTEXT_ALPHA", "NYAR_CONTEXT_BRAVO"))
        clock_values = iter((1.0, 1.25, 2.0, 2.75))
        probe = ContextWindowProbe(
            runner,
            monotonic=lambda: next(clock_values),
            marker_factory=lambda: next(markers),
            session_factory=lambda: next(sessions),
        )

        results = probe.run((2, 6), payload_chars=128)

        self.assertEqual([result.filler_turns for result in results], [2, 6])
        self.assertEqual([result.duration_ms for result in results], [250, 750])
        self.assertEqual(
            {session_id for session_id, _prompt in runner.calls},
            {"session-two", "session-six"},
        )
        self.assertEqual(len(runner.calls), (2 + 2) + (6 + 2))

    def test_recall_failure_does_not_include_marker_or_model_response(self):
        marker = "NYAR_CONTEXT_MUST_NOT_LEAK"
        runner = RememberingRunner(fail_recall=True)
        probe = ContextWindowProbe(
            runner,
            marker_factory=lambda: marker,
            session_factory=lambda: "session-failure",
        )

        with self.assertRaises(ContextProbeError) as captured:
            probe.run((1,), payload_chars=128)

        message = str(captured.exception)
        self.assertEqual(message, "context recall failed for 1-turn case")
        self.assertNotIn(marker, message)
        self.assertNotIn("private model response", message)

    def test_payload_size_is_bounded_before_any_model_call(self):
        runner = RememberingRunner()
        probe = ContextWindowProbe(runner)

        with self.assertRaisesRegex(ContextProbeError, "payload chars"):
            probe.run((2,), payload_chars=127)

        self.assertEqual(runner.calls, [])

    def test_at_least_one_case_is_required_before_any_model_call(self):
        runner = RememberingRunner()
        probe = ContextWindowProbe(runner)

        with self.assertRaisesRegex(ContextProbeError, "at least one"):
            probe.run((), payload_chars=128)

        self.assertEqual(runner.calls, [])


if __name__ == "__main__":
    unittest.main()
