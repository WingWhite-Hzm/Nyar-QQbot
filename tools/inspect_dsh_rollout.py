from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any


_SAFE_CODE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_TERMINAL_STATUSES = {"succeeded", "failed", "cancelled", "expired"}


class RolloutInspectionError(RuntimeError):
    pass


def _timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("timestamp must include timezone")
    return parsed.astimezone(timezone.utc)


def _percentile(values: list[int], percentile: float) -> int | None:
    if not values:
        return None
    ordered = sorted(values)
    index = max(
        0,
        min(
            len(ordered) - 1,
            int(len(ordered) * percentile + 0.999999) - 1,
        ),
    )
    return ordered[index]


def _safe_json_field(value: str | None, field: str) -> str:
    if not value:
        return "none"
    try:
        payload = json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return "invalid"
    if not isinstance(payload, dict):
        return "invalid"
    candidate = payload.get(field)
    if not isinstance(candidate, str) or not _SAFE_CODE.fullmatch(candidate):
        return "invalid"
    return candidate


def build_rollout_snapshot(
    database_path: str | Path,
    *,
    bot_outbox_path: str | Path | None = None,
    window_minutes: int = 30,
    receipt_grace_seconds: int = 15,
    now: datetime | None = None,
) -> dict[str, Any]:
    if window_minutes <= 0:
        raise RolloutInspectionError("window_minutes_invalid")
    if receipt_grace_seconds < 0:
        raise RolloutInspectionError("receipt_grace_seconds_invalid")
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    since = current - timedelta(minutes=window_minutes)
    path = Path(database_path).expanduser().resolve()
    if not path.is_file():
        raise RolloutInspectionError("database_unavailable")

    try:
        connection = sqlite3.connect(
            f"{path.as_uri()}?mode=ro",
            uri=True,
            timeout=2,
        )
        connection.row_factory = sqlite3.Row
        with connection:
            request_rows = connection.execute(
                """
                SELECT request_id, status, created_at, updated_at, error_json
                FROM dsh_gateway_requests
                WHERE created_at >= ?
                ORDER BY created_at ASC
                """,
                (since.isoformat(),),
            ).fetchall()
            delivery_rows = connection.execute(
                """
                SELECT request_id, receipt_json
                FROM dsh_gateway_deliveries
                WHERE recorded_at >= ?
                """,
                (since.isoformat(),),
            ).fetchall()
            delivered_request_rows = connection.execute(
                "SELECT request_id FROM dsh_gateway_deliveries"
            ).fetchall()
            session_rows = connection.execute(
                """
                SELECT scope_kind, COUNT(*) AS count
                FROM dsh_gateway_sessions
                GROUP BY scope_kind
                """
            ).fetchall()
    except (OSError, sqlite3.Error, ValueError):
        raise RolloutInspectionError("database_read_failed") from None
    finally:
        if "connection" in locals():
            connection.close()

    request_statuses: Counter[str] = Counter()
    errors: Counter[str] = Counter()
    terminal_latencies: list[int] = []
    pending_ages: list[int] = []
    succeeded_request_ids: set[str] = set()
    receipt_due_request_ids: set[str] = set()
    for row in request_rows:
        status = str(row["status"])
        request_statuses[status] += 1
        try:
            created_at = _timestamp(str(row["created_at"]))
            updated_at = _timestamp(str(row["updated_at"]))
        except ValueError:
            errors["invalid_timestamp"] += 1
            continue
        if status in _TERMINAL_STATUSES:
            terminal_latencies.append(
                max(0, round((updated_at - created_at).total_seconds() * 1000))
            )
            if status == "succeeded":
                request_id = str(row["request_id"])
                succeeded_request_ids.add(request_id)
                if updated_at <= current - timedelta(seconds=receipt_grace_seconds):
                    receipt_due_request_ids.add(request_id)
        elif status in {"queued", "running"}:
            pending_ages.append(max(0, round((current - created_at).total_seconds())))
        if status == "failed":
            errors[_safe_json_field(row["error_json"], "code")] += 1

    delivery_statuses: Counter[str] = Counter()
    delivery_errors: Counter[str] = Counter()
    for row in delivery_rows:
        receipt = str(row["receipt_json"])
        status = _safe_json_field(receipt, "status")
        delivery_statuses[status] += 1
        if status != "sent":
            delivery_errors[_safe_json_field(receipt, "error_code")] += 1

    terminal_total = sum(request_statuses[name] for name in _TERMINAL_STATUSES)
    succeeded = request_statuses["succeeded"]
    delivery_total = sum(delivery_statuses.values())
    delivered_request_ids = {
        str(row["request_id"])
        for row in delivered_request_rows
    }
    receipted_succeeded = len(succeeded_request_ids & delivered_request_ids)
    session_counts = {
        str(row["scope_kind"]): int(row["count"])
        for row in session_rows
        if str(row["scope_kind"]) in {"private", "group"}
    }
    bot_delivery_outbox = (
        _read_bot_delivery_outbox(bot_outbox_path)
        if bot_outbox_path is not None
        else None
    )

    return {
        "window_minutes": window_minutes,
        "requests_total": len(request_rows),
        "request_statuses": dict(sorted(request_statuses.items())),
        "terminal_success_rate": (
            round(succeeded / terminal_total, 4) if terminal_total else None
        ),
        "terminal_latency_ms": {
            "p50": _percentile(terminal_latencies, 0.50),
            "p95": _percentile(terminal_latencies, 0.95),
            "max": max(terminal_latencies) if terminal_latencies else None,
        },
        "pending": {
            "count": len(pending_ages),
            "oldest_seconds": max(pending_ages) if pending_ages else None,
        },
        "request_errors": dict(sorted(errors.items())),
        "delivery_statuses": dict(sorted(delivery_statuses.items())),
        "delivery_errors": dict(sorted(delivery_errors.items())),
        "delivery_receipt_rate": (
            round(receipted_succeeded / succeeded, 4) if succeeded else None
        ),
        "delivery_receipt_overdue": len(
            receipt_due_request_ids - delivered_request_ids
        ),
        "sessions": {
            "total": sum(session_counts.values()),
            "by_scope_kind": session_counts,
        },
        "bot_delivery_outbox": bot_delivery_outbox,
    }


