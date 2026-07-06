import unittest

from nyar_bot.core.deduplicator import MessageDeduplicator


class MessageDeduplicatorTest(unittest.TestCase):
    def test_rejects_repeated_message_id(self):
        deduplicator = MessageDeduplicator()

        self.assertFalse(deduplicator.is_duplicate("message-1"))
        self.assertTrue(deduplicator.is_duplicate("message-1"))

    def test_evicts_old_message_ids(self):
        deduplicator = MessageDeduplicator(max_entries=2)

        deduplicator.is_duplicate("message-1")
        deduplicator.is_duplicate("message-2")
        deduplicator.is_duplicate("message-3")

        self.assertFalse(deduplicator.is_duplicate("message-1"))

    def test_empty_message_id_is_not_deduplicated(self):
        deduplicator = MessageDeduplicator()

        self.assertFalse(deduplicator.is_duplicate(""))
        self.assertFalse(deduplicator.is_duplicate(""))


if __name__ == "__main__":
    unittest.main()
