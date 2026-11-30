"""Builds b.kicad_pcb / b.kicad_pro / b.board.json: the declared-pair router fixture
(test_router_pair_plain.py). KiCad python:

    "C:/Program Files/KiCad/10.0/bin/python.exe" make.py

A 20 x 12 mm two-layer board, tracks only (a short track is a land the router must join):
  * USB_DP / USB_DM, a two-net same_layer match group "USB": two lands each, 12 mm apart, not
    joined -- an open declared pair.
  * KEL_P / KEL_N, a diff_pairs entry and no match group: two lands each, not joined.
  * HUB_DP / HUB_DM, a diff_pairs entry: laid whole on F.Cu, x 10.0 / 10.4, y 2..10 -- a wall
    across the board's middle, already joined.
  * SIG, an ordinary net: a land either side of that wall, at y 6.
"""
import json
import os
import pcbnew

HERE = os.path.dirname(os.path.abspath(__file__))
MM = pcbnew.FromMM
b = pcbnew.BOARD()
b.SetCopperLayerCount(2)
nets = {}
for n in ("USB_DP", "USB_DM", "KEL_P", "KEL_N", "HUB_DP", "HUB_DM", "SIG"):
    ni = pcbnew.NETINFO_ITEM(b, n)
    b.Add(ni)
    nets[n] = ni


def edge(x0, y0, x1, y1):
    """Four gr_lines (repair_search._edges reads lines and arcs, not a gr_rect)."""
    for (ax, ay), (bx, by) in (((x0, y0), (x1, y0)), ((x1, y0), (x1, y1)),
                               ((x1, y1), (x0, y1)), ((x0, y1), (x0, y0))):
        s = pcbnew.PCB_SHAPE(b)
        s.SetShape(pcbnew.SHAPE_T_SEGMENT)
        s.SetStart(pcbnew.VECTOR2I(MM(ax), MM(ay)))
        s.SetEnd(pcbnew.VECTOR2I(MM(bx), MM(by)))
        s.SetLayer(pcbnew.Edge_Cuts)
        s.SetWidth(MM(0.1))
        b.Add(s)


def track(net, x0, y0, x1, y1, w=0.2):
    t = pcbnew.PCB_TRACK(b)
    t.SetStart(pcbnew.VECTOR2I(MM(x0), MM(y0)))
    t.SetEnd(pcbnew.VECTOR2I(MM(x1), MM(y1)))
    t.SetWidth(MM(w))
    t.SetLayer(pcbnew.F_Cu)
    t.SetNet(nets[net])
    b.Add(t)


edge(0, 0, 20, 12)
for net, y in (("USB_DP", 1.0), ("USB_DM", 1.4), ("KEL_P", 10.6), ("KEL_N", 11.0)):
    track(net, 3, y, 4, y)
    track(net, 16, y, 17, y)
track("HUB_DP", 10.0, 2, 10.0, 10)
track("HUB_DM", 10.4, 2, 10.4, 10)
track("SIG", 3, 6, 4, 6)
track("SIG", 16, 6, 17, 6)
pcbnew.SaveBoard(os.path.join(HERE, "b.kicad_pcb"), b)
json.dump({"net_settings": {"classes": [{"name": "Default", "clearance": 0.127, "via_diameter": 0.6,
                                         "via_drill": 0.3}]},
           "board": {"design_settings": {"rules": {"min_copper_edge_clearance": 0.3}}}},
          open(os.path.join(HERE, "b.kicad_pro"), "w"), indent=1)
# run_layers / fallback: keys the router once read; it must pass over them without a word
json.dump({"plane_layers": [], "quality": {},
           "match": [{"name": "USB", "nets": ["USB_DP", "USB_DM"], "same_layer": True, "max_vias": 2,
                      "max_skew_mm": 8.3, "run_layers": ["F.Cu"]}],
           "diff_pairs": [{"nets": ["KEL_P", "KEL_N"], "chain": ["U3", "R1"]},
                          {"nets": ["HUB_DP", "HUB_DM"], "chain": ["U1", "U2"], "gap": 0.2, "width": 0.2,
                           "fallback": {"tracks": [], "vias": []}}]},
          open(os.path.join(HERE, "b.board.json"), "w"), indent=1)
prl = os.path.join(HERE, "b.kicad_prl")
if os.path.exists(prl):
    os.remove(prl)                              # KiCad's per-user file: not part of the fixture
print("pair_plain fixture written")
import sys; sys.stdout.flush(); os._exit(0)
