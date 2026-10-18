import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from nyar_bot.ai.dsh_delivery_outbox import (
    DshDeliveryOutbox,
    DshDeliveryOutcomeConflictError,
)


class DshDeliveryOutboxTest(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.database = Path(self.temporary_directory.name) / "delivery.sqlite3"
        self.outbox = DshDeliveryOutbox(self.database)
        self.outbox.initialize()

    def tearDown(self):
        self.temporary_directory.cleanup()

    def test_stage_prevents_duplicate_delivery_across_instances(self):
        self.assertTrue(self.outbox.stage("act_001"))

        reopened = DshDeliveryOutbox(self.database)
        reopened.initialize()

        self.assertFalse(reopened.stage("act_001"))
        self.assertEqual(reopened.pending_receipts(), [])

    def test_terminal_receipt_is_kept_until_acknowledged(self):
        self.assertTrue(self.outbox.stage("act_001"))
        self.outbox.mark_receipt("act_001", status="sent")

        receipts = self.outbox.pending_receipts()
        self.assertEqual(len(receipts), 1)
        self.assertEqual(receipts[0].action_id, "act_001")
        self.assertEqual(receipts[0].status, "sent")

        self.outbox.acknowledge("act_001")
        self.assertEqual(self.outbox.pending_receipts(), [])

    def test_restart_recovers_pending_delivery_as_uncertain(self):
        self.outbox.stage(
            "act_interrupted",
            now=datetime(2026, 9, 25, tzinfo=timezone.utc),
        )

        recovered = self.outbox.recover_pending(
            now=datetime(2026, 9, 25, 0, 1, tzinfo=timezone.utc),
        )

        self.assertEqual(recovered, 1)
        receipt = self.outbox.pending_receipts()[0]
        self.assertEqual(receipt.status, "uncertain")
        self.assertEqual(receipt.error_code, "bot_restarted")

    def test_acknowledged_outcomes_remain_deduplicated_after_restart(self):
        for status in ("sent", "failed", "expired", "uncertain"):
            with self.subTest(status=status):
                action_id = f"act_{status}"
                outcome = {"status": status}
                if status != "sent":
                    outcome["error_code"] = "test_outcome"
                self.assertTrue(self.outbox.stage(action_id))
                self.outbox.mark_receipt(action_id, **outcome)
                self.outbox.acknowledge(action_id)
                self.outbox.acknowledge(action_id)

                reopened = DshDeliveryOutbox(self.database)
                reopened.initialize()
                self.assertFalse(reopened.stage(action_id))
                reopened.mark_receipt(action_id, **outcome)
                self.assertEqual(reopened.recover_pending(), 0)
                self.assertEqual(reopened.pending_receipts(), [])
                with self.assertRaises(DshDeliveryOutcomeConflictError):
                    reopened.mark_receipt(
                        action_id, status="failed", error_code="different_outcome"
                    )

    def test_acknowledging_pending_action_does_not_discard_recovery(self):
        self.outbox.stage("act_pending")
        self.outbox.acknowledge("act_pending")

        self.assertEqual(self.outbox.recover_pending(), 1)
        self.assertFalse(self.outbox.stage("act_pending"))
        self.assertEqual(self.outbox.pending_receipts()[0].status, "uncertain")

    def test_legacy_database_preserves_unacknowledged_actions_on_upgrade(self):
        legacy_path = Path(self.temporary_directory.name) / "legacy.sqlite3"
        connection = sqlite3.connect(legacy_path)
        try:
            connection.execute(
                """
                CREATE TABLE dsh_delivery_outbox (
                    action_id TEXT PRIMARY KEY, status TEXT NOT NULL,
                    error_code TEXT, error_message TEXT,
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
                )
                """
            )
            timestamp = datetime.now(timezone.utc).isoformat()
            connection.executemany(
                "INSERT INTO dsh_delivery_outbox VALUES (?, ?, NULL, NULL, ?, ?)",
                [("act_old_sent", "sent", timestamp, timestamp),
                 ("act_old_pending", "pending", timestamp, timestamp)],
            )
            connection.commit()
        finally:
            connection.close()

        upgraded = DshDeliveryOutbox(legacy_path)
        upgraded.initialize()
        self.assertEqual(
            [receipt.action_id for receipt in upgraded.pending_receipts()],
            ["act_old_sent"],
        )
        upgraded.acknowledge("act_old_sent")
        reopened = DshDeliveryOutbox(legacy_path)
        reopened.initialize()
        self.assertFalse(reopened.stage("act_old_sent"))
        self.assertEqual(reopened.recover_pending(), 1)
        self.assertEqual(
            [receipt.action_id for receipt in reopened.pending_receipts()],
            ["act_old_pending"],
        )

    def test_terminal_outcome_cannot_be_overwritten(self):
        self.outbox.mark_receipt(
            "act_001",
            status="failed",
            error_code="chat_state_changed",
            error_message="AI chat state changed before delivery",
        )

        with self.assertRaises(DshDeliveryOutcomeConflictError):
            self.outbox.mark_receipt("act_001", status="sent")


if __name__ == "__main__":
    unittest.main()
