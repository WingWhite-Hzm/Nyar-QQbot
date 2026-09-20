import unittest

from services.dsh_gateway.runner import normalize_reply


class DshGatewayRunnerTest(unittest.TestCase):
    def test_normalize_reply_removes_multiline_reasoning_block(self):
        reply = "<think>\ninternal reasoning\n</think>\n\n最终回复"

        self.assertEqual(normalize_reply(reply), "最终回复")

    def test_normalize_reply_removes_multiple_reasoning_blocks(self):
        reply = "<think>first</think>正文<think>second</think>"

        self.assertEqual(normalize_reply(reply), "正文")

    def test_normalize_reply_keeps_normal_text(self):
        self.assertEqual(normalize_reply("  普通回复  "), "普通回复")

    def test_normalize_reply_can_produce_empty_text_for_rejection(self):
        self.assertEqual(normalize_reply("<think>only reasoning</think>"), "")
