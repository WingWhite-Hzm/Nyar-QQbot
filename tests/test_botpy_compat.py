import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from nyar_bot.adapters.botpy_compat import install_group_message_parsers


class BotpyCompatTest(unittest.TestCase):
    def test_group_full_message_parser_dispatches_group_message(self):
        client = SimpleNamespace(
            api=Mock(),
            _connection=SimpleNamespace(parser={}),
            ws_dispatch=Mock(),
        )
        install_group_message_parsers(client)

        client._connection.parser["group_message_create"](
            {
                "id": "event-1",
                "d": {
                    "id": "message-1",
                    "content": ".r 1d1",
                    "group_openid": "group-1",
                    "author": {
                        "member_openid": "member-1",
                        "member_role": "member",
                        "bot": False,
                    },
                },
            }
        )

        event_name, message = client.ws_dispatch.call_args.args
        self.assertEqual(event_name, "group_message_create")
        self.assertEqual(message.id, "message-1")
        self.assertEqual(message.group_openid, "group-1")
        self.assertEqual(message.author.member_openid, "member-1")
        self.assertEqual(message.author.member_role, "member")
        self.assertFalse(message.author.bot)

    def test_parser_marks_bot_author(self):
        client = SimpleNamespace(
            api=Mock(),
            _connection=SimpleNamespace(parser={}),
            ws_dispatch=Mock(),
        )
        install_group_message_parsers(client)

        client._connection.parser["group_at_message_create"](
            {
                "id": "event-2",
                "d": {
                    "id": "message-2",
                    "author": {"member_openid": "bot-1", "bot": True},
                },
            }
        )

        message = client.ws_dispatch.call_args.args[1]
        self.assertTrue(message.author.bot)


if __name__ == "__main__":
    unittest.main()
