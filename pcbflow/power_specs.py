"""power_specs.py STEM OUT.json -- one widepath spec per quality.power_paths entry, for the
rasterpath pre-order gate (and the same ends close_last's CLOSE_POUR_GUARD=2 builds).

    KiCad-python cadkit/pcbflow/power_specs.py elec/out/brain_board OUT.json

Each END is every pad of the named part on the path's net (a USB-C socket's four VBUS pins, a
FET's four drain pins), as polygons in BOARD mm (y down) per copper layer; `need` is
quality.required_width_mm(amps) on an outer layer; `scale` turns inner-layer width into
outer-equivalent width (IPC-2221: k 0.024 vs 0.048 and the inner copper weight), so one `need`
judges every layer.
"""
import json
import os
import sys

import pcbnew

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from quality import required_width_mm  # noqa: E402

_CU = (("F", "F.Cu"), ("I1", "In1.Cu"), ("I2", "In2.Cu"), ("B", "B.Cu"))


def end_polys(board, ref, net, lid):
    """{layer: [polygon [[x, y], ...] mm]} of every pad of `ref` on `net`."""
    TM = pcbnew.ToMM
    fp = board.FindFootprintByReference(ref)
    out = {}
    for p in fp.Pads():
        if p.GetNetname() != net:
            continue
        for k, L in lid.items():
            if not p.IsOnLayer(L):
                continue
            sps = pcbnew.SHAPE_POLY_SET()
            p.TransformShapeToPolygon(sps, L, 0, pcbnew.FromMM(0.005), pcbnew.ERROR_INSIDE)
            for i in range(sps.OutlineCount()):
                o = sps.Outline(i)
                out.setdefault(k, []).append([[TM(o.CPoint(j).x), TM(o.CPoint(j).y)]
                                              for j in range(o.PointCount())])
    return out


def specs(board, notes):
    q = notes.get("quality") or {}
    lid = {k: board.GetLayerID(L) for k, L in _CU if board.IsLayerEnabled(board.GetLayerID(L))}
    one = required_width_mm(1.0, "F.Cu", q)
    scale = {k: (1.0 if L in ("F.Cu", "B.Cu") else one / required_width_mm(1.0, L, q))
             for k, L in _CU if k in lid}
    out = []
    for e in q.get("power_paths") or ():
        amps = float(e.get("amps", 0) or 0)
        if amps <= 0:
            continue
        to = e["to"][0] if isinstance(e["to"], list) else e["to"]
        out.append(dict(name="%s %s>%s" % (e["net"], e["from"], to), net=e["net"], amps=amps,
                        need=round(required_width_mm(amps, "F.Cu", q), 3),
                        a=end_polys(board, e["from"].split(".")[0], e["net"], lid),
                        b=end_polys(board, to.split(".")[0], e["net"], lid)))
    return dict(scale=scale, specs=out)


if __name__ == "__main__":
    stem = sys.argv[1]
    b = pcbnew.LoadBoard(stem + ".kicad_pcb")
    d = specs(b, json.load(open(stem + ".board.json", encoding="utf-8")))
    json.dump(d, open(sys.argv[2], "w"))
    print("power_specs: %d paths, scale %s" % (len(d["specs"]), d["scale"]))
    sys.stdout.flush()
    os._exit(0)
