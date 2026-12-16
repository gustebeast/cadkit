"""memgate.py's Linux half: free RAM, one process's memory, a lock, and the systemd user scope a
gated command runs in. memgate_win.py offers the same names.

THE SCOPE is a cgroup of the user's own (`systemd-run --user --scope`, no root): memory.max is
the cap for everything in it together, swap included (the job may not swap, so what it may use is
the cap and no more), and past it the kernel kills the process that asked, in that group only.
WITHOUT systemd there is no cap, which is said, and the command's process group is what is killed.

KILLED AS A WHOLE WHEN MEMGATE ENDS, however it ends: a small shell of its own session holds the
reading end of a pipe from memgate. A killed memgate cannot tidy up, but its end of the pipe
closes, and the shell then ends the group."""
import fcntl
import os
import shutil
import signal
import subprocess
import sys
import time

GB = 1 << 30
_PAGE = os.sysconf("SC_PAGE_SIZE")


def _fields(path):
    out = {}
    with open(path) as fh:
        for line in fh:
            k, _, v = line.partition(" " if ":" not in line else ":")
            v = v.split()
            if v and v[0].isdigit():
                out[k] = int(v[0])
    return out


def avail_ram():
    """(bytes a new job can have without pushing anything out, all there is)."""
    m = _fields("/proc/meminfo")
    return m["MemAvailable"] << 10, m["MemTotal"] << 10


def alive(pid):
    try:
        with open("/proc/%d/stat" % pid) as fh:
            return fh.read().rpartition(")")[2].split()[0] not in ("Z", "X")
    except OSError:
        return False


def proc_mem(pid):
    """(resident set, its own peak) of one process, bytes; (0, 0) if gone."""
    try:
        m = _fields("/proc/%d/status" % pid)
    except OSError:
        return 0, 0
    return m.get("VmRSS", 0) << 10, m.get("VmHWM", 0) << 10


def lock_file(f):
    fcntl.flock(f, fcntl.LOCK_EX)


def unlock_file(f):
    fcntl.flock(f, fcntl.LOCK_UN)


def ram_users():
    """Every process as (resident bytes, name, pid)."""
    rows = []
    for d in os.listdir("/proc"):
        if d.isdigit():
            try:
                with open("/proc/%s/statm" % d) as fh:
                    rss = int(fh.read().split()[1]) * _PAGE
                with open("/proc/%s/comm" % d) as fh:
                    rows.append((rss, fh.read().strip(), d))
            except (OSError, IndexError, ValueError):
                continue
    return rows


class Job:
    def __init__(self, cap_gb, name):
        self.cap = int(cap_gb * GB)
        self.unit = "cadkit-memgate-%d" % os.getpid()
        self.group = None                       # the scope's cgroup folder, once it runs
        self.peak, self.hit = 0, False
        self.proc = self.guard = None

    def start(self, cmd):
        scope = []
        if shutil.which("systemd-run") and os.path.exists("/sys/fs/cgroup/cgroup.controllers") and \
                subprocess.run(["systemctl", "--user", "show-environment"], stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL).returncode == 0:
            # the shell in the group says where that is (asked from inside, no guessing at the path),
            # and, when the command has ended, the group's own figures: the folder goes with its last
            # process, so a job killed in its first seconds would leave nothing to read
            scope = ["systemd-run", "--user", "--scope", "--quiet", "--collect", "--unit", self.unit,
                     "-p", "MemoryMax=%d" % self.cap, "-p", "MemorySwapMax=0", "--",
                     "sh", "-c", 'g=$(sed -n "s/^0:://p" /proc/self/cgroup); echo "$g" >&{0}; "$@" {0}>&-; '
                     'rc=$?; cd "/sys/fs/cgroup$g" && echo $(cat memory.peak; '
                     'sed -n "s/^oom_kill //p" memory.events) >&{0}; exit $rc']
        else:
            print("memgate: no systemd user session here: NO MEMORY CAP on this job", flush=True)
        r, w = os.pipe()
        if scope:
            scope[-1] = scope[-1].replace("{0}", str(w))
            cmd = scope + ["sh"] + cmd
        for s in (signal.SIGTERM, signal.SIGHUP):
            signal.signal(s, lambda n, f: sys.exit(128 + n))
        self.proc = subprocess.Popen(cmd, pass_fds=(w,) if scope else (), start_new_session=not scope)
        os.close(w)
        self.said = os.fdopen(r)
        where = self.said.readline().strip() if scope else ""
        if where.endswith(self.unit + ".scope"):
            self.group = "/sys/fs/cgroup" + where
        end = 'echo 1 > "$1/cgroup.kill"' if self.group else 'kill -KILL -- "-$1"'
        self.guard = subprocess.Popen(["sh", "-c", "read _; %s 2>/dev/null" % end, "sh",
                                       self.group or str(self.proc.pid)],
                                      stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                      stderr=subprocess.DEVNULL, start_new_session=True)
        return self.proc

    def _read(self):
        # the folder goes when the last process does, so the figures are kept as they are seen
        try:
            with open(self.group + "/memory.peak") as fh:
                self.peak = max(self.peak, int(fh.read()))
            self.hit |= _fields(self.group + "/memory.events").get("oom_kill", 0) > 0
        except (OSError, ValueError, TypeError):
            pass

    def pids(self):
        self._read()
        if self.group:
            try:
                with open(self.group + "/cgroup.procs") as fh:
                    return [int(x) for x in fh.read().split()]
            except OSError:
                return []
        out = []
        for d in os.listdir("/proc"):
            try:
                if d.isdigit() and os.getpgid(int(d)) == self.proc.pid:
                    out.append(int(d))
            except OSError:
                continue
        return out

    def commit_peak(self):
        """(the job's largest use in bytes, whether the kernel killed in it for the cap)."""
        self._read()
        last = self.said.readline().split() if self.group else []
        if len(last) == 2:
            self.peak, self.hit = max(self.peak, int(last[0])), self.hit or int(last[1]) > 0
        return self.peak, self.hit

    def close(self):
        """End what the command left running; the guard does it, as it does if memgate is killed."""
        self.guard.stdin.close()
        self.guard.wait()
