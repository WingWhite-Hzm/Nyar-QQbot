import unittest

from tools.check_dsh_rollout import (
    RolloutAssessmentError,
    assess_rollout_snapshot,
)


def healthy_snapshot(*, succeeded=20):
    return {
        "request_statuses": {"succeeded": succeeded},
        "request_errors": {},
        "terminal_success_rate": 1.0,
        "terminal_latency_ms": {"p50": 20_000, "p95": 40_000, "max": 50_000},
        "pending": {"count": 0, "oldest_seconds": None},
        "delivery_statuses": {"sent": succeeded},
        "delivery_receipt_rate": 1.0,
        "delivery_receipt_overdue": 0,
        "sessions": {
            "total": 2,
            "by_scope_kind": {"private": 1, "group": 1},
        },
        "bot_delivery_outbox": {"total": 0, "statuses": {}},
    }


class DshRolloutCheckTest(unittest.TestCase):
    def test_healthy_complete_sample_can_continue(self):
        assessment = assess_rollout_snapshot(
            healthy_snapshot(),
            expected_private_sessions=1,
            expected_group_sessions=1,
        )

        self.assertEqual(assessment.decision, "continue")
        self.assertEqual(assessment.reasons, ())
        self.assertEqual(assessment.terminal_requests, 20)

    def test_healthy_incomplete_sample_keeps_collecting(self):
        assessment = assess_rollout_snapshot(healthy_snapshot(succeeded=6))

        self.assertEqual(assessment.decision, "collect")
        self.assertEqual(assessment.reasons, ("terminal_sample_incomplete",))

    def test_warning_thresholds_pause_expansion(self):
        snapshot = healthy_snapshot()
        snapshot["terminal_latency_ms"] = {
            "p50": 40_000,
            "p95": 80_000,
            "max": 130_000,
        }
        snapshot["pending"] = {"count": 2, "oldest_seconds": 10}
        snapshot["request_statuses"] = {"succeeded": 19, "failed": 1}
        snapshot["request_errors"] = {"dsh_unavailable": 1}
        snapshot["terminal_success_rate"] = 0.95

        assessment = assess_rollout_snapshot(snapshot)

        self.assertEqual(assessment.decision, "pause")
        self.assertIn("terminal_p95_pause", assessment.reasons)
        self.assertIn("pending_count_pause", assessment.reasons)
        self.assertIn("dsh_unavailable_observed", assessment.reasons)

    def test_safety_failures_stop_expansion(self):
        snapshot = healthy_snapshot()
        snapshot["request_statuses"] = {"succeeded": 19, "failed": 1}
        snapshot["request_errors"] = {"timeout": 1}
        snapshot["terminal_success_rate"] = 0.95
        snapshot["delivery_statuses"] = {"sent": 19, "uncertain": 1}
        snapshot["delivery_receipt_rate"] = 0.95
        snapshot["delivery_receipt_overdue"] = 1

        assessment = assess_rollout_snapshot(snapshot)

        self.assertEqual(assessment.decision, "stop")
        self.assertIn("request_failure_present", assessment.reasons)
        self.assertIn("delivery_uncertain_present", assessment.reasons)
        self.assertIn("delivery_receipt_overdue", assessment.reasons)

    def test_expected_session_counts_and_exercise_allowances_are_explicit(self):
        snapshot = healthy_snapshot()
        snapshot["request_statuses"] = {
            "succeeded": 20,
            "cancelled": 1,
            "failed": 1,
        }
        snapshot["request_errors"] = {"gateway_restarted": 1}
        snapshot["terminal_success_rate"] = round(20 / 22, 4)

        allowed = assess_rollout_snapshot(
            snapshot,
            expected_private_sessions=1,
            expected_group_sessions=1,
            allowed_cancelled=1,
            allowed_gateway_restarted=1,
        )
        denied = assess_rollout_snapshot(
            snapshot,
            expected_private_sessions=2,
            expected_group_sessions=1,
        )

        self.assertEqual(allowed.decision, "pause")
        self.assertEqual(allowed.reasons, ("terminal_success_rate_pause",))
        self.assertEqual(denied.decision, "stop")
        self.assertIn("unexpected_cancelled_request", denied.reasons)
        self.assertIn("unexpected_gateway_restart", denied.reasons)
        self.assertIn("private_session_count_mismatch", denied.reasons)

    def test_invalid_threshold_is_rejected(self):
        with self.assertRaisesRegex(RolloutAssessmentError, "limit"):
            assess_rollout_snapshot(
                healthy_snapshot(),
                minimum_terminal_requests=0,
            )

    def test_unknown_request_status_stops_expansion(self):
        snapshot = healthy_snapshot()
        snapshot["request_statuses"]["mystery"] = 1

        assessment = assess_rollout_snapshot(snapshot)

        self.assertEqual(assessment.decision, "stop")
        self.assertIn("unknown_request_status", assessment.reasons)

    def test_pending_bot_delivery_outbox_stops_expansion(self):
        snapshot = healthy_snapshot()
        snapshot["bot_delivery_outbox"] = {
            "total": 1,
            "statuses": {"sent": 1},
        }

        assessment = assess_rollout_snapshot(snapshot)

        self.assertEqual(assessment.decision, "stop")
        self.assertIn("bot_delivery_outbox_pending", assessment.reasons)


if __name__ == "__main__":
    unittest.main()
