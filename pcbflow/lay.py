"""Lay copper on a routed board by plan: check it against the board first, then apply it.

    KiCad-python lay.py show   <board.kicad_pcb> NET [NET ...]     a net's copper, as ordered runs
    KiCad-python lay.py check  <board.kicad_pcb> <plan.json>       clearances of the plan; exit 1 on a conflict
    KiCad-python lay.py apply  <board.kicad_pcb> <plan.json>       check, then edit the board in place
    KiCad-python lay.py copy   <from.kicad_pcb> <to.kicad_pcb> NET[,NET]   one board's copper of these nets onto another
    KiCad-python lay.py place  <board.kicad_pcb> REF:x:y[:rot] ... [--notes <board.json>]
    KiCad-python lay.py relief <board.kicad_pcb> REF.PAD ...       thermal-relief zone connection on these pads
    KiCad-python lay.py prune  <board.kicad_pcb> [--apply]         dead-end tracks and vias: list them, or take them up

All coordinates are KiCad's, in mm. `apply` refuses a plan with conflicts unless --force.

WHAT IT IS FOR. The router does not lay differential pairs, and some copper is quicker to state
than to search for: a pair's hop, a power strap through a pinch, a return via, a stub to remove.
A plan is that statement. `check` measures it against everything already on the board, so the
plan is right before the board is touched; `apply` then makes exactly that edit and nothing else.
The usual loop is: `show` the nets, write the plan, `check` until it prints 0 conflicts, `apply`,
`ownroute.py --core` for whatever ordinary nets the plan took up, DRC.

THE PLAN (JSON; every key optional):
    "runs":      [[layer, [[x, y], ...], net, width]]    a polyline; width defaults to 0.2
    "vias":      [[x, y, net]]                           through vias, "via": [size, drill] (0.6 / 0.3)
    "kill":      [[net, layer or "via", [x0, y0, x1, y1]]]   copper of the net wholly inside the box
    "rip_win":   [[net, [x0, y0, x1, y1]]]               copper of the net with an end inside the box
    "rip_spots": [[x, y, net]]                           copper of the net ending at the point
    "rip_nets":  [net]                                   all copper of the net
    "clearance": 0.14, "hole_gap": 0.25                  what `check` holds copper and drills to

`apply` and `copy` ask frozen_wall.py first, as every post-route copper writer does: copper
that would enter another net's frozen band, or a keep-out, is refused whole (test_frozen_wall.py).

`check` is a screen, not the judge: pads are taken as their bounding boxes and zones are not
read, so KiCad's DRC and the power gate still decide. It errs toward reporting.

`copy` exists for one case: a tool took up or re-laid a net badly (a footprint swap that prunes
a power net, a router loop) and the copper on the board before it was right.

`prune` finds copper that ends on nothing -- what a moved part or an abandoned route leaves
behind (KiCad's DRC only warns, and names the last segment, not the 15 mm behind it). A net
with a pour is skipped (a track may end in its fill), and so is a net whose copper would ALL
go. --apply refuses to save if the board then has one more open connection than before.

`place` moves footprints; with --notes it writes the new seats into the notes' placements
(sheet origin 100, 100, y up) so the next generate keeps them.
"""
import json
import math
import os
import sys

SHEET_ORIGIN = (100.0, 100.0)
VIA = (0.6, 0.3)


# ── the board as plain data ──────────────────────────────────────────────────────────────────

def read(pcb):
    """{"fps": [[ref, [pad, net, box, side]...]], "segs": [...], "vias": [...]} of a board file."""
    import pcbnew
    b = pcbnew.LoadBoard(pcb)
    mm = lambda v: v / 1e6
    out = {"fps": [], "segs": [], "vias": []}
    for fp in b.GetFootprints():
        pads = []
        for pd in fp.Pads():
            bb = pd.GetBoundingBox()
            f, k = pd.IsOnLayer(pcbnew.F_Cu), pd.IsOnLayer(pcbnew.B_Cu)
            pads.append([pd.GetNumber(), pd.GetNetname(),
                         [mm(bb.GetLeft()), mm(bb.GetTop()), mm(bb.GetRight()), mm(bb.GetBottom())],
                         "*" if f and k else ("F" if f else "B")])
        out["fps"].append([fp.GetReference(), pads])
    for t in b.GetTracks():
        if t.GetClass() == "PCB_VIA":
            p = t.GetPosition()
            out["vias"].append([mm(p.x), mm(p.y), mm(t.GetWidth(pcbnew.F_Cu)), t.GetNetname()])
        else:
            s, e = t.GetStart(), t.GetEnd()
            out["segs"].append([mm(s.x), mm(s.y), mm(e.x), mm(e.y), mm(t.GetWidth()), t.GetLayerName(), t.GetNetname()])
    return out


