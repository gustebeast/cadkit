"""Close the nets a finished route left open, by maze search on the ROUTED board.

    KiCad-python cadkit/pcbflow/close_last.py elec/out/output_panel

finish.py runs this itself, after the last routing round, on a board with nothing wrong
but unconnected items; it keeps the result only if DRC then reads strictly better.

WHY IT EXISTS (output_panel, 2026-10-02). With the USB-C sockets the board sat exactly at
the router's limit: seven consecutive routes each left ONE or TWO nets open, and never the
same ones -- POT_SDI, then HUB_DN2_DP, then NRST and PWR_GND, then OSC_IN and POT_CS, then
NRST again. Every per-net medicine (a pin escape, more passes, another round) closed the
net it was aimed at and opened a neighbour. That is not a placement fault to find; it is
the last half-percent of a search the router does not finish.

⚠ AND THE ANSWER CANNOT BE WRITTEN DOWN. repair_search.py says why at the top: a repair is
pinned to the routing it was searched against, and BOARD_NOTES["repair_tracks"] has gone
stale that way more than once. So this does not emit coordinates for anyone to paste. It
searches AGAIN, every run, against whatever the router just produced, and nothing it finds
outlives the board it was found on.

It reuses repair_search's obstacle model and maze3d rather than growing a fourth.
"""
from __future__ import annotations

import json
import math
import os
import re
import sys

import pcbnew

import stable_fill  # noqa: E402  (PCBFLOW_STABLE_FILL)
import frozen_wall  # noqa: E402  (the one frozen-band wall for post-route copper)
import wx                                       # noqa: E402  (KiCad's python ships it)
wx.DisableAsserts()                             # NO MODAL DIALOGS IN A BUILD STEP -- see route.py

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import repair_search as RS   # noqa: E402
import time as _time_mod    # noqa: E402
# ⚠ THE BUDGET RUNS ON THIS PROCESS'S CPU TIME, NOT THE WALL CLOCK (brain_board mV28,
# 2026-11-18): with three jobs on the machine close_last ran out of its 1200 s after half its
# list -- 16 nets left open that a quiet run would have tried. The router moved to CPU time
# for the same reason (negotiate._clock, 2026-11-14): the same board does the same work
# whatever runs beside it. CLOSE_LAST_CPU_CLOCK=0 restores the wall clock.
# ⚠ AND ITS CHILDREN'S CPU IS ITS WORK TOO (brain_board fold13 / fold15_s1, 2026-11-27): the
# pour guard measures power paths in widepath.py, a subprocess (KiCad's python has no scipy),
# and process_time never saw it -- "out of time after 600 s" on an attempt that ran 1268 s,
# the other 668 s in widepath. Every child close_last runs goes through _run_child, which adds
# the child's own CPU seconds to the clock (CHILD_CPU), and main says the split at the end so
# finish's CLOSE_TOTAL_S counts it as well.
CHILD_CPU = [0.0]


def _child_seconds(proc):
    """User + kernel CPU seconds of a finished subprocess (0.0 where it cannot be read)."""
    try:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes
            ft = [wintypes.FILETIME() for _ in range(4)]
            if not ctypes.windll.kernel32.GetProcessTimes(
                    wintypes.HANDLE(int(proc._handle)), *[ctypes.byref(f) for f in ft]):
                return 0.0
            return sum((f.dwHighDateTime << 32 | f.dwLowDateTime) for f in ft[2:]) / 1e7
        import resource                     # posix: children's totals, as a delta
        r = resource.getrusage(resource.RUSAGE_CHILDREN)
        tot = r.ru_utime + r.ru_stime
        d, _child_seconds.last = tot - getattr(_child_seconds, "last", 0.0), tot
        return d
    except Exception:
        return 0.0


def _run_child(cmd):
    """subprocess.run(cmd, check=True) whose CPU seconds go on close_last's clock."""
    import subprocess
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    out, err = proc.communicate()
    CHILD_CPU[0] += _child_seconds(proc)
    if proc.returncode:
        raise subprocess.CalledProcessError(proc.returncode, cmd, out, err)
    return out


def _cpu_clock():
    return _time_mod.process_time() + CHILD_CPU[0]


_clock = _cpu_clock if os.environ.get("CLOSE_LAST_CPU_CLOCK", "1") == "1" else _time_mod.time
# ⚠ ONE NET MUST NOT EAT THE CLOCK (brain_board mV40, 2026-11-18): UI_ENC_B was taken up and
# put back 25 times through _rip_one's first/stay retries, 600 s spent, and ten nets later
# in the list were never tried at all. With CLOSE_LAST_NET_SHARE=k a net's search ends at
# k x its fair share of what is left (left / nets left), never under NET_SHARE_MIN_S.
NET_SHARE = float(os.environ.get("CLOSE_LAST_NET_SHARE", "2"))
NET_SHARE_MIN_S = float(os.environ.get("CLOSE_LAST_NET_SHARE_MIN_S", "30"))
# and with CLOSE_LAST_MAX_RESTORES=n a net whose way through was taken up and put back n
# times is left open for this pass: a time share alone still lets it circle its slice.
MAX_RESTORES = int(os.environ.get("CLOSE_LAST_MAX_RESTORES", "3"))
_RESTORES = {}
# ⚠ A VIA TAKEN UP JOINED A PIECE ON EVERY LAYER IT TOUCHED (brain_board W48w seed 1,
# 2026-11-20). PA_VBUS's rip took up PA_V5V's via at (47.49, 108.45), where an In2 run and a
# B.Cu run of PA_V5V met. _pieces anchored the via on the FIRST padded piece it touched and
# stopped, so the B.Cu piece was never queued to join again: the rip said "PA_V5V joining it
# again" and left PA_V5V open. finish then saw 5 unconnected before and after, and put the
# whole close_last pass back -- PA_VBUS's real closure with it. CLOSE_VIA_ANCHORS=1 anchors a
# taken-up via on each padded piece it touched (flag while A/B'd).
VIA_ANCHORS = os.environ.get("CLOSE_VIA_ANCHORS", "0") == "1"
# and CLOSE_RIP_VERIFY=1 asks the board itself before a rip is kept: KiCad's unconnected
# count, the nets the rip touched refilled, must be lower than before the rip, or that rip
# alone is put back -- a wrong "joined" in close_last's own model then costs one net, not the
# pass (flag while A/B'd).
RIP_VERIFY = os.environ.get("CLOSE_RIP_VERIFY", "0") == "1"
# ⚠ A NET THAT CARRIES STATED CURRENT IS NEVER CLOSED NARROWER THAN THAT CURRENT NEEDS
# (brain_board W48w seed 1, 2026-11-20). PA_VBUS is FL1.4 -> R70.1 at 5 A in the board's
# quality.power_paths (R70 is port A's 5 mR sense resistor). Its pour island at R70.1 was
# "closed" with 3.2 mm of 0.2 mm track -- IPC-2221 asks ~2.8 mm at 5 A -- and the unconnected
# count went down while quality's count stayed level (the open FAIL became a choke FAIL):
# connected on paper, a fuse in practice. A power-path net's width ladder stops at its drawn
# width (copper.drawn_width_mm(amps) on an outer layer), the rip-up (which lays at signal
# width) is skipped for it, and it is left open saying it cannot carry the current -- an open
# the board must fix in its copper, not a thin closure that hides it.
# ALWAYS ON (brain_board fold7c, 2026-11-26): it was a flag, off by default, and the fold runs
# never set it -- +24V Q209>F203 (3 A) was "closed" with 6.78 mm of 0.20 mm track on In2,
# KiCad read the net as connected and the power gate read it OPEN. A fake connection is a
# correctness bug, not a tuning choice, so there is no switch.
# ⚠ ANOTHER NET'S CLOSURE MUST NOT CUT A POWER POUR (brain_board W48w seed 1, 2026-11-20).
# Pours are not obstacles to the search (repair_search.track_ok says why: the fill retreats
# round whatever is laid). For a power pour that retreat IS the damage: with PA_VOUT_SNS's
# F.Cu crossing and PA_V5V's via taken out of the PA_VBUS neck, the fill reached R70.1 in one
# 20.7 mm2 piece -- and close_last joined PA_VOUT_SNS again straight back across the neck
# (F.Cu 48.59,107.90 -> 47.99,107.90), cutting R70.1 off again. With CLOSE_POUR_GUARD=1 the
# FILLED pours of every quality.power_paths net are walls, at their zone clearance, to every
# other net's search, so a closure goes round a power pour or under it, never through it
# (flag while A/B'd).
POUR_GUARD = os.environ.get("CLOSE_POUR_GUARD", "0")
_GUARD_NETS = set()
# ⚠ v1 (=1) WALLS THE POUR AS IT IS FILLED NOW, AND THAT IS TOO MUCH (W48w seed 1, same day).
# With PA_VBUS's neck cleared the pour refilled into the whole corner under U13 pins 20-22;
# every via site for PA_V5V's escape then sat "inside" it and pin 20 was sealed -- the guard
# protected overflow copper no current needs. CLOSE_POUR_GUARD=2 judges what matters: a
# closure is laid as before, the power pours near it are refilled, and every
# quality.power_paths entry on those nets must still carry its current (widest path >=
# quality.required_width_mm(amps), or no narrower than it already was) -- measured by
# widepath.py, the same core the pre-order rasterpath gate uses, so guard and gate agree. A
# closure that cuts one is taken back and searched again with v1's walls; if that cuts one
# too, the net is left open saying which path it would have cut.
_PATHS = []                    # quality.power_paths entries (main fills it)
_REQ = None                    # (required_width_mm, quality notes)
WP_RES = float(os.environ.get("CLOSE_POUR_GUARD_RES", "0.025"))
_CU = (("F", "F.Cu"), ("I1", "In1.Cu"), ("I2", "In2.Cu"), ("I3", "In3.Cu"), ("I4", "In4.Cu"),
       ("I5", "In5.Cu"), ("I6", "In6.Cu"), ("B", "B.Cu"))
_SCALE = {}                    # inner copper -> outer-equivalent width (power_specs.specs)
# notes["net_layers"] = {net: [layer, ...]}: the router keeps these nets to those layers
# (router.model.net_layers, hard), and a closure must not undo it -- the brain bans its
# power_paths nets from the 0.5 oz inner layers. An end already on another layer keeps it.
_NET_LAYERS = {}


def _lays(net, layers, *ends):
    keep = _NET_LAYERS.get(net)
    if not keep:
        return layers
    return [L for L in layers if L in keep or L in ends]


def _pour_guard(m, force=False):
    """Add the power pours' outlines to model `m` as in-plane walls (repair_search._Index
    reads m.guard; via_ok does not, so a via may still pass through a pour as a clearance
    hole), wide enough that a track's centre keeps w/2 + zone clearance off them."""
    if not ((POUR_GUARD == "1" or force) and _GUARD_NETS):
        return m
    add = []
    for z in m.zones:
        if z["net"] not in _GUARD_NETS or z["net"] == m.net:
            continue
        h = max(z.get("clear") or 0.0, m.zone_clear) - RS.RULE_CLEAR
        pts = z["pts"]
        for (ax, ay), (bx, by) in zip(pts, pts[1:] + pts[:1]):
            add.append(dict(x1=ax, y1=ay, x2=bx, y2=by, layer=z["layer"], half=h))
    m.guard = add
    return m


