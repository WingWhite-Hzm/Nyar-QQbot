import unittest

from nyar_bot.process_job import (
    NullProcessJob,
    ProcessContainmentError,
    WindowsKillOnCloseJob,
)


class FakeWindowsJobApi:
    def __init__(self, *, create_error=None, enable_error=None, assign_error=None):
        self.create_error = create_error
        self.enable_error = enable_error
        self.assign_error = assign_error
        self.events = []

    def create(self):
        self.events.append("create")
        if self.create_error is not None:
            raise self.create_error
        return 101

    def enable_kill_on_close(self, handle):
        self.events.append(f"enable:{handle}")
        if self.enable_error is not None:
            raise self.enable_error

    def assign(self, job_handle, process_handle):
        self.events.append(f"assign:{job_handle}:{process_handle}")
        if self.assign_error is not None:
            raise self.assign_error

    def close(self, handle):
        self.events.append(f"close:{handle}")


class FakeProcess:
    _handle = 202


class ProcessJobTest(unittest.TestCase):
    def test_windows_job_enables_kill_on_close_and_assigns_child(self):
        api = FakeWindowsJobApi()
        job = WindowsKillOnCloseJob(api=api)

        job.assign(FakeProcess())
        job.close()

        self.assertEqual(
            api.events,
            ["create", "enable:101", "assign:101:202", "close:101"],
        )

    def test_windows_job_closes_handle_when_configuration_fails(self):
        api = FakeWindowsJobApi(enable_error=OSError("denied"))

        with self.assertRaisesRegex(ProcessContainmentError, "could not be created"):
            WindowsKillOnCloseJob(api=api)

        self.assertEqual(api.events, ["create", "enable:101", "close:101"])

    def test_windows_job_rejects_process_without_handle(self):
        job = WindowsKillOnCloseJob(api=FakeWindowsJobApi())

        with self.assertRaisesRegex(ProcessContainmentError, "no Windows handle"):
            job.assign(object())

        job.close()

    def test_windows_job_reports_assignment_failure(self):
        job = WindowsKillOnCloseJob(
            api=FakeWindowsJobApi(assign_error=OSError("access denied"))
        )

        with self.assertRaisesRegex(ProcessContainmentError, "could not enter"):
            job.assign(FakeProcess())

        job.close()

    def test_close_is_idempotent(self):
        api = FakeWindowsJobApi()
        job = WindowsKillOnCloseJob(api=api)

        job.close()
        job.close()

        self.assertEqual(api.events.count("close:101"), 1)

    def test_null_job_accepts_arbitrary_process(self):
        job = NullProcessJob()

        job.assign(object())
        job.close()


if __name__ == "__main__":
    unittest.main()