# ── geometry ─────────────────────────────────────────────────────────────────────────────────

def _pt_seg(p, a, b):
    vx, vy = b[0] - a[0], b[1] - a[1]
    l2 = vx * vx + vy * vy
    t = 0 if l2 == 0 else max(0, min(1, ((p[0] - a[0]) * vx + (p[1] - a[1]) * vy) / l2))
    return math.hypot(p[0] - a[0] - t * vx, p[1] - a[1] - t * vy)


def _seg_seg(a, b, c, e):
    def side(p, q, r):
        return (r[1] - p[1]) * (q[0] - p[0]) - (q[1] - p[1]) * (r[0] - p[0])
    if side(a, b, c) * side(a, b, e) < 0 and side(c, e, a) * side(c, e, b) < 0:
        return 0.0
    return min(_pt_seg(a, c, e), _pt_seg(b, c, e), _pt_seg(c, a, b), _pt_seg(e, a, b))


def _seg_box(a, b, r):
    best = 1e9
    n = max(1, int(math.hypot(b[0] - a[0], b[1] - a[1]) / 0.04))
    for k in range(n + 1):
        x, y = a[0] + (b[0] - a[0]) * k / n, a[1] + (b[1] - a[1]) * k / n
        best = min(best, math.hypot(max(r[0] - x, 0, x - r[2]), max(r[1] - y, 0, y - r[3])))
    return best


def _in(p, box):
    return box[0] <= p[0] <= box[2] and box[1] <= p[1] <= box[3]


# ── the plan against the board ───────────────────────────────────────────────────────────────

def taken_up(plan, net, layer, pts):
    """Does the plan remove this piece of copper? layer is a copper layer's name, or "via"."""
    if net in plan.get("rip_nets", ()):
        return True
    for kn, kl, box in plan.get("kill", ()):
        if kn == net and kl == layer and all(_in(p, box) for p in pts):
            return True
    for wn, box in plan.get("rip_win", ()):
        if wn == net and any(_in(p, box) for p in pts):
            return True
    for sx, sy, sn in plan.get("rip_spots", ()):
        if sn == net and any(abs(p[0] - sx) < 0.02 and abs(p[1] - sy) < 0.02 for p in pts):
            return True
    return False


