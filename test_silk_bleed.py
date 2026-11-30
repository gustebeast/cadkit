"""kicad_silk: the last run's ink-bleed rims all leave the board, grouped or not; a logo stays.

    "C:/Program Files/KiCad/10.0/bin/python.exe" test_silk_bleed.py

A synthetic board file: four rims (a 2 mm square ring 0.015 mm wide, as add_bleed lays round
a glyph), two in a bleed group and two loose -- what a run used to leave behind -- plus a
filled 2 mm square (a logo) and a stroked silk polygon, neither of them a rim.
1. _is_rim: the four rims and nothing else.
2. old_bleed names all four by uuid, the loose ones too.
3. a new group of two rims is laid, then drop_bleed: the four old rims and the old group are
   gone, the new two and their group stand, the logo and the stroked polygon are untouched.
4. the board saves and loads with the same counts (no rim written twice).
Exit 0 = PASS.
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pcbnew  # noqa: E402
import kicad_silk as ks  # noqa: E402

F = pcbnew.FromMM
BAD = []


def want(ok, what):
    print(("ok   " if ok else "FAIL ") + what)
    if not ok:
        BAD.append(what)


def square(x, y, side):
    ps = pcbnew.SHAPE_POLY_SET()
    ps.NewOutline()
    for dx, dy in ((0, 0), (side, 0), (side, side), (0, side)):
        ps.Append(F(x + dx), F(y + dy))
    return ps


def shape(board, ps, width=0, filled=True):
    sh = pcbnew.PCB_SHAPE(board, pcbnew.SHAPE_T_POLY)
    sh.SetPolyShape(ps)
    sh.SetFilled(filled)
    sh.SetWidth(F(width))
    sh.SetLayer(pcbnew.F_SilkS)
    board.Add(sh)
    return sh


def rim(board, x, y):
    ring = square(x, y, 2.0)
    ring.BooleanSubtract(square(x + 0.015, y + 0.015, 1.97))
    ring.Fracture()
    return shape(board, ring)


def group(board, items):
    g = pcbnew.PCB_GROUP(board)
    g.SetName("%s %.3f" % (ks.BLEED_GROUP, 0.015))
    for it in items:
        g.AddItem(it)
    board.Add(g)
    return g


def polys(board):
    return [d for d in board.GetDrawings()
            if d.GetClass() == "PCB_SHAPE" and d.GetShape() == pcbnew.SHAPE_T_POLY]


def bleed_groups(board):
    return [g for g in board.Groups() if g.GetName().split(" ")[0] == ks.BLEED_GROUP]


tmp = tempfile.mkdtemp(prefix="test_silk_bleed_")
path = os.path.join(tmp, "b.kicad_pcb")
b = pcbnew.BOARD()
group(b, [rim(b, 0, 0), rim(b, 5, 0)])
rim(b, 10, 0)
rim(b, 15, 0)
shape(b, square(0, 5, 2.0))                         # a logo: filled, not a ring
shape(b, square(5, 5, 2.0), width=0.15, filled=False)
pcbnew.SaveBoard(path, b)

b = pcbnew.LoadBoard(path)
# 1
want(sum(1 for d in polys(b) if ks._is_rim(d)) == 4 and len(polys(b)) == 6, "1 four rims among six silk polygons")
# 2
old = ks.old_bleed(b)
want(len(old) == 4, "2 old_bleed names the two grouped and the two loose (%d)" % len(old))
# 3
new = [rim(b, 0, 10), rim(b, 5, 10)]
keep = {d.m_Uuid.AsString() for d in new}
group(b, new)
n = ks.drop_bleed(b, old)
left = polys(b)
rims = {d.m_Uuid.AsString() for d in left if ks._is_rim(d)}
want(n == 4 and rims == keep and len(left) == 4, "3 the four old rims are gone, the new two and the other two polygons stand")
want(len(bleed_groups(b)) == 1 and len(list(bleed_groups(b)[0].GetItems())) == 2, "3 one bleed group, of the new two")
# 4
pcbnew.SaveBoard(path, b)
b2 = pcbnew.LoadBoard(path)
want(len(polys(b2)) == 4 and len(ks.old_bleed(b2)) == 2 and len(bleed_groups(b2)) == 1, "4 the saved board reads back the same")

print("PASS" if not BAD else "FAIL: %d" % len(BAD))
sys.stdout.flush()
os._exit(1 if BAD else 0)
