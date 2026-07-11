import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nyar_bot.commands.jrrp import (
    JrrpError,
    handle_jrrp_command,
    load_jrrp_image_paths,
    load_jrrp_image_urls,
)
from nyar_bot.core.context import MessageContext
from nyar_bot.core.reply_templates import ReplyTemplates
from nyar_bot.core.services import CommandServices
from nyar_bot.storage.group_store import GroupStore
from nyar_bot.storage.message_recorder import MessageRecorder
from nyar_bot.storage.user_store import UserStore


class SequenceRng:
    def __init__(self, values, choice_index: int = 0):
        self.values = iter(values)
        self.choice_index = choice_index

    def randint(self, start, end):
        return next(self.values)

    def choice(self, values):
        return values[self.choice_index]


def make_context(content: str = ".jrrp") -> MessageContext:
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


class JrrpCommandTest(unittest.TestCase):
    def setUp(self):
        self.temp_directory = tempfile.TemporaryDirectory()
        directory = Path(self.temp_directory.name)
        self.user_store = UserStore(directory / "users.json")
        self.group_store = GroupStore(directory / "groups.json")
        self.recorder = MessageRecorder(self.user_store, self.group_store)
        self.image_urls_path = directory / "jrrp_picture_urls.txt"
        self.local_image_directory = directory / "sign"
        self.reply_templates_path = directory / "reply_templates.json"
        self.services = CommandServices(
            message_recorder=self.recorder,
            reply_templates=ReplyTemplates(file_path=self.reply_templates_path),
        )
        self.local_image_patcher = patch(
            "nyar_bot.commands.jrrp.DEFAULT_JRRP_IMAGE_DIRECTORY",
            self.local_image_directory,
        )
        self.local_image_patcher.start()

    def tearDown(self):
        self.local_image_patcher.stop()
        self.temp_directory.cleanup()

    def test_jrrp_draws_and_saves_today_result_without_image(self):
        context = make_context(".jrrp")
        self.group_store.set_member_nickname("group-1", "member-1", "本群调查员")
        self.image_urls_path.write_text("# 暂无图片", encoding="utf-8")

        with (
            patch("nyar_bot.commands.jrrp._today", return_value="2026-07-08"),
            patch("nyar_bot.commands.jrrp.DEFAULT_JRRP_IMAGE_URLS_PATH", self.image_urls_path),
            patch("nyar_bot.commands.jrrp.random.Random", return_value=SequenceRng([77])),
        ):
            actions = handle_jrrp_command(context, self.services)

        self.assertEqual(actions[0].type, "reply_text")
        self.assertIn("<本群调查员>今日人品：77/100", actions[0].content)
        self.assertIn("抽签图片暂未配置", actions[0].content)
        saved = self.user_store.get_user("member-1")
        self.assertEqual(saved["last_sign_date"], "2026-07-08")
        self.assertEqual(saved["luck"], 77)
        self.assertEqual(saved["last_sign_image_url"], "")

    def test_jrrp_repeat_uses_saved_result_and_repeat_template(self):
        context = make_context(".jrrp")
        self.user_store.update_sign("member-1", "2026-07-08", 42, "")
        services = CommandServices(
            message_recorder=self.recorder,
            reply_templates=ReplyTemplates(
                file_path=self.reply_templates_path,
                overrides={
                    "jrrp.draw": "新抽:{name}:{luck}",
                    "jrrp.repeat": "已抽:{name}:{luck}",
                }
            ),
        )

        with patch("nyar_bot.commands.jrrp._today", return_value="2026-07-08"):
            actions = handle_jrrp_command(context, services)

        self.assertEqual(actions[0].content, "已抽:调查员:42")

    def test_jrrp_repeat_migrates_saved_url_to_local_image(self):
        context = make_context(".jrrp")
        self.local_image_directory.mkdir()
        local_image = self.local_image_directory / "001.png"
        local_image.write_bytes(b"local")
        self.user_store.update_sign(
            "member-1",
            "2026-07-08",
            42,
            "https://example.com/old.png",
        )

        with (
            patch("nyar_bot.commands.jrrp._today", return_value="2026-07-08"),
            patch(
                "nyar_bot.commands.jrrp.random.Random",
                return_value=SequenceRng([]),
            ),
        ):
            actions = handle_jrrp_command(context, self.services)

        self.assertEqual(actions[0].image_path, str(local_image))
        self.assertIn("42/100", actions[0].content)
        saved = self.user_store.get_user("member-1")
        self.assertEqual(saved["luck"], 42)
        self.assertEqual(saved["last_sign_image_url"], "")
        self.assertEqual(saved["last_sign_image_path"], str(local_image))

    def test_jrrp_repeat_clears_missing_saved_local_image(self):
        context = make_context(".jrrp")
        missing_image = self.local_image_directory / "missing.png"
        self.user_store.update_sign(
            "member-1",
            "2026-07-08",
            42,
            image_url="https://example.com/old.png",
            image_path=str(missing_image),
        )

        with patch("nyar_bot.commands.jrrp._today", return_value="2026-07-08"):
            actions = handle_jrrp_command(context, self.services)

        self.assertEqual(actions[0].image_path, "")
        self.assertEqual(actions[0].image_url, "https://example.com/old.png")
        saved = self.user_store.get_user("member-1")
        self.assertEqual(saved["last_sign_image_url"], "https://example.com/old.png")
        self.assertEqual(saved["last_sign_image_path"], "")

    def test_jrrp_redraws_when_saved_result_is_not_today(self):
        context = make_context(".jrrp")
        self.user_store.update_sign("member-1", "2026-07-07", 12, "")
        self.image_urls_path.write_text("", encoding="utf-8")

        with (
            patch("nyar_bot.commands.jrrp._today", return_value="2026-07-08"),
            patch("nyar_bot.commands.jrrp.DEFAULT_JRRP_IMAGE_URLS_PATH", self.image_urls_path),
            patch("nyar_bot.commands.jrrp.random.Random", return_value=SequenceRng([91])),
        ):
            actions = handle_jrrp_command(context, self.services)

        self.assertIn("91/100", actions[0].content)
        saved = self.user_store.get_user("member-1")
        self.assertEqual(saved["last_sign_date"], "2026-07-08")
        self.assertEqual(saved["luck"], 91)

    def test_jrrp_draws_image_url_when_configured(self):
        context = make_context(".jrrp")
        self.image_urls_path.write_text(
            "\n".join(
                [
                    "https://example.com/a.jpg",
                    "https://example.com/b.png",
                ]
            ),
            encoding="utf-8",
        )

        with (
            patch("nyar_bot.commands.jrrp._today", return_value="2026-07-08"),
            patch("nyar_bot.commands.jrrp.DEFAULT_JRRP_IMAGE_URLS_PATH", self.image_urls_path),
            patch(
                "nyar_bot.commands.jrrp.random.Random",
                return_value=SequenceRng([88], choice_index=1),
            ),
        ):
            actions = handle_jrrp_command(context, self.services)

        self.assertEqual(actions[0].type, "send_image")
        self.assertEqual(actions[0].image_url, "https://example.com/b.png")
        self.assertIn("88/100", actions[0].content)
        self.assertIn("已附上今日抽签图", actions[0].content)
        saved = self.user_store.get_user("member-1")
        self.assertEqual(saved["last_sign_image_url"], "https://example.com/b.png")
        self.assertEqual(saved["last_sign_image_path"], "")

    def test_jrrp_prefers_and_saves_local_image(self):
        context = make_context(".jrrp")
        self.local_image_directory.mkdir()
        first_image = self.local_image_directory / "001.png"
        second_image = self.local_image_directory / "002.png"
        first_image.write_bytes(b"first")
        second_image.write_bytes(b"second")

        with (
            patch("nyar_bot.commands.jrrp._today", return_value="2026-07-08"),
            patch(
                "nyar_bot.commands.jrrp.random.Random",
                return_value=SequenceRng([88], choice_index=1),
            ),
        ):
            actions = handle_jrrp_command(context, self.services)

        self.assertEqual(actions[0].type, "send_image")
        self.assertEqual(actions[0].image_path, str(second_image))
        self.assertEqual(actions[0].image_url, "")
        self.assertIn("88/100", actions[0].content)
        self.assertIn("已附上今日抽签图", actions[0].content)
        saved = self.user_store.get_user("member-1")
        self.assertEqual(saved["last_sign_image_path"], str(second_image))
        self.assertEqual(saved["last_sign_image_url"], "")

    def test_jrrp_rejects_extra_arguments(self):
        actions = handle_jrrp_command(make_context(".jrrp 额外"), self.services)

        self.assertEqual(actions[0].type, "reply_text")
        self.assertIn("今日人品格式", actions[0].content)

    def test_non_jrrp_command_is_ignored(self):
        self.assertIsNone(handle_jrrp_command(make_context(".jr"), self.services))

    def test_load_jrrp_image_urls_allows_missing_or_empty_file(self):
        self.assertEqual(load_jrrp_image_urls(self.image_urls_path), [])

        self.image_urls_path.write_text("# 暂无图片", encoding="utf-8")
        self.assertEqual(load_jrrp_image_urls(self.image_urls_path), [])

    def test_load_jrrp_image_urls_rejects_invalid_url(self):
        self.image_urls_path.write_text("ftp://example.com/a.jpg", encoding="utf-8")

        with self.assertRaisesRegex(JrrpError, "不是有效的 HTTP 图片 URL"):
            load_jrrp_image_urls(self.image_urls_path)

    def test_load_jrrp_image_paths_filters_and_sorts_supported_files(self):
        self.local_image_directory.mkdir()
        (self.local_image_directory / "002.PNG").write_bytes(b"second")
        (self.local_image_directory / "001.jpg").write_bytes(b"first")
        (self.local_image_directory / "notes.txt").write_text("skip", encoding="utf-8")

        self.assertEqual(
            load_jrrp_image_paths(),
            [
                str(self.local_image_directory / "001.jpg"),
                str(self.local_image_directory / "002.PNG"),
            ],
        )


if __name__ == "__main__":
    unittest.main()