def check(board, plan):
    """(conflicts, summary): conflicts [(gap_mm, text)] nearest first; summary lines per net laid."""
    cl = float(plan.get("clearance", 0.14))
    hole_gap = float(plan.get("hole_gap", 0.25))
    vsize, vdrill = plan.get("via", VIA)
    vr = vsize / 2.0
    segs = [s for s in board["segs"] if not taken_up(plan, s[6], s[5], [(s[0], s[1]), (s[2], s[3])])]
    vias = [v for v in board["vias"] if not taken_up(plan, v[3], "via", [(v[0], v[1])])]
    runs = plan.get("runs", ())
    pvias = plan.get("vias", ())
    new = [(r[0], tuple(a), tuple(b), r[2], (r[3] if len(r) > 3 else 0.2) / 2.0)
           for r in runs for a, b in zip(r[1], r[1][1:])]
    hits = []

    def hit(gap, text):
        if gap < cl:
            hits.append((round(gap, 3), text))

    for lay, a, b, net, hw in new:
        where = "%s %s (%.2f,%.2f)-(%.2f,%.2f)" % (net, lay, a[0], a[1], b[0], b[1])
        for s in segs:
            if s[5] == lay and s[6] != net:
                hit(_seg_seg(a, b, (s[0], s[1]), (s[2], s[3])) - hw - s[4] / 2,
                    "%s vs track %s at %.2f,%.2f" % (where, s[6], s[0], s[1]))
        for v in vias:
            if v[3] != net:
                hit(_pt_seg((v[0], v[1]), a, b) - hw - v[2] / 2, "%s vs via %s at %.2f,%.2f" % (where, v[3], v[0], v[1]))
        for v in pvias:
            if v[2] != net:
                hit(_pt_seg((v[0], v[1]), a, b) - hw - vr, "%s vs planned via %s at %.2f,%.2f" % (where, v[2], v[0], v[1]))
        for l2, a2, b2, n2, hw2 in new:
            if l2 == lay and n2 != net and net < n2:
                hit(_seg_seg(a, b, a2, b2) - hw - hw2, "%s vs planned %s" % (where, n2))
        for ref, pads in board["fps"]:
            for num, pnet, box, side in pads:
                if pnet != net and (side == "*" or side + ".Cu" == lay):
                    hit(_seg_box(a, b, box) - hw, "%s vs pad %s.%s %s" % (where, ref, num, pnet))
    for i, v in enumerate(pvias):
        where = "planned via %s %.2f,%.2f" % (v[2], v[0], v[1])
        for s in segs:
            if s[6] != v[2]:
                hit(_pt_seg(v[:2], (s[0], s[1]), (s[2], s[3])) - vr - s[4] / 2,
                    "%s vs track %s %s at %.2f,%.2f" % (where, s[6], s[5], s[0], s[1]))
        for o in vias:
            d = math.hypot(v[0] - o[0], v[1] - o[1])
            if d - vdrill < hole_gap:
                hits.append((round(d - vdrill - hole_gap, 3), "%s vs via %s at %.2f,%.2f (drills)" % (where, o[3], o[0], o[1])))
            elif o[3] != v[2]:
                hit(d - vr - o[2] / 2, "%s vs via %s at %.2f,%.2f" % (where, o[3], o[0], o[1]))
        for w in pvias[i + 1:]:
            d = math.hypot(v[0] - w[0], v[1] - w[1])
            if d - vdrill < hole_gap or (w[2] != v[2] and d - vsize < cl):
                hits.append((round(d - vsize, 3), "%s vs planned via %s" % (where, w[2])))
        for ref, pads in board["fps"]:
            for num, pnet, box, side in pads:
                if pnet != v[2]:
                    hit(_seg_box(v[:2], v[:2], box) - vr, "%s vs pad %s.%s %s (%s)" % (where, ref, num, pnet, side))
    seen, conflicts = set(), []
    for g, t in sorted(hits):
        if t not in seen:
            seen.add(t)
            conflicts.append((g, t))
    summary = ["copper taken up: %d track(s), %d via(s)" % (len(board["segs"]) - len(segs), len(board["vias"]) - len(vias))]
    for net in sorted({r[2] for r in runs} | {v[2] for v in pvias}):
        laid = sum(math.hypot(b[0] - a[0], b[1] - a[1]) for _l, a, b, n, _h in new if n == net)
        kept = sum(math.hypot(s[2] - s[0], s[3] - s[1]) for s in segs if s[6] == net)
        nv = sum(1 for v in vias if v[3] == net) + sum(1 for v in pvias if v[2] == net)
        summary.append("%s: kept %.1f + laid %.1f = %.1f mm, %d via(s)" % (net, kept, laid, kept + laid, nv))
    return conflicts, summary


