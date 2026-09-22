from __future__ import annotations

import ctypes
import os
from ctypes import wintypes
from typing import Protocol


JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS = 9


class ProcessContainmentError(RuntimeError):
    """A child process could not be placed in the required containment boundary."""


class ProcessJob(Protocol):
    def assign(self, process) -> None: ...

    def close(self) -> None: ...


class NullProcessJob:
    """No-op containment used outside Windows and by injected test processes."""

    def assign(self, process) -> None:
        return None

    def close(self) -> None:
        return None


class _IoCounters(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_ulonglong),
        ("WriteOperationCount", ctypes.c_ulonglong),
        ("OtherOperationCount", ctypes.c_ulonglong),
        ("ReadTransferCount", ctypes.c_ulonglong),
        ("WriteTransferCount", ctypes.c_ulonglong),
        ("OtherTransferCount", ctypes.c_ulonglong),
    ]


class _BasicLimitInformation(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_longlong),
        ("PerJobUserTimeLimit", ctypes.c_longlong),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _ExtendedLimitInformation(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicLimitInformation),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class _WindowsJobApi:
    def __init__(self):
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.SetInformationJobObject.argtypes = (
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
        )
        kernel32.SetInformationJobObject.restype = wintypes.BOOL
        kernel32.AssignProcessToJobObject.argtypes = (
            wintypes.HANDLE,
            wintypes.HANDLE,
        )
        kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel32.CloseHandle.restype = wintypes.BOOL
        self.kernel32 = kernel32

    def create(self):
        handle = self.kernel32.CreateJobObjectW(None, None)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        return handle

    def enable_kill_on_close(self, handle) -> None:
        limits = _ExtendedLimitInformation()
        limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not self.kernel32.SetInformationJobObject(
            handle,
            JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
            ctypes.byref(limits),
            ctypes.sizeof(limits),
        ):
            raise ctypes.WinError(ctypes.get_last_error())

    def assign(self, job_handle, process_handle) -> None:
        if not self.kernel32.AssignProcessToJobObject(job_handle, process_handle):
            raise ctypes.WinError(ctypes.get_last_error())

    def close(self, handle) -> None:
        self.kernel32.CloseHandle(handle)


class WindowsKillOnCloseJob:
    """Kill all assigned children when the final supervisor job handle closes."""

    def __init__(self, *, api=None):
        self._api = api or _WindowsJobApi()
        self._handle = None
        try:
            self._handle = self._api.create()
            self._api.enable_kill_on_close(self._handle)
        except OSError as error:
            if self._handle is not None:
                self._api.close(self._handle)
                self._handle = None
            raise ProcessContainmentError(
                "Windows kill-on-close job could not be created"
            ) from error

    def assign(self, process) -> None:
        if self._handle is None:
            raise ProcessContainmentError("Windows kill-on-close job is closed")
        process_handle = getattr(process, "_handle", None)
        if process_handle is None:
            raise ProcessContainmentError("child process has no Windows handle")
        try:
            self._api.assign(self._handle, process_handle)
        except OSError as error:
            raise ProcessContainmentError(
                "child process could not enter the Windows kill-on-close job"
            ) from error

    def close(self) -> None:
        if self._handle is None:
            return
        self._api.close(self._handle)
        self._handle = None

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass


def create_process_job() -> ProcessJob:
    if os.name == "nt":
        return WindowsKillOnCloseJob()
    return NullProcessJob()
