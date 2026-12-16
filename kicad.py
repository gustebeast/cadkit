"""Run a script under KiCad's own Python, whatever the system.

    python3.12 cadkit/kicad.py elec/fab.py optical_board
    python3.12 cadkit/kicad.py cadkit/pcbflow/quality.py elec/out/optical_board

The board scripts `import pcbnew`, which only KiCad's Python has (a python.exe inside KiCad on
Windows, the system's python3 on Linux); pcbflow/kicad_env.py finds it. With no script: says
which Python, kicad-cli and libraries were found, and whether they work."""
import os
import subprocess
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "pcbflow"))
import kicad_env as K  # noqa: E402


def check():
    py, cli = K.kicad_python(), K.kicad_cli()
    ok = True
    for what, cmd in (("python", [py, "-c", "import pcbnew, wx, numpy; print('pcbnew', pcbnew.GetBuildVersion())"]),
                      ("kicad-cli", [cli, "version"]),
                      ("CAD python", K.cad_python() + ["-c", "import cadquery, scipy, numba; print('cadquery', cadquery.__version__)"])):
        try:
            r = subprocess.run(cmd, capture_output=True, text=True)
            good, said = r.returncode == 0, ((r.stdout.strip() or r.stderr.strip()) or "?").splitlines()[-1]
        except OSError as e:
            good, said = False, str(e)
        ok &= good
        print("%-10s %s  %s\n           %s" % (what, "ok     " if good else "MISSING", cmd[0], said))
    fp = K.kicad_share("footprints")
    ok &= os.path.isdir(fp)
    print("footprints %s  %s" % ("ok     " if os.path.isdir(fp) else "MISSING", fp))
    return 0 if ok else 1


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(check())
    try:
        sys.exit(subprocess.call([K.kicad_python()] + sys.argv[1:]))
    except FileNotFoundError:
        sys.exit("KiCad's Python was not found at %s: install KiCad 10, or set KICAD_PYTHON" % K.kicad_python())
    except KeyboardInterrupt:
        sys.exit(130)
