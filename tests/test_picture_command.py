import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nyar_bot.commands.picture import (
    PictureError,
    handle_picture_command,
    load_picture_paths,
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
        self.reply_templates_path = (
            Path(self.temp_directory.name) / "missing_reply_templates.json"
        )
        self.picture_directory = Path(self.temp_directory.name) / "picture"
        self.picture_directory.mkdir()
        (self.picture_directory / "a.jpg").write_bytes(b"first")
        (self.picture_directory / "b.png").write_bytes(b"second")

    def tearDown(self):
        self.temp_directory.cleanup()

    def make_services(self) -> CommandServices:
        return CommandServices(
            reply_templates=ReplyTemplates(file_path=self.reply_templates_path)
        )

    def test_load_picture_paths_keeps_supported_images_in_name_order(self):
        (self.picture_directory / "notes.txt").write_text("skip", encoding="utf-8")
        paths = load_picture_paths(self.picture_directory)

        self.assertEqual(
            paths,
            [
                str(self.picture_directory / "a.jpg"),
                str(self.picture_directory / "b.png"),
            ],
        )

    def test_load_picture_paths_rejects_directory_without_images(self):
        empty_directory = Path(self.temp_directory.name) / "empty"
        empty_directory.mkdir()
        (empty_directory / "notes.txt").write_text("skip", encoding="utf-8")

        with self.assertRaisesRegex(PictureError, "没有支持的图片"):
            load_picture_paths(empty_directory)

    def test_pic_sends_random_image_with_configurable_text(self):
        services = CommandServices(
            reply_templates=ReplyTemplates(
                overrides={"picture.random": "抽图：{file_name}"}
            )
        )
        selected_path = str(self.picture_directory / "b.png")

        with (
            patch(
                "nyar_bot.commands.picture.DEFAULT_PICTURE_DIRECTORY",
                self.picture_directory,
            ),
            patch("nyar_bot.commands.picture.random.choice", return_value=selected_path),
        ):
            actions = handle_picture_command(make_context(".pic"), services)

        self.assertEqual(actions[0].type, "send_image")
        self.assertEqual(actions[0].image_path, selected_path)
        self.assertEqual(actions[0].image_url, "")
        self.assertEqual(actions[0].content, "抽图：b.png")

    def test_pic_reports_missing_picture_directory(self):
        with patch(
            "nyar_bot.commands.picture.DEFAULT_PICTURE_DIRECTORY",
            Path(self.temp_directory.name) / "missing",
        ):
            actions = handle_picture_command(make_context(".pic"), self.make_services())

        self.assertEqual(actions[0].type, "reply_text")
        self.assertIn("图片资源目录不存在", actions[0].content)

    def test_pic_rejects_extra_arguments(self):
        actions = handle_picture_command(make_context(".pic 多余参数"), self.make_services())

        self.assertEqual(actions[0].type, "reply_text")
        self.assertIn("图片命令格式", actions[0].content)

    def test_non_picture_command_is_ignored(self):
        self.assertIsNone(handle_picture_command(make_context(".pick"), CommandServices()))


if __name__ == "__main__":
    unittest.main()