def runs_of(board, net):
    """A net's tracks joined into polylines: [(layer, length_mm, [(x, y), ...])]."""
    segs = [s for s in board["segs"] if s[6] == net]
    key = lambda x, y: (round(x, 2), round(y, 2))
    at = {}
    for i, s in enumerate(segs):
        at.setdefault((key(s[0], s[1]), s[5]), []).append(i)
        at.setdefault((key(s[2], s[3]), s[5]), []).append(i)
    used = [False] * len(segs)
    out = []
    starts = [k for k, v in at.items() if len(v) != 2] + list(at)
    for p, lay in starts:
        while any(not used[i] for i in at[(p, lay)]):
            pts, cur = [p], p
            while True:
                nxt = [i for i in at.get((cur, lay), ()) if not used[i]]
                if not nxt:
                    break
                used[nxt[0]] = True
                s = segs[nxt[0]]
                a, b = key(s[0], s[1]), key(s[2], s[3])
                cur = b if a == cur else a
                pts.append(cur)
                if len(at[(cur, lay)]) != 2:
                    break
            out.append((lay, sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(pts, pts[1:])), pts))
    return out


# ── editing the board (KiCad's python) ───────────────────────────────────────────────────────

def _open(pcb):
    try:
        import wx
        wx.DisableAsserts()
    except Exception:
        pass
    import pcbnew
    return pcbnew, pcbnew.LoadBoard(pcb)


def _pts(pcbnew, t):
    if t.GetClass() == "PCB_VIA":
        p = t.GetPosition()
        return "via", [(p.x / 1e6, p.y / 1e6)]
    s, e = t.GetStart(), t.GetEnd()
    return t.GetLayerName(), [(s.x / 1e6, s.y / 1e6), (e.x / 1e6, e.y / 1e6)]


