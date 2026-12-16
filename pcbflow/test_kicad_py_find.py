"""kicad_env.kicad_python, place_refine.KICAD_PY (and so place_flow's KiCad steps and place_cells' pour gate) finds KiCad's
python by glob, not a hard-coded 10.0 path (lead 2026-11-28).  python3.12 test_kicad_py_find.py

1. KiCad 9.0, 10.0 and 11.0 under a Program Files root -> 11.0 (numeric order: 11.0 > 9.0).
2. $KICAD_PYTHON set -> that, whatever is installed.
3. Nothing installed -> the 10.0 path (place_flow then reports the missing interpreter itself).
4. place_cells uses place_refine's KICAD_PY, not a copy of its own.
5. No Windows root and no $KICAD_PYTHON off Windows: an existing Python, never a C:/ path.
(The root is passed in: Windows resets ProgramFiles for every new process, so a child's
environment cannot fake it.)
Exit 0 = PASS.
"""
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.environ.pop("KICAD_PYTHON", None)
import place_cells as pc  # noqa: E402
import place_refine as pr  # noqa: E402
import kicad_env as ke  # noqa: E402

bad = []
pf = tempfile.mkdtemp(prefix="kicad_pf_")
for v in ("9.0", "10.0", "11.0"):
    os.makedirs(os.path.join(pf, "KiCad", v, "bin"))
    open(os.path.join(pf, "KiCad", v, "bin", "python.exe"), "w").close()
g = ke.kicad_python(pf)
print("1:", g)
if g != os.path.join(pf, "KiCad", "11.0", "bin", "python.exe"):
    bad.append("1: picked %r, wants 11.0" % g)
os.environ["KICAD_PYTHON"] = "C:/k/python.exe"
g = ke.kicad_python(pf)
print("2:", g)
if g != "C:/k/python.exe":
    bad.append("2: $KICAD_PYTHON ignored: %r" % g)
os.environ.pop("KICAD_PYTHON")
empty = tempfile.mkdtemp(prefix="kicad_none_")
g = ke.kicad_python(empty)
print("3:", g)
if g != os.path.join(empty, "KiCad", "10.0", "bin", "python.exe"):
    bad.append("3: no KiCad -> %r" % g)
print("4:", pc.KICAD_PY is pr.KICAD_PY)
if pc.KICAD_PY is not pr.KICAD_PY:
    bad.append("4: place_cells keeps its own KICAD_PY")
g = ke.kicad_python()
print("5:", g)
if os.name != "nt" and ("Program Files" in g or not (os.path.isfile(g) or shutil.which(g))):
    bad.append("5: off Windows -> %r" % g)
shutil.rmtree(pf, ignore_errors=True)
shutil.rmtree(empty, ignore_errors=True)
print("\n".join(bad) if bad else "PASS")
sys.exit(1 if bad else 0)
