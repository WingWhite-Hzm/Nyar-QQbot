from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


from tools.inspect_dsh_rollout import RolloutInspectionError, build_rollout_snapshot


class RolloutAssessmentError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class RolloutAssessment:
    decision: str
    reasons: tuple[str, ...]
    terminal_requests: int


def _counts(snapshot: Mapping[str, Any], field: str) -> Mapping[str, int]:
    value = snapshot.get(field)
    if not isinstance(value, Mapping):
        raise RolloutAssessmentError("snapshot_invalid")
    if any(not isinstance(count, int) or count < 0 for count in value.values()):
        raise RolloutAssessmentError("snapshot_invalid")
    return value


def assess_rollout_snapshot(
    snapshot: Mapping[str, Any],
    *,
    minimum_terminal_requests: int = 20,
    expected_private_sessions: int | None = None,
    expected_group_sessions: int | None = None,
    allowed_cancelled: int = 0,
    allowed_gateway_restarted: int = 0,
) -> RolloutAssessment:
    for value in (
        minimum_terminal_requests,
        allowed_cancelled,
        allowed_gateway_restarted,
    ):
        if value < 0:
            raise RolloutAssessmentError("assessment_limit_invalid")
    if minimum_terminal_requests == 0:
        raise RolloutAssessmentError("assessment_limit_invalid")
    for value in (expected_private_sessions, expected_group_sessions):
        if value is not None and value < 0:
            raise RolloutAssessmentError("assessment_limit_invalid")

    request_statuses = _counts(snapshot, "request_statuses")
    request_errors = _counts(snapshot, "request_errors")
    delivery_statuses = _counts(snapshot, "delivery_statuses")
    terminal_requests = sum(
        request_statuses.get(status, 0)
        for status in ("succeeded", "failed", "cancelled", "expired")
    )

    severity = 0
    reasons: list[str] = []

    def flag(level: int, reason: str) -> None:
        nonlocal severity
        severity = max(severity, level)
        if reason not in reasons:
            reasons.append(reason)

    if set(request_statuses) - {
        "queued",
        "running",
        "succeeded",
        "failed",
        "cancelled",
        "expired",
    }:
        flag(3, "unknown_request_status")

    if terminal_requests < minimum_terminal_requests:
        flag(1, "terminal_sample_incomplete")
    else:
        success_rate = snapshot.get("terminal_success_rate")
        if not isinstance(success_rate, (int, float)):
            raise RolloutAssessmentError("snapshot_invalid")
        if success_rate < 0 or success_rate > 1:
            raise RolloutAssessmentError("snapshot_invalid")
        if success_rate < 0.90:
            flag(3, "terminal_success_rate_stop")
        elif success_rate < 0.95:
            flag(2, "terminal_success_rate_pause")

    if request_statuses.get("cancelled", 0) > allowed_cancelled:
        flag(3, "unexpected_cancelled_request")
    if request_statuses.get("expired", 0):
        flag(3, "expired_request_present")

    unavailable = request_errors.get("dsh_unavailable", 0)
    if unavailable >= 2:
        flag(3, "dsh_unavailable_repeated")
    elif unavailable == 1:
        flag(2, "dsh_unavailable_observed")

    restarted = request_errors.get("gateway_restarted", 0)
    if restarted > allowed_gateway_restarted:
        flag(3, "unexpected_gateway_restart")

    classified_failures = unavailable + restarted
    other_failures = sum(request_errors.values()) - classified_failures
    if other_failures > 0:
        flag(3, "request_failure_present")
    if request_statuses.get("failed", 0) != sum(request_errors.values()):
        flag(3, "request_failure_count_mismatch")

    latency = snapshot.get("terminal_latency_ms")
    pending = snapshot.get("pending")
    if not isinstance(latency, Mapping) or not isinstance(pending, Mapping):
        raise RolloutAssessmentError("snapshot_invalid")
    p95 = latency.get("p95")
    maximum = latency.get("max")
    pending_count = pending.get("count")
    pending_oldest = pending.get("oldest_seconds")
    if p95 is not None:
        if not isinstance(p95, int):
            raise RolloutAssessmentError("snapshot_invalid")
        if p95 > 120_000:
            flag(3, "terminal_p95_stop")
        elif p95 > 60_000:
            flag(2, "terminal_p95_pause")
    if maximum is not None:
        if not isinstance(maximum, int):
            raise RolloutAssessmentError("snapshot_invalid")
        if maximum > 180_000:
            flag(3, "terminal_max_stop")
        elif maximum > 120_000:
            flag(2, "terminal_max_pause")
    if not isinstance(pending_count, int):
        raise RolloutAssessmentError("snapshot_invalid")
    if pending_count >= 5:
        flag(3, "pending_count_stop")
    elif pending_count >= 2:
        flag(2, "pending_count_pause")
    if pending_oldest is not None:
        if not isinstance(pending_oldest, int):
            raise RolloutAssessmentError("snapshot_invalid")
        if pending_oldest > 30:
            flag(3, "pending_oldest_stop")
        elif pending_oldest >= 10:
            flag(2, "pending_oldest_pause")

    if delivery_statuses.get("uncertain", 0):
        flag(3, "delivery_uncertain_present")
    if sum(
        count
        for status, count in delivery_statuses.items()
        if status != "sent" and status != "uncertain"
    ):
        flag(3, "delivery_failure_present")
    overdue = snapshot.get("delivery_receipt_overdue")
    if not isinstance(overdue, int) or overdue < 0:
        raise RolloutAssessmentError("snapshot_invalid")
    if overdue:
        flag(3, "delivery_receipt_overdue")
    receipt_rate = snapshot.get("delivery_receipt_rate")
    if receipt_rate is not None:
        if not isinstance(receipt_rate, (int, float)):
            raise RolloutAssessmentError("snapshot_invalid")
        if receipt_rate < 0 or receipt_rate > 1:
            raise RolloutAssessmentError("snapshot_invalid")
        if receipt_rate < 1.0 and not overdue:
            flag(2, "delivery_receipt_pending")

    bot_delivery_outbox = snapshot.get("bot_delivery_outbox")
    if bot_delivery_outbox is not None:
        if not isinstance(bot_delivery_outbox, Mapping):
            raise RolloutAssessmentError("snapshot_invalid")
        outbox_statuses = bot_delivery_outbox.get("statuses")
        outbox_total = bot_delivery_outbox.get("total")
        if not isinstance(outbox_statuses, Mapping) or not isinstance(outbox_total, int):
            raise RolloutAssessmentError("snapshot_invalid")
        validated_outbox_statuses = _counts(
            {"outbox": outbox_statuses},
            "outbox",
        )
        if outbox_total < 0 or outbox_total != sum(validated_outbox_statuses.values()):
            raise RolloutAssessmentError("snapshot_invalid")
        if outbox_total:
            flag(3, "bot_delivery_outbox_pending")

    sessions = snapshot.get("sessions")
    if not isinstance(sessions, Mapping):
        raise RolloutAssessmentError("snapshot_invalid")
    by_scope = sessions.get("by_scope_kind")
    if not isinstance(by_scope, Mapping):
        raise RolloutAssessmentError("snapshot_invalid")
    if (
        expected_private_sessions is not None
        and by_scope.get("private", 0) != expected_private_sessions
    ):
        flag(3, "private_session_count_mismatch")
    if (
        expected_group_sessions is not None
        and by_scope.get("group", 0) != expected_group_sessions
    ):
        flag(3, "group_session_count_mismatch")

    decision = ("continue", "collect", "pause", "stop")[severity]
    return RolloutAssessment(
        decision=decision,
        reasons=tuple(reasons),
        terminal_requests=terminal_requests,
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Apply phase-1 rollout thresholds to a safe DSH snapshot.",
    )
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--bot-outbox", type=Path)
    parser.add_argument("--minutes", type=int, default=30)
    parser.add_argument("--minimum-terminal-requests", type=int, default=20)
    parser.add_argument("--expected-private-sessions", type=int)
    parser.add_argument("--expected-group-sessions", type=int)
    parser.add_argument("--allow-cancelled", type=int, default=0)
    parser.add_argument("--allow-gateway-restarted", type=int, default=0)
    args = parser.parse_args()

    try:
        snapshot = build_rollout_snapshot(
            args.database,
            bot_outbox_path=args.bot_outbox,
            window_minutes=args.minutes,
        )
        assessment = assess_rollout_snapshot(
            snapshot,
            minimum_terminal_requests=args.minimum_terminal_requests,
            expected_private_sessions=args.expected_private_sessions,
            expected_group_sessions=args.expected_group_sessions,
            allowed_cancelled=args.allow_cancelled,
            allowed_gateway_restarted=args.allow_gateway_restarted,
        )
    except (RolloutInspectionError, RolloutAssessmentError) as error:
        print(f"DSH rollout check failed: {error}", file=sys.stderr)
        return 1

    print(f"decision={assessment.decision}")
    print(f"reasons={json.dumps(assessment.reasons)}")
    print(f"terminal_requests={assessment.terminal_requests}")
    return 0 if assessment.decision == "continue" else 2


if __name__ == "__main__":
    raise SystemExit(main())