def _scipy_py():
    """A python with numpy + scipy for widepath (KiCad's has no scipy)."""
    import shutil as _sh
    if os.environ.get("CADKIT_SCIPY_PY"):
        return [os.environ["CADKIT_SCIPY_PY"]]
    if _sh.which("py"):
        # ⚠ THE INTERPRETER ITSELF, NOT THE LAUNCHER: py.exe starts python.exe as ITS child, so
        # the CPU _run_child reads off the process it started was the launcher's -- ~0 s
        if not getattr(_scipy_py, "exe", None):
            import subprocess
            _scipy_py.exe = subprocess.run([_sh.which("py"), "-3.12", "-c", "import sys; print(sys.executable)"],
                                           capture_output=True, text=True, check=True).stdout.strip()
        return [_scipy_py.exe]
    return [_sh.which("python3") or "python"]


def _path_widths(board, ents):
    """{name: widest-path mm} for power_paths entries `ents`, on `board`'s copper as filled.
    Each net is rasterised alone (copper of other nets never touches it) over its own bbox."""
    import tempfile
    import numpy as np
    from PIL import Image, ImageDraw
    import widepath
    import power_specs
    TM = pcbnew.ToMM
    lid = {k: board.GetLayerID(L) for k, L in _CU if board.IsLayerEnabled(board.GetLayerID(L))}

    def chains(ps):
        out = []
        for i in range(ps.OutlineCount()):
            o = ps.Outline(i)
            hs = [ps.Hole(i, j) for j in range(ps.HoleCount(i))]
            out.append(([(TM(o.CPoint(j).x), TM(o.CPoint(j).y)) for j in range(o.PointCount())],
                        [[(TM(h.CPoint(j).x), TM(h.CPoint(j).y)) for j in range(h.PointCount())]
                         for h in hs]))
        return out
    out = {}
    for net in sorted({e["net"] for e in ents}):
        polys = {k: [] for k in lid}
        lines = {k: [] for k in lid}
        discs = {k: [] for k in lid}
        holes = []
        for z in board.Zones():
            if z.GetNetname() != net or z.GetIsRuleArea():
                continue
            for k, L in lid.items():
                if z.IsOnLayer(L):
                    polys[k] += chains(z.GetFilledPolysList(L))
        for t in board.GetTracks():
            if t.GetNetname() != net:
                continue
            if t.GetClass() == "PCB_VIA":
                c = (TM(t.GetPosition().x), TM(t.GetPosition().y))
                for k, L in lid.items():
                    if t.IsOnLayer(L):
                        discs[k].append((c, TM(t.GetWidth(pcbnew.F_Cu)) / 2.0))
                holes.append((c, TM(t.GetDrill())))
            else:
                k = [k for k, L in lid.items() if L == t.GetLayer()]
                if k:
                    lines[k[0]].append(((TM(t.GetStart().x), TM(t.GetStart().y)),
                                        (TM(t.GetEnd().x), TM(t.GetEnd().y)), TM(t.GetWidth())))
        for f in board.GetFootprints():
            for p in f.Pads():
                if p.GetNetname() != net:
                    continue
                for k, L in lid.items():
                    if p.IsOnLayer(L):
                        sps = pcbnew.SHAPE_POLY_SET()
                        p.TransformShapeToPolygon(sps, L, 0, pcbnew.FromMM(0.005), pcbnew.ERROR_INSIDE)
                        polys[k] += chains(sps)
                if p.GetAttribute() == pcbnew.PAD_ATTRIB_PTH:
                    d = p.GetDrillSize()
                    holes.append(((TM(p.GetPosition().x), TM(p.GetPosition().y)), TM(min(d.x, d.y))))
        xs, ys = [], []
        for k in lid:
            for o, _h in polys[k]:
                xs += [q[0] for q in o]
                ys += [q[1] for q in o]
            for a, b, w in lines[k]:
                xs += [a[0] - w, b[0] + w, a[0] + w, b[0] - w]
                ys += [a[1] - w, b[1] + w, a[1] + w, b[1] - w]
        if not xs:
            continue
        x0, y0 = min(xs) - 0.5, min(ys) - 0.5
        Wd = int((max(xs) + 0.5 - x0) / WP_RES) + 1
        Hd = int((max(ys) + 0.5 - y0) / WP_RES) + 1

        def px(q):
            return ((q[0] - x0) / WP_RES, (q[1] - y0) / WP_RES)
        masks = {}
        for k in lid:
            im = Image.new("1", (Wd, Hd), 0)
            d = ImageDraw.Draw(im)
            for o, hs in polys[k]:
                if len(o) >= 3:
                    d.polygon([px(q) for q in o], fill=1)
                    for h in hs:
                        if len(h) >= 3:
                            d.polygon([px(q) for q in h], fill=0)
            for a, b, w in lines[k]:
                r = w / 2 / WP_RES
                d.line([px(a), px(b)], fill=1, width=max(1, int(round(w / WP_RES))))
                for c in (px(a), px(b)):
                    d.ellipse([c[0] - r, c[1] - r, c[0] + r, c[1] + r], fill=1)
            for c, r in discs[k]:
                c, r = px(c), r / WP_RES
                d.ellipse([c[0] - r, c[1] - r, c[0] + r, c[1] + r], fill=1)
            # a drilled hole stays copper in the plane (widepath; rasterpath draws it the same)
            masks[k] = np.array(im, dtype=bool)
        # the ends exactly as the pre-order gate builds them (power_specs.end_polys: every pad
        # of the part on the net), so guard and gate measure the same path
        specs = []
        for e in ents:
            if e["net"] != net:
                continue
            to = e["to"][0] if isinstance(e["to"], list) else e["to"]
            ends = [{k: [[px(q) for q in poly] for poly in ps]
                     for k, ps in power_specs.end_polys(board, s.split(".")[0], net, lid).items()}
                    for s in (e["from"], to)]
            specs.append(dict(name=e["_name"], need=_REQ[0](e["amps"], "F.Cu", _REQ[1]),
                              a=ends[0], b=ends[1]))
        hp = [(px(c)[0], px(c)[1], math.pi * hd * widepath.PLATING) for c, hd in holes]
        fd, npz = tempfile.mkstemp(suffix=".npz")
        os.close(fd)
        js = npz[:-4] + ".json"
        np.savez(npz, res=WP_RES, layers=np.array(list(lid)),
                 holes=np.array(hp) if hp else np.zeros((0, 3)),
                 scale=json.dumps(_SCALE), specs=json.dumps(specs),
                 **{"mask_" + k: m for k, m in masks.items()})
        _run_child(_scipy_py() + [os.path.join(os.path.dirname(os.path.abspath(__file__)), "widepath.py"), npz, js])
        out.update({n_: r_["width"] for n_, r_ in json.load(open(js)).items()})
        for f_ in (npz, js):
            try:
                os.remove(f_)
            except OSError:
                pass
    return out


def _power_hurt(before_path, board, box, who):
    """True if what is on `board` (vs the file `before_path`) leaves a power path whose pour
    comes near `box` (x0, y0, x1, y1) narrower than its current needs AND than it was."""
    if POUR_GUARD != "2" or not _PATHS or _REQ is None:
        return False
    near = set()
    for z in board.Zones():
        n = z.GetNetname()
        if n not in _GUARD_NETS:
            continue
        bb = z.GetBoundingBox()
        if (pcbnew.ToMM(bb.GetLeft()) <= box[2] + 1 and pcbnew.ToMM(bb.GetRight()) >= box[0] - 1
                and pcbnew.ToMM(bb.GetTop()) <= box[3] + 1 and pcbnew.ToMM(bb.GetBottom()) >= box[1] - 1):
            near.add(n)
    ents = [e for e in _PATHS if e["net"] in near]
    if not ents:
        return False
    before = pcbnew.LoadBoard(before_path)
    stable_fill.fill(before, [z for z in before.Zones() if z.GetNetname() in near])
    stable_fill.fill(board, [z for z in board.Zones() if z.GetNetname() in near])
    wb, wa = _path_widths(before, ents), _path_widths(board, ents)
    bad = False
    for e in ents:
        need = _REQ[0](e["amps"], "F.Cu", _REQ[1])
        a, b = wa.get(e["_name"], 0.0), wb.get(e["_name"], 0.0)
        if a < min(b, need) - WP_RES:
            print("close_last: %s -- would leave %s at %.2f mm (was %.2f, %.1f A wants %.2f)"
                  % (who, e["_name"], a, b, e["amps"], need))
            bad = True
    return bad

LAYERS = ("F.Cu", "In2.Cu", "In3.Cu", "In4.Cu", "In5.Cu", "In6.Cu", "B.Cu")   # In1 stays out (4-layer behaviour unchanged); a layer the board lacks drops out below
WIDTH = 0.2                   # the board's own signal width: a QFN pad row is on 0.4
REACH = 6.0                   # mm of margin round the two ends' bounding box


def _ends(item):
    m = re.search(r"\[([^\]]+)\]", item["description"])
    lay = re.search(r"on ((?:F|B|In\d)\.Cu)", item["description"])
    return (m.group(1) if m else None, lay.group(1) if lay else "F.Cu",
            (item["pos"]["x"], item["pos"]["y"]), item["description"].startswith("Track"))


def _free_end(board, net, layer, pos, target):
    """The end of the dangling copper at `pos` that is NEAREST `target`, as (layer, point).

    ⚠ DRC REPORTS A TRACK BY ITS START POINT, NOT BY ITS LOOSE END (pi_cap, 2026-10-04).
    An unconnected "Track [UI_RES_N] on F.Cu" came back positioned at the END OF THE
    HEADER'S EDGE LANE -- the far end of a 4.7 mm escape stub whose free end stood in open
    board -- so the search started in a lane with 0.15 mm to its neighbour, left it with a
    0.05 mm jog at this file's 0.2 mm width, and the one clearance error that made was
    enough for finish.py to throw away a board with nothing else wrong.
    So: walk the copper joined to that point (same net, joined end to end on one layer) and
    start from whichever of its ends is closest to where the net has to go.
    """
    eps = pcbnew.FromMM(0.005)
    lid = board.GetLayerID(layer)
    segs = [t for t in board.GetTracks()
            if t.GetClass() != "PCB_VIA" and t.GetNetname() == net and t.GetLayer() == lid]
    key = lambda p: (round(p.x / eps), round(p.y / eps))
    here = (round(pcbnew.FromMM(pos[0]) / eps), round(pcbnew.FromMM(pos[1]) / eps))
    seen, edge, used = {here}, [here], set()
    while edge:
        k = edge.pop()
        for i, t in enumerate(segs):
            if i in used:
                continue
            a, b = key(t.GetStart()), key(t.GetEnd())
            if k in (a, b):
                used.add(i)
                for q in (a, b):
                    if q not in seen:
                        seen.add(q)
                        edge.append(q)
    if not used:
        return layer, pos
    count = {}
    for i in used:
        for q in (key(segs[i].GetStart()), key(segs[i].GetEnd())):
            count[q] = count.get(q, 0) + 1
    tips = [q for q, n in count.items() if n == 1] or list(count)
    best = min(tips, key=lambda q: (pcbnew.ToMM(int(q[0] * eps)) - target[0]) ** 2
               + (pcbnew.ToMM(int(q[1] * eps)) - target[1]) ** 2)
    return layer, (pcbnew.ToMM(int(best[0] * eps)), pcbnew.ToMM(int(best[1] * eps)))


