"""Windows Job Object backend helpers for plugin sandbox."""

from __future__ import annotations

import ctypes
import os
import subprocess

_WIN_JOB_SUPPORTED: bool | None = None


def _win_job_supported() -> bool:
    global _WIN_JOB_SUPPORTED
    if _WIN_JOB_SUPPORTED is not None:
        return _WIN_JOB_SUPPORTED
    if os.name != "nt":
        _WIN_JOB_SUPPORTED = False
        return False
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        create = kernel32.CreateJobObjectW
        create.restype = ctypes.c_void_p
        handle = create(None, None)
        if not handle:
            _WIN_JOB_SUPPORTED = False
            return False
        kernel32.CloseHandle(ctypes.c_void_p(handle))
        _WIN_JOB_SUPPORTED = True
    except Exception:  # noqa: BLE001
        _WIN_JOB_SUPPORTED = False
    return _WIN_JOB_SUPPORTED


# ---- Windows Job Object -------------------------------------------------------


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_ulonglong),
        ("WriteOperationCount", ctypes.c_ulonglong),
        ("OtherOperationCount", ctypes.c_ulonglong),
        ("ReadTransferCount", ctypes.c_ulonglong),
        ("WriteTransferCount", ctypes.c_ulonglong),
        ("OtherTransferCount", ctypes.c_ulonglong),
    ]


class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
    ]


class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", _IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class _WindowsJob:
    JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
    JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x8
    JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x100
    JOB_OBJECT_LIMIT_JOB_MEMORY = 0x200

    def __init__(self, *, memory_mb: int, max_processes: int) -> None:
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        create = self.kernel32.CreateJobObjectW
        create.restype = ctypes.c_void_p
        create.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        self.handle = create(None, None)
        if not self.handle:
            raise OSError("CreateJobObjectW failed")
        info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = (
            self.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            | self.JOB_OBJECT_LIMIT_ACTIVE_PROCESS
            | self.JOB_OBJECT_LIMIT_PROCESS_MEMORY
            | self.JOB_OBJECT_LIMIT_JOB_MEMORY
        )
        info.BasicLimitInformation.ActiveProcessLimit = max(1, max_processes)
        info.ProcessMemoryLimit = memory_mb * 1024 * 1024
        info.JobMemoryLimit = memory_mb * 1024 * 1024
        set_info = self.kernel32.SetInformationJobObject
        set_info.restype = ctypes.c_int
        if not set_info(
            ctypes.c_void_p(self.handle),
            self.JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(info),
            ctypes.sizeof(info),
        ):
            self.close()
            raise OSError("SetInformationJobObject failed")

    def assign(self, process: subprocess.Popen[str]) -> bool:
        assign = self.kernel32.AssignProcessToJobObject
        assign.restype = ctypes.c_int
        handle = getattr(process, "_handle", None)
        if handle is None:
            return False
        return bool(assign(ctypes.c_void_p(self.handle), ctypes.c_void_p(int(handle))))

    def terminate(self) -> None:
        if not self.handle:
            return
        try:
            self.kernel32.TerminateJobObject(ctypes.c_void_p(self.handle), 1)
        except Exception:  # noqa: BLE001
            pass

    def close(self) -> None:
        if not self.handle:
            return
        handle = self.handle
        self.handle = None
        try:
            self.kernel32.CloseHandle(ctypes.c_void_p(handle))
        except Exception:  # noqa: BLE001
            pass
