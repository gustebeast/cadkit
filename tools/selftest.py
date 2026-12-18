"""Every self-test cadkit carries, in one command.

    python3.12 -m cadkit.tools.selftest            all of them, side by side
    python3.12 -m cadkit.tools.selftest holes      only the ones whose name has `holes` in it
    python3.12 -m cadkit.tools.selftest pcbflow    only the board flow's
    python3.12 -m cadkit.tools.selftest --list

The modules grew their checks one at a time, each started its own way (`python -m cadkit.holes`,
`... print_corners --test`, `... print_queue --self-test`), so nobody ran them all after a change
to a shared helper. This is the list, and the way to run it. Each runs as its own process from the
folder cadkit lies in (the canonical copy or a project's vendored one, whichever this file is in);
a non-zero exit or a timeout is a failure. Exit code = how many failed.

THE BOARD FLOW'S (pcbflow/test_*.py and test_silk_bleed.py) are found by name, not listed: a new
one is run from the day it is written. Each is tried under KiCad's Python first (most `import
pcbnew`), and under the project's Python when it asks for a module KiCad's has not got: the
placer's and the router's own tests need scipy and numba, which only the project's Python has on
Linux. Run on 2026-12-17 after the move to Linux, with no such command: 38 of 91 did not pass,
25 for that reason and 12 because they crashed where they should have said SKIP.
A test that works on a real board says SKIP when run without one (pcbflow/_testargs.py); those
are counted and named at the end, since a SKIP has checked nothing.
"""
import concurrent.futures
import glob
import os
import pathlib
import subprocess
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent.parent          # cadkit itself
sys.path.insert(0, str(HERE / "pcbflow"))
import kicad_env as K  # noqa: E402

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
    ("cadkit.tools.check_kept_keys", []),         # the cache key moves when what a part reads is edited
    ("cadkit.slicer_check", ["--test"]),          # needs the slicer installed; slowest (~10 s)
]
TIMEOUT = 600.0


def board_tests():
    """The board flow's test files, as paths."""
    return sorted(glob.glob(str(HERE / "pcbflow" / "test_*.py"))) + [str(HERE / "test_silk_bleed.py")]


def _name(test):
    return test[0] if isinstance(test, tuple) else "pcbflow." + pathlib.Path(test).stem


def _call(cmd, cwd):
    try:
        p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=TIMEOUT)
        return p.returncode, p.stdout + p.stderr
    except subprocess.TimeoutExpired as e:
        return -1, "timed out after %.0f s\n%s" % (TIMEOUT, (e.stdout or b"").decode(errors="replace"))
    except OSError as e:
        return -1, "%s: %s" % (cmd[0], e)


def _run(test, cwd):
    t0 = time.time()
    if isinstance(test, tuple):
        mod, args = test
        rc, out = _call([sys.executable, "-m", mod] + args, cwd)
    else:
        # KiCad's Python, then the project's when a module is missing there (see the top)
        for py in ([K.kicad_python()], K.cad_python()):
            rc, out = _call(py + [test], os.path.dirname(test))
            if rc == 0 or "ModuleNotFoundError" not in out:
                break
    skip = rc == 0 and any(ln.startswith("SKIP") for ln in out.splitlines())
    return _name(test), rc, skip, time.time() - t0, out


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    every = TESTS + board_tests()
    if "--list" in argv:
        for t in every:
            print(" ".join(["python3.12", "-m", t[0]] + t[1]) if isinstance(t, tuple)
                  else "python3.12 cadkit/kicad.py cadkit/" + os.path.relpath(t, HERE).replace(os.sep, "/"))
        return 0
    want = [t for t in every if not argv or any(a in _name(t) for a in argv)]
    if not want:
        print("no self-test matches %s (see --list)" % " ".join(argv))
        return 1
    cwd = str(HERE.parent)
    bad, skipped = 0, []
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(want), os.cpu_count() or 4)) as ex:
        for name, rc, skip, dt, out in ex.map(lambda t: _run(t, cwd), want):
            print("%-4s %-40s %5.1f s" % ("FAIL" if rc else "skip" if skip else "ok", name, dt), flush=True)
            if skip:
                skipped.append(name)
            if rc:
                bad += 1
                tail = [ln for ln in out.splitlines() if ln.strip() and "ontconfig" not in ln][-12:]
                print("\n".join("       " + ln for ln in tail))
    if skipped:
        print("%d skipped, each wants a real board and was given none: %s"
              % (len(skipped), ", ".join(n.replace("pcbflow.test_", "") for n in skipped)))
    print("selftest: %d of %d failed" % (bad, len(want)) if bad else
          "selftest: all %d pass" % (len(want) - len(skipped)) if not skipped else
          "selftest: %d pass, %d skipped, none failed" % (len(want) - len(skipped), len(skipped)))
    return bad


if __name__ == "__main__":
    sys.exit(main())
