import json
import tempfile
import unittest
from pathlib import Path

from nyar_bot.commands.help import handle_help_command
from nyar_bot.core.help_catalog import DEFAULT_HELP_TOPICS, HelpCatalog, HelpCatalogError
from nyar_bot.core.context import MessageContext
from nyar_bot.core.reply_templates import ReplyTemplates
from nyar_bot.core.services import CommandServices


def make_context(content: str) -> MessageContext:
    return MessageContext(
        chat_type="private",
        event_type="test",
        chat_id="user-1",
        private_id="user-1",
        user_id="user-1",
        content=content,
        clean_content=content,
        message_id="message-1",
    )


def make_services(**values) -> CommandServices:
    return CommandServices(
        reply_templates=ReplyTemplates(
            file_path=Path("tests/__missing_reply_templates__.json")
        ),
        **values,
    )


class HelpCommandTest(unittest.TestCase):
    def test_help_without_arguments_lists_all_commands(self):
        actions = handle_help_command(make_context(".help"), make_services())

        self.assertEqual(actions[0].type, "reply_text")
        self.assertIn("可用命令", actions[0].content)
        self.assertIn(".r 表达式", actions[0].content)
        self.assertIn(".jrrp", actions[0].content)
        self.assertIn(".ai", actions[0].content)
        self.assertIn(".help <命令>", actions[0].content)

    def test_help_with_command_returns_detail(self):
        actions = handle_help_command(make_context(".help r"), make_services())

        self.assertEqual(actions[0].type, "reply_text")
        self.assertIn(".r [表达式]", actions[0].content)
        self.assertIn("示例：.r 1d100", actions[0].content)

    def test_ai_help_describes_status_switches_and_prerequisite(self):
        actions = handle_help_command(make_context(".help ai"), make_services())

        self.assertEqual(actions[0].type, "reply_text")
        self.assertIn(".ai / .ai status", actions[0].content)
        self.assertIn(".ai on", actions[0].content)
        self.assertIn(".ai off", actions[0].content)
        self.assertIn("ai.enabled=true", actions[0].content)
        self.assertIn("单聊", actions[0].content)
        self.assertIn("群聊", actions[0].content)

    def test_help_normalizes_dot_and_alias(self):
        dot_actions = handle_help_command(make_context(".help .rd"), make_services())
        alias_actions = handle_help_command(make_context(".help roll"), make_services())

        self.assertIn(".rd [角色名]", dot_actions[0].content)
        self.assertIn(".r [表达式]", alias_actions[0].content)

    def test_help_rejects_too_many_arguments(self):
        actions = handle_help_command(make_context(".help r extra"), make_services())

        self.assertIn("帮助命令格式", actions[0].content)

    def test_non_help_command_is_ignored(self):
        self.assertIsNone(handle_help_command(make_context(".hello"), CommandServices()))

    def test_external_help_topics_can_override_content(self):
        catalog = HelpCatalog(
            overrides={
                "order": ["r"],
                "topics": {
                    "r": {
                        "summary": ".r：自定义短说明",
                        "detail": "自定义详细说明",
                    }
                },
            }
        )
        services = CommandServices(help_catalog=catalog)

        summary_actions = handle_help_command(make_context(".help"), services)
        detail_actions = handle_help_command(make_context(".help r"), services)

        self.assertIn(".r：自定义短说明", summary_actions[0].content)
        self.assertEqual(detail_actions[0].content, "自定义详细说明")

    def test_default_help_catalog_uses_builtin_topics_only(self):
        catalog = HelpCatalog()

        self.assertEqual(catalog.render_detail("ai"), DEFAULT_HELP_TOPICS["ai"]["detail"])

    def test_help_catalog_loads_external_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "help_topics.json"
            path.write_text(
                json.dumps(
                    {
                        "topics": {
                            "new": {
                                "summary": ".new：新增说明",
                                "detail": "新增命令详细说明",
                                "aliases": ["n"],
                            }
                        }
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            catalog = HelpCatalog(file_path=path)

        self.assertIn(".new：新增说明", catalog.render_summary())
        self.assertEqual(catalog.render_detail("n"), "新增命令详细说明")

    def test_help_catalog_rejects_invalid_external_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "help_topics.json"
            path.write_text("[]", encoding="utf-8")

            with self.assertRaisesRegex(HelpCatalogError, "根对象必须是字典"):
                HelpCatalog(file_path=path)


if __name__ == "__main__":
    unittest.main()
