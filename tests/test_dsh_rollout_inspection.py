import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from nyar_bot.ai.dsh_delivery_outbox import DshDeliveryOutbox
from tools.inspect_dsh_rollout import (
    RolloutInspectionError,
    build_rollout_snapshot,
)


class DshRolloutInspectionTest(unittest.TestCase):
    def setUp(self):
        self.temp_directory = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_directory.name)
        self.database = self.root / "gateway.sqlite3"
        self.now = datetime(2026, 9, 21, 12, 0, tzinfo=timezone.utc)
        connection = sqlite3.connect(self.database)
        try:
            connection.executescript(
                """
                CREATE TABLE dsh_gateway_requests (
                    request_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    request_json TEXT NOT NULL,
                    error_json TEXT
                );
                CREATE TABLE dsh_gateway_deliveries (
                    request_id TEXT NOT NULL,
                    receipt_json TEXT NOT NULL,
                    recorded_at TEXT NOT NULL
                );
                CREATE TABLE dsh_gateway_sessions (
                    scope_kind TEXT NOT NULL,
                    scope_hash TEXT NOT NULL
                );
                """
            )
            self._insert_request(
                connection,
                status="succeeded",
                request_id="req-success",
                age_seconds=20,
                duration_seconds=4,
            )
            self._insert_request(
                connection,
                status="failed",
                request_id="req-failed",
                age_seconds=15,
                duration_seconds=8,
                error={
                    "code": "timeout",
                    "message": "SENSITIVE_ERROR_DETAIL",
                },
            )
            self._insert_request(
                connection,
                status="queued",
                request_id="req-queued",
                age_seconds=10,
                duration_seconds=0,
            )
            connection.execute(
                "INSERT INTO dsh_gateway_deliveries VALUES (?, ?, ?)",
                (
                    "req-success",
                    json.dumps(
                        {
                            "status": "sent",
                            "platform_message_id": "SENSITIVE_PLATFORM_ID",
                        }
                    ),
                    (self.now - timedelta(seconds=10)).isoformat(),
                ),
            )
            connection.executemany(
                "INSERT INTO dsh_gateway_sessions VALUES (?, ?)",
                (
                    ("private", "SENSITIVE_PRIVATE_HASH"),
                    ("group", "SENSITIVE_GROUP_HASH"),
                ),
            )
            connection.commit()
        finally:
            connection.close()

    def tearDown(self):
        self.temp_directory.cleanup()

    def _insert_request(
        self,
        connection: sqlite3.Connection,
        *,
        request_id: str,
        status: str,
        age_seconds: int,
        duration_seconds: int,
        error: dict | None = None,
    ) -> None:
        created_at = self.now - timedelta(seconds=age_seconds)
        updated_at = created_at + timedelta(seconds=duration_seconds)
        connection.execute(
            "INSERT INTO dsh_gateway_requests VALUES (?, ?, ?, ?, ?, ?)",
            (
                request_id,
                status,
                created_at.isoformat(),
                updated_at.isoformat(),
                '{"text":"SENSITIVE_MESSAGE_BODY"}',
                json.dumps(error) if error else None,
            ),
        )

    def test_snapshot_reports_only_aggregate_rollout_metrics(self):
        snapshot = build_rollout_snapshot(
            self.database,
            window_minutes=30,
            now=self.now,
        )

        self.assertEqual(snapshot["requests_total"], 3)
        self.assertEqual(
            snapshot["request_statuses"],
            {"failed": 1, "queued": 1, "succeeded": 1},
        )
        self.assertEqual(snapshot["terminal_success_rate"], 0.5)
        self.assertEqual(snapshot["terminal_latency_ms"]["p50"], 4000)
        self.assertEqual(snapshot["terminal_latency_ms"]["p95"], 8000)
        self.assertEqual(snapshot["pending"], {"count": 1, "oldest_seconds": 10})
        self.assertEqual(snapshot["request_errors"], {"timeout": 1})
        self.assertEqual(snapshot["delivery_statuses"], {"sent": 1})
        self.assertEqual(snapshot["delivery_receipt_rate"], 1.0)
        self.assertEqual(snapshot["delivery_receipt_overdue"], 0)
        self.assertEqual(
            snapshot["sessions"],
            {"total": 2, "by_scope_kind": {"group": 1, "private": 1}},
        )
        rendered = json.dumps(snapshot, ensure_ascii=False)
        self.assertNotIn("SENSITIVE", rendered)

    def test_missing_database_returns_a_stable_safe_error(self):
        with self.assertRaisesRegex(
            RolloutInspectionError,
            "database_unavailable",
        ):
            build_rollout_snapshot(self.root / "missing.sqlite3")

    def test_overdue_receipt_count_excludes_recent_success(self):
        connection = sqlite3.connect(self.database)
        try:
            self._insert_request(
                connection,
                status="succeeded",
                request_id="req-overdue",
                age_seconds=40,
                duration_seconds=4,
            )
            self._insert_request(
                connection,
                status="succeeded",
                request_id="req-recent",
                age_seconds=5,
                duration_seconds=4,
            )
            connection.commit()
        finally:
            connection.close()

        snapshot = build_rollout_snapshot(
            self.database,
            window_minutes=30,
            receipt_grace_seconds=15,
            now=self.now,
        )

        self.assertEqual(snapshot["delivery_receipt_overdue"], 1)

    def test_acknowledged_history_does_not_count_as_outbox_backlog(self):
        outbox_path = self.root / "delivery.sqlite3"
        outbox = DshDeliveryOutbox(outbox_path)
        outbox.initialize()
        for status in ("sent", "failed", "expired", "uncertain"):
            action_id = f"SENSITIVE_ACTION_{status}"
            outbox.mark_receipt(
                action_id, status=status,
                error_code=None if status == "sent" else "test_outcome",
            )
            outbox.acknowledge(action_id)
        outbox.stage("SENSITIVE_ACTION_pending")
        outbox.mark_receipt("SENSITIVE_ACTION_retry", status="sent")

        snapshot = build_rollout_snapshot(
            self.database, bot_outbox_path=outbox_path, now=self.now,
        )
        self.assertEqual(
            snapshot["bot_delivery_outbox"],
            {"total": 2, "statuses": {"pending": 1, "sent": 1}},
        )
        self.assertNotIn("SENSITIVE_ACTION", json.dumps(snapshot))

        outbox.recover_pending()
        for receipt in outbox.pending_receipts():
            outbox.acknowledge(receipt.action_id)
        snapshot = build_rollout_snapshot(
            self.database, bot_outbox_path=outbox_path, now=self.now,
        )
        self.assertEqual(snapshot["bot_delivery_outbox"], {"total": 0, "statuses": {}})

    def test_snapshot_reports_only_aggregate_bot_outbox_statuses(self):
        outbox = self.root / "delivery.sqlite3"
        connection = sqlite3.connect(outbox)
        try:
            connection.execute(
                "CREATE TABLE dsh_delivery_outbox (action_id TEXT, status TEXT)"
            )
            connection.executemany(
                "INSERT INTO dsh_delivery_outbox VALUES (?, ?)",
                (("SENSITIVE_ACTION_1", "sent"), ("SENSITIVE_ACTION_2", "pending")),
            )
            connection.commit()
        finally:
            connection.close()

        snapshot = build_rollout_snapshot(
            self.database,
            bot_outbox_path=outbox,
            window_minutes=30,
            now=self.now,
        )

        self.assertEqual(
            snapshot["bot_delivery_outbox"],
            {"total": 2, "statuses": {"pending": 1, "sent": 1}},
        )
        self.assertNotIn("SENSITIVE_ACTION", json.dumps(snapshot))


if __name__ == "__main__":
    unittest.main()
