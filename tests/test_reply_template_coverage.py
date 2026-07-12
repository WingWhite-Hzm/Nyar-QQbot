import ast
import json
import unittest
from pathlib import Path

from nyar_bot.commands.admin import handle_admin_command
from nyar_bot.commands.ai import handle_ai_command
from nyar_bot.commands.attributes import handle_attribute_command
from nyar_bot.commands.dice import handle_dice
from nyar_bot.commands.help import handle_help_command
from nyar_bot.commands.jrrp import handle_jrrp_command
from nyar_bot.commands.nickname import handle_nickname_command
from nyar_bot.commands.picture import handle_picture_command
from nyar_bot.commands.replay import handle_replay_command
from nyar_bot.core.context import MessageContext
from nyar_bot.core.reply_templates import DEFAULT_REPLY_TEMPLATES, ReplyTemplates
from nyar_bot.core.services import CommandServices


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def make_context(content: str, *, is_admin: bool = False) -> MessageContext:
    return MessageContext(
        chat_type="private",
        event_type="test",
        chat_id="user-1",
        private_id="user-1",
        user_id="user-1",
        content=content,
        clean_content=content,
        message_id="message-1",
        is_admin=is_admin,
    )


class ReplyTemplateCoverageTest(unittest.TestCase):
    def test_example_contains_every_default_template(self):
        example = json.loads(
            (PROJECT_ROOT / "reply_templates.example.json").read_text(encoding="utf-8")
        )

        self.assertEqual(set(example), set(DEFAULT_REPLY_TEMPLATES))

    def test_default_constructor_uses_builtin_templates_only(self):
        templates = ReplyTemplates()

        self.assertEqual(
            templates.render("ai.disabled"),
            DEFAULT_REPLY_TEMPLATES["ai.disabled"],
        )

    def test_usage_and_error_replies_can_be_overridden(self):
        templates = ReplyTemplates(
            file_path=PROJECT_ROOT / "missing-reply-templates.json",
            overrides={
                "admin.usage": "ADMIN",
                "ai.disabled": "AI",
                "attribute.recorder_unavailable": "ATTRIBUTE",
                "dice.roll_error": "DICE",
                "help.usage": "HELP",
                "nickname.recorder_unavailable": "NICKNAME",
                "picture.usage": "PICTURE",
                "jrrp.usage": "JRRP",
                "replay.recorder_unavailable": "REPLAY",
            },
        )
        services = CommandServices(reply_templates=templates)

        cases = [
            (handle_admin_command, make_context(".admin", is_admin=True), "ADMIN"),
            (handle_ai_command, make_context(".ai"), "AI"),
            (handle_attribute_command, make_context(".st list"), "ATTRIBUTE"),
            (handle_dice, make_context(".r 1/1"), "DICE"),
            (handle_help_command, make_context(".help too many"), "HELP"),
            (handle_nickname_command, make_context(".nn name"), "NICKNAME"),
            (handle_picture_command, make_context(".pic extra"), "PICTURE"),
            (handle_jrrp_command, make_context(".jrrp extra"), "JRRP"),
            (handle_replay_command, make_context(".replay on"), "REPLAY"),
        ]

        for handler, context, expected in cases:
            with self.subTest(handler=handler.__name__):
                actions = handler(context, services)
                self.assertEqual(actions[0].content, expected)

    def test_actions_do_not_receive_literal_reply_content(self):
        violations: list[str] = []

        for path in (PROJECT_ROOT / "nyar_bot").rglob("*.py"):
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source)
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                if not isinstance(node.func, ast.Attribute):
                    continue
                if not isinstance(node.func.value, ast.Name):
                    continue
                if node.func.value.id != "Action":
                    continue
                if node.func.attr not in {"reply_text", "send_text", "send_image"}:
                    continue

                content_index = 2 if node.func.attr == "send_text" else 0
                if len(node.args) <= content_index:
                    continue
                content = node.args[content_index]
                if isinstance(content, (ast.Constant, ast.JoinedStr)):
                    relative_path = path.relative_to(PROJECT_ROOT)
                    violations.append(f"{relative_path}:{node.lineno}")

        self.assertEqual(violations, [])


if __name__ == "__main__":
    unittest.main()
