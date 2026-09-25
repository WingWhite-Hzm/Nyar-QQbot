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