def _via_starts(board, net, pos, layers):
    """Every (layer, point) the net's copper joined to `pos` offers through a via of its own.

    ⚠ AN END THAT ALREADY HAS ITS ESCAPE VIA WAS SEARCHED FROM THE WRONG LAYER
    (motor_ctrl PG_5V, 2026-10-04). Both ends of that net were declared escapes: a QFN pin
    with a 0.15 mm track to a via 1 mm away, and a regulator pin walled in on the front by
    its own thermal pad and the input copper, with a via beside it. The search started on
    F.Cu at each -- the one layer with no way out, which is why the vias were drawn -- and
    said "no path" for two vias with open board between them on both other layers.
    So: walk the net's copper from `pos` across layers, and offer each via it reaches as a
    start on every routable layer.
    """
    eps = pcbnew.FromMM(0.005)
    key = lambda p: (round(p.x / eps), round(p.y / eps))
    segs = [t for t in board.GetTracks()
            if t.GetClass() != "PCB_VIA" and t.GetNetname() == net]
    vias = {key(t.GetPosition()): t for t in board.GetTracks()
            if t.GetClass() == "PCB_VIA" and t.GetNetname() == net}
    here = (round(pcbnew.FromMM(pos[0]) / eps), round(pcbnew.FromMM(pos[1]) / eps))
    seen, edge, used = {here}, [here], set()
    while edge:
        k = edge.pop()
        for i, t in enumerate(segs):
            if i in used:
                continue
            a, b = key(t.GetStart()), key(t.GetEnd())
            if k in (a, b):
                used.add(i)
                for q in (a, b):
                    if q not in seen:
                        seen.add(q)
                        edge.append(q)
    out = []
    for k in seen:
        if k in vias:
            c = vias[k].GetPosition()
            out += [(L, (pcbnew.ToMM(c.x), pcbnew.ToMM(c.y))) for L in layers]
    return out