def _walled(pcbnew, wall, items):
    """What of this copper a frozen band or a keep-out refuses: [text]. items are
    ("s", net, ax, ay, bx, by, width, layer id) and ("v", net, x, y, size), in KiCad units."""
    mm = pcbnew.ToMM
    bad = []
    if not wall:
        return bad
    for it in items:
        if it[0] == "v":
            if not wall.via_ok(it[2], it[3], it[1], it[4] // 2):
                bad.append("via %s at %.3f, %.3f" % (it[1], mm(it[2]), mm(it[3])))
        elif not wall.seg_ok((it[2], it[3]), (it[4], it[5]), it[1], it[6] // 2, it[7]):
            bad.append("track %s (%.3f, %.3f)-(%.3f, %.3f)" % (it[1], mm(it[2]), mm(it[3]), mm(it[4]), mm(it[5])))
    return bad


def _refuse(what, bad):
    raise SystemExit("lay: %s not done -- %d item(s) would enter another net's frozen band or a "
                     "keep-out (frozen_wall.py; no --force for this):\n  %s"
                     % (what, len(bad), "\n  ".join(bad[:12])))


def apply(pcb, plan):
    """Take up what the plan names and lay its runs and vias. Returns (taken up, tracks laid, vias laid)."""
    pcbnew, b = _open(pcb)
    import frozen_wall
    mm = pcbnew.FromMM
    vsize, vdrill = plan.get("via", VIA)
    # ⚠ THE FROZEN BANDS (lead, 2026-11-30): hand-laid copper is post-route copper like any
    # other writer's, and a band's outline is invisible to `check` (it reads no zones). A plan
    # that enters another net's band, or a keep-out, is refused whole -- --force does not apply.
    wall = frozen_wall.FrozenWall(b)
    ask = [("s", run[2], mm(a[0]), mm(a[1]), mm(c[0]), mm(c[1]),
            mm(run[3] if len(run) > 3 else 0.2), b.GetLayerID(run[0]))
           for run in plan.get("runs", ()) for a, c in zip(run[1], run[1][1:])]
    ask += [("v", v[2], mm(v[0]), mm(v[1]), mm(vsize)) for v in plan.get("vias", ())]
    bad = _walled(pcbnew, wall, ask)
    if bad:
        _refuse("plan", bad)
    gone = 0
    for t in list(b.GetTracks()):
        layer, pts = _pts(pcbnew, t)
        if taken_up(plan, t.GetNetname(), layer, pts):
            b.Remove(t)
            gone += 1
    laid = 0
    for run in plan.get("runs", ()):
        net = b.FindNet(run[2])
        if net is None:
            raise SystemExit("lay: the board has no net %r" % run[2])
        for a, c in zip(run[1], run[1][1:]):
            t = pcbnew.PCB_TRACK(b)
            t.SetStart(pcbnew.VECTOR2I(mm(a[0]), mm(a[1])))
            t.SetEnd(pcbnew.VECTOR2I(mm(c[0]), mm(c[1])))
            t.SetWidth(mm(run[3] if len(run) > 3 else 0.2))
            t.SetLayer(b.GetLayerID(run[0]))
            t.SetNet(net)
            b.Add(t)
            laid += 1
    for v in plan.get("vias", ()):
        net = b.FindNet(v[2])
        if net is None:
            raise SystemExit("lay: the board has no net %r" % v[2])
        t = pcbnew.PCB_VIA(b)
        t.SetPosition(pcbnew.VECTOR2I(mm(v[0]), mm(v[1])))
        t.SetWidth(pcbnew.F_Cu, mm(vsize))
        t.SetDrill(mm(vdrill))
        t.SetLayerPair(pcbnew.F_Cu, pcbnew.B_Cu)
        t.SetNet(net)
        b.Add(t)
    pcbnew.SaveBoard(pcb, b)
    return gone, laid, len(plan.get("vias", ()))


def copy_nets(src, dst, nets):
    """Replace dst's copper on `nets` with src's. Returns (taken up, laid)."""
    pcbnew, s = _open(src)
    items = []
    for t in s.GetTracks():
        if t.GetNetname() not in nets:
            continue
        if t.GetClass() == "PCB_VIA":
            p = t.GetPosition()
            items.append(("v", t.GetNetname(), p.x, p.y, t.GetWidth(pcbnew.F_Cu), t.GetDrill(),
                          t.TopLayer(), t.BottomLayer(), int(t.GetViaType())))
        else:
            a, e = t.GetStart(), t.GetEnd()
            items.append(("s", t.GetNetname(), a.x, a.y, e.x, e.y, t.GetWidth(), t.GetLayer()))
    del s
    b = pcbnew.LoadBoard(dst)
    missing = sorted(n for n in nets if b.FindNet(n) is None)
    if missing:
        raise SystemExit("lay: %s has no net %s" % (dst, ", ".join(missing)))
    import frozen_wall
    wall = frozen_wall.FrozenWall(b)        # the other board's copper may cross a band this one has
    bad = _walled(pcbnew, wall, [("v", it[1], it[2], it[3], it[4]) if it[0] == "v"
                                 else ("s", it[1], it[2], it[3], it[4], it[5], it[6], it[7]) for it in items])
    if bad:
        _refuse("copy", bad)
    gone = 0
    for t in list(b.GetTracks()):
        if t.GetNetname() in nets:
            b.Remove(t)
            gone += 1
    for it in items:
        if it[0] == "v":
            t = pcbnew.PCB_VIA(b)
            t.SetPosition(pcbnew.VECTOR2I(it[2], it[3]))
            t.SetViaType(it[8])
            t.SetLayerPair(it[6], it[7])
            t.SetWidth(pcbnew.F_Cu, it[4])
            t.SetDrill(it[5])
        else:
            t = pcbnew.PCB_TRACK(b)
            t.SetStart(pcbnew.VECTOR2I(it[2], it[3]))
            t.SetEnd(pcbnew.VECTOR2I(it[4], it[5]))
            t.SetWidth(it[6])
            t.SetLayer(it[7])
        t.SetNet(b.FindNet(it[1]))
        b.Add(t)
    pcbnew.SaveBoard(dst, b)
    return gone, len(items)


def place(pcb, moves, notes=None):
    """moves {ref: (x, y) or (x, y, rot)} in KiCad mm / degrees; notes: a board.json to keep in step."""
    pcbnew, b = _open(pcb)
    seats = {}
    for ref, m in moves.items():
        fp = b.FindFootprintByReference(ref)
        if fp is None:
            raise SystemExit("lay: no footprint %s on the board" % ref)
        fp.SetPosition(pcbnew.VECTOR2I(pcbnew.FromMM(m[0]), pcbnew.FromMM(m[1])))
        if len(m) > 2:
            fp.SetOrientationDegrees(m[2])
        p = fp.GetPosition()
        seats[ref] = [round(p.x / 1e6 - SHEET_ORIGIN[0], 3), round(SHEET_ORIGIN[1] - p.y / 1e6, 3),
                      fp.GetOrientationDegrees() % 360]
    pcbnew.SaveBoard(pcb, b)
    if notes:
        with open(notes, encoding="utf-8") as f:
            n = json.load(f)
        n.setdefault("placements", {}).update(seats)
        with open(notes, "w", encoding="utf-8") as f:
            json.dump(n, f, indent=1)
    return seats


def relief(pcb, pads):
    """Thermal-relief zone connection on these "REF.PAD" (a small part with one pad in a pour)."""
    pcbnew, b = _open(pcb)
    done = []
    for pd in b.GetPads():
        k = "%s.%s" % (pd.GetParentFootprint().GetReference(), pd.GetNumber())
        if k in pads:
            pd.SetLocalZoneConnection(pcbnew.ZONE_CONNECTION_THERMAL)
            done.append(k)
    pcbnew.SaveBoard(pcb, b)
    return done


def _two_ways(adj, v, pads):
    """Does v reach the pads by two routes that share nothing but v and end on two different
    pads? Unit flow with every other vertex split in two (in, out): two augmenting searches."""
    cap = {}

    def edge(a, b):
        cap[(a, b)] = 1
        cap.setdefault((b, a), 0)

    out = {}
    for u in range(len(adj)):
        if u != v:
            edge(("i", u), ("o", u))
        for w in adj[u]:
            if w != v:
                edge(("o", u), ("i", w))
        if u in pads:
            edge(("o", u), "T")
    for a, b in cap:
        out.setdefault(a, []).append(b)
    src = ("o", v)
    for _ in range(2):
        prev, queue = {src: None}, [src]
        while queue and "T" not in prev:
            a = queue.pop(0)
            for b in out.get(a, ()):
                if b not in prev and cap[(a, b)] > 0:
                    prev[b] = a
                    queue.append(b)
        if "T" not in prev:
            return False
        b = "T"
        while prev[b] is not None:
            cap[(prev[b], b)] -= 1
            cap[(b, prev[b])] += 1
            b = prev[b]
    return True


def prune(pcb, write=False):
    """Dead-end copper: tracks and vias that are on no route between two pads of their net.
    Returns (rows, removed, error); rows are (net, tracks, mm, vias, (x, y), layer) per net.

    Touch is KiCad's own shape collision, layer by layer. "On a route between two pads" is
    asked of the whole net at once, not of each track's ends: a run of short segments that all
    overlap one another has no free end to find, and a track whose end overruns a joint by a
    tenth of a millimetre has one that means nothing."""
    pcbnew, b = _open(pcb)
    mm = pcbnew.ToMM
    cu = [l_ for l_ in b.GetEnabledLayers().CuStack()]
    poured = {z.GetNetname() for z in b.Zones()}
    pads, by = {}, {}
    for pd in b.GetPads():
        pads.setdefault(pd.GetNetname(), []).append(pd)
    for t in b.GetTracks():
        by.setdefault(t.GetNetname(), []).append(t)
    rows, dead_all = [], []
    for net, items in sorted(by.items()):
        if not net or net in poured or len(pads.get(net, ())) < 2:
            continue
        nodes = list(items) + pads[net]
        n_it = len(items)
        on = [[l_ for l_ in cu if o.IsOnLayer(l_)] for o in nodes]
        shp = [{l_: o.GetEffectiveShape(l_) for l_ in ls} for o, ls in zip(nodes, on)]
        adj = [set() for _ in nodes]
        for a in range(len(nodes)):
            for c in range(a + 1, len(nodes)):
                if a >= n_it and c >= n_it:
                    continue                # two pads: not copper's business
                if any(l_ in shp[c] and shp[a][l_].Collide(shp[c][l_], 0) for l_ in shp[a]):
                    adj[a].add(c)
                    adj[c].add(a)
        padset = set(range(n_it, len(nodes)))
        dead = [items[k] for k in range(n_it) if not _two_ways(adj, k, padset)]
        if not dead or len(dead) == n_it:   # nothing dead, or no copper joins two pads at all: not a stub
            continue
        tr = [t for t in dead if t.GetClass() != "PCB_VIA"]
        q = dead[0].GetPosition() if dead[0].GetClass() == "PCB_VIA" else dead[0].GetStart()
        rows.append((net, len(tr), sum(mm(t.GetLength()) for t in tr), len(dead) - len(tr),
                     (round(mm(q.x), 3), round(mm(q.y), 3)), b.GetLayerName(dead[0].GetLayer())))
        dead_all += dead
    if not write or not dead_all:
        return rows, 0, None
    b.BuildConnectivity()
    before = b.GetConnectivity().GetUnconnectedCount(False)
    for t in dead_all:
        b.Remove(t)
    b.BuildConnectivity()
    after = b.GetConnectivity().GetUnconnectedCount(False)
    if after > before:
        return rows, 0, "not saved: %d open connection(s) after against %d before" % (after, before)
    pcbnew.SaveBoard(pcb, b)
    return rows, len(dead_all), None


# ── command line ─────────────────────────────────────────────────────────────────────────────

def main(argv):
    if len(argv) < 3 or argv[1] not in ("show", "check", "apply", "copy", "place", "relief", "prune"):
        print(__doc__)
        return 2
    cmd, pcb = argv[1], argv[2]
    rest = [a for a in argv[3:] if not a.startswith("--")]
    if cmd == "show":
        board = read(pcb)
        for net in rest:
            segs = [s for s in board["segs"] if s[6] == net]
            print("== %s: %d track(s), %d via(s), %.1f mm" % (
                net, len(segs), sum(1 for v in board["vias"] if v[3] == net),
                sum(math.hypot(s[2] - s[0], s[3] - s[1]) for s in segs)))
            for ref, pads in board["fps"]:
                for num, pnet, box, side in pads:
                    if pnet == net:
                        print("  pad %s.%s (%s) %s" % (ref, num, side, [round(v, 2) for v in box]))
            for v in board["vias"]:
                if v[3] == net:
                    print("  via %.2f,%.2f" % (v[0], v[1]))
            for lay, length, pts in runs_of(board, net):
                print("  %s %.1f mm: %s" % (lay, length, " ".join("%.2f,%.2f" % p for p in pts)))
        return 0
    if cmd in ("check", "apply"):
        with open(rest[0], encoding="utf-8") as f:
            plan = json.load(f)
        conflicts, summary = check(read(pcb), plan)
        for g, t in conflicts:
            print("%7.3f  %s" % (g, t))
        print("%d conflict(s)" % len(conflicts))
        for line in summary:
            print(line)
        if cmd == "check":
            return 1 if conflicts else 0
        if conflicts and "--force" not in argv:
            print("not applied: clear the conflicts, or --force")
            return 1
        print("took up %d, laid %d track(s) and %d via(s)" % apply(pcb, plan))
        return 0
    if cmd == "copy":
        print("took up %d, laid %d" % copy_nets(pcb, rest[0], set(rest[1].split(","))))
        return 0
    if cmd == "place":
        notes = argv[argv.index("--notes") + 1] if "--notes" in argv else None
        moves = {}
        for a in rest:
            if a == notes:
                continue
            p = a.split(":")
            moves[p[0]] = tuple(float(v) for v in p[1:])
        for ref, seat in place(pcb, moves, notes).items():
            print("%s -> %s" % (ref, seat))
        return 0
    if cmd == "prune":
        rows, n, err = prune(pcb, "--apply" in argv)
        for net, k, length, nv, at, lay in rows:
            print("%-20s %2d track(s) %6.2f mm %d via(s)  from %s %s" % (net, k, length, nv, at, lay))
        print(err or "%d net(s) with dead-end copper; %d item(s) taken up" % (len(rows), n))
        return 1 if err else 0
    print("relief on: %s" % ", ".join(relief(pcb, set(rest))))
    return 0


if __name__ == "__main__":
    rc = main(sys.argv)
    sys.stdout.flush()
    os._exit(rc)          # pcbnew's teardown can hang the interpreter on exit
