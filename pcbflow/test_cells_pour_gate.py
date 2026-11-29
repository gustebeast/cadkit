"""place_cells: a turn that FAILs a power path its parent does not is not eligible (brain_board
fold17_s1 / fold19_off_s1, 2026-11-28: R70's Kelvin cell kept at 270 on route score, PA_VCC
0.66 / 0.21 mm of 1.00 after the route).

    py -3.12 test_cells_pour_gate.py [CELLS_DIR]

1. _pour_eligible: a turn failing only what the parent fails is kept; one with a new FAIL is
   dropped with a POUR line and an "ineligible": "pour" record; one the gate cannot judge is
   dropped; with no parent verdict every turn is kept and the log says the gate did not run.
2. _pour_fails reads a verdict JSON stamped with the board's hash (FAIL paths only) and does not
   trust one stamped with another board's hash.
3. cells() asks _pour_eligible before its full-route confirm.
4. (with CELLS_DIR, e.g. a fold19_off_s1/cells copy holding parent/ and R70_270/, run under the
   project's PYTHONPATH / PCBFLOW_* env) the real gate: R70_270 FAILs PA_VCC R70.2>Q4.5 and the
   parent does not.
Exit 0 = PASS.
"""
import hashlib
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import place_cells as pc  # noqa: E402

sys.stdout.reconfigure(encoding="utf-8")
bad = []
# 1.
log, rec = [], []
good = [("R70_90", {}, {}), ("R70_180", {}, {}), ("R70_270", {}, {})]
fails = {"R70_90": {"X": (0.2, 1.0)}, "R70_180": None,
         "R70_270": {"X": (0.2, 1.0), "PA_VCC R70.2>Q4.5": (0.34, 1.0)}}
kept = pc._pour_eligible("R70", good, {"X": (0.2, 1.0)}, fails.get, rec, log.append)
print("1:", [t for t, _, _ in kept], log)
if [t for t, _, _ in kept] != ["R70_90"]:
    bad.append("1: kept %r, wants only R70_90" % [t for t, _, _ in kept])
if not any(l.startswith("place_cells: POUR: R70_270 FAILs PA_VCC R70.2>Q4.5 0.34 of 1.00") for l in log):
    bad.append("1: no POUR line for R70_270: %r" % log)
if {"cell": "R70", "cand": "R70_270", "ineligible": "pour", "fails": ["PA_VCC R70.2>Q4.5"]} not in rec:
    bad.append("1: no ineligible record for R70_270: %r" % rec)
if not any("DID NOT RUN on R70_180" in l for l in log):
    bad.append("1: the unjudged turn is not reported")
log = []
kept = pc._pour_eligible("R70", good, None, fails.get, [], log.append)
if len(kept) != 3 or not any("DID NOT RUN on the parent" in l for l in log):
    bad.append("1: with no parent verdict: kept %d, log %r" % (len(kept), log))
# 2.
tmp = tempfile.mkdtemp(prefix="cells_pour_")
stem = os.path.join(tmp, "b")
open(stem + ".kicad_pcb", "w").write("(kicad_pcb)\n")
h = hashlib.sha1(open(stem + ".kicad_pcb", "rb").read()).hexdigest()
jp = stem + pc.POUR_REPORT[:-4] + ".json"
paths = [{"name": "A", "verdict": "FAIL", "width": 0.3, "need": 1.0}, {"name": "B", "verdict": "PASS", "width": 2, "need": 1}]
json.dump({"board_sha1": h, "paths": paths}, open(jp, "w"))
got = pc._pour_fails(stem)
print("2:", got)
if got != {"A": (0.3, 1.0)}:
    bad.append("2: cached verdict read as %r" % got)
json.dump({"board_sha1": "0" * 40, "paths": paths}, open(jp, "w"))
pc.KICAD_PY = sys.executable          # no pcbnew here: the re-run cannot write a verdict
got = pc._pour_fails(stem)
print("2: stale hash ->", got)
if got == {"A": (0.3, 1.0)}:
    bad.append("2: a verdict for another board was trusted")
shutil.rmtree(tmp, ignore_errors=True)
# 3.
src = open(os.path.join(HERE, "place_cells.py"), encoding="utf-8").read()
body = src[src.index("def cells("):]
if not ("_pour_eligible(" in body and body.index("_pour_eligible(") < body.index("# 4. confirm by a full route")):
    bad.append("3: cells() does not judge pours before the full-route confirm")
# 4.
if len(sys.argv) > 1:
    pc.KICAD_PY = os.environ.get("KICAD_PYTHON", "C:/Program Files/KiCad/10.0/bin/python.exe")
    d = sys.argv[1]
    p0 = pc._pour_fails(os.path.join(d, "parent", "output_board"))
    p1 = pc._pour_fails(os.path.join(d, "R70_270", "output_board"))
    print("4: parent FAILs", p0, "\n   R70_270 FAILs", p1)
    if p0 is None or p1 is None or "PA_VCC R70.2>Q4.5" not in set(p1) - set(p0):
        bad.append("4: the real gate does not single out R70_270's PA_VCC")
else:
    print("4: SKIP (no CELLS_DIR)")
print("\n".join(bad) if bad else "PASS")
sys.exit(1 if bad else 0)