def _zone_point(board, net, layer, toward, inset=0.35):
    """The point of the net's poured copper on `layer` nearest `toward`, pulled `inset` mm into
    the copper (None if the net has no pour there).

    ⚠ DRC NAMES A ZONE BY ITS OUTLINE'S FIRST CORNER (optical, 2026-11-05). A decap moved
    beside U6 and left "Pad 158 [GND] of U6" unconnected to "Zone [GND] on F.Cu", the zone at
    (71.69, 189.53): the board's own bottom-left corner, 60 mm from the pad. The search went
    looking for a path to that corner and found none, with GND pour all round the pad.
    So a zone end is the zone's copper nearest the other end, not the point DRC printed."""
    lid = board.GetLayerID(layer)
    tx, ty = pcbnew.FromMM(toward[0]), pcbnew.FromMM(toward[1])
    d = pcbnew.FromMM(inset)
    best = None
    for z in board.Zones():
        if z.GetNetname() != net or not z.IsOnLayer(lid):
            continue
        fill = z.GetFilledPolysList(lid)
        for k in range(fill.OutlineCount()):
            o = fill.Outline(k)
            for i in range(o.PointCount()):
                v = o.CPoint(i)
                r = (v.x - tx) ** 2 + (v.y - ty) ** 2
                if best is not None and r >= best[0]:
                    continue
                # a vertex is ON the copper's edge, where the clearance shuts the start cell
                for dx, dy in ((d, 0), (-d, 0), (0, d), (0, -d), (d, d), (-d, -d), (d, -d), (-d, d)):
                    q = pcbnew.VECTOR2I(v.x + dx, v.y + dy)
                    if all(fill.Contains(pcbnew.VECTOR2I(q.x + ex, q.y + ey))
                           for ex, ey in ((0, 0), (d // 2, 0), (-d // 2, 0), (0, d // 2), (0, -d // 2))):
                        best = (r, (pcbnew.ToMM(q.x), pcbnew.ToMM(q.y)))
                        break
    return best[1] if best else None


# ⚠ AN ISLAND OF A NET'S OWN POUR IS JOINED FROM ITS PAD, NOT FROM THE POINT DRC NAMED
# (brain_board W48k/W48w, 2026-11-20: final unconnected in both arms). R70.1 sat in a 0.8-1.3
# mm2 piece of the PA_VBUS F.Cu pour that a neighbour had cut off from the 15-17 mm2 rest.
# DRC named the island zone-to-zone at ONE point (50.19, 108.79) for both ends, the net has
# no plane for _stitch_islands, so the search ran from a point to itself, laid nothing and
# printed STRANDED every run. Now such an end goes from the
# island's own pad (or the island) to the nearest copper of the net OUTSIDE the island:
# another piece of the pour, a via, a track end or a pad -- an ordinary closure. A/B on
# W48w seeds 1/2: seed 1 neutral (found PA_VBUS a path, put back for cutting PA_V5V), seed 2
# 10 -> 9 (PB_VBUS_J closed over In2.Cu), nothing else changed.


def _island_retarget(board, net, layer, p, inset=0.35):
    """((layer, start), (layer, target), pads) joining the pour island at `p` on `layer` to the
    nearest same-net copper outside it, or None when `p` is in no piece of the net's pour.
    `pads` are the island's own pads ("U220.18"), for the current the join must carry.

    ⚠ THE JOIN STARTS AT THE ISLAND'S COPPER NEAREST THE REST, NOT AT ITS FIRST PAD
    (brain_board fold12, 2026-11-27). BST_SW's pour broke into the switch node (115.7 mm2:
    L204, Q208/Q209, C299) and a 0.8 mm2 sliver on U220.18, 0.2 mm below it. The piece
    nearest DRC's point was the big one and the join started at its first pad, 15.1 mm from
    the sliver: a ROUTER OPEN over a 0.2 mm gap. The start is now the island point (pad or
    inset fill vertex) nearest any outside copper."""
    lid = board.GetLayerID(layer)
    P = pcbnew.VECTOR2I(pcbnew.FromMM(p[0]), pcbnew.FromMM(p[1]))
    pieces = []
    for z in board.Zones():
        if z.GetNetname() != net or not z.IsOnLayer(lid):
            continue
        fill = z.GetFilledPolysList(lid)
        for k in range(fill.OutlineCount()):
            piece = pcbnew.SHAPE_POLY_SET()
            piece.AddOutline(fill.Outline(k))
            pieces.append(piece)
    # DRC names a zone by its OUTLINE's first corner (_zone_point), which sits near the
    # island, not on it (R70's island: 0.045 mm off): the island is the piece nearest that
    # point, if one is within 1 mm
    near = [(0 if pc.Contains(P) else pc.SquaredDistance(P), i) for i, pc in enumerate(pieces)]
    if not near or min(near)[0] > pcbnew.FromMM(1.0) ** 2:
        return None
    isl = pieces[min(near)[1]]
    others = [pc for i, pc in enumerate(pieces) if i != min(near)[1]]
    inside = lambda q: isl.Contains(q) or isl.Collide(q, pcbnew.FromMM(0.05))
    pads, starts = [], []
    for f in board.GetFootprints():
        for q in f.Pads():
            if q.GetNetname() == net and q.IsOnLayer(lid) and inside(q.GetPosition()):
                pads.append("%s.%s" % (f.GetReference(), q.GetNumber()))
                starts.append(q.GetPosition())
    d = pcbnew.FromMM(inset)
    o = isl.Outline(0)
    for i in range(o.PointCount()):
        v = o.CPoint(i)
        for dx, dy in ((d, 0), (-d, 0), (0, d), (0, -d)):
            q = pcbnew.VECTOR2I(v.x + dx, v.y + dy)
            if isl.Contains(q):
                starts.append(q)
                break
    if not starts:
        P0 = pcbnew.VECTOR2I(*[pcbnew.FromMM(c) for c in (_zone_point(board, net, layer, p, inset) or p)])
        starts.append(P0)
    cands = []
    for f in board.GetFootprints():
        for q in f.Pads():
            c = q.GetPosition()
            if q.GetNetname() == net and not isl.Collide(c, pcbnew.FromMM(0.3)):
                L = layer if q.IsOnLayer(lid) else ("F.Cu" if q.IsOnLayer(pcbnew.F_Cu) else "B.Cu")
                cands.append((L, c))
    for t in board.GetTracks():
        if t.GetNetname() != net:
            continue
        # copper touching the island is the island's own (0.3 mm: a track end on its edge)
        if t.GetClass() == "PCB_VIA":
            if not isl.Collide(t.GetPosition(), pcbnew.FromMM(0.3)):
                cands.append((layer, t.GetPosition()))
        else:
            for c in (t.GetStart(), t.GetEnd()):
                if not isl.Collide(c, pcbnew.FromMM(0.3)):
                    cands.append((board.GetLayerName(t.GetLayer()), c))
    for piece in others:
        o = piece.Outline(0)
        for i in range(o.PointCount()):
            v = o.CPoint(i)
            for dx, dy in ((d, 0), (-d, 0), (0, d), (0, -d)):
                q = pcbnew.VECTOR2I(v.x + dx, v.y + dy)
                if piece.Contains(q):
                    cands.append((layer, q))
                    break
    if not cands:
        return None
    # the island's own copper nearest each candidate: its outline's nearest point, stepped
    # `inset` into the fill (a rectangle's corners alone left a 0.2 mm gap joined from 6 mm off)
    oc = isl.Outline(0)
    for _L, c in cands:
        e = oc.NearestPoint(c)
        dx, dy = e.x - c.x, e.y - c.y
        h = math.hypot(dx, dy)
        if h > 0:
            q = pcbnew.VECTOR2I(int(e.x + dx / h * d), int(e.y + dy / h * d))
            if isl.Contains(q):
                starts.append(q)
    S, (L, c) = min(((s_, lc) for s_ in starts for lc in cands),
                    key=lambda t: (t[1][1].x - t[0].x) ** 2 + (t[1][1].y - t[0].y) ** 2)
    mm = lambda v: (pcbnew.ToMM(v.x), pcbnew.ToMM(v.y))
    return (layer, mm(S)), (L, mm(c)), pads


def _open_count(board, net):
    """The board's unconnected count, after refilling `net`'s zones (a stitch via joins an
    island only through the fill). KiCad's python exposes no per-net ratsnest, so the
    caller compares counts before and after."""
    try:
        stable_fill.fill(board, [z for z in board.Zones() if z.GetNetname() == net])
        board.BuildConnectivity()
        try:
            return board.GetConnectivity().GetUnconnectedCount(False)
        except TypeError:
            return board.GetConnectivity().GetUnconnectedCount()
    except Exception:
        return None


def _count(board, nets):
    """KiCad's unconnected count with the zones of `nets` refilled first (None on failure)."""
    try:
        stable_fill.fill(board, [z for z in board.Zones() if z.GetNetname() in nets])
        board.BuildConnectivity()
        try:
            return board.GetConnectivity().GetUnconnectedCount(False)
        except TypeError:
            return board.GetConnectivity().GetUnconnectedCount()
    except Exception:
        return None


def _stitch_islands(board, net, plane, clr=0.2, step=0.25):
    """A via in every island of the net's pour that nothing goes through, where the plane's
    pour is too (or, with no plane, a joined piece of the net's pour on another layer):
    [(x, y), ...] laid.

    ⚠ ZONE TO ZONE IS AN ISLAND, NOT A PATH (pi_cap, 2026-11-05). Two of ten nudged reroutes
    came back with "Zone [GND] on B.Cu" open to "Zone [GND] on In2.Cu" -- both named by the
    board's corner, which says nothing. The real fault was a 33 mm2 strip of the B.Cu pour
    along the south edge, cut off from the rest of it by a track, with no via or through-hole
    pad in it; the In2 plane lay under the whole strip. A maze search has nothing to aim at
    there, and needs nothing: one via down to the plane joins it. An island that has a via
    or a through-hole pad of the net in it is already joined through that and is left alone.
    Clear of every other net's copper on every layer by `clr` past the via's ring, of every
    pad, and hole to hole."""
    r = RS.VIA_D / 2.0
    code = board.GetNetcodeFromNetname(net)
    cu = [L for L in board.GetEnabledLayers().CuStack()]
    at = lambda x, y: pcbnew.VECTOR2I(pcbnew.FromMM(x), pcbnew.FromMM(y))
    thru = [t.GetPosition() for t in board.GetTracks()
            if t.GetClass() == "PCB_VIA" and t.GetNetname() == net]
    thru += [q.GetPosition() for f in board.GetFootprints() for q in f.Pads()
             if q.GetNetname() == net and q.GetDrillSize().x > 0]
    holes = [(t.GetPosition(), pcbnew.ToMM(t.GetDrillValue()) / 2.0) for t in board.GetTracks()
             if t.GetClass() == "PCB_VIA"]
    holes += [(q.GetPosition(), pcbnew.ToMM(max(q.GetDrillSize().x, q.GetDrillSize().y)) / 2.0)
              for f in board.GetFootprints() for q in f.Pads() if q.GetDrillSize().x > 0]
    pads = [q for f in board.GetFootprints() for q in f.Pads()]
    others = [t for t in board.GetTracks() if t.GetNetname() != net]
    ozones = [z for z in board.Zones() if z.GetNetname() != net and not z.GetIsRuleArea()]
    # what an island may be stitched to: the plane's pour, or on a board without one, a piece
    # of the net's pour on another layer that something already goes through
    targets = []
    for z in board.Zones():
        if z.GetNetname() == net:
            for L in z.GetLayerSet().Seq():
                fill = z.GetFilledPolysList(L)
                for k in range(fill.OutlineCount()):
                    o = fill.Outline(k)
                    if board.GetLayerName(L) in plane or any(o.PointInside(t) for t in thru):
                        ps = pcbnew.SHAPE_POLY_SET()
                        ps.AddOutline(o)
                        targets.append((L, ps))

    def ring(ps, x, y, rr):
        return all(ps.Contains(at(x + dx * rr, y + dy * rr)) for dx, dy in
                   ((0, 0), (1, 0), (-1, 0), (0, 1), (0, -1), (.7, .7), (-.7, -.7), (.7, -.7), (-.7, .7)))

    # ⚠ A FILL TEST IS NOT A BAND WALL: a band's fill sits its zone clearance (0.5) inside the
    # outline, so a via clr (0.2) off the fill still knocks the refill back (frozen_wall)
    wall = frozen_wall.FrozenWall(board)

    def legal(x, y):
        p = at(x, y)
        reach = pcbnew.FromMM(r + clr)
        if wall and not wall.via_ok_mm(x, y, code, r):
            return False
        for h, hr in holes:
            if (pcbnew.ToMM(h.x) - x) ** 2 + (pcbnew.ToMM(h.y) - y) ** 2 < (hr + RS.VIA_DRILL / 2 + 0.3) ** 2:
                return False
        for L in cu:
            if any(t.IsOnLayer(L) and t.GetEffectiveShape(L).Collide(p, reach) for t in others):
                return False
            if any(q.IsOnLayer(L) and q.GetEffectiveShape(L).Collide(p, reach) for q in pads):
                return False
            if any(z.IsOnLayer(L) and z.GetFilledPolysList(L).Collide(p, reach) for z in ozones):
                return False
        return True

    laid = []
    for z in board.Zones():
        if z.GetNetname() != net:
            continue
        for L in z.GetLayerSet().Seq():
            if board.GetLayerName(L) in plane:
                continue
            fill = z.GetFilledPolysList(L)
            for k in range(fill.OutlineCount()):
                o = fill.Outline(k)
                if any(o.PointInside(t) for t in thru):
                    continue
                isl = pcbnew.SHAPE_POLY_SET()
                isl.AddOutline(o)
                bb = o.BBox()
                x0, y0 = pcbnew.ToMM(bb.GetX()), pcbnew.ToMM(bb.GetY())
                x1, y1 = pcbnew.ToMM(bb.GetRight()), pcbnew.ToMM(bb.GetBottom())
                cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
                pts = [(x0 + i * step, y0 + j * step) for i in range(int((x1 - x0) / step) + 1)
                       for j in range(int((y1 - y0) / step) + 1)]
                pts.sort(key=lambda q: (q[0] - cx) ** 2 + (q[1] - cy) ** 2)
                for x, y in pts:
                    if ring(isl, x, y, r + 0.05) and any(TL != L and ring(ps, x, y, r + 0.05)
                                                          for TL, ps in targets) \
                            and legal(x, y):
                        v = pcbnew.PCB_VIA(board)
                        v.SetPosition(at(x, y))
                        v.SetWidth(pcbnew.F_Cu, pcbnew.FromMM(RS.VIA_D))
                        v.SetDrill(pcbnew.FromMM(RS.VIA_DRILL))
                        v.SetNetCode(code)
                        board.Add(v)
                        thru.append(at(x, y))
                        holes.append((at(x, y), RS.VIA_DRILL / 2.0))
                        laid.append((round(x, 2), round(y, 2)))
                        break
    return laid


def _record(stem, closure):
    """Append one laid closure to <stem>.closures.json, for quality A23 to judge.

    ⚠ A CLOSURE IS NOT CLEAN BECAUSE IT CONNECTS (optical, 2026-11-05). After a decap moved,
    the board came back 0 open, 0 FAIL with +3V3D joined by 38.2 mm of track across a 2.4 mm
    gap, and FLASH_RX by 33.2 mm across 7.8 on another move: DRC and every check passed, so the
    robustness count read both as good boards.
    Each closure is written down with the straight distance between the two ends it joins,
    and A23 sets the length against it. A record whose copper is no longer on the board (a
    put-back attempt, prune_closures, an eco move) is ignored there, so this only appends."""
    path = stem + ".closures.json"
    try:
        with open(path, encoding="utf-8") as fh:
            got = json.load(fh)
    except (OSError, ValueError):
        got = []
    got.append(closure)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(got, fh, indent=1)


def _pad_layer(board, net, layer, pos):
    """The layer an SMD pad at `pos` is really on (a through-hole pad keeps `layer`).

    ⚠ A DRC ITEM FOR A PAD NAMES NO LAYER, and the default here was F.Cu -- so a search
    for a capacitor on the BACK ended on the front, over the pad, and reached it with a
    via drilled into a 0.56 mm land (quality A12, pi_cap 2026-10-04).
    """
    at = pcbnew.VECTOR2I(pcbnew.FromMM(pos[0]), pcbnew.FromMM(pos[1]))
    for f in board.GetFootprints():
        for q in f.Pads():
            if q.GetNetname() == net and q.GetDrillSize().x == 0 and q.HitTest(at):
                return "B.Cu" if q.IsOnLayer(pcbnew.B_Cu) else "F.Cu"
    return layer


LAST_STRANDED = False      # _lay: the last closure laid nothing (main does not count it)


def _lay(board, stem, net, res, width, layer_id, named, gap):
    """Lay one search result `res` = (runs, vias) for `net` at `width`, and record it as a
    closure of `gap` between the two ends `named`. Returns the track length laid."""
    runs, vias = res
    code = board.GetNetcodeFromNetname(net)
    # ⚠ TWO VIAS A TENTH OF A MILLIMETRE APART ARE ONE VIA. The maze can
    # return a layer change that immediately reverses -- F.Cu down to B.Cu
    # and back up, with a B.Cu run between them shorter than the drill. On
    # the watering-backpack board that put two LEVEL vias 0.067 mm apart and
    # two GATE_A vias 0.242 mm apart, against a 0.25 mm hole-to-hole
    # minimum. DRC reports it as hole_to_hole at "actual 0.0000 mm" -- the
    # holes do not merely crowd, they OVERLAP -- and grades it a WARNING, so
    # the error count stays at zero and nobody looks. A fab either rejects
    # the drill file or drills one ragged hole.
    #
    # So the via list is merged first and the track ends are snapped onto
    # whatever they merged into: one via still joins F.Cu to B.Cu at that
    # point, which is all the pair ever did, and the short run between them
    # collapses to nothing and is dropped. Snapping can only move a point by
    # less than the merge radius, and finish.py keeps this whole pass only
    # if DRC comes out strictly better, so a snap that hurt would be thrown
    # away rather than shipped.
    merge_r = RS.VIA_DRILL + 0.25
    # Seeded with the vias ALREADY on this net, because the hole the new one
    # crowds need not be another new one. The first version of this merged
    # only within close_last's own list and left a LEVEL via 0.0673 mm from
    # one the ROUTER had put down -- same violation, different neighbour.
    # Snapping onto an existing via is better than merging two new ones: the
    # layer transition is already there and already in the zones' pour.
    keep_v, snap = [], {}
    for _t in board.GetTracks():
        if isinstance(_t, pcbnew.PCB_VIA) and _t.GetNetname() == net:
            _p = _t.GetPosition()
            keep_v.append((pcbnew.ToMM(_p.x), pcbnew.ToMM(_p.y)))
    n_existing = len(keep_v)

    def _snap(q):
        for k in keep_v:
            if (q[0] - k[0]) ** 2 + (q[1] - k[1]) ** 2 < merge_r ** 2:
                return k
        return None

    for q in vias:
        k = _snap(q)
        if k is None:
            keep_v.append(q)
        else:
            snap[(round(q[0], 6), round(q[1], 6))] = k
    vias = keep_v[n_existing:]
    if len(vias) != len(res[1]):
        print("close_last: %s -- merged %d via(s) that would have overlapped "
              "a neighbouring hole (min %.2f mm)"
              % (net, len(res[1]) - len(vias), merge_r))

    def _pt(q):
        return snap.get((round(q[0], 6), round(q[1], 6)), q)

    length, laid = 0.0, []
    for L, pts in runs:
        pts = [_pt(q) for q in pts]
        for q0, q1 in zip(pts, pts[1:]):
            if q0 == q1:
                continue
            laid.append((L, round(q0[0], 4), round(q0[1], 4), round(q1[0], 4), round(q1[1], 4)))
            t = pcbnew.PCB_TRACK(board)
            t.SetStart(pcbnew.VECTOR2I(pcbnew.FromMM(q0[0]), pcbnew.FromMM(q0[1])))
            t.SetEnd(pcbnew.VECTOR2I(pcbnew.FromMM(q1[0]), pcbnew.FromMM(q1[1])))
            t.SetWidth(pcbnew.FromMM(width))
            t.SetLayer(layer_id[L])
            t.SetNetCode(code)
            board.Add(t)
            length += ((q1[0] - q0[0]) ** 2 + (q1[1] - q0[1]) ** 2) ** 0.5
    # ⚠ FINISH AT THE VIA'S CENTRE, NOT AT ITS RIM (optical +3V3A, 2026-10-04). Own-net
    # copper is free ground to the search, so a path aimed at a via stops at the first
    # cell that touches its ring: the track ended 0.30 mm from the centre of a 0.60 mm
    # via, joined by the 0.1 mm its round end overlaps the ring. DRC calls that
    # connected; it is a sliver, and the quality pass's own walk (which joins a track
    # to a via at the via's centre) read the rail as cut in two.
    _own_vias = [(pcbnew.ToMM(t.GetPosition().x), pcbnew.ToMM(t.GetPosition().y),
                  pcbnew.ToMM(t.GetWidth(pcbnew.F_Cu)) / 2.0)
                 for t in board.GetTracks()
                 if t.GetClass() == "PCB_VIA" and t.GetNetname() == net]
    _flat = [(L, q) for L, pts in runs for q in pts]
    for L, q in (_flat[0], _flat[-1]) if _flat else ():
        for vx, vy, vr in _own_vias:
            d = ((q[0] - vx) ** 2 + (q[1] - vy) ** 2) ** 0.5
            if 0.005 < d <= vr + width / 2.0:
                t = pcbnew.PCB_TRACK(board)
                t.SetStart(pcbnew.VECTOR2I(pcbnew.FromMM(q[0]), pcbnew.FromMM(q[1])))
                t.SetEnd(pcbnew.VECTOR2I(pcbnew.FromMM(vx), pcbnew.FromMM(vy)))
                t.SetWidth(pcbnew.FromMM(width))
                t.SetLayer(layer_id[L])
                t.SetNetCode(code)
                board.Add(t)
                break
    # ⚠ NO VIA IN A THROUGH-HOLE PAD OF THE SAME NET (pi_cap, 2026-10-04). The search
    # is told which layer each end is on, and a DRC "PTH pad" item names F.Cu whatever
    # layer the route arrives on -- so a path that came in on B.Cu changed layer AT the
    # pin, and the via it dropped there was a second hole drilled through the pin's own
    # (quality A12: hole to hole -0.65 mm). The plated barrel is already the layer
    # change; the two runs meet at its centre without one.
    barrels = [(pcbnew.ToMM(q.GetPosition().x), pcbnew.ToMM(q.GetPosition().y),
                pcbnew.ToMM(min(q.GetSize().x, q.GetSize().y)) / 2.0)
               for f in board.GetFootprints() for q in f.Pads()
               if q.GetNetname() == net and q.GetDrillSize().x > 0]
    # ...and the same for a via the net already has (motor_ctrl PG_5V, 2026-10-04): a
    # search started FROM an escape via on one layer and changing to another beside it
    # dropped its own via 0.02 mm from the first -- two holes 0.28 mm into each other.
    barrels += [(pcbnew.ToMM(t.GetPosition().x), pcbnew.ToMM(t.GetPosition().y),
                 RS.VIA_D) for t in board.GetTracks()
                if t.GetClass() == "PCB_VIA" and t.GetNetname() == net]
    # ⚠ ...AND A LAYER CHANGE THAT BORROWS A BARREL HAS TO REACH IT ON BOTH LAYERS
    # (optical +3V3A, 2026-10-04). The path left an escape via on In2, stepped 0.30 mm
    # and changed to B.Cu; its own via was dropped as above, which left the B.Cu run
    # starting 0.30 mm from the barrel that was now carrying it -- joined by overlap
    # with the ring, a sliver DRC accepts. Each run that turned at a dropped via gets
    # a stub to the centre of the barrel that replaced it.
    kept = []
    for vx, vy in vias:
        hit = [(bx, by) for bx, by, br in barrels
               if (vx - bx) ** 2 + (vy - by) ** 2 <= br * br]
        if not hit:
            kept.append((vx, vy))
            continue
        bx, by = min(hit, key=lambda c: (vx - c[0]) ** 2 + (vy - c[1]) ** 2)
        for L, pts in runs:
            near = lambda q, x, y: abs(q[0] - x) < 0.003 and abs(q[1] - y) < 0.003
            if (any(near(q, vx, vy) for q in pts)
                    and not any(near(q, bx, by) for q in pts)
                    and (vx - bx) ** 2 + (vy - by) ** 2 > 1e-6):
                t = pcbnew.PCB_TRACK(board)
                t.SetStart(pcbnew.VECTOR2I(pcbnew.FromMM(vx), pcbnew.FromMM(vy)))
                t.SetEnd(pcbnew.VECTOR2I(pcbnew.FromMM(bx), pcbnew.FromMM(by)))
                t.SetWidth(pcbnew.FromMM(width))
                t.SetLayer(layer_id[L])
                t.SetNetCode(code)
                board.Add(t)
    vias = kept
    for vx, vy in vias:
        v = pcbnew.PCB_VIA(board)
        v.SetPosition(pcbnew.VECTOR2I(pcbnew.FromMM(vx), pcbnew.FromMM(vy)))
        v.SetWidth(pcbnew.F_Cu, pcbnew.FromMM(RS.VIA_D))
        v.SetDrill(pcbnew.FromMM(RS.VIA_DRILL))
        v.SetNetCode(code)
        board.Add(v)
    # ⚠ A CLOSURE THAT LAYS NOTHING CLOSED NOTHING (connector_board d15 rerouted, 2026-11-15):
    # J2.2 (GND) sat in a 22 mm2 island of the F.Cu pour that LEV_L / LEV_H / PED_H had fenced
    # off; the search walked the net's own pour cells to the plane, laid 0 mm and 0 vias, and
    # this printed "closed" while DRC kept the item open. The model's pour is the outline, not
    # the fill KiCad makes: with nothing laid, say STRANDED and do not count it.
    global LAST_STRANDED
    LAST_STRANDED = length < 1e-3 and not vias and not laid
    if LAST_STRANDED:
        print("close_last: %s STRANDED between (%.2f, %.2f) and (%.2f, %.2f): the only way found runs "
              "through the net's own pour, whose fill does not join them there -- NOT closed (move a "
              "track off the patch, or give the pad its own via)"
              % (net, named[0][1][0], named[0][1][1], named[1][1][0], named[1][1][1]))
        return length
    print("close_last: %s closed with %.2f mm over %s and %d via(s)"
          % (net, length, "/".join(L for L, _p in runs), len(vias)))
    _record(stem, {"net": net, "a": [round(c, 3) for c in named[0][1]],
                   "b": [round(c, 3) for c in named[1][1]], "gap": round(gap, 3),
                   "length": round(length, 3), "tracks": laid})
    return length


CLOSE_MAX_GAP_MM = float(os.environ.get("CLOSE_MAX_GAP_MM", "15.0"))   # longer is the router's (see main)
RIP_MAX = 6                   # nets close_last may take up for one closure
RIP_TOTAL = 9                 # ...and in all, counting those that must move to rejoin them


def _pieces(board, B, rip, layers, layer_id):
    """What taking up the copper `rip` (uuids) leaves of net B: (anchors, stubs).

    anchors = [(piece, layer, point)]: where ripped copper met a piece of B that keeps a pad;
    stubs = uuids of kept copper left in a piece with no pad, which goes with the ripped."""
    mm = lambda p: (pcbnew.ToMM(p.x), pcbnew.ToMM(p.y))
    eps = 0.005
    same = lambda p, q: abs(p[0] - q[0]) < eps and abs(p[1] - q[1]) < eps
    items = [t for t in board.GetTracks() if t.GetNetname() == B]
    pads = [q for f in board.GetFootprints() for q in f.Pads() if q.GetNetname() == B]
    kept = [t for t in items if t.m_Uuid.AsString() not in rip]
    nodes = [("t", t) for t in kept] + [("p", q) for q in pads]
    up = list(range(len(nodes)))

    def find(i):
        while up[i] != i:
            up[i] = up[up[i]]
            i = up[i]
        return i

    def ends(nd):
        k, o = nd
        if k == "p":
            return []
        if o.GetClass() == "PCB_VIA":
            return [(None, mm(o.GetPosition()))]
        return [(o.GetLayerName(), mm(o.GetStart())), (o.GetLayerName(), mm(o.GetEnd()))]

    def on(nd, L, p):
        """Does node `nd` take copper at point p on layer L (None = any layer)?"""
        k, o = nd
        if k == "p":
            return o.HitTest(pcbnew.VECTOR2I(pcbnew.FromMM(p[0]), pcbnew.FromMM(p[1]))) and (
                L is None or o.GetDrillSize().x > 0 or o.IsOnLayer(layer_id.get(L, -1)))
        return any((L is None or L2 is None or L == L2) and same(p, q) for L2, q in ends(nd))
    for i, nd in enumerate(nodes):
        for L, p in ends(nd):
            for j in range(len(nodes)):
                if j != i and on(nodes[j], L, p):
                    up[find(i)] = find(j)
    padded = {find(i) for i, nd in enumerate(nodes) if nd[0] == "p"}
    stubs = {nd[1].m_Uuid.AsString() for i, nd in enumerate(nodes)
             if nd[0] == "t" and find(i) not in padded}
    anchors = []
    for t in items:
        if t.m_Uuid.AsString() not in rip:
            continue
        pts = ([(None, mm(t.GetPosition()))] if t.GetClass() == "PCB_VIA"
               else [(t.GetLayerName(), mm(t.GetStart())), (t.GetLayerName(), mm(t.GetEnd()))])
        for L0, p in pts:
            seen = set()
            for i, nd in enumerate(nodes):
                if find(i) in padded and on(nd, L0, p) and find(i) not in seen:
                    L = L0
                    if L is None:               # a ripped via: its kept neighbour's layer
                        if nd[0] == "p":
                            L = "F.Cu" if nd[1].IsOnLayer(pcbnew.F_Cu) else "B.Cu"
                        else:
                            Ls = [L2 for L2, q in ends(nd) if L2 and same(p, q)]
                            L = Ls[0] if Ls else None
                    if L in layers:
                        anchors.append((find(i), L, p))
                        seen.add(find(i))
                    if L0 is not None or not VIA_ANCHORS:
                        break
    return anchors, stubs


def _rip_one(board, stem, net, model, layers, layer_id, named, gap, tries, close_w, deadline,
             stay=frozenset(), first=(), sc=1.0, nw=None):
    """No path for `net`: find the path that crosses the fewest other nets' copper, take up
    what it runs into, lay `net`, and join each net taken up again round it. Returns
    (board, 1) on success, or the board as it was and 0.

    ⚠ THE LAST OPEN NET IS WALLED IN, NOT UNROUTABLE (output_panel, 2026-11-08). Pin 34 for
    ROLE_INT_N took the board to 9 of 11 nudged reroutes, and the two failures were one net
    each -- POT_CS on one route, I2S_WS on another -- with "no path" round the MCU's north
    pins, where the router had already laid its neighbours. Every per-net cure tried (declared
    escapes) moved the failure to another net. What a router does about that is rip-up and
    reroute, and close_last had none. Taking up ONE net was tried first and opened nothing:
    POT_CS's shortest way through crossed seven. So the search is told the other signal nets'
    track is soft -- crossable at a cost -- and finds the way through the fewest; only the
    segments and vias that path runs into are taken up; each net they belonged to is joined
    again by the same maze (each joint a closure A23 judges, like any other); and if any will
    not join, or more than RIP_MAX nets would have to move, the board is put back as it was.
    Only narrow signal nets are soft: no pour net, no net with a width of its own
    (close_widths), no net with track over 0.3 mm anywhere."""
    import copy
    import shutil
    import time as _time
    mm = lambda p: (pcbnew.ToMM(p.x), pcbnew.ToMM(p.y))
    pour = {z.GetNetname() for z in board.Zones()}
    wide = {s["net"] for s in model.segs if s["half"] * 2.0 > 0.3 + 1e-6}
    # a matched or frozen net (a USB pair, a length group) is laid as a set: never taken up
    notes = json.load(open(stem + ".board.json", encoding="utf-8"))
    fixed = set(notes.get("frozen_nets", ())) | set(notes.get("net_widths", {}) or {})
    # A supply on narrow track with no pour MAY move (output_panel RR_8, 2026-11-08: +3V3 at
    # 0.25 mm through the corridor inside U1's pin ring was the whole wall round I2S_WS). It is
    # joined again at the width it had, and every joint is held to the A23 detour limits below,
    # so it comes back no thinner and no longer than the closure rule allows any net.
    q = notes.get("quality", {}) or {}
    ratio, excess = float(q.get("closure_ratio", 1.5)), float(q.get("closure_excess", 10.0))
    per_net = q.get("closure_limits", {}) or {}

    def too_long(n, length, g):
        """Would A23 fail this joint? Then it is not a closure worth the move."""
        lim = per_net.get(n)
        if lim is not None:
            return length > float(lim["ratio"]) * g + 1e-9 or length > float(lim["max_mm"]) + 1e-9
        return length > ratio * g and length - g > excess
    for g in list(notes.get("match") or ()) + list(notes.get("diff_pairs") or ()):
        fixed |= set(g.get("nets", ()) if isinstance(g, dict) else g)
    moved = set()           # nets taken up so far: laid again, never taken up twice
    softnet = lambda n: (n and n != net and n not in pour and n not in close_w and n not in wide
                         and n not in fixed and n not in stay and n not in moved)

    def search(m, ends, w):
        """The way from one end to the other through the fewest soft nets' copper."""
        hard = copy.copy(m)
        hard.segs = [s for s in m.segs if not softnet(s["net"])]
        hard.vias = [v for v in m.vias if not softnet(v["net"])]
        hard._vn_key = None
        soft = copy.copy(m)
        soft.segs = [s for s in m.segs if softnet(s["net"])]
        soft.vias = [v for v in m.vias if softnet(v["net"])]
        soft.pads, soft.edges, soft.keepouts = [], [], []
        soft.frozen = []          # a frozen power band is never ripped: it stays in `hard`
        for (l1, p1), (l2, p2), step in ends:
            if _clock() > deadline:
                return None
            r = RS.maze3d(hard, _lays(net, layers, l1, l2), p1, l1, p2, l2, w=w, step=step, reach=REACH,
                          soft=soft, soft_cost=sc)
            if r is not None:
                return r
        return None

    def hits(res, w):
        """uuids and nets of the soft copper the path `res` (laid at width w) runs into."""
        runs, pvias = res
        path = [(L, q0, q1) for L, pts in runs for q0, q1 in zip(pts, pts[1:])]
        clr = RS.RULE_CLEAR + 0.02
        hw, vr = w / 2.0, RS.VIA_D / 2.0

        def hit(t):
            if t.GetClass() == "PCB_VIA":
                c, r = mm(t.GetPosition()), pcbnew.ToMM(t.GetWidth(pcbnew.F_Cu)) / 2.0
                return (any(RS._d_pt_seg(c[0], c[1], q0[0], q0[1], q1[0], q1[1]) < r + hw + clr
                            for _L, q0, q1 in path)
                        or any(math.hypot(c[0] - v[0], c[1] - v[1]) < r + vr + clr for v in pvias))
            a, b = mm(t.GetStart()), mm(t.GetEnd())
            h, L = pcbnew.ToMM(t.GetWidth()) / 2.0, t.GetLayerName()
            return (any(L == L2 and RS._d_seg_seg(a[0], a[1], b[0], b[1], q0[0], q0[1], q1[0], q1[1])
                        < h + hw + clr for L2, q0, q1 in path)
                    or any(RS._d_pt_seg(v[0], v[1], a[0], a[1], b[0], b[1]) < h + vr + clr
                           for v in pvias))
        rip, nets = set(), {}
        for t in board.GetTracks():
            if softnet(t.GetNetname()) and hit(t):
                rip.add(t.m_Uuid.AsString())
                nets.setdefault(t.GetNetname(), []).append(t)
        return rip, nets

    def take_up(rip, nets):
        """Plan each net's rejoin, then cut `rip` (and the stubs it strands) from the file."""
        nonlocal board
        plan = []
        for B in sorted(nets):
            anchors, stubs = _pieces(board, B, rip, layers, layer_id)
            rip |= stubs
            widths = [pcbnew.ToMM(t.GetWidth()) for t in nets[B] if t.GetClass() != "PCB_VIA"]
            plan.append((B, anchors, max(WIDTH, min(widths)) if widths else WIDTH))
        moved.update(nets)
        # ⚠ TAKEN UP IN THE FILE, NOT THROUGH board.Remove: after removing seven items through
        # SWIG the board handed back raw proxies ('SwigPyObject' has no GetNetcodeFromNetname)
        # and the script died with the copper gone. The blocks are cut from the saved text by
        # uuid and the board is read back fresh.
        board.Save(stem + ".kicad_pcb")
        txt = open(stem + ".kicad_pcb", encoding="utf-8", newline="").read()
        txt = re.sub(r"\n\t\((?:segment|via|arc)\b.*?\n\t\)",
                     lambda m_: "" if any(u in m_.group(0) for u in rip) else m_.group(0), txt,
                     flags=re.S)
        open(stem + ".kicad_pcb", "w", encoding="utf-8", newline="").write(txt)
        board = pcbnew.LoadBoard(stem + ".kicad_pcb")
        return plan

    # ⚠ THE DEADLINE HOLDS INSIDE A RIP TOO (motor_ctrl from footprints, f10, 2026-11-12):
    # the budget was checked between tries, the maze inside one respected it, but the
    # through-other-nets `search` it falls back to did not -- once past the deadline every
    # join skipped the maze and went straight to an unbounded search. Twelve take-up / put-back
    # rounds on CAN1_TX ran finish to 40186 s (11 h) for the same 1 unconnected. Past the
    # deadline nothing new is searched: the rip is given up and the board put back.
    if _clock() > deadline:
        print("close_last: %s -- out of time before the way through was looked for" % net)
        return board, 0
    W_ = nw or WIDTH            # a power net is laid at the width its current needs
    res = search(model, tries, W_)
    if res is None:
        print("close_last: %s -- no path even through other nets' track" % net)
        return board, 0
    rip, nets = hits(res, W_)
    if len(nets) > RIP_MAX:
        print("close_last: %s -- the way through crosses %d nets (%s), more than %d"
              % (net, len(nets), ", ".join(sorted(nets)), RIP_MAX))
        return board, 0
    print("close_last: %s -- taking up %s to get through" % (net, ", ".join(sorted(nets)) or "nothing"))
    shutil.copy(stem + ".kicad_pcb", stem + ".rip.kicad_pcb")
    rec = stem + ".closures.json"
    had_rec = os.path.isfile(rec)
    if had_rec:
        shutil.copy(rec, rec + ".rip")
    todo = take_up(rip, nets)
    ok, stuck = True, None
    if too_long(net, _lay(board, stem, net, res, W_, layer_id, named, gap), gap):
        print("close_last: %s -- the way through is longer than A23 allows" % net)
        ok = False
    # ⚠ A NET TAKEN UP MAY ITSELF BE WALLED IN BY THE NEW ONE (output_panel RR_8, 2026-11-08):
    # I2S_WS went through, and I2S_SDI, then SWCLK, then RELAY found no way back round it on
    # three tries. Each net that will not join gets the same treatment as the first -- the
    # way through the fewest others, what it runs into taken up and queued -- until
    # RIP_TOTAL nets have moved; past that the board is put back.
    todo.sort(key=lambda p: (first.index(p[0]) if p[0] in first else len(first), len(p[1])))
    while todo and ok:
        B, anchors, wb = todo.pop(0)
        joined = {anchors[0][0]} if anchors else set()
        while any(a[0] not in joined for a in anchors):
            board.Save(stem + ".kicad_pcb")
            mb = _pour_guard(RS.Board(stem, B))
            a, b = min(((a, b) for a in anchors if a[0] in joined for b in anchors
                        if b[0] not in joined),
                       key=lambda ab: math.hypot(ab[0][2][0] - ab[1][2][0], ab[0][2][1] - ab[1][2][1]))
            r2 = None
            for step in (RS.MAZE_STEP, 0.05):
                if _clock() > deadline:
                    break
                r2 = RS.maze3d(mb, _lays(B, layers, a[1], b[1]), a[2], a[1], b[2], b[1], w=wb, step=step, reach=REACH)
                if r2 is not None:
                    break
            if r2 is None and _clock() > deadline:
                print("close_last: %s -- out of time joining it again round %s" % (B, net))
                stuck, ok = B, False
                break
            if r2 is None:
                r2 = search(mb, [((a[1], a[2]), (b[1], b[2]), RS.MAZE_STEP),
                                 ((a[1], a[2]), (b[1], b[2]), 0.05)], wb)
                more = hits(r2, wb) if r2 is not None else None
                if more is None or len(moved) + len(more[1]) > RIP_TOTAL:
                    print("close_last: %s would not join again round %s%s" % (B, net, "" if more is None
                          else " (would move %s too)" % ", ".join(sorted(more[1]))))
                    stuck, ok = B, False
                    break
                print("close_last: %s -- taking up %s to join again"
                      % (B, ", ".join(sorted(more[1])) or "nothing"))
                todo += take_up(*more)
            g = math.hypot(a[2][0] - b[2][0], a[2][1] - b[2][1])
            if too_long(B, _lay(board, stem, B, r2, wb, layer_id, ((a[1], a[2]), (b[1], b[2])), g), g):
                print("close_last: %s joins again only longer than A23 allows" % B)
                stuck, ok = B, False
                break
            joined.add(b[0])
    if ok and RIP_VERIFY:
        zs = {net} | set(moved)
        after = _count(board, zs)
        before = _count(pcbnew.LoadBoard(stem + ".rip.kicad_pcb"), zs)
        if after is not None and before is not None and after >= before:
            print("close_last: %s -- the board says %d unconnected after taking up %s, %d before: "
                  "not joined" % (net, after, ", ".join(sorted(moved)), before))
            ok = False
    if ok and POUR_GUARD == "2":
        _pts = [q for _L, pts in res[0] for q in pts] + list(res[1])
        _box = (min(q[0] for q in _pts) - 3, min(q[1] for q in _pts) - 3,
                max(q[0] for q in _pts) + 3, max(q[1] for q in _pts) + 3)
        if _power_hurt(stem + ".rip.kicad_pcb", board, _box, net):
            ok = False
    if ok:
        board.Save(stem + ".kicad_pcb")
        os.remove(stem + ".rip.kicad_pcb")
        if had_rec:
            os.remove(rec + ".rip")
        print("close_last: %s closed by taking up %s and joining it again"
              % (net, ", ".join(sorted(moved)) or "nothing"))
        return board, 1
    print("close_last: %s -- putting the board back as it was" % net)
    shutil.copy(stem + ".rip.kicad_pcb", stem + ".kicad_pcb")
    os.remove(stem + ".rip.kicad_pcb")
    if had_rec:
        shutil.copy(rec + ".rip", rec)
        os.remove(rec + ".rip")
    elif os.path.isfile(rec):
        os.remove(rec)
    board = pcbnew.LoadBoard(stem + ".kicad_pcb")
    _RESTORES[net] = _RESTORES.get(net, 0) + 1
    if MAX_RESTORES and _RESTORES[net] >= MAX_RESTORES:
        print("close_last: %s -- put back %d times, left open this pass" % (net, _RESTORES[net]))
        return board, 0
    # the net that would not join goes first next time, before the others take its room
    # (RR_8: SWCLK, joined last, found every way out filled by the three joined before it);
    # if it is already first it stays where it is and the way through is looked for again
    if stuck and stuck not in first and len(first) < 3 and _clock() < deadline:
        return _rip_one(board, stem, net, model, layers, layer_id, named, gap, tries, close_w,
                        deadline, stay, first + (stuck,), sc, nw=nw)
    if stuck and len(stay) < 4 and _clock() < deadline:
        return _rip_one(board, stem, net, model, layers, layer_id, named, gap, tries, close_w,
                        deadline, stay | {stuck}, first, sc, nw=nw)
    return board, 0


# ⚠ THE GUARD SIZES A BREAK BY THE CURRENT THAT CROSSES IT, NOT THE NET'S BIGGEST PATH
# (brain_board fold7d, 2026-11-26). Sized by the net's max, VIN_BRAIN's 6.5 A asked 2.70 mm
# of every joint, and six were left open as CAN'T CARRY -- C202.1, C97.1, C248.1 (caps),
# U16.8/9 (sense), D201.1 / D212.1 (TVS): branches no stated current flows through, while
# the 6.5 A trunk R112.2>Q202.3 was already joined. DRC's unconnected pairs are the
# ratsnest, a tree over the net's copper islands, so the current through one break is the
# sum of the quality.power_paths whose ends fall on opposite sides of that tree edge. A
# break with an end that cannot be placed on an island keeps the net's max (unjudged).
def _island_pads(board, conn, net, it):
    p = pcbnew.VECTOR2I(pcbnew.FromMM(it["pos"]["x"]), pcbnew.FromMM(it["pos"]["y"]))
    tol = pcbnew.FromMM(0.005)
    o = None
    for f in board.GetFootprints():
        for q in f.Pads():
            if q.GetNetname() == net and q.HitTest(p):
                o = q
                break
        if o is not None:
            break
    if o is None:
        for t in board.GetTracks():
            if t.GetNetname() != net:
                continue
            ends = (t.GetPosition(),) if t.GetClass() == "PCB_VIA" else (t.GetStart(), t.GetEnd())
            if any((e - p).EuclideanNorm() <= tol for e in ends):
                o = t
                break
    if o is None:
        for z in board.Zones():
            if z.GetNetname() == net and any(z.HitTestFilledArea(L_, p) for L_ in z.GetLayerSet().Seq()):
                o = z
                break
    if o is None:
        return None
    seen, todo, pads = {o.m_Uuid.AsString()}, [o], set()
    while todo:
        x = todo.pop()
        if x.GetClass() == "PAD":
            pads.add("%s.%s" % (x.GetParentFootprint().GetReference(), x.GetNumber()))
        for y in conn.GetConnectedItems(x):
            k = y.m_Uuid.AsString()
            if k not in seen and y.GetNetname() == net:
                seen.add(k)
                todo.append(y)
    return frozenset(pads) or None


def _cut_amps(board, net, pads, paths):
    """The stated current between a pour island (its pads, and those its tracks reach) and the
    rest of the net: the quality.power_paths with an end on each side.

    ⚠ A ZONE-TO-ZONE BREAK WAS SIZED AT THE NET'S BIGGEST CURRENT (brain_board fold11/12,
    2026-11-27). DRC names both ends of an island break by one zone corner, _island_pads
    finds no copper there, and the break kept the net's max: BST_SW's 6.5 A asked 2.70 mm
    (6.15 inner) to join U220.18 -- the LM5122's SW pin, the high-side gate drive's return,
    which carries the driver's gate charge, not switch current -- and it was left open as
    CAN'T CARRY. The island is placed by _island_retarget, so its current is judged too."""
    board.BuildConnectivity()
    conn = board.GetConnectivity()
    by = {"%s.%s" % (f.GetReference(), q.GetNumber()): q for f in board.GetFootprints()
          for q in f.Pads() if q.GetNetname() == net}
    todo = [by[k] for k in pads if k in by]
    seen = {x.m_Uuid.AsString() for x in todo}
    left = set()
    while todo:
        x = todo.pop()
        if x.GetClass() == "PAD":
            left.add("%s.%s" % (x.GetParentFootprint().GetReference(), x.GetNumber()))
        for y in conn.GetConnectedItems(x):
            k = y.m_Uuid.AsString()      # pads, tracks and vias only: the pour is what is split
            if k not in seen and y.GetNetname() == net and y.GetClass() != "ZONE":
                seen.add(k)
                todo.append(y)
    del conn
    amps = 0.0
    for p_ in paths:
        if p_["net"] != net or not float(p_.get("amps", 0) or 0) > 0:
            continue
        ends = [p_["from"]] + (p_["to"] if isinstance(p_["to"], list) else [p_["to"]])
        ends = [e for x in ends for e in x.split("+")]
        if any(e in left for e in ends) and any(e not in left for e in ends):
            amps += float(p_["amps"])
    print("close_last: %s island %s carries %.2f A of stated current"
          % (net, ",".join(sorted(left))[:40], amps))
    return amps


def _break_amps(board, todo, raw, paths):
    """The stated current through each todo break (None = unjudged: use the net's max)."""
    paths = [p_ for p_ in paths if float(p_.get("amps", 0) or 0) > 0]
    pnets = {p_["net"] for p_ in paths}
    out = [None] * len(todo)
    if not pnets:
        return out
    board.BuildConnectivity()
    conn = board.GetConnectivity()
    sides = {}
    for k, (t, (ia, ib)) in enumerate(zip(todo, raw)):
        if t[0] in pnets:
            a, b = _island_pads(board, conn, t[0], ia), _island_pads(board, conn, t[0], ib)
            if a and b:
                sides[k] = (a, b)
    del conn
    for k, (A, B) in sides.items():
        net = todo[k][0]
        es = [(j, s_) for j, s_ in sides.items() if todo[j][0] == net and j != k]
        comp, grow = {A}, True
        while grow:
            grow = False
            for _j, (X, Y) in es:
                for P_, Q_ in ((X, Y), (Y, X)):
                    if P_ in comp and Q_ not in comp:
                        comp.add(Q_)
                        grow = True
        left = set().union(*comp)
        amps = 0.0
        for p_ in paths:
            if p_["net"] != net:
                continue
            ends = [p_["from"]] + (p_["to"] if isinstance(p_["to"], list) else [p_["to"]])
            if any(e in left for e in ends) and any(e not in left for e in ends):
                amps += float(p_["amps"])
        out[k] = amps
        print("close_last: %s break %s | %s carries %.2f A of stated current"
              % (net, ",".join(sorted(A))[:40], ",".join(sorted(B))[:40], amps))
    return out


def main(stem):
    d = json.load(open(stem + ".finish.drc.json", encoding="utf-8"))
    todo, raw = [], []
    for u in d.get("unconnected_items", []):
        if len(u.get("items", [])) != 2:
            continue
        (na, la, pa, ta), (nb, lb, pb, tb) = _ends(u["items"][0]), _ends(u["items"][1])
        if na and na == nb:
            za, zb = (i["description"].startswith("Zone") for i in u["items"][:2])
            todo.append((na, la, pa, ta, lb, pb, tb, za, zb))
            raw.append(u["items"][:2])
    # nets finish.py asks to leave alone on this attempt: a closure of theirs broke a rule
    # last time, and one bad closure must not cost the board the good ones (see finish.py)
    skip = {s for s in os.environ.get("CLOSE_LAST_SKIP", "").split(",") if s}
    if skip:
        print("close_last: leaving %s open on this attempt" % ", ".join(sorted(skip)))
        keep = [k for k, t in enumerate(todo) if t[0] not in skip]
        todo, raw = [todo[k] for k in keep], [raw[k] for k in keep]
    if not todo:
        print("close_last: nothing to close")
        return 0
    board = pcbnew.LoadBoard(stem + ".kicad_pcb")
    layer_id = {L: board.GetLayerID(L) for L in LAYERS}
    have = {L for L in LAYERS if board.IsLayerEnabled(layer_id[L])}
    _notes = json.load(open(stem + ".board.json", encoding="utf-8"))
    plane = set(_notes.get("plane_layers", ()))
    # ⚠ A RAIL IS NOT CLOSED AT SIGNAL WIDTH IF THE BOARD SAYS HOW WIDE IT WANTS IT
    # (optical +3V3A, 2026-10-04). The net left open was the only feed from an LDO to
    # fifteen analog parts, and this file joined it with 23 mm of 0.2 mm track: connected,
    # DRC-clean, and the whole rail through a hair. BOARD_NOTES["close_widths"] =
    # {net: mm} asks for a width; if no path exists at it the search falls back to WIDTH
    # and SAYS SO, because an open net is still worse than a thin one.
    close_w = _notes.get("close_widths", {}) or {}
    amps_of = {}
    for _p in ((_notes.get("quality") or {}).get("power_paths") or ()):
        amps_of[_p["net"]] = max(amps_of.get(_p["net"], 0.0), float(_p.get("amps", 0) or 0))
    _GUARD_NETS.update(n for n, a in amps_of.items() if a > 0)
    brk_amps = _break_amps(board, todo, raw, (_notes.get("quality") or {}).get("power_paths") or ())
    if POUR_GUARD == "2":
        global _REQ
        from quality import required_width_mm as _rw
        _REQ = (_rw, _notes.get("quality") or {})
        _one = _rw(1.0, "F.Cu", _REQ[1])
        _SCALE.update({k: (1.0 if L in ("F.Cu", "B.Cu") else _one / _rw(1.0, L, _REQ[1]))
                       for k, L in _CU})
        for _p in ((_notes.get("quality") or {}).get("power_paths") or ()):
            if float(_p.get("amps", 0) or 0) > 0:
                _t = _p["to"][0] if isinstance(_p["to"], list) else _p["to"]
                _PATHS.append(dict(_p, _name="%s %s>%s" % (_p["net"], _p["from"], _t)))
    if amps_of:
        from copper import drawn_width_mm as _drawn_w     # the need + one raster step (copper.py)
        _qn = _notes.get("quality") or {}
    layers = [L for L in LAYERS if L in have and L not in plane]
    _NET_LAYERS.update({n: set(v) for n, v in (_notes.get("net_layers") or {}).items()})
    made, stitched = 0, set()
    # ⚠ THE SEARCH HAS A CLOCK (optical, 2026-10-05). Ten open nets on a 188 mm board took
    # this file past an hour, silently, on a route whose real fault was a placement that
    # left four of them open in the first place. A closing step that runs longer than the
    # router is not finishing a board, it is hiding one that needs another look: after
    # CLOSE_LAST_BUDGET_S (default 20 minutes) the nets not yet reached are left open
    # and named.
    import time as _time
    _t0 = _clock()
    _budget = float(os.environ.get("CLOSE_LAST_BUDGET_S", "1200"))
    for _i, (net, la, pa, ta, lb, pb, tb, za, zb) in enumerate(todo):
        if _clock() - _t0 > _budget:
            print("close_last: out of time after %.0f s -- left open: %s"
                  % (_clock() - _t0, ", ".join(t[0] for t in todo[_i:])))
            break
        _end = _t0 + _budget
        if NET_SHARE > 0:
            _left = _end - _clock()
            _end = min(_end, _clock() + max(NET_SHARE_MIN_S, NET_SHARE * _left / (len(todo) - _i)))
        # zone to zone: an island nothing goes through, joined to the plane by a via
        # ⚠ ONCE PER NET, THEN ROUTED (optical fold, 2026-11-11): every later zone-to-zone
        # item on a net already stitched was skipped outright, so a pour sliver round U7.1/2
        # that the stitcher had no room to drill stayed open beside a GND via 1.1 mm away.
        # After the one stitching pass, what is still open is closed like any other pair.
        if za and zb and net not in stitched:
            stitched.add(net)
            n0 = _open_count(board, net)
            laid = _stitch_islands(board, net, plane)
            if laid:
                made += 1
                print("close_last: %s -- %d pour island(s) stitched to the plane at %s"
                      % (net, len(laid), laid))
                n1 = _open_count(board, net)
                if n0 is None or n1 is None or n1 < n0:
                    continue
                print("close_last: %s -- still open after stitching: routing it" % net)
        # an island of the net's own pour that DRC named at one point (see _island_retarget)
        if za and zb and abs(pa[0] - pb[0]) + abs(pa[1] - pb[1]) < 0.05:
            rt = _island_retarget(board, net, la, pa)
            if rt:
                (la, pa), (lb, pb), _ipads = rt
                za = zb = ta = tb = False
                if brk_amps[_i] is None and _ipads:
                    brk_amps[_i] = _cut_amps(board, net, _ipads,
                                             (_notes.get("quality") or {}).get("power_paths") or ())
                print("close_last: %s -- pour island at (%.2f, %.2f): joining it from (%.2f, %.2f) "
                      "to the net's copper at (%.2f, %.2f) on %s" % (net, rt[0][1][0], rt[0][1][1],
                                                                       pa[0], pa[1], pb[0], pb[1], lb))
        # a zone end goes to its copper nearest the other end
        if za and not zb:
            pa = _zone_point(board, net, la, pb) or pa
        if zb and not za:
            pb = _zone_point(board, net, lb, pa) or pb
        if ta:
            la, pa = _free_end(board, net, la, pa, pb)
        else:
            la = _pad_layer(board, net, la, pa)
        if tb:
            lb, pb = _free_end(board, net, lb, pb, pa)
        else:
            lb = _pad_layer(board, net, lb, pb)
        if la not in layers or lb not in layers:
            print("close_last: %s ends on a layer this does not route (%s / %s)"
                  % (net, la, lb))
            continue
        # ⚠ A LONG GAP IS A ROUTER OPEN, NOT A CLOSURE (motor_ctrl f27, 2026-11-12): CAN1_TX /
        # CAN1_RX left open across ~33 mm, and the rip-up maze spent 829 + 453 s laying 34-46 mm
        # detours through four other nets -- the finish went 650 -> 1496 s. This step joins
        # the last short breaks a route leaves; a gap over CLOSE_MAX_GAP_MM is named and left
        # for placement and the router.
        _g = ((pa[0] - pb[0]) ** 2 + (pa[1] - pb[1]) ** 2) ** 0.5
        if _g > CLOSE_MAX_GAP_MM:
            print("close_last: %s -- ROUTER OPEN, gap %.1f mm between (%.2f, %.2f) and (%.2f, %.2f): "
                  "over %.0f mm, not a closure -- left open" % (net, _g, pa[0], pa[1], pb[0], pb[1], CLOSE_MAX_GAP_MM))
            continue
        # a fresh model per net: the copper laid for the previous one is an obstacle now
        board.Save(stem + ".kicad_pcb")
        model = _pour_guard(RS.Board(stem, net))
        # ⚠ NO VIA IN A SMALL SOLDERED PAD OF THE NET'S OWN (output_panel PWR_GND,
        # 2026-10-04). Same-net copper is free ground to the search, so it changed layer
        # in the middle of a SOD-523 land -- quality A12's hard finding, "solder wicks down
        # it". Lands under 4 mm2 that carry paste are closed to vias; bigger ones can
        # afford one, and a pad with no paste has nothing to lose.
        model.own_lands = []
        for f in board.GetFootprints():
            for q in f.Pads():
                if (q.GetNetname() != net or q.GetDrillSize().x > 0
                        or not (q.IsOnLayer(pcbnew.F_Paste) or q.IsOnLayer(pcbnew.B_Paste))):
                    continue
                bb = q.GetBoundingBox()
                w, h = pcbnew.ToMM(bb.GetWidth()), pcbnew.ToMM(bb.GetHeight())
                if w * h < 4.0:
                    c = bb.GetCenter()
                    model.own_lands.append((pcbnew.ToMM(c.x), pcbnew.ToMM(c.y), w / 2, h / 2))
        # ⚠ TWO GRIDS, COARSE FIRST. maze3d pads its clearance by half a cell diagonal, and
        # at the default 0.15 mm cell that pad alone (0.106) walls in a QFN pin on 0.4 mm
        # pitch: 0.1 + 0.127 + 0.106 = 0.333 against the 0.3 to its neighbour's edge, so
        # the START cell is blocked and the answer is "no path" for a pin with a clear
        # run straight out. A 0.05 mm cell costs nine times the cells and 0.035 of pad.
        # From any via the end's copper already reaches, inner layers first, and from the
        # end as DRC named it last: a via was drawn because the pin's own layer is shut,
        # so the search from the pin is the one most likely to spend its time failing.
        # The fine grid is for a pin in a 0.4 mm row and is tried on that pairing alone --
        # sixteen pairings at nine times the cells was a quarter of an hour of "no path".
        pref = {L: i for i, L in enumerate(("In2.Cu", "In3.Cu", "In4.Cu", "In5.Cu", "In6.Cu", "B.Cu", "F.Cu"))}
        via_a = sorted(_via_starts(board, net, pa, layers), key=lambda c: pref.get(c[0], 9))
        via_b = sorted(_via_starts(board, net, pb, layers), key=lambda c: pref.get(c[0], 9))
        named = ((la, pa), (lb, pb))
        gap = ((pa[0] - pb[0]) ** 2 + (pa[1] - pb[1]) ** 2) ** 0.5
        # ⚠ NEAREST PAIRING FIRST, AND NOT EVERY PAIRING (optical +3V3D, 2026-10-05). The
        # first path found is the one laid, and a rail's copper reaches dozens of vias: in
        # arbitrary order the first success joined two islands 18 mm apart with 134 mm of
        # track -- the MCU's whole supply through it, 170 mV down -- and the failures
        # before it were long searches that ate the clock. Sorted by the straight line
        # between the two starts, the first success is near the shortest there is.
        def _gap(t):
            (_la, a), (_lb, b) = t[0], t[1]
            return ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5

        def _near(pairs, keep):
            pairs = sorted(pairs, key=lambda t: (round(_gap(t), 2),
                                                 pref.get(t[0][0], 9) + pref.get(t[1][0], 9)))
            return pairs[:keep]

        tries = (_near([(x, y, RS.MAZE_STEP) for x in via_a for y in via_b], 18)
                 + _near([(x, named[1], RS.MAZE_STEP) for x in via_a], 6)
                 + _near([(named[0], y, RS.MAZE_STEP) for y in via_b], 6)
                 + [(named[0], named[1], RS.MAZE_STEP), (named[0], named[1], 0.05)])
        res = None
        want_w = max(WIDTH, float(close_w.get(net, WIDTH)))
        # A STEP BETWEEN: a rail that will not go at its asked width is tried halfway down
        # before the minimum. On optical two links of the MCU's supply ring fell straight
        # from 0.5 to 0.2 mm and took the rail's drop over its limit.
        _ladder = [want_w]
        if want_w - WIDTH >= 0.2:
            _ladder.append(round((want_w + WIDTH) / 2.0, 2))
        if want_w > WIDTH:
            _ladder.append(WIDTH)
        _need = _need_all = 0.0
        _steps = [(w_, None) for w_ in _ladder]      # (width, layers): None = _lays as asked
        _amps = brk_amps[_i] if brk_amps[_i] is not None else amps_of.get(net, 0.0)
        if _amps:
            _need = _drawn_w(_amps, "F.Cu", _qn)
            if _need <= WIDTH:          # signal width already carries it: no guard
                _need = 0.0
            else:
                _ladder = [w_ for w_ in sorted(set(_ladder + [_need]), reverse=True) if w_ >= _need]
                # ⚠ AN INNER LAYER CARRIES LESS AT THE SAME WIDTH (brain_board fold7d, 2026-11-26):
                # the guard sized +24V's closure for F.Cu (0.95 mm at 3 A) and the search laid it
                # on In2, where 0.95 mm reads 0.41 mm outer-equivalent -- the gate's FAIL at 0.39 /
                # 0.90. maze3d takes one width for every layer, so a power net is searched on the
                # outer layers at the outer need first, then on every layer at the widest need any
                # of them has (the rip-up likewise): never narrower than the layer it lands on.
                _out = [L_ for L_ in layers if L_ in ("F.Cu", "B.Cu")]
                _need_all = max([_need] + [_drawn_w(_amps, L_, _qn) for L_ in layers])
                _steps = [(w_, _out) for w_ in _ladder] if _out else []
                if _need_all > _need or not _out:
                    _steps.append((max(_ladder[-1], _need_all), None))
        for _i, (width, _only) in enumerate(_steps):
            for (la, pa), (lb, pb), step in tries:
                # the clock again: one net's pairings can outlast the whole budget
                if _clock() > _end:
                    break
                if _only is not None and (la not in _only or lb not in _only):
                    continue
                _ls = _lays(net, layers, la, lb)
                if _only is not None:
                    _ls = [L_ for L_ in _ls if L_ in _only]
                res = RS.maze3d(model, _ls, pa, la, pb, lb, w=width, step=step, reach=REACH)
                if res is not None:
                    break
            if res is not None:
                break
            if width > WIDTH and _i + 1 < len(_steps):
                print("close_last: %s -- no path at %.2f mm%s, trying %.2f%s"
                      % (net, width, " (outer layers)" if _only is not None else "", _steps[_i + 1][0],
                         " (outer layers)" if _steps[_i + 1][1] is not None else ""))
        if res is None:
            print("close_last: %s -- no path between (%.2f, %.2f) and (%.2f, %.2f)"
                  % (net, pa[0], pa[1], pb[0], pb[1]))
            if _need:
                # the rip-up at the width the current needs: take up the signal nets in the way
                # and join them again round it (PA_VBUS: PA_VOUT_SNS and PA_V5V cut the pour's
                # neck to R70.1) -- never a signal-width closure
                ok = 0
                if _clock() < _end and not (MAX_RESTORES and _RESTORES.get(net, 0) >= MAX_RESTORES):
                    board, ok = _rip_one(board, stem, net, model, layers, layer_id, named, gap,
                                         tries[:4] + tries[-2:], close_w, _end, nw=_need_all)
                made += ok
                if not ok:
                    print("close_last: %s -- CAN'T CARRY: %.1f A wants %.2f mm (%.2f on an inner layer) and no path is that "
                          "wide, even taking others up; left open (fix the copper, not a thin "
                          "closure)" % (net, _amps, _need, _need_all))
                continue
            if _clock() < _end:
                # then a way that keeps clear of other nets' track wherever it can: a longer
                # one that takes up less leaves the nets taken up more room to join again
                for sc in (1.0, 4.0):
                    if MAX_RESTORES and _RESTORES.get(net, 0) >= MAX_RESTORES:
                        break
                    board, ok = _rip_one(board, stem, net, model, layers, layer_id, named, gap,
                                         tries[:4] + tries[-2:], close_w, _end, sc=sc)
                    if ok or _clock() > _end:
                        break
                made += ok
            continue
        _lay(board, stem, net, res, width, layer_id, named, gap)
        if POUR_GUARD == "2" and not LAST_STRANDED:
            # the file at stem is still the board before this closure (saved for the model)
            for _try in (0, 1):
                _pts = [q for _L, pts in res[0] for q in pts] + list(res[1])
                _box = (min(q[0] for q in _pts), min(q[1] for q in _pts),
                        max(q[0] for q in _pts), max(q[1] for q in _pts))
                if not _power_hurt(stem + ".kicad_pcb", board, _box, net):
                    break
                board = pcbnew.LoadBoard(stem + ".kicad_pcb")
                res = None
                if _try == 0:
                    print("close_last: %s -- searching again with the power pours as walls" % net)
                    _pour_guard(model, force=True)
                    for (la, pa), (lb, pb), step in tries:
                        if _clock() > _end:
                            break
                        res = RS.maze3d(model, _lays(net, layers, la, lb), pa, la, pb, lb, w=width, step=step, reach=REACH)
                        if res is not None:
                            break
                if res is None:
                    print("close_last: %s -- every way found cuts a power path; left open" % net)
                    break
                _lay(board, stem, net, res, width, layer_id, named, gap)
            if res is None:
                continue
        if not LAST_STRANDED:
            made += 1
    board.Save(stem + ".kicad_pcb")
    return made


if __name__ == "__main__":
    try:
        main(os.path.abspath(sys.argv[1]))
    finally:
        # finish adds the CHILD_CPU figure to close_last.py's own (its CLOSE_TOTAL_S)
        print("close_last: CPU %.0f s own, CHILD_CPU %.1f s in child processes"
              % (_time_mod.process_time(), CHILD_CPU[0]), flush=True)