def _read_bot_delivery_outbox(database_path: str | Path) -> dict[str, Any]:
    path = Path(database_path).expanduser().resolve()
    if not path.is_file():
        raise RolloutInspectionError("bot_outbox_unavailable")
    try:
        connection = sqlite3.connect(
            f"{path.as_uri()}?mode=ro",
            uri=True,
            timeout=2,
        )
        connection.row_factory = sqlite3.Row
        with connection:
            columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(dsh_delivery_outbox)")
            }
            # 兼容未升级的旧库；已确认的历史去重记录不属于待补偿积压。
            pending_filter = (
                "WHERE acknowledged_at IS NULL"
                if "acknowledged_at" in columns else ""
            )
            rows = connection.execute(
                f"""
                SELECT status, COUNT(*) AS count
                FROM dsh_delivery_outbox
                {pending_filter}
                GROUP BY status
                """
            ).fetchall()
    except (OSError, sqlite3.Error, ValueError):
        raise RolloutInspectionError("bot_outbox_read_failed") from None
    finally:
        if "connection" in locals():
            connection.close()
    allowed = {"pending", "sent", "failed", "expired", "uncertain"}
    statuses = {
        str(row["status"]): int(row["count"])
        for row in rows
        if str(row["status"]) in allowed
    }
    unknown = sum(int(row["count"]) for row in rows if str(row["status"]) not in allowed)
    if unknown:
        statuses["unknown"] = unknown
    return {
        "total": sum(statuses.values()),
        "statuses": dict(sorted(statuses.items())),
    }


def _render_text(snapshot: dict[str, Any]) -> str:
    latency = snapshot["terminal_latency_ms"]
    pending = snapshot["pending"]
    lines = [
        f"window_minutes={snapshot['window_minutes']}",
        f"requests_total={snapshot['requests_total']}",
        f"request_statuses={json.dumps(snapshot['request_statuses'], sort_keys=True)}",
        f"terminal_success_rate={snapshot['terminal_success_rate']}",
        (
            "terminal_latency_ms="
            f"p50:{latency['p50']},p95:{latency['p95']},max:{latency['max']}"
        ),
        f"pending=count:{pending['count']},oldest_seconds:{pending['oldest_seconds']}",
        f"request_errors={json.dumps(snapshot['request_errors'], sort_keys=True)}",
        f"delivery_statuses={json.dumps(snapshot['delivery_statuses'], sort_keys=True)}",
        f"delivery_errors={json.dumps(snapshot['delivery_errors'], sort_keys=True)}",
        f"delivery_receipt_rate={snapshot['delivery_receipt_rate']}",
        f"delivery_receipt_overdue={snapshot['delivery_receipt_overdue']}",
        f"sessions={json.dumps(snapshot['sessions'], sort_keys=True)}",
    ]
    if snapshot["bot_delivery_outbox"] is not None:
        lines.append(
            "bot_delivery_outbox="
            + json.dumps(snapshot["bot_delivery_outbox"], sort_keys=True)
        )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Summarize DSH rollout health without exposing request content or IDs.",
    )
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--bot-outbox", type=Path)
    parser.add_argument("--minutes", type=int, default=30)
    parser.add_argument("--receipt-grace-seconds", type=int, default=15)
    parser.add_argument("--format", choices=("text", "json"), default="text")
    args = parser.parse_args()

    try:
        snapshot = build_rollout_snapshot(
            args.database,
            bot_outbox_path=args.bot_outbox,
            window_minutes=args.minutes,
            receipt_grace_seconds=args.receipt_grace_seconds,
        )
    except RolloutInspectionError as error:
        print(f"DSH rollout inspection failed: {error}", file=sys.stderr)
        return 1

    if args.format == "json":
        print(json.dumps(snapshot, ensure_ascii=False, sort_keys=True))
    else:
        print(_render_text(snapshot))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
