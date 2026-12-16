"""place_cells._write re-draws the pours at the candidate's pins (brain_board fold21_s2, 2026-11-29).

    python3.12 test_cells_repour.py

No board. Q1 and R1 on F.Cu; A pours Q1.1-R1.1, B pours Q1.2-R1.2 -- R1 turned 180 swaps its pads.
1. The parent (R1 at 0) written: its pours are place_flow._pours' own at the parent's pins.
2. R1_180 written from the parent's notes: A's and B's polygons are re-drawn at the turned pins
   (they differ from the parent's and equal _pours' at R1 180) -- fold21_s2 scored and pour-gated
   R70_180 with R70-at-0 pours, kept it, and layout refused the flow's board 3 h later.
3. The parent's notes are not changed by writing a candidate; a stale band escape stub (drawn at
   the parent's pins) is dropped, a plain declared track is kept.
Exit 0 = PASS. Writes under a temp dir only.
"""
import copy
import json
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import place_cells as C  # noqa: E402
import place_flow as F  # noqa: E402


def two(net1, net2, dx):
    return {"pads": [{"num": "1", "net": net1, "xy": [-dx, 0.0], "size": [0.8, 0.8], "rot": 0.0, "tht": False},
                     {"num": "2", "net": net2, "xy": [dx, 0.0], "size": [0.8, 0.8], "rot": 0.0, "tht": False}],
            "crtyd": [[dx + 0.6, 0.6], [dx + 0.6, -0.6], [-dx - 0.6, -0.6], [-dx - 0.6, 0.6]],
            "fab": [-dx, dx, -0.4, 0.4]}


PARTS = {"Q1": two("A", "B", 1.0), "R1": two("A", "B", 1.0)}
RULES = [{"kind": "pour", "net": "A", "layer": "F.Cu", "along": ["Q1.1", "R1.1"], "width_mm": 0.6},
         {"kind": "pour", "net": "B", "layer": "F.Cu", "along": ["Q1.2", "R1.2"], "width_mm": 0.6}]
PL0 = {"Q1": [0.0, 0.0, 0.0], "R1": [0.0, 6.0, 0.0]}
PL1 = dict(PL0, R1=[0.0, 6.0, 180.0])
NOTES = {"outline_mm": [30.0, 30.0], "zones": [], "placements": PL0,
         "tracks": [["C", "F.Cu", 0.2, [[5.0, 5.0], [8.0, 5.0]]], ["A", "F.Cu", 0.3, [[-1.0, 0.0], [-1.0, 1.0]]]],
         "band_escapes": [{"key": "A:R1.1", "pts": [[-1.0, 0.0], [-1.0, 1.0]]}]}
bad = []


def polys(n):
    return {z["net"]: z["poly"] for z in n["zones"] if isinstance(z, dict) and "poly" in z}


def drawn(pl):
    n = copy.deepcopy(dict(NOTES, placements=pl))
    n.pop("band_escapes")
    n["tracks"] = n["tracks"][:1]
    F._pours(n, PARTS, pl, RULES, [])
    return polys(n)


tmp = tempfile.mkdtemp(prefix="cells_repour_")
try:
    stem = os.path.join(tmp, "b")
    open(stem + ".net", "w").write("(export)")
    src = copy.deepcopy(NOTES)
    F._pours(src, PARTS, PL0, RULES, [])        # the parent's notes as place_flow hands them over
    src0 = copy.deepcopy(src)
    # 1.
    p = json.load(open(C._write(os.path.join(tmp, "parent"), src, stem, PL0, PARTS, RULES) + ".board.json"))
    if polys(p) != drawn(PL0):
        bad.append("1: the parent's pours are not _pours' own")
    # 2.
    c = json.load(open(C._write(os.path.join(tmp, "R1_180"), src, stem, PL1, PARTS, RULES) + ".board.json"))
    print("A parent", polys(p)["A"][:2], "turned", polys(c)["A"][:2])
    if polys(c) == polys(p):
        bad.append("2: R1_180 carries the parent's pours")
    elif polys(c) != drawn(PL1):
        bad.append("2: R1_180's pours are not _pours' at R1 180")
    if len(c["zones"]) != 2:
        bad.append("2: %d zones, wants 2 (a pour stacked, not replaced)" % len(c["zones"]))
    # 3.
    if src != src0:
        bad.append("3: writing a candidate changed the parent's notes")
    if [t[0] for t in c["tracks"]] != ["C"]:
        bad.append("3: tracks %r, wants the declared C track only (the stale escape dropped)" % c["tracks"])
finally:
    shutil.rmtree(tmp, ignore_errors=True)
print("\n".join(bad) if bad else "PASS")
sys.exit(1 if bad else 0)
