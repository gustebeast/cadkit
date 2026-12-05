"""power_vias: a via laid beside the first is joined to it by copper as wide as the path.
KiCad python:   test_power_vias_join.py

A 1.5 mm +24V track on F.Cu ends on a via and leaves on B.Cu at a right angle. The second via
can only sit in the corner both tracks share, so its centre is 0.2 mm inside each track's edge:
the gate would not count it (connector_board cb21, 2026-12-04). Wanted: a second via, joined to
the first on BOTH layers by a 1.5 mm track; with another net's track close by on F.Cu the join
there is narrower but never under the via's ring, and it clears that track; a pair that lies
along one wide track needs no join; the saved board has the join and no new unconnected item."""
import json
import os
import tempfile
import wx
wx.DisableAsserts()
import pcbnew
import power_vias as PV

F = pcbnew.FromMM
MM = pcbnew.ToMM


def make(other_y=None, straight=False):
    d = tempfile.mkdtemp(prefix="pvj_")
    stem = os.path.join(d, "t")
    b = pcbnew.BOARD()
    b.SetCopperLayerCount(2)
    nets = {}
    for n in ("+24V", "OTHER"):
        ni = pcbnew.NETINFO_ITEM(b, n)
        b.Add(ni)
        nets[n] = ni
    for (x0, y0, x1, y1) in ((20, 30, 80, 30), (80, 30, 80, 80), (80, 80, 20, 80), (20, 80, 20, 30)):
        s = pcbnew.PCB_SHAPE(b)
        s.SetShape(pcbnew.SHAPE_T_SEGMENT)
        s.SetStart(pcbnew.VECTOR2I(F(x0), F(y0)))
        s.SetEnd(pcbnew.VECTOR2I(F(x1), F(y1)))
        s.SetLayer(pcbnew.Edge_Cuts)
        s.SetWidth(F(0.1))
        b.Add(s)

    def trk(net, x0, y0, x1, y1, layer, w):
        t = pcbnew.PCB_TRACK(b)
        t.SetStart(pcbnew.VECTOR2I(F(x0), F(y0)))
        t.SetEnd(pcbnew.VECTOR2I(F(x1), F(y1)))
        t.SetWidth(F(w))
        t.SetLayer(layer)
        t.SetNet(nets[net])
        b.Add(t)
    trk("+24V", 40, 50, 50, 50, pcbnew.F_Cu, 1.5)
    if straight:
        trk("+24V", 45, 50, 60, 50, pcbnew.B_Cu, 1.5)       # both layers run on through the via
        trk("+24V", 50, 50, 60, 50, pcbnew.F_Cu, 1.5)
    else:
        trk("+24V", 50, 50, 50, 60, pcbnew.B_Cu, 1.5)
    if other_y is not None:
        trk("OTHER", 40, other_y, 60, other_y, pcbnew.F_Cu, 0.2)
    v = pcbnew.PCB_VIA(b)
    v.SetPosition(pcbnew.VECTOR2I(F(50), F(50)))
    v.SetDrill(F(0.3))
    v.SetWidth(pcbnew.F_Cu, F(0.6))
    v.SetLayerPair(pcbnew.F_Cu, pcbnew.B_Cu)
    v.SetNet(nets["+24V"])
    b.Add(v)
    pcbnew.SaveBoard(stem + ".kicad_pcb", b)
    json.dump({"net_widths": {"+24V": 1.5}}, open(stem + ".board.json", "w"))
    json.dump({"board": {"design_settings": {"rules": {"min_clearance": 0.15, "min_hole_to_hole": 0.25,
               "min_hole_clearance": 0.25, "min_copper_edge_clearance": 0.3}}},
               "net_settings": {"classes": [{"name": "Default", "clearance": 0.15}]}}, open(stem + ".kicad_pro", "w"))
    return stem


bad = 0


def check(ok, text):
    global bad
    print("ok " if ok else "BAD", text)
    bad += not ok


# 1. the corner: joined on both layers at the path's width
stem = make()
board = pcbnew.LoadBoard(stem + ".kicad_pcb")
rows = PV.plan(stem, board)
check(len(rows) == 1 and len(rows[0][7]) >= 1, "a second via is planned at the corner (%d row, %d via)"
      % (len(rows), len(rows[0][7]) if rows else 0))
