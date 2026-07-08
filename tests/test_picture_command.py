import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nyar_bot.commands.picture import (
    PictureError,
    handle_picture_command,
    load_picture_urls,
)
from nyar_bot.core.context import MessageContext
from nyar_bot.core.reply_templates import ReplyTemplates
from nyar_bot.core.services import CommandServices


def make_context(content: str = ".pic") -> MessageContext:
    return MessageContext(
        chat_type="group",
        event_type="test",
        chat_id="group-1",
        group_id="group-1",
        user_id="member-1",
        content=content,
        clean_content=content,
        message_id="message-1",
    )


class PictureCommandTest(unittest.TestCase):
    def setUp(self):
        self.temp_directory = tempfile.TemporaryDirectory()
        self.urls_path = Path(self.temp_directory.name) / "picture_urls.txt"
        self.urls_path.write_text(
            "\n".join(
                [
                    "# 注释行",
                    "https://example.com/a.jpg",
                    "",
                    "https://example.com/b.png",
                ]
            ),
            encoding="utf-8",
        )

    def tearDown(self):
        self.temp_directory.cleanup()

    def test_load_picture_urls_keeps_valid_urls_and_skips_comments(self):
        urls = load_picture_urls(self.urls_path)

        self.assertEqual(
            urls,
            [
                "https://example.com/a.jpg",
                "https://example.com/b.png",
            ],
        )

    def test_load_picture_urls_rejects_invalid_url(self):
        self.urls_path.write_text("not-a-url", encoding="utf-8")

        with self.assertRaisesRegex(PictureError, "不是有效的 HTTP 图片 URL"):
            load_picture_urls(self.urls_path)

    def test_pic_sends_random_image_with_configurable_text(self):
        services = CommandServices(
            reply_templates=ReplyTemplates(
                overrides={"picture.random": "抽图：{image_url}"}
            )
        )

        with (
            patch("nyar_bot.commands.picture.DEFAULT_PICTURE_URLS_PATH", self.urls_path),
            patch("nyar_bot.commands.picture.random.choice", return_value="https://example.com/b.png"),
        ):
            actions = handle_picture_command(make_context(".pic"), services)

        self.assertEqual(actions[0].type, "send_image")
        self.assertEqual(actions[0].image_url, "https://example.com/b.png")
        self.assertEqual(actions[0].content, "抽图：https://example.com/b.png")

    def test_pic_reports_missing_url_file(self):
        with patch(
            "nyar_bot.commands.picture.DEFAULT_PICTURE_URLS_PATH",
            Path(self.temp_directory.name) / "missing.txt",
        ):
            actions = handle_picture_command(make_context(".pic"), CommandServices())

        self.assertEqual(actions[0].type, "reply_text")
        self.assertIn("图片 URL 文件不存在", actions[0].content)

    def test_pic_rejects_extra_arguments(self):
        actions = handle_picture_command(make_context(".pic 多余参数"), CommandServices())

        self.assertEqual(actions[0].type, "reply_text")
        self.assertIn("图片命令格式", actions[0].content)

    def test_non_picture_command_is_ignored(self):
        self.assertIsNone(handle_picture_command(make_context(".pick"), CommandServices()))


if __name__ == "__main__":
    unittest.main()
