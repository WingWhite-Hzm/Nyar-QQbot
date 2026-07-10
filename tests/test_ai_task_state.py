import unittest

from nyar_bot.ai.task_state import AiTaskBusyError, AiTaskManager
from nyar_bot.core.context import MessageContext


def make_context(message_id: str = "message-1") -> MessageContext:
    return MessageContext(
        chat_type="private",
        event_type="test",
        chat_id="user-1",
        private_id="user-1",
        user_id="user-1",
        content=".ai hello",
        clean_content=".ai hello",
        message_id=message_id,
    )


class FakeClock:
    def __init__(self, value: float = 100.0):
        self.value = value

    def __call__(self) -> float:
        return self.value


class AiTaskManagerTest(unittest.TestCase):
    def test_begin_records_running_status_and_finish_clears_it(self):
        clock = FakeClock()
        manager = AiTaskManager(clock=clock)

        ticket = manager.begin(make_context(), timeout_seconds=300)

        status = manager.current_status()
        self.assertIsNotNone(status)
        self.assertEqual(status.message_id, "message-1")
        self.assertEqual(status.elapsed_seconds(now=130.0), 30)

        manager.finish(ticket)

        self.assertIsNone(manager.current_status())

    def test_begin_rejects_when_another_task_is_running(self):
        clock = FakeClock()
        manager = AiTaskManager(clock=clock)
        manager.begin(make_context("message-1"), timeout_seconds=300)

        with self.assertRaises(AiTaskBusyError) as caught:
            manager.begin(make_context("message-2"), timeout_seconds=300)

        self.assertEqual(caught.exception.status.message_id, "message-1")
        self.assertIn("已运行 0 秒", caught.exception.status.busy_reply(now=100.0))

    def test_finish_ignores_unknown_ticket(self):
        manager = AiTaskManager(clock=FakeClock())
        ticket = manager.begin(make_context(), timeout_seconds=300)

        manager.finish(type(ticket)(task_id="other-task"))

        self.assertIsNotNone(manager.current_status())
        manager.finish(ticket)
        self.assertIsNone(manager.current_status())


if __name__ == "__main__":
    unittest.main()
