"""lay: a plan is checked against the board, applied as stated, and a net's copper copies across.

    "C:/Program Files/KiCad/10.0/bin/python.exe" test_lay.py

No board file to start from: a synthetic board, net A's track along y 0 from x 0 to 10 on F.Cu,
a net-B via at (5, 1.5), a net-B pad box at x 7..8, y 0.9..1.5 on the front.
1. check: a net-C run along y 1 crosses nothing but passes the via and the pad too close -- two
   conflicts, nearest first; the same run on B.Cu meets only the via.
2. check: taking the via up (kill) and moving the run to y 0.5 leaves the pad alone and A's track
   at 0.3 mm -- clean; at y 0.3 the track is the conflict.
3. check: two planned vias 0.4 mm apart are reported; a planned via on the pad is reported.
4. apply on a real board file: the kill removes exactly the via, the run and a via are laid on
   their nets, and runs_of reads the new run back as one polyline.
5. copy: net A's copper replaces another board's, other nets untouched.
6. place with --notes: the seat lands in the notes in the sheet frame (origin 100, 100, y up).
Exit 0 = PASS.
"""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pcbnew  # noqa: E402
import lay as L  # noqa: E402

F = pcbnew.FromMM
BAD = []


def want(ok, what):
    print(("ok   " if ok else "FAIL ") + what)
    if not ok:
        BAD.append(what)


BOARD = {"fps": [["R1", [["1", "B", [7.0, 0.9, 8.0, 1.5], "F"]]]],
         "segs": [[0.0, 0.0, 10.0, 0.0, 0.2, "F.Cu", "A"]],
         "vias": [[5.0, 1.5, 0.6, "B"]]}

# 1
c, _ = L.check(BOARD, {"runs": [["F.Cu", [[0, 1], [10, 1]], "C"]]})
want(len(c) == 2 and "pad R1.1" in c[0][1] and "via B" in c[1][1], "1 run past a via and a pad: both reported, nearest first")
c, _ = L.check(BOARD, {"runs": [["B.Cu", [[0, 1], [10, 1]], "C"]]})
want(len(c) == 1 and "via B" in c[0][1], "1 the same run on the back meets only the via")
# 2
kill = [["B", "via", [4.9, 1.4, 5.1, 1.6]]]
c, s = L.check(BOARD, {"runs": [["F.Cu", [[0, 0.5], [10, 0.5]], "C"]], "kill": kill})
want(not c and s[0].startswith("copper taken up: 0 track(s), 1 via(s)"), "2 via taken up, run at 0.3 mm from A: clean")
c, _ = L.check(BOARD, {"runs": [["F.Cu", [[0, 0.3], [10, 0.3]], "C"]], "kill": kill})
want(len(c) == 1 and "track A" in c[0][1], "2 run at 0.1 mm from A: the track is the conflict")
# 3
c, _ = L.check(BOARD, {"vias": [[2, 3, "C"], [2.4, 3, "C"]]})
want(len(c) == 1 and "planned via" in c[0][1], "3 two planned vias 0.4 mm apart")
c, _ = L.check(BOARD, {"vias": [[7.5, 1.2, "C"]]})
want(any("pad R1.1" in t for _g, t in c), "3 a planned via on another net's pad")


def board_file(path, with_b=True):
    b = pcbnew.BOARD()
    nets = {n: pcbnew.NETINFO_ITEM(b, n) for n in ("A", "B", "C")}
    for n in nets.values():
        b.Add(n)
    t = pcbnew.PCB_TRACK(b)
    t.SetStart(pcbnew.VECTOR2I(F(0), F(0)))
    t.SetEnd(pcbnew.VECTOR2I(F(10), F(0)))
    t.SetWidth(F(0.2))
    t.SetLayer(pcbnew.F_Cu)
    t.SetNet(nets["A"])
    b.Add(t)
    if with_b:
        v = pcbnew.PCB_VIA(b)
        v.SetPosition(pcbnew.VECTOR2I(F(5), F(1.5)))
        v.SetWidth(pcbnew.F_Cu, F(0.6))
        v.SetDrill(F(0.3))
        v.SetLayerPair(pcbnew.F_Cu, pcbnew.B_Cu)
        v.SetNet(nets["B"])
        b.Add(v)
    fp = pcbnew.FOOTPRINT(b)
    fp.SetReference("R1")
    fp.SetPosition(pcbnew.VECTOR2I(F(20), F(20)))
    b.Add(fp)
    for i, n in enumerate(("A", "B", "C")):         # a net with no pad is dropped when the board is saved
        pd = pcbnew.PAD(fp)
        pd.SetNumber(str(i + 1))
        pd.SetAttribute(pcbnew.PAD_ATTRIB_SMD)
        pd.SetLayerSet(pcbnew.PAD.SMDMask())
        pd.SetSize(pcbnew.F_Cu, pcbnew.VECTOR2I(F(0.5), F(0.5)))
        pd.SetPosition(pcbnew.VECTOR2I(F(20 + i), F(20)))
        pd.SetNet(nets[n])
        fp.Add(pd)
    pcbnew.SaveBoard(path, b)


tmp = tempfile.mkdtemp(prefix="test_lay_")
one, two = os.path.join(tmp, "one.kicad_pcb"), os.path.join(tmp, "two.kicad_pcb")
board_file(one)
# 4
plan = {"runs": [["F.Cu", [[0, 1], [4, 1], [6, 3]], "C", 0.3]], "vias": [[6, 3, "C"]], "kill": kill}
c, _ = L.check(L.read(one), plan)
got = L.apply(one, plan)
d = L.read(one)
runs = L.runs_of(d, "C")
want(not c and got == (1, 2, 1), "4 apply: 1 taken up, 2 tracks and 1 via laid (%s)" % (got,))
want(not [v for v in d["vias"] if v[3] == "B"] and [v[:2] for v in d["vias"] if v[3] == "C"] == [[6.0, 3.0]], "4 the via is C's, B's is gone")
want(len(runs) == 1 and runs[0][0] == "F.Cu" and len(runs[0][2]) == 3 and abs(d["segs"][-1][4] - 0.3) < 1e-6, "4 the run reads back as one 0.3 mm polyline")
# 5
board_file(two, with_b=True)
pcbnew_b = pcbnew.LoadBoard(two)
for t in list(pcbnew_b.GetTracks()):
    if t.GetNetname() == "A":
        t.SetEnd(pcbnew.VECTOR2I(F(3), F(0)))
pcbnew.SaveBoard(two, pcbnew_b)
got = L.copy_nets(one, two, {"A"})
d2 = L.read(two)
want(got == (1, 1) and [s[2] for s in d2["segs"] if s[6] == "A"] == [10.0] and len([v for v in d2["vias"] if v[3] == "B"]) == 1,
     "5 copy: A's track restored, B's via untouched")
# 6
notes = os.path.join(tmp, "one.board.json")
with open(notes, "w", encoding="utf-8") as f:
    json.dump({"placements": {}}, f)
seat = L.place(one, {"R1": (130.0, 60.0, 90.0)}, notes)["R1"]
with open(notes, encoding="utf-8") as f:
    kept = json.load(f)["placements"]["R1"]
want(seat == [30.0, 40.0, 90.0] and kept == seat, "6 place: seat %s written to the notes" % (seat,))

print("PASS" if not BAD else "FAIL: %d" % len(BAD))
sys.stdout.flush()
os._exit(1 if BAD else 0)
