import json
import tempfile
import unittest
from pathlib import Path

from nyar_bot.commands.replay import handle_replay_command
from nyar_bot.core.context import MessageContext
from nyar_bot.core.reply_templates import ReplyTemplates
from nyar_bot.core.services import CommandServices
from nyar_bot.storage.group_store import GroupStore
from nyar_bot.storage.message_recorder import MessageRecorder
from nyar_bot.storage.replay_store import ReplayStore
from nyar_bot.storage.user_store import UserStore


def make_group_context(
    member_id: str,
    content: str,
    message_id: str = "message-1",
) -> MessageContext:
    return MessageContext(
        chat_type="group",
        event_type="test",
        chat_id="group-1",
        group_id="group-1",
        user_id=member_id,
        content=content,
        clean_content=content,
        message_id=message_id,
    )


class ReplayCommandTest(unittest.TestCase):
    def setUp(self):
        self.temp_directory = tempfile.TemporaryDirectory()
        directory = Path(self.temp_directory.name)
        self.recorder = MessageRecorder(
            UserStore(directory / "users.json"),
            GroupStore(directory / "groups.json"),
            replay_store=ReplayStore(
                directory / "replay_state.json",
                directory / "replay_logs",
            ),
        )
        self.services = CommandServices(
            message_recorder=self.recorder,
            reply_templates=ReplyTemplates(
                file_path=directory / "missing_reply_templates.json",
            ),
        )

    def tearDown(self):
        self.temp_directory.cleanup()

    def test_replay_command_toggles_current_chat(self):
        context = make_group_context("member-1", ".replay")

        status_actions = handle_replay_command(context, self.services)
        self.assertIn("关闭", status_actions[0].content)
        self.assertNotIn(
            str(self.recorder.replay_status(context).log_path),
            status_actions[0].content,
        )

        on_actions = handle_replay_command(
            make_group_context("member-1", ".replay on"),
            self.services,
        )
        self.assertIn("已开启", on_actions[0].content)
        self.assertTrue(self.recorder.replay_status(context).enabled)
        self.assertNotIn(
            str(self.recorder.replay_status(context).log_path),
            on_actions[0].content,
        )

        off_actions = handle_replay_command(
            make_group_context("member-1", ".replay off"),
            self.services,
        )
        self.assertIn("已关闭", off_actions[0].content)
        self.assertFalse(self.recorder.replay_status(context).enabled)
        self.assertNotIn(
            str(self.recorder.replay_status(context).log_path),
            off_actions[0].content,
        )

    def test_replay_records_sender_and_text_only_in_event_order(self):
        self.recorder.set_replay_enabled(
            make_group_context("member-1", ".replay on"),
            True,
        )
        self.recorder.group_store.set_member_nickname(
            "group-1",
            "member-2",
            "Alice",
        )

        self.recorder.record(make_group_context("member-1", "第一条", "message-1"))
        self.recorder.record(make_group_context("member-2", "第二条", "message-2"))
        self.recorder.record_replay_reply(
            make_group_context("member-2", "", "message-2"),
            "奈亚子的回答",
        )
        self.recorder.record(make_group_context("member-1", "第三条", "message-3"))

        status = self.recorder.replay_status(
            make_group_context("member-1", ".replay status")
        )
        lines = status.log_path.read_text(encoding="utf-8").splitlines()
        entries = [json.loads(line) for line in lines]

        self.assertEqual(
            entries,
            [
                {"sender": "用户1", "text": "第一条"},
                {"sender": "Alice", "text": "第二条"},
                {"sender": "奈亚子", "text": "奈亚子的回答"},
                {"sender": "用户1", "text": "第三条"},
            ],
        )
        self.assertEqual(status.message_count, 4)
        self.assertNotIn("member-1", status.log_path.read_text(encoding="utf-8"))

    def test_replay_ignores_non_replay_commands(self):
        self.assertIsNone(
            handle_replay_command(
                make_group_context("member-1", ".reply on"),
                self.services,
            )
        )


if __name__ == "__main__":
    unittest.main()
