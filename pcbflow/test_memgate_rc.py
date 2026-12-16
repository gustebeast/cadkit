"""memgate logs the job's own exit status, and a nonzero one reads FAIL (brain_board fold19_off_s2 /
fold17_s1, 2026-11-28: exit 1 and exit 124 both logged "done rc 0").  python3.12 test_memgate_rc.py

1. A job that exits 1 -> memgate exits 1, prints "FAIL rc 1", and peaks.json records rc 1
   (so need_for, which learns only from rc 0 runs, never learns from it).
2. A job that exits 0 -> "done rc 0".
3. A bash job whose LAST command succeeds after a failing one it must report (`false; rc=$?;
   echo; exit $rc`) -> rc 1: the wrapper pattern routes must use (a trailing `| tail` / grep
   would exit 0 and hide it).
Exit 0 = PASS.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
bad = []
state = tempfile.mkdtemp(prefix="memgate_rc_")
env = dict(os.environ, MEMGATE_STATE=state)


def gate(name, *cmd):
    r = subprocess.run([sys.executable, os.path.join(HERE, "memgate.py"), "--name", name, "--need", "0.01",
                        "--margin", "0", "--"] + list(cmd), env=env, capture_output=True, text=True)
    line = [l for l in r.stdout.splitlines() if l.startswith("memgate: %s " % name) and " rc " in l]
    return r.returncode, (line[-1] if line else r.stdout + r.stderr)


rc, line = gate("rc_one", sys.executable, "-c", "import sys; sys.exit(1)")
print("1:", rc, line)
if rc != 1 or "FAIL rc 1" not in line:
    bad.append("1: an exit-1 job: memgate rc %s, %r" % (rc, line))
recs = json.load(open(os.path.join(state, "peaks.json")))
if [r["rc"] for r in recs if r["name"] == "rc_one"] != [1]:
    bad.append("1: peaks.json does not record rc 1: %r" % recs)
rc, line = gate("rc_zero", sys.executable, "-c", "pass")
print("2:", rc, line)
if rc != 0 or "done rc 0" not in line:
    bad.append("2: an exit-0 job: memgate rc %s, %r" % (rc, line))
rc, line = gate("rc_wrap", "bash", "-c", "false; rc=$?; echo exit $rc; echo tail-ok | tail -1; exit $rc")
print("3:", rc, line)
if rc != 1 or "FAIL rc 1" not in line:
    bad.append("3: a wrapper that keeps its job's status: memgate rc %s, %r" % (rc, line))
shutil.rmtree(state, ignore_errors=True)
print("\n".join(bad) if bad else "PASS")
sys.exit(1 if bad else 0)
