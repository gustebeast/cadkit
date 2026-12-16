"""memgate.py's Windows half: free RAM, one process's memory, a lock, and the job object a gated
command runs in. memgate_linux.py offers the same names."""
import ctypes
import ctypes.wintypes as wt
import msvcrt
import os
import re
import subprocess

GB = 1 << 30
k32 = ctypes.WinDLL("kernel32", use_last_error=True)


class MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [("dwLength", wt.DWORD), ("dwMemoryLoad", wt.DWORD),
                ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]


class BASIC_LIMIT(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wt.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wt.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", wt.DWORD),
                ("SchedulingClass", wt.DWORD)]


class IO_COUNTERS(ctypes.Structure):
    _fields_ = [(n, ctypes.c_ulonglong) for n in ("r", "w", "o", "rb", "wb", "ob")]


class EXTENDED_LIMIT(ctypes.Structure):
    _fields_ = [("Basic", BASIC_LIMIT), ("Io", IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]


class PMC(ctypes.Structure):
    _fields_ = [("cb", wt.DWORD), ("PageFaultCount", wt.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                ("a", ctypes.c_size_t), ("b", ctypes.c_size_t), ("c", ctypes.c_size_t),
                ("d", ctypes.c_size_t), ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t)]


JobObjectBasicProcessIdList, JobObjectExtendedLimitInformation = 3, 9
LIMIT_JOB_MEMORY, LIMIT_KILL_ON_CLOSE = 0x200, 0x2000
QUERY = 0x1000 | 0x0010          # PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_VM_READ
STILL_ACTIVE = 259

k32.CreateJobObjectW.restype = wt.HANDLE
k32.OpenProcess.restype = wt.HANDLE
k32.GetCurrentProcess.restype = wt.HANDLE
for _f, _a in ((k32.SetInformationJobObject, [wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.DWORD]),
               (k32.QueryInformationJobObject, [wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.DWORD,
                                                ctypes.c_void_p]),
               (k32.AssignProcessToJobObject, [wt.HANDLE, wt.HANDLE]),
               (k32.K32GetProcessMemoryInfo, [wt.HANDLE, ctypes.c_void_p, wt.DWORD]),
               (k32.GetExitCodeProcess, [wt.HANDLE, ctypes.POINTER(wt.DWORD)]),
               (k32.CloseHandle, [wt.HANDLE])):
    _f.argtypes = _a


def avail_ram():
    m = MEMORYSTATUSEX()
    m.dwLength = ctypes.sizeof(m)
    k32.GlobalMemoryStatusEx(ctypes.byref(m))
    return m.ullAvailPhys, m.ullTotalPhys


def alive(pid):
    h = k32.OpenProcess(QUERY, False, pid)
    if not h:
        return False
    code = wt.DWORD()
    ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
    k32.CloseHandle(h)
    return bool(ok) and code.value == STILL_ACTIVE


def proc_mem(pid):
    """(working set, own peak working set) of one process, bytes; (0, 0) if gone."""
    h = k32.OpenProcess(QUERY, False, pid)
    if not h:
        return 0, 0
    c = PMC()
    c.cb = ctypes.sizeof(c)
    ok = k32.K32GetProcessMemoryInfo(h, ctypes.byref(c), c.cb)
    k32.CloseHandle(h)
    return (c.WorkingSetSize, c.PeakWorkingSetSize) if ok else (0, 0)


def lock_file(f):
    while True:
        try:
            msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)
            return
        except OSError:
            continue


def unlock_file(f):
    f.seek(0)
    msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)


def ram_users():
    """Every process as (working set bytes, name, pid)."""
    try:
        out = subprocess.run(["tasklist", "/fo", "csv", "/nh"], capture_output=True, text=True,
                             timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    rows = []
    for line in out.splitlines():
        f = line.strip().strip('"').split('","')
        if len(f) >= 5:
            kb = re.sub(r"[^0-9]", "", f[4])
            if kb:
                rows.append((int(kb) << 10, f[0], f[1]))
    return rows


def _make_job(cap_gb):
    job = k32.CreateJobObjectW(None, None)
    if not job:
        raise OSError(ctypes.get_last_error(), "CreateJobObject")
    info = EXTENDED_LIMIT()
    info.Basic.LimitFlags = LIMIT_JOB_MEMORY | LIMIT_KILL_ON_CLOSE
    info.JobMemoryLimit = int(cap_gb * GB)
    if not k32.SetInformationJobObject(job, JobObjectExtendedLimitInformation,
                                       ctypes.byref(info), ctypes.sizeof(info)):
        raise OSError(ctypes.get_last_error(), "SetInformationJobObject")
    return job


def _job_pids(job):
    n = 512
    buf = (ctypes.c_size_t * (n + 1))()      # 2 DWORDs pack into the first slot
    if not k32.QueryInformationJobObject(job, JobObjectBasicProcessIdList, buf,
                                         ctypes.sizeof(buf), None):
        return []
    count = buf[0] >> 32
    return [buf[1 + i] for i in range(min(count, n))]


def _job_commit_peak(job):
    info = EXTENDED_LIMIT()
    k32.QueryInformationJobObject(job, JobObjectExtendedLimitInformation, ctypes.byref(info),
                                  ctypes.sizeof(info), None)
    return info.PeakJobMemoryUsed


class Job:
    def __init__(self, cap_gb, name):
        self.job = _make_job(cap_gb)

    def start(self, cmd):
        # memgate joins the job first so everything CMD spawns inherits it; closing memgate
        # (normally or killed) closes the last handle and KILL_ON_JOB_CLOSE ends the tree
        if not k32.AssignProcessToJobObject(self.job, k32.GetCurrentProcess()):
            raise OSError(ctypes.get_last_error(), "AssignProcessToJobObject")
        return subprocess.Popen(cmd)

    def pids(self):
        return _job_pids(self.job)

    def commit_peak(self):
        """(the job's largest commit in bytes, whether the system says the cap was met)."""
        return _job_commit_peak(self.job), False

    def close(self):
        pass                     # the handle goes with memgate, and the tree with the handle
