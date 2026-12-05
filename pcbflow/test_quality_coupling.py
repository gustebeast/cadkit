"""A36: switching copper keeps out of a sensitive node's band (owner 2026-12-04).  KiCad python:
        test_quality_coupling.py

A victim track at y = 50 on F.Cu and an aggressor beside it: 10 mm long at 0.3 mm (inside the 0.6
band) fails at max_len 0 and passes at max_len 12; at 1.5 mm it passes; on B.Cu at 0.3 mm it
passes (same layer only); a declaration whose victims or aggressors match no net, or with no
`why`, is a HARD failure; no declaration is not judged; {"none": why} passes."""
import json
import os
import tempfile
import wx
wx.DisableAsserts()
import pcbnew
import quality as Q

F = pcbnew.FromMM


def board(agg_y, agg_layer=pcbnew.F_Cu, coupling=None):
    d = tempfile.mkdtemp(prefix="a36_")
    stem = os.path.join(d, "t")
    b = pcbnew.BOARD()
    nets = {}
    for n in ("TIA_IN_1", "LED_ROW", "OTHER"):
        ni = pcbnew.NETINFO_ITEM(b, n)
        b.Add(ni)
        nets[n] = ni

    def trk(net, x0, y0, x1, y1, layer, w=0.2):
        t = pcbnew.PCB_TRACK(b)
        t.SetStart(pcbnew.VECTOR2I(F(x0), F(y0)))
        t.SetEnd(pcbnew.VECTOR2I(F(x1), F(y1)))
        t.SetWidth(F(w))
        t.SetLayer(layer)
        t.SetNet(nets[net])
        b.Add(t)
    trk("TIA_IN_1", 40, 50, 70, 50, pcbnew.F_Cu)
    trk("LED_ROW", 50, agg_y, 60, agg_y, agg_layer)          # 10 mm beside it
    trk("LED_ROW", 60, agg_y, 60, agg_y + 20, agg_layer)     # then away
    pcbnew.SaveBoard(stem + ".kicad_pcb", b)
    if coupling is not None:
        with open(stem + ".board.json", "w", encoding="utf-8") as fh:
            json.dump({"quality": {"coupling": coupling}}, fh)
    return Q.RULES["A36"](Q.Ctx(stem))


def decl(**kw):
    e = {"victims": "^TIA_IN", "why": "summing node", "aggressors": {"LED drive": "LED_ROW$"}}
    e.update(kw)
    return [e]


def verdict(rows):
    bad = [t for _s, ok, t in rows if ok is False]
    if bad:
        return "hard" if any(Q.is_hard("A36", t) for t in bad) else "fail"
    return "n/a" if all(ok is None for _s, ok, _t in rows) else "ok"


CASES = (
    ("10 mm at 0.3 mm edge gap, max_len 0", dict(agg_y=50.5, coupling=decl()), "fail"),
    ("the same, max_len 12 with a why", dict(agg_y=50.5, coupling=decl(max_len=12.0)), "ok"),
    ("the same, min_gap 0.5", dict(agg_y=50.5, coupling=decl(max_len=12.0, min_gap=0.5)), "fail"),
    ("1.5 mm away", dict(agg_y=51.7, coupling=decl()), "ok"),
    ("0.3 mm away on the other layer", dict(agg_y=50.5, agg_layer=pcbnew.B_Cu, coupling=decl()), "ok"),
    ("victims match no net", dict(agg_y=50.5, coupling=decl(victims="^NOPE")), "hard"),
    ("aggressor matches no net", dict(agg_y=50.5, coupling=decl(aggressors={"x": "^NOPE"})), "hard"),
    ("no why", dict(agg_y=51.7, coupling=decl(why="")), "hard"),
    ("no declaration", dict(agg_y=50.5), "n/a"),
    ("declared none", dict(agg_y=50.5, coupling={"none": "digital board"}), "ok"),
)
bad = 0
for name, kw, want in CASES:
    rows = board(**kw)
    got = verdict(rows)
    print("ok " if got == want else "BAD", "%s: %s (want %s)" % (name, got, want), [t for _s, ok, t in rows if ok is False][:1])
    bad += got != want
# the measured length: 10 mm beside the node, plus the first ~0.5 mm of the leg leaving it
rows = board(agg_y=50.5, coupling=decl())
txt = [t for _s, ok, t in rows if ok is False][0]
mm = float(txt.split(": ")[1].split(" mm")[0])
ok = 9.8 <= mm <= 10.6
print("ok " if ok else "BAD", "coupled length reads %.1f mm (10 mm run)" % mm)
bad += not ok
raise SystemExit(bad)
