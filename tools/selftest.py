"""Every self-test cadkit's modules carry, in one command.

    python3.12 -m cadkit.tools.selftest            all of them, side by side
    python3.12 -m cadkit.tools.selftest holes      only the ones whose name has `holes` in it
    python3.12 -m cadkit.tools.selftest --list

The modules grew their checks one at a time, each started its own way (`python -m cadkit.holes`,
`... print_corners --test`, `... print_queue --self-test`), so nobody ran them all after a change
to a shared helper. This is the list, and the way to run it. Each runs as its own process from the
folder cadkit lies in (the canonical copy or a project's vendored one, whichever this file is in);
a non-zero exit or a timeout is a failure. Exit code = how many failed.

Not here: the checks that need KiCad's Python (test_silk_bleed.py, pcbflow's) -- run those through
`python3.12 -m cadkit.kicad`.
"""
import concurrent.futures
import os
import pathlib
import subprocess
import sys
import time

# (module, its arguments). Add a module's self-test HERE when it gets one.
TESTS = [
    ("cadkit.bearings", []),
    ("cadkit.contact", []),
    ("cadkit.fasteners", []),
    ("cadkit.fitted_joint", []),
    ("cadkit.holes", []),
    ("cadkit.joinery", []),
    ("cadkit.orientation", []),
    ("cadkit.printing", []),
    ("cadkit.step_export", []),
    ("cadkit.supports", []),
    ("cadkit.threads", []),
    ("cadkit.print_corners", ["--test"]),
    ("cadkit.print_queue", ["--self-test"]),
    ("cadkit.slicer_check", ["--test"]),          # needs the slicer installed; slowest (~10 s)
]
TIMEOUT = 600.0


def _run(test, cwd):
    mod, args = test
    t0 = time.time()
    try:
        p = subprocess.run([sys.executable, "-m", mod] + args, cwd=cwd, capture_output=True, text=True,
                           timeout=TIMEOUT)
        rc, out = p.returncode, (p.stdout + p.stderr)
    except subprocess.TimeoutExpired as e:
        rc, out = -1, "timed out after %.0f s\n%s" % (TIMEOUT, (e.stdout or b"").decode(errors="replace"))
    return mod, rc, time.time() - t0, out


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--list" in argv:
        for mod, args in TESTS:
            print(" ".join(["python3.12", "-m", mod] + args))
        return 0
    want = [t for t in TESTS if not argv or any(a in t[0] for a in argv)]
    if not want:
        print("no self-test matches %s (see --list)" % " ".join(argv))
        return 1
    cwd = str(pathlib.Path(__file__).resolve().parent.parent.parent)
    bad = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(want), os.cpu_count() or 4)) as ex:
        for mod, rc, dt, out in ex.map(lambda t: _run(t, cwd), want):
            print("%-4s %-24s %5.1f s" % ("ok" if rc == 0 else "FAIL", mod, dt), flush=True)
            if rc:
                bad += 1
                tail = [ln for ln in out.splitlines() if ln.strip() and "ontconfig" not in ln][-12:]
                print("\n".join("       " + ln for ln in tail))
    print("selftest: %d of %d failed" % (bad, len(want)) if bad else "selftest: all %d pass" % len(want))
    return bad


if __name__ == "__main__":
    sys.exit(main())