joins = rows[0][9] if rows else []
g = rows[0][7][0]
mine = [j for j in joins if j[6] == g]
check({j[0] for j in mine} == {pcbnew.F_Cu, pcbnew.B_Cu}, "the first new via is joined on both layers %s" % [board.GetLayerName(j[0]) for j in mine])
check(all(abs(j[5] - 1.5) < 1e-6 for j in mine), "each join is the path's 1.5 mm wide %s" % [j[5] for j in mine])

# 2. another net 0.9 mm off the via row on F.Cu: the F.Cu join narrows and still clears it
stem = make(other_y=50.9)
board = pcbnew.LoadBoard(stem + ".kicad_pcb")
rows = PV.plan(stem, board)
ok_all = bool(rows)
detail = []
for row in rows:
    for (L, ax, ay, bx, by, w, g) in row[9]:
        if L != pcbnew.F_Cu:
            continue
        gap = min(abs(50.9 - ay), abs(50.9 - by)) - w / 2.0 - 0.1
        detail.append((round(w, 2), round(gap, 3)))
        ok_all &= 0.6 - 1e-6 <= w < 1.5 and gap >= 0.15 - 1e-6
check(ok_all, "beside another net's track the F.Cu join is ring-wide or more and clears it (width, gap) %s" % detail)

# 3. a pair along one wide track on both layers: no join needed
stem = make(straight=True)
board = pcbnew.LoadBoard(stem + ".kicad_pcb")
rows = PV.plan(stem, board)
along = [j for row in rows for j in row[9] if abs(j[2] - j[4]) < 1e-6 and abs(j[4] - 50.0) < 1e-6]
check(rows and rows[0][7] and not along, "a second via on the track's centre line gets no join (%d via, %d join)"
      % (len(rows[0][7]) if rows else 0, len(along)))

# 4. the whole step on the corner board: vias and joins are in the saved file
stem = make()
n = PV.main(stem)
board = pcbnew.LoadBoard(stem + ".kicad_pcb")
vias = [t for t in board.GetTracks() if t.GetClass() == "PCB_VIA"]
wide = [t for t in board.GetTracks() if t.GetClass() == "PCB_TRACK" and MM(t.GetLength()) < 1.5 and abs(MM(t.GetWidth()) - 1.5) < 1e-3]
check(n >= 1 and len(vias) == 1 + n, "main() laid %d via(s); the board has %d" % (n, len(vias)))
check(len(wide) >= 2, "the saved board carries the short 1.5 mm joins (%d)" % len(wide))
# 5. run again on that board: nothing more to lay (the joins are found, not doubled)
n_tracks = len(list(board.GetTracks()))
n2 = PV.main(stem)
board = pcbnew.LoadBoard(stem + ".kicad_pcb")
check(n2 == 0 and len(list(board.GetTracks())) == n_tracks, "a second run adds nothing (%d via, %d -> %d items)"
      % (n2, n_tracks, len(list(board.GetTracks()))))

# 6. a pair that was already there with no join (a kept route): the join is laid, no via
stem = make()
board = pcbnew.LoadBoard(stem + ".kicad_pcb")
for g in PV.plan(stem, board)[0][7]:
    v0 = [t for t in board.GetTracks() if t.GetClass() == "PCB_VIA"][0]
    nv = v0.Duplicate()
    nv.SetPosition(pcbnew.VECTOR2I(F(g[0]), F(g[1])))
    board.Add(nv)
pcbnew.SaveBoard(stem + ".kicad_pcb", board)
n3 = PV.main(stem)
board = pcbnew.LoadBoard(stem + ".kicad_pcb")
wide = [t for t in board.GetTracks() if t.GetClass() == "PCB_TRACK" and MM(t.GetLength()) < 1.5 and abs(MM(t.GetWidth()) - 1.5) < 1e-3]
vias = [t for t in board.GetTracks() if t.GetClass() == "PCB_VIA"]
check(n3 == 0 and len(vias) == 3 and len(wide) >= 2, "vias already there are joined, none added (%d added, %d vias, %d joins)"
      % (n3, len(vias), len(wide)))
raise SystemExit(bad)
