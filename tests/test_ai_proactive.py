import unittest

from nyar_bot.ai.proactive import AiProactiveGroupTracker, build_proactive_context
from nyar_bot.core.context import MessageContext


def make_group_context(
    message_id: str = "message-1",
    content: str = "普通群聊消息",
) -> MessageContext:
    return MessageContext(
        chat_type="group",
        event_type="group_message_create",
        chat_id="group-1",
        group_id="group-1",
        user_id="member-1",
        content=content,
        clean_content=content,
        message_id=message_id,
    )


class AiProactiveGroupTrackerTest(unittest.TestCase):
    def test_tracker_only_reports_groups_with_unreplied_new_messages(self):
        tracker = AiProactiveGroupTracker()
        context = make_group_context("message-1")

        self.assertEqual(tracker.pending_snapshots(), [])

        tracker.mark_message(context)

        pending = tracker.pending_snapshots()
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0].last_message_id, "message-1")

        tracker.mark_replied("group-1", "message-1")

        self.assertEqual(tracker.pending_snapshots(), [])

        tracker.mark_message(make_group_context("message-2"))

        pending = tracker.pending_snapshots()
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0].last_message_id, "message-2")

    def test_tracker_ignores_command_messages(self):
        tracker = AiProactiveGroupTracker()

        tracker.mark_message(make_group_context("message-1", ".r 1d20"))

        self.assertEqual(tracker.pending_snapshots(), [])

    def test_mark_replied_does_not_clear_newer_message(self):
        tracker = AiProactiveGroupTracker()
        tracker.mark_message(make_group_context("message-1"))
        snapshot = tracker.pending_snapshots()[0]

        tracker.mark_message(make_group_context("message-2"))
        tracker.mark_replied(snapshot.group_id, snapshot.last_message_id)

        pending = tracker.pending_snapshots()
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0].last_message_id, "message-2")

    def test_build_proactive_context_uses_synthetic_message_id(self):
        snapshot = AiProactiveGroupTracker()
        snapshot.mark_message(make_group_context("message-1"))

        context = build_proactive_context(
            snapshot.pending_snapshots()[0],
            prompt="主动接话",
        )

        self.assertEqual(context.clean_content, "主动接话")
        self.assertEqual(context.event_type, "ai_proactive_reply")
        self.assertIn("message-1", context.message_id)


if __name__ == "__main__":
    unittest.main()
