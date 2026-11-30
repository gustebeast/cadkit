"""Negotiated routing (PathFinder): every open net is routed with every other in view, and
space two nets both want is priced up round by round until nobody shares it.

Not "try orders until one works": the order is fixed (shortest first) and only matters in
round one; from then on each net pays for what it takes from the others, and what it took
last round is remembered (history), so a net that keeps fighting for a pin's only exit
learns to leave it to the net that has no other way."""
from __future__ import annotations

import math
import os
import time

# ⚠ THE ROUTER'S BUDGETS RUN ON ITS OWN CPU TIME, NOT THE WALL CLOCK (output_board mL2,
# 2026-11-14). The same code on the same placed board ended 0, 2 and 7 nets open: the logs
# are identical until a re-route phase stopped "out of time" after round 6 on a quiet machine
# and after round 4 with renders and three other routes running, and everything after
# diverged. A result that depends on what else the machine is doing cannot gate anything.
# process_time() counts only this process's work (the router is single-threaded), so the
# same board makes the same rounds whatever runs beside it; the budgets still cap the work.
_clock = time.process_time
# ⚠ ...BUT CPU-SECONDS ARE NOT WORK (W47a/b, 2026-11-19): same inputs, identical route logs
# through the main rounds, then a deadline-bounded pair re-negotiation stopped at a different
# net and the boards finished 7 vs 4 unconnected. CPU-seconds per unit of work move with
# load (clock speed, cache). OWNROUTE_WORK_CLOCK=<cells per second> makes _clock count A*
# search-box cells instead (_astar adds L*h*w per call, x9 for turn states), so every
# deadline falls at the same net whatever runs beside it and only OWNROUTE_SEED varies a
# route. Calibrate the rate from OWNROUTE_WORK_LOG=1's "work clock" line.
# DEFAULT ON at 5.1e7 (2026-11-19): calibrated on W47s2/W48s2 (4.99-5.31e7) so the budgets
# buy the same work as before; with PCBFLOW_STABLE_FILL two replays (mVRP1/2) wrote
# md5-identical routed boards. =0 restores the CPU-second clock.
_WORK = [0.0]
_WORK_RATE = float(os.environ.get("OWNROUTE_WORK_CLOCK", "5.1e7") or 0.0)
if _WORK_RATE > 0.0:
    def _clock():
        return _WORK[0] / _WORK_RATE

import numpy as np

from . import search as S
from .model import GROUND_RE, pair_groups, via_ban_for

W_REF = 0.2          # the narrowest track: a wide net's necked width at its lands


def _dilate_disk(a, rr):
    """binary_dilation(a, disk of radius rr cells), exactly: a cell is set iff a set cell
    lies within rr of it -- one distance transform over the set cells' box grown by rr.

    ⚠ scipy's binary_dilation by the disk was 12.5 s of a 72 s optical route (2026-11-10):
    each hop of a multi-leg net bans the net's other copper, grown by a track and a
    clearance, over the whole window, layer by layer. Same cells (checked on 300 masks),
    a fifth of the time."""
    out = np.zeros_like(a)
    if not a.any():
        return out
    from scipy.ndimage import distance_transform_edt
    ti, tj = np.nonzero(a)
    a0, a1 = max(0, ti.min() - rr), min(a.shape[0], ti.max() + rr + 1)
    b0, b1 = max(0, tj.min() - rr), min(a.shape[1], tj.max() + rr + 1)
    out[a0:a1, b0:b1] = distance_transform_edt(~a[a0:a1, b0:b1]) <= rr
    return out


def _max_disk(a, rr):
    """maximum_filter(a, disk footprint of radius rr), exactly, for a of non-negative
    whole numbers (occupancy counts): the sum over levels t of the disk dilation of
    a >= t. scipy's reflect border adds nothing a disk does not already reach (a mirrored
    cell lies inside the same disk). 4x faster on 200 masks, same values; past 8 levels
    scipy is used."""
    top = int(a.max()) if a.size else 0
    if top > 8:
        from scipy.ndimage import maximum_filter
        yy, xx = np.mgrid[-rr:rr + 1, -rr:rr + 1]
        return maximum_filter(a, footprint=(yy * yy + xx * xx) <= rr * rr)
    out = np.zeros(a.shape, a.dtype)
    for t in range(1, top + 1):
        out += _dilate_disk(a >= t, rr)
    return out


class Net:
    def __init__(self, name, nid, width):
        self.name, self.id, self.width = name, nid, width
        self.via_d = None       # a power net's own via (model.via_size), else the board's
        self.pieces = []        # [np.array of flat cell indices (full-board, k*ny*nx + i*nx + j)]
        self.paths = []         # [np.array of flat cell indices] laid this round
        self.rec_t = None
        self.n_t = 0
        self.rec_v = None
        self.n_v = 0
        self.bbox = None
        self.failed = False
        self.plane = False
        self.via_mult = 1.0     # a match group's vias cost more (its via budget)
        self.partner = None     # the other net of a two-net match group, routed right after it
        self.layers_only = None # a match group's allowed routing layers (indices)
        self.layers_hard = False  # layers_only from notes["net_layers"]: never relaxed
        self.same_layer = False # in a same_layer match group
        self.merge = None       # (x, y, r): a pad-merge connector's circle (match merge_at)
        self.run_layers = None  # a same_layer group's layers OUTSIDE its merge circle
        self.relaxed = False    # run_layers given up: it shared space round after round
        self.fixed = []         # copper drawn before negotiation (the merge crossing)
        self.stuck = 0          # consecutive rounds this net has shared space
        self.necks = []         # per path: bool per cell, True where it runs necked down
        self.mate = None        # the other net of a two-net match group (both directions)
        self.group = None       # its match group (board.json "match" entry), if any
        self.main_xy = None     # a pour net's island re-join: the fill its main body reaches (bool[H, W])
        self.keep_paths = None  # ...and the joins of its good pieces, kept as laid {piece: (path, necks)}


class Router:
    def __init__(self, model, via_cost=15.0, layer_cost=None, log=print, turn45=4.0, turn90=12.0):
        self.m = model
        self.turn45, self.turn90 = np.float32(turn45), np.float32(turn90)
        # the width a dynamic keep-out assumes of the OTHER net: the widest an un-widened
        # net runs (wider nets dilate their own test, necked cells mark narrower)
        self.wref = max(model.default_w, W_REF)
        self.log = log
        m = model
        self.L, self.H, self.W = m.L, m.ny, m.nx
        n = self.L * self.H * self.W
        self.occ_t = np.zeros(n, np.int32)
        self.gen_t = np.zeros(n, np.int64)
        self.occ_v = np.zeros(self.H * self.W, np.int32)
        self.gen_v = np.zeros(self.H * self.W, np.int64)
        self.hist = np.zeros(n, np.float32)
        self.hist_v = np.zeros(self.H * self.W, np.float32)
        self.gval = 0
        self.via_cost = via_cost
        lc = layer_cost or {}
        self.layer_cost = np.array([lc.get(L, 1.0) for L in m.route_layers], np.float32)
        # an inner layer gets a direction, as an engineer would give it one: alternate
        # horizontal/vertical preference on inner layers, outer layers free
        self.dir_cost = np.zeros((self.L, 2), np.float32)
        self.nets = []

    # ----------------------------------------------------------------- pieces
    def build_nets(self, skip=(), pours=None):
        """pours: {net: set of layers it is poured on}. Such a net is joined to its planes,
        not pad to pad (see _to_plane)."""
        pours = pours or {}
        m = self.m
        L, H, W = self.L, self.H, self.W
        lid = {n: k for k, n in enumerate(m.route_layers)}
        # a declared pair is laid by hand (model.pair_groups): its nets are never routed,
        # and their pads and copper stay fixed copper that every other net keeps clear of
        pairs = pair_groups(m.notes)
        self.pair_nets = {x for _, ns in pairs for x in ns}
        pair_open = set()
        by_net = {}
        for p in m.pads:
            if p["net"]:
                by_net.setdefault(p["net"], []).append(("p", p))
        for s in m.segs:
            if s["net"] and s["layer"] in lid:
                by_net.setdefault(s["net"], []).append(("s", s))
        for v in m.vias:
            if v["net"]:
                by_net.setdefault(v["net"], []).append(("v", v))
        for name in sorted(by_net):
            if name in skip:
                continue
            items = by_net[name]
            if sum(1 for k, _ in items if k == "p") < 2 and not any(k != "p" for k, _ in items):
                continue
            cells = [self._cells(k, it, lid) for k, it in items]
            # union items that share a cell
            up = list(range(len(items)))

            def find(a):
                while up[a] != a:
                    up[a] = up[up[a]]
                    a = up[a]
                return a
            owner = {}
            for a, cs in enumerate(cells):
                for c in cs.tolist():
                    b = owner.setdefault(c, a)
                    if b != a:
                        up[find(a)] = find(b)
            groups = {}
            for a in range(len(items)):
                groups.setdefault(find(a), []).append(a)
            if name in self.pair_nets:
                if sum(1 for g in groups.values() if any(cells[a].size for a in g)) > 1:
                    pair_open.add(name)
                continue
            if name in pours:
                from .model import _in_poly
                pl = pours[name]               # [(layer, outline pts)]

                def inside(x, y, layers):
                    return any(L_ in layers and bool(_in_poly(np.array([[x]]), np.array([[y]]), pts)[0, 0])
                               for L_, pts in pl)

                def planed(a):
                    # reached by one of the net's pours: copper on the pour's layer, inside
                    # its outline (a via or through-hole land is on every layer)
                    k, it = items[a]
                    if k == "v":
                        return inside(it["x"], it["y"], set(m.layers))
                    if k == "p":
                        return inside(it["gx"], it["gy"], set(m.layers) if it["cu"] is None else it["cu"])
                    return (inside(it["x1"], it["y1"], {it["layer"]})
                            or inside(it["x2"], it["y2"], {it["layer"]}))
                # ⚠ A FILL IN TWO PIECES IS NOT ONE PLANE (output_board mL2, 2026-11-14): the
                # +24V and PB_VBUS bands were already cut in two by other parts' pads before
                # any routing, and every pad in either fragment counted as reached -- R75.1
                # sat in a 3.9 mm2 fragment of its own, open, and nothing joined it. Fragments
                # are linked by the net's own copper touching two of them (stitch vias, a
                # through-hole land, a track); the linked set with the most area is the plane,
                # a group touching only the others is a piece to join, and joins land only in
                # the plane's fragments.
                def _ar(pts):
                    xs, ys = np.array([q[0] for q in pts]), np.array([q[1] for q in pts])
                    return abs(float(np.dot(xs, np.roll(ys, 1)) - np.dot(ys, np.roll(xs, 1)))) / 2.0

                # ⚠ AN SMD PAD IN ITS OWN LAYER'S POUR IS NOT JOINED BY THAT POUR ALONE
                # (connector_board d15 rerouted, 2026-11-15): J2.2 (GND, F.Cu) counted as
                # reached because it sat in the F.Cu GND pour, so it got no stub of its own;
                # LEV_L took a lane 1.65 mm higher and with LEV_H and PED_H fenced the patch
                # into a 22 mm2 island -- one open, and close_last "closed" it with 0 mm. On a
                # layer that is also ROUTED, other nets' tracks can cut that fill anywhere. Where
                # the net pours another layer too, such a pad is its own piece: _to_plane gives
                # it a stub and a via into the planes, as an engineer drops one beside a ground
                # pad. On by default since its A/B (2026-11-15: connector_board 0/0, optical
                # 0/0 0 FAIL, output_panel 0/0 -- all same or better); OWNROUTE_PAD_OWN_JOIN=0
                # turns it off.
                pour_layers = {L_ for L_, _ in pl}

                def own_join(it):
                    if not self.PAD_OWN_JOIN or it["cu"] is None:
                        return False
                    mine = set(it["cu"]) & pour_layers
                    return bool(mine) and mine <= set(lid) and bool(pour_layers - set(it["cu"]))

                def in_frag(fi, a):
                    L_, pts = pl[fi]
                    k, it = items[a]
                    one = lambda x, y, lays: L_ in lays and bool(_in_poly(np.array([[x]]), np.array([[y]]), pts)[0, 0])
                    if k == "v":
                        return one(it["x"], it["y"], set(m.layers))
                    if k == "p":
                        if own_join(it):
                            return False
                        return one(it["gx"], it["gy"], set(m.layers) if it["cu"] is None else it["cu"])
                    return one(it["x1"], it["y1"], {it["layer"]}) or one(it["x2"], it["y2"], {it["layer"]})
                gl = list(groups.values())
                touch = [{fi for fi in range(len(pl)) for a in g if in_frag(fi, a)} for g in gl]
                fu = list(range(len(pl)))

                def ff(x):
                    while fu[x] != x:
                        fu[x] = fu[fu[x]]
                        x = fu[x]
                    return x
                for t_ in touch:
                    t_ = sorted(t_)
                    for o_ in t_[1:]:
                        fu[ff(o_)] = ff(t_[0])
                comp = {}
                for fi in range(len(pl)):
                    comp[ff(fi)] = comp.get(ff(fi), 0.0) + _ar(pl[fi][1])
                main = max(comp, key=comp.get) if comp else None
                mainf = {fi for fi in range(len(pl)) if ff(fi) == main}
                if len(comp) > 1:
                    print("  %s: its fill is in %d unlinked part(s); the plane is the %.0f mm2 one, "
                          "copper on the others is joined to it" % (name, len(comp), comp[main]))
                reach = [a for g, t_ in zip(gl, touch) if t_ & mainf for a in g]
                # ...and a cut-off fragment is ONE piece: its own fill joins every group on it
                # (mL2: one piece per group made PA_VOUT / PB_VOUT 11 joins each, and the
                # crowding cost USBA_DP / DM); a group on no fragment is its own piece
                byc = {}
                loose = []
                for g, t_ in zip(gl, touch):
                    if t_ & mainf:
                        continue
                    if t_:
                        byc.setdefault(ff(min(t_)), []).extend(g)
                    else:
                        loose.append(g)
                loose = list(byc.values()) + loose
                if not loose:
                    continue
                net = Net(name, m.net_id[name], m.width[name])
                net.plane = True
                net.via_d, net.via_drill = m.via_size.get(name, (m.via_d, m.via_drill))
                net.pour_polys = [pl[fi][1] for fi in sorted(mainf)] or [pts for _, pts in pl]
                net.pieces = ([np.unique(np.concatenate([cells[a] for a in reach]))]
                              if reach else [np.empty(0, np.int64)])
                net.pieces += [np.unique(np.concatenate([cells[a] for a in g])) for g in loose]
                allc = np.concatenate(net.pieces[1:])
                r = allc % (H * W)
                ii, jj = r // W, r % W
                net.bbox = (int(ii.min()), int(ii.max()), int(jj.min()), int(jj.max()))
                self.nets.append(net)
                continue
            pieces = [np.unique(np.concatenate([cells[a] for a in g])) for g in groups.values()]
            pieces = [p for p in pieces if p.size]
            if len(pieces) < 2:
                continue
            net = Net(name, m.net_id[name], m.width[name])
            net.via_d, net.via_drill = m.via_size.get(name, (m.via_d, m.via_drill))
            net.pieces = sorted(pieces, key=lambda p: -p.size)
            allc = np.concatenate(net.pieces)
            r = allc % (H * W)
            ii, jj = r // W, r % W
            net.bbox = (int(ii.min()), int(ii.max()), int(jj.min()), int(jj.max()))
            self.nets.append(net)
        # shortest first: the only place order matters is round one
        # ⚠ REPLAYS IN LOCKSTEP ARE ONE SAMPLE (brain_board mVW48a/b, 2026-11-19): budgets run on
        # process_time, so two replays of one board launched together came out byte-identical.
        # OWNROUTE_SEED=<int> jitters round one's order (each net's span x 1 +- SEED_JITTER, drawn
        # per net name from the seed) so an A/B arm's replays are independent. Unset: unchanged.
        seed = os.environ.get("OWNROUTE_SEED", "")
        if seed:
            import random
            jit = {n.name: 1.0 + random.Random("%s/%s" % (seed, n.name)).uniform(-self.SEED_JITTER, self.SEED_JITTER)
                   for n in self.nets}
            self.nets.sort(key=lambda n: (((n.bbox[1] - n.bbox[0]) + (n.bbox[3] - n.bbox[2])) * jit[n.name], n.name))
            self.log("  OWNROUTE_SEED=%s: round-one order jittered +-%g" % (seed, self.SEED_JITTER))
        else:
            self.nets.sort(key=lambda n: ((n.bbox[1] - n.bbox[0]) + (n.bbox[3] - n.bbox[2]), n.name))
        # matched groups (USB pairs): vias priced to their budget, the two routed back to back
        by = {n.name: n for n in self.nets}
        # notes["net_layers"]: a net kept to these layers whatever happens (model.net_layers)
        _lid = {n_: k for k, n_ in enumerate(m.route_layers)}
        for _nm, _lays in (getattr(m, "net_layers", None) or {}).items():
            _keep = {_lid[L_] for L_ in _lays if L_ in _lid}
            if _nm in by and _keep:
                by[_nm].layers_only, by[_nm].layers_hard = _keep, True
        for g in m.notes.get('match', ()) or ():
            names = [x for x in g.get('nets', ()) if x in by]
            for x in names:
                by[x].group = g
            # ⚠ ONLY A GROUP WITH A VIA BUDGET PRICES ITS VIAS UP (optical ULPI, 2026-11-08):
            # ULPI declares max_vias null -- 60 MHz, the budget is skew -- yet its twelve
            # nets paid x20 a via, could not escape U7's pin row, and ULPI_D3 / D4 were
            # ripped out run after run
            if g.get("max_vias") is not None:
                for x in names:
                    by[x].via_mult = 20.0
            # ⚠ A same_layer PAIR STAYS ON ITS LAYERS (optical USB_HS, 2026-11-08): the router
            # bridged J1's B-side DP on In2 and DM on F.Cu, and the pair split its layer set
            # (quality A3). Both nets may use only the layers ALL of the group's own fixed
            # copper already shares (else any layer that copper uses).
            if g.get("same_layer") and names:
                for x in names:
                    by[x].same_layer = True
            # ⚠ A PAD-MERGE CONNECTOR IS JOINED FIRST, INSIDE ITS CIRCLE, and the pair RUNS
            # on its lands' layer (optical USB_HS, 2026-11-08). A USB-C carries D+ on A6
            # and B6 either side of D-'s A7, so one rail must hop a layer to join its two
            # lands -- the standard crossing. verify excludes copper within merge_r of the
            # connector for exactly that; the router spread the hop 6 mm along B.Cu, past
            # the circle, and the pair read as split and 11 mm skewed. Join each net's
            # lands at the connector first, inside the circle (all layers), then keep the
            # run outside it on the lands' common layer (falls back if that cannot route).
            if g.get("merge_at") and names:
                at = next(((p["fpx"], p["fpy"]) for p in m.pads
                           if p.get("name", "").startswith(g["merge_at"] + ".")), None)
                if at is not None:
                    r = float(g.get("merge_r", 4.0)) - 0.5
                    for x in names:
                        by[x].merge = (at[0], at[1], r)
                    if g.get("same_layer"):
                        lid = {n_: k for k, n_ in enumerate(m.route_layers)}
                        run = set(range(len(m.route_layers)))
                        for p in m.pads:
                            if p["net"] in names and p["cu"] is not None:
                                run &= {lid[c] for c in p["cu"] if c in lid}
                        if run:
                            for x in names:
                                by[x].run_layers = run
                lid = {n_: k for k, n_ in enumerate(m.route_layers)}
                per = [{lid[s["layer"]] for s in m.segs if s["net"] == x and s["layer"] in lid}
                       for x in g.get("nets", ())]
                per = [s for s in per if s]
                keep = set.intersection(*per) if per else set()
                keep = keep or (set.union(*per) if per else set())
                if keep:
                    for x in names:
                        by[x].layers_only = keep
            # ⚠ A same_layer PAIR WITHOUT A MERGE CONNECTOR RUNS ON ITS LANDS' LAYER TOO
            # (optical HUB_PHY, 2026-11-09): nothing held it, the leading rail dived to B.Cu
            # wherever its lane was busy, its mate followed the layers it was handed, and the
            # negotiation ended with the pair split -- which no finish attempt could undo on
            # a board settled round it. An engineer lays a hub-to-PHY pair on the layer both
            # chips sit on. Same strict-then-relaxed rule as the merge case.
            if g.get("same_layer") and not g.get("merge_at") and names:
                lid_ = {n_: k for k, n_ in enumerate(m.route_layers)}
                run = set(range(len(m.route_layers)))
                for p in m.pads:
                    if p["net"] in names and p["cu"] is not None:
                        run &= {lid_[c] for c in p["cu"] if c in lid_}
                if run and len(run) < len(m.route_layers):
                    for x in names:
                        by[x].run_layers = run
            if len(names) == 2:
                a_, b_ = by[names[0]], by[names[1]]
                b_.partner = a_
                a_.mate, b_.mate = b_, a_
                self.nets.remove(b_)
                self.nets.insert(self.nets.index(a_) + 1, b_)
        self._static_unreachable()
        self.pairs_open = [(label, [x for x in ns if x in pair_open])
                           for label, ns in pairs if pair_open & set(ns)]
        if self.pair_nets:
            self.log("  %d declared pair net(s) are not routed: their copper stays as it is" % len(self.pair_nets))
        if self.pairs_open:
            self.log("  %s (open rails: %s)" % (self.pairs_note(), ", ".join(
                x for _, ns in self.pairs_open for x in ns)))
        return self.nets

    def pairs_note(self):
        """"2 pair(s) to lay by hand: USBB, SVC" for the declared pairs build_nets found not
        joined up ("" when there are none). They are not failed nets: the router does not
        route them, so they count in no open / failed total and drive no retry."""
        po = getattr(self, "pairs_open", None) or []
        return "%d pair(s) to lay by hand: %s" % (len(po), ", ".join(label for label, _ in po)) if po else ""

    # A net whose pieces sit in DIFFERENT regions of the board's static map -- the outline
    # and the rule-area keep-outs, which bind every net alike -- cannot be routed by any
    # amount of negotiation. ⚠ OUTPUT_BOARD mF (2026-11-13): three digital parts placed
    # inside the isolated audio corner, its moat sealed by a rule area on every layer, and
    # the placement-scoring route negotiated their five nets for 3017 s (budget 900) until
    # the flow's timeout killed it. Refused here in about a second, by name; the nets go to
    # self.unreachable and run() reports them failed without routing them.
    STATIC_COARSE = 4                # cells per coarse cell (0.2 mm at the 0.05 pitch)

    def _static_unreachable(self):
        self.unreachable = []
        m = self.m
        if not m.keepouts:
            return
        from scipy.ndimage import label
        from .model import _in_poly
        L, H, W, f = self.L, self.H, self.W, self.STATIC_COARSE
        h, w = -(-H // f), -(-W // f)
        ys = m.cy[::f][:h]
        xs = m.cx[::f][:w]
        X, Y = np.meshgrid(xs, ys)
        # coarse "open" per routing layer: inside the board, not in a track ban. Sampled at
        # the coarse cell's corner -- a wall thinner than a coarse cell can be missed, which
        # only ever makes the map MORE connected: a missed refusal, never a wrong one.
        inside = m.edge[::f, ::f][:h, :w] > 0
        opened = np.repeat(inside[None], L, axis=0)
        via_ok = inside.copy()
        for z in m.keepouts:
            zin = _in_poly(X, Y, z["pts"])
            if z["tracks"]:
                for k, ln in enumerate(m.route_layers):
                    if ln in z["layers"] or "*.Cu" in z["layers"]:
                        opened[k] &= ~zin
            if z["vias"] or z["tracks"]:
                via_ok &= ~zin
        lab = np.zeros((L, h, w), np.int64)
        base = 0
        for k in range(L):
            lk, n = label(opened[k])
            lab[k] = np.where(lk > 0, lk + base, 0)
            base += n
        if base == 0:
            return
        parent = np.arange(base + 1)

        def find(a):
            while parent[a] != a:
                parent[a] = parent[parent[a]]
                a = parent[a]
            return a
        for k in range(1, L):            # a via joins the layers wherever one may stand
            both = via_ok & (lab[k] > 0) & (lab[k - 1] > 0)
            for a_, b_ in set(zip(lab[k][both].tolist(), lab[k - 1][both].tolist())):
                ra, rb = find(a_), find(b_)
                if ra != rb:
                    parent[ra] = rb
        keep = []
        for net in self.nets:
            # ⚠ PLANE NETS TOO (output_board mJ, 2026-11-13): U30, the isolated converter,
            # sat 3.81 mm off the moat -- its AGND pin on the charger side, the AGND pour and
            # every other AGND pad on the audio side -- and a plane net was not checked here,
            # so the cut showed up 50 minutes later as 50 unconnected AGND items. A plane
            # net's piece 0 is its pour: the pour's regions must reach every pad piece.
            if net.mate is not None or len(net.pieces) < 2:
                keep.append(net)
                continue
            roots = []
            for pc in net.pieces:
                k = pc // (H * W)
                rc = pc % (H * W)
                ids = lab[k, (rc // W) // f, (rc % W) // f]
                ids = {find(int(x)) for x in ids[ids > 0]}
                if not ids:              # a piece wholly on blocked cells: no claim
                    roots = None
                    break
                roots.append(ids)
            if roots is None:
                keep.append(net)
                continue
            # pieces join if they share a region; anything left apart is unreachable
            reach = set(roots[0])
            grown = True
            rest = roots[1:]
            idx = {id(r_): q for q, r_ in enumerate(roots)}
            while grown and rest:
                grown = False
                for r_ in list(rest):
                    if r_ & reach:
                        reach |= r_
                        rest.remove(r_)
                        grown = True
            if rest:
                net.failed = True
                self.unreachable.append(net)
                where = []
                for r_ in rest[:4]:      # the stray pieces, by a cell of each (board mm)
                    c0 = int(net.pieces[idx[id(r_)]][0])
                    rc = c0 % (H * W)
                    where.append("(%.2f, %.2f) on %s" % (m.cx[rc % W], m.cy[rc // W],
                                                         m.route_layers[c0 // (H * W)]))
                (getattr(self, "log", None) or print)(
                    "UNREACHABLE: %s -- its %s lie in %d separate region(s) of the board's "
                    "outline and keep-outs; refused before negotiation. Cut off: %s"
                    % (net.name, "pour and pads" if net.plane else "pads", len(rest) + 1,
                       "; ".join(where)))
            else:
                keep.append(net)
        self.nets = keep

    def _cells(self, kind, it, lid):
        """Flat indices of the grid cells inside an item's copper, on its layers."""
        m = self.m
        H, W = self.H, self.W
        p = m.pitch
        if kind == "p":
            from .model import pad_dist, pad_reach
            r = pad_reach(it)
            i0, i1, j0, j1 = m._window(it["gx"] - r, it["gy"] - r, it["gx"] + r, it["gy"] + r, 0.0)
            X, Y = np.meshgrid(m.cx[j0:j1], m.cy[i0:i1])
            inside = pad_dist(it, X, Y) <= 1e-9
            if not inside.any():          # a land smaller than a cell: its nearest cell
                ci, cj = m.ij(it["gx"], it["gy"])
                inside = np.zeros_like(inside)
                inside[min(max(ci - i0, 0), inside.shape[0] - 1), min(max(cj - j0, 0), inside.shape[1] - 1)] = True
            layers = [k for L_, k in lid.items() if it["cu"] is None or L_ in it["cu"]]
        elif kind == "s":
            h = it["half"]
            i0, i1, j0, j1 = m._window(min(it["x1"], it["x2"]), min(it["y1"], it["y2"]),
                                       max(it["x1"], it["x2"]), max(it["y1"], it["y2"]), h)
            X, Y = np.meshgrid(m.cx[j0:j1], m.cy[i0:i1])
            from .model import _d_pts_seg
            inside = _d_pts_seg(X, Y, it["x1"], it["y1"], it["x2"], it["y2"]) <= h + 1e-9
            layers = [lid[it["layer"]]]
        else:
            i0, i1, j0, j1 = m._window(it["x"], it["y"], it["x"], it["y"], it["r"])
            X, Y = np.meshgrid(m.cx[j0:j1], m.cy[i0:i1])
            inside = np.hypot(X - it["x"], Y - it["y"]) <= it["r"] + 1e-9
            layers = list(range(self.L))
        ii, jj = np.nonzero(inside)
        ii, jj = ii + i0, jj + j0
        out = [(k * H + ii) * W + jj for k in layers]
        return np.concatenate(out).astype(np.int64) if out else np.empty(0, np.int64)

    # ----------------------------------------------------------------- one net
    REGION_COST = 6.0                # crossing another net's regional pour (model.region_net)
    WHOLE_COST = 200.0               # crossing another net's WHOLE pour (model.whole_net)
    DEBUG_MERGE = False
    DIVE_STUB = 1.0                  # a diving rail keeps to the surface this near its lands
    OFFRUN_COST = 4.0                # a relaxed pair's cell price off its home layers
    WIDEN_AFTER = 3                  # rounds a net may share before its search window widens...
    STALL_ROUNDS = 2                 # ...once the whole negotiation is this many rounds without gain
    SUB_STALL_STOP = 3               # a re-negotiation round locked copper stops this many rounds without gain
    SEED_JITTER = 0.15               # OWNROUTE_SEED: round-one order, each net's span scaled by 1 +- this
    RELAX_AFTER = 10                 # rounds a layer-held pair may share before it is relaxed (4 relaxed USB mid-negotiation, 11-08)
    FILL_MARGIN = 0.15               # a plane-join via's pad this far inside the fill's edge
    PAD_OWN_JOIN = os.environ.get("OWNROUTE_PAD_OWN_JOIN", "1") == "1"   # build_nets: an SMD plane pad gets its own stub + via
    PLANE_JOIN_MM = (2.0, 6.0)       # a plane join looks this near its piece first (then everywhere)
    RING_COST = 4.0                  # inside another net's poured land's thermal room (model.ring_net)
    VOID_COST = 3.0                  # over a void in the track's return plane (model.ref_void)
    NECK_W = W_REF                   # a net's width where it necks down at its own lands
    NECK_MM = 1.2                    # ...within this distance of its own copper
    TURN_STATES_MAX = 40_000_000     # heading-aware search up to this many states (x9 cells)
    PLANE_PARTIAL = True             # a plane net still sharing loses only its sharing joins (_rip)
    PLANE_OPEN_PIECE = os.environ.get("ROUTER_PLANE_OPEN_PIECE", "1") == "1"   # see _to_plane
    # ⚠ THE LAST ROUND IS NOT THE BEST ROUND (brain_board mV25, 2026-11-17): pf x1.6 a round
    # reached 1e6 and the sharing count swung 21..41 from round to round; the budget ran out at
    # round 32 with 27 sharing, all ripped, while round 28 had left 21. With this on, _rounds
    # keeps the copper of its best round (fewest sharing + failed) and ends on it.
    BEST_ROUND = os.environ.get("ROUTER_BEST_ROUND", "1") == "1"
    TREE_PARTIAL = os.environ.get("ROUTER_TREE_PARTIAL", "1") == "1"   # see _bad_joins
    RIP_RECHECK = os.environ.get("ROUTER_RIP_RECHECK", "1") == "1"     # see _rip
    NO_SHORTS_COVER = os.environ.get("ROUTER_NO_SHORTS_COVER", "1") == "1"   # see _no_shorts
    PAIR_BAND = float(os.environ.get("ROUTER_PAIR_BAND", "0.6"))   # the partner's price in its band (_route_in)
    TREE_PARTIAL_MIN = 6             # pieces: a smaller tree net is ripped whole, as before
    # pf's ceiling (0 = none). Past a few hundred, occupied cells are walls whatever pf is,
    # and the round-to-round swing (mV25: 21..41 sharing from pf 1e3 on) is the price
    # outrunning history (hf 0.4 a round): a capped pf leaves history to break the ties.
    PF_MAX = float(os.environ.get("ROUTER_PF_MAX", "0"))
    PLANE_MAIN = True                # plane joins aim at the main body's fill as it stands (_rounds)
    # RAILS EARLY (DEFAULT; OWNROUTE_RAILS_EARLY=0 turns it off; the EE order, power before
    # signals): rails -- non-plane nets drawn at least RAIL_W_MIN wide -- are negotiated alone on
    # the empty board, widest first, then held RAILS_HOLD_ROUNDS signal rounds before everything
    # negotiates.
    # ⚠ WHY: brain_board q6c's 12 power OPENs (V5_PRE L1 > U36, +24V Q209 > F203, +5V_OPT U15 > J4)
    # all fit at width on the board with only pads and frozen copper; the routed signals boxed
    # them in (trunk_probe, F.Cu: 0.15 / -0.05 / 0.35 against 0.44 / 0.25 / 0.90 wanted).
    # A/B 2026-11-25 (brain_board fold5_s2, one placed board, 2 seeds): joins_open 49 / 41 on
    # against 58 / 59 off, power gate 2F/8O and 2F/6O against 3F/9O and 4F/7O (PB_VBUS_J clears);
    # time a wash (every arm over 1 h; seed 2 on +28 % cpu, seed 1 even). Ruled a win, made default.
    RAIL_W_MIN = 0.40
    RAILS_ROUNDS = 6
    RAILS_HOLD_ROUNDS = 3
    RAILS_BUDGET = 0.2               # share of the run's budget each early stage may spend
    NOPATH_RETRY = 3                 # rounds a net may find no path before _rounds stops searching it
    PLANE_KEEP = True                # a sharing plane net re-joins only its sharing pieces (_rounds)
    LEFT_ISLANDS = os.environ.get("OWNROUTE_LEFT_ISLANDS", "1") != "0"   # _left_w: island-only plane net = its islands
    ESC_PLANE_PINS = os.environ.get("OWNROUTE_ESC_PLANE_PINS", "0") != "0"  # _escape_map: plane pins off their pour's layers (opt-in pending mL2)

    # ⚠ HEURISTIC WEIGHT 1.2 (optical S53o0, 2026-11-09): negotiation 123 -> 90 s, same
    # nets, same pair faults (none), +0.4 % track, vias 192 -> 191. Congestion pricing
    # leaves the straight-line heuristic weak; a small weight buys most of the speed back.
    ASTAR_EPS = 1.2
    # ⚠ HEURISTIC TO THE NEAREST TARGET CELL, NOT ITS BOX (optical BOOT0, 2026-11-09: lands
    # spread over a 9 x 15 mm box left the search unguided inside it -- 7.7 M states, 5.6 s,
    # for one 46 mm net). See search.astar_s_h.
    HMAP = True

    def _astar(self, cellf, vcellf, src, tgt, L, h, w, tb, dir_cost, vmult=1.0):
        vc = np.float32(self.via_cost * vmult)
        bufs = self.__dict__.setdefault("_bufs", S.Buffers())
        src_idx = np.flatnonzero(src).astype(np.int64)
        eps = np.float32(self.ASTAR_EPS)
        turn = L * h * w * 9 <= self.TURN_STATES_MAX and self.turn45 + self.turn90 > 0
        _WORK[0] += L * h * w * (9 if turn else 1)
        if self.HMAP:
            # straight-line distance to the nearest target cell, in cells (search.py)
            from scipy.ndimage import distance_transform_edt
            t2 = tgt.reshape(L, h * w).any(axis=0).reshape(h, w)
            hmap = (S.edt_to(t2) if t2.any() else distance_transform_edt(~t2).astype(np.float32)).ravel()
            if turn:
                g, par, st, base = bufs.take(L * h * w * 9)
                return S.astar_turn_s_h(cellf, vcellf, src_idx, tgt, L, h, w, vc, tb, hmap,
                                        dir_cost, self.turn45, self.turn90, eps, g, par, st, base)
            g, par, st, base = bufs.take(L * h * w)
            return S.astar_s_h(cellf, vcellf, src_idx, tgt, L, h, w, vc, tb, hmap, dir_cost, eps,
                               g, par, st, base)
        if turn:
            g, par, st, base = bufs.take(L * h * w * 9)
            return S.astar_turn_s(cellf, vcellf, src_idx, tgt, L, h, w, vc, tb, dir_cost,
                                  self.turn45, self.turn90, eps, g, par, st, base)
        g, par, st, base = bufs.take(L * h * w)
        return S.astar_s(cellf, vcellf, src_idx, tgt, L, h, w, vc, tb, dir_cost, eps,
                         g, par, st, base)

    USE_GLOBAL = True                # plan every net on a coarse grid first (globalroute.py): placement feedback
    # ⚠ CORRIDORS DID NOT PAY (optical S53o0, 2026-11-09): holding the detailed search to
    # the plan halved round 1 but nets shared longer, 123 s either way (131 s releasing a
    # net at its first share). Kept, off, for a better plan to try again.
    CORRIDORS = False
    CORR_WIDEN = 2                   # corridor = the plan's squares widened this many squares
    CORR_RELAX = 3                   # rounds a net may share space inside its corridor before it leaves it

    def _corridor(self, net):
        """⚠ PLAN FIRST, THEN DRAW (2026-11-09): with congestion priced in, a long net's
        true cost runs far over the straight-line heuristic and A* explored millions of
        states (optical BOOT0, 3.4 s a search). The global plan gives each net a corridor;
        the detailed search keeps to it, and leaves it only if no path fits there or the
        net keeps sharing space (CORR_RELAX rounds): a plan is a guide, not a cage."""
        gr = getattr(self, "_gr", None)
        if (not self.CORRIDORS or gr is None or net.plane or net.stuck >= self.CORR_RELAX
                or net.fixed):
            return None
        c = gr.corridor(net.name, widen=self.CORR_WIDEN)
        if not c.any():
            return None
        # every land of the net must sit in it, or the search cannot even start there
        for p in net.pieces:
            r = p % (self.H * self.W)
            if not c[(r // self.W) // gr.b, (r % self.W) // gr.b].any():
                return None
        return c

    # ⚠ A FINE-PITCH PIN LEAVES STRAIGHT OUT (optical U7, C112 moved 0.6 mm, 2026-11-09):
    # eight ULPI pins at 0.5 mm pitch all leave north on F.Cu; straight-out escapes fit (a
    # track and its clearance is 0.357), but the router laid them as it pleased, a neighbour
    # jogged into the next pin's exit, and whichever of D3 / D4 went second could not get
    # out -- both ripped out, on a placement whose neighbours route. An engineer plans the
    # fan-out first: each pin's first ESC_MM is its own. Other nets crossing that stub pay
    # ESC_COST (a price, not a wall: a board that needs it can still cross).
    ESC_COST = 4.0
    ESC_MM = 0.8
    ESC_PITCH = 0.8                  # a part is fine-pitch below this pad pitch...
    ESC_PINS = 8                     # ...with at least this many pads

    def _escape_map(self):
        es = getattr(self, "_esc", None)
        if es is not None:
            return es
        m = self.m
        L, H, W = self.L, self.H, self.W
        es = np.zeros((L, H, W), np.int32)
        lid = {n_: k for k, n_ in enumerate(m.route_layers)}
        # ⚠ A PLANE NET'S PIN ESCAPES TOO, OFF ITS POUR'S LAYERS (output_board mL2,
        # 2026-11-14): every pad on a poured net was skipped here, so U1.126 -- GND on the
        # CM5 connector's 0.5 mm F.Cu row, GND poured on In1 / B.Cu only -- had no stub, and
        # its neighbours' fan-out vias stood at both ends of it (+3V3D north, VCAP2 south):
        # its join was ripped every round and it finished open. A pin on its own pour's
        # layer is joined by the fill; any other needs its exit like a signal pin.
        plane = {(n_, L_) for n_, ps in m.pours.items() for L_, _ in ps}
        by = {}
        for p in m.pads:
            ref = (p.get("name") or "").rsplit(".", 1)[0]
            if ref:
                by.setdefault(ref, []).append(p)
        need = self.wref / 2.0 + m.clear + m.margin - m.pitch
        for ref, pads in by.items():
            if len(pads) < self.ESC_PINS:
                continue
            xy = np.array([(p["gx"], p["gy"]) for p in pads])
            d = np.hypot(xy[:, None, 0] - xy[None, :, 0], xy[:, None, 1] - xy[None, :, 1])
            np.fill_diagonal(d, np.inf)
            if np.median(d.min(axis=1)) >= self.ESC_PITCH:
                continue
            cx, cy = xy.mean(axis=0)
            for p in pads:
                if not p["net"] or p["net"] not in m.net_id or not p.get("cu"):
                    continue
                if (any((p["net"], c) in plane for c in p["cu"]) if self.ESC_PLANE_PINS
                        else p["net"] in m.pours):
                    continue
                ks = [lid[c] for c in p["cu"] if c in lid]
                if len(ks) != 1:
                    continue                # a through land escapes by any layer
                ax, ay = p["x2"] - p["x1"], p["y2"] - p["y1"]
                la = math.hypot(ax, ay)
                if la < 1e-6:
                    continue
                ux, uy = ax / la, ay / la
                if (p["gx"] - cx) * ux + (p["gy"] - cy) * uy < 0:
                    ux, uy = -ux, -uy
                tx, ty = p["gx"] + ux * (la / 2.0 + p["r"]), p["gy"] + uy * (la / 2.0 + p["r"])
                ex, ey = tx + ux * self.ESC_MM, ty + uy * self.ESC_MM
                x0, x1 = min(tx, ex) - need, max(tx, ex) + need
                y0, y1 = min(ty, ey) - need, max(ty, ey) + need
                j0, j1 = max(0, int((x0 - m.x0) / m.pitch)), min(W, int((x1 - m.x0) / m.pitch) + 2)
                i0, i1 = max(0, int((y0 - m.y0) / m.pitch)), min(H, int((y1 - m.y0) / m.pitch) + 2)
                if i0 >= i1 or j0 >= j1:
                    continue
                X, Y = np.meshgrid(m.cx[j0:j1], m.cy[i0:i1])
                t = np.clip((X - tx) * ux + (Y - ty) * uy, 0.0, self.ESC_MM)
                dd = np.hypot(X - (tx + t * ux), Y - (ty + t * uy))
                sub = es[ks[0], i0:i1, j0:j1]
                sub[(dd < need) & (sub == 0)] = m.net_id[p["net"]]
        self._esc = es
        return es

    def _window(self, net, margin_mm):
        mc = int(math.ceil(margin_mm / self.m.pitch))
        i0, i1, j0, j1 = net.bbox
        return (max(0, i0 - mc), min(self.H, i1 + mc + 1), max(0, j0 - mc), min(self.W, j1 + mc + 1))

    def _route_net(self, net, pf):
        m = self.m
        self._partial_open = 0
        L, H, W = self.L, self.H, self.W
        # the global plan's corridor first (globalroute.py), then the net's own windows
        corr = self._corridor(net)
        for strict in ((True, False) if net.run_layers and not net.relaxed else (False,)):
            self._strict = strict
            # ⚠ A NET THAT KEEPS SHARING LOOKS WIDER (pi_cap, 2026-11-09): the window grew
            # only when it held NO path, and a shared one always exists, so SCK_FOOT_PI and
            # UI_SW_C fought over one gap in the socket row for eight rounds at pf 576 while
            # room lay just outside both windows, and both were ripped out. An engineer
            # stuck like that steps back: once the negotiation has STALLED (no better for
            # STALL_ROUNDS rounds), a net that has shared WIDEN_AFTER rounds starts at
            # 12 mm, after twice that over the whole board. Only when stalled: widening
            # while the negotiation still improved moved optical's nets round its USB pair
            # and left the pair unfinishable; and never a two-net match group, which has
            # its own way out (RELAX_AFTER).
            margins = (4.0, 12.0, 1e4)
            if net.mate is not None or not getattr(self, "_stalled", False):
                pass
            elif net.stuck >= 2 * self.WIDEN_AFTER:
                margins = (1e4,)
            elif net.stuck >= self.WIDEN_AFTER:
                margins = (12.0, 1e4)
            for margin in ((("corr", corr),) if corr is not None else ()) + margins:
                if isinstance(margin, tuple):
                    self._corr = margin[1]
                    win = self._window(net, 4.0)
                else:
                    self._corr = None
                    win = self._window(net, margin)
                self._necks = []
                paths = self._route_in(net, pf, win)
                self._corr = None
                if paths is not None:
                    net.necks = [np.zeros(p.size, bool) for p in net.fixed] + self._necks
                    return list(net.fixed) + paths
                if win == (0, H, 0, W):
                    break
        return None

    def _route_in(self, net, pf, win):
        m = self.m
        L, H, W = self.L, self.H, self.W
        i0, i1, j0, j1 = win
        h, w = i1 - i0, j1 - j0
        # fixed-copper legality for this net in the window
        nid = net.id
        sl = (slice(None), slice(i0, i1), slice(j0, j1))
        fd = np.where(m.n1[sl] == nid, m.d2[sl], m.d1[sl])
        legal = fd >= net.width / 2.0 + m.clear + m.margin
        legal &= (m.edge[i0:i1, j0:j1] >= net.width / 2.0 + m.edge_clear + m.margin)[None]
        allowed = net.layers_only if net.layers_hard else (None if net.relaxed else net.layers_only)
        # ⚠ WITH NO COPPER OF ITS OWN, A same_layer PAIR'S SECOND NET FOLLOWS THE FIRST
        # (optical USB_HS, 2026-11-08: layout could not lay the pair on this placement, so
        # there was nothing to key off, and DP took B.Cu while DM stayed on F.Cu).
        if (allowed is None and net.same_layer and not net.relaxed and net.partner is not None
                and net.partner.paths):
            allowed = {int(k) for pth in net.partner.paths for k in np.unique(pth // (H * W))}
        if allowed is not None:
            for k in range(L):
                if k not in allowed:
                    legal[k] = False
        circle = None
        if net.merge is not None:
            X, Y = np.meshgrid(m.cx[j0:j1], m.cy[i0:i1])
            circle = np.hypot(X - net.merge[0], Y - net.merge[1]) < net.merge[2]
            if net.run_layers and getattr(self, "_strict", False):
                for k in range(L):
                    if k not in net.run_layers:
                        legal[k] &= circle
        if net.run_layers and net.merge is None and getattr(self, "_strict", False):
            for k in range(L):
                if k not in net.run_layers:
                    legal[k] = False
        corr = getattr(self, "_corr", None)
        if corr is not None:
            gb = self._gr.b
            legal &= corr[np.ix_(np.arange(i0, i1) // gb, np.arange(j0, j1) // gb)][None]
        nvd = getattr(net, "via_d", None) or m.via_d     # a power net's via is its own size (model.via_size)
        vlegal = np.all(fd >= nvd / 2.0 + m.clear + m.margin, axis=0)
        vlegal &= m.edge[i0:i1, j0:j1] >= nvd / 2.0 + m.edge_clear + m.margin
        vlegal &= ~via_ban_for(m, net.id, (i0, i1, j0, j1), nvd)
        occ =self.occ_t.reshape(L, H, W)[sl].astype(np.float32)
        if net.width > self.wref + 1e-6:
            rr = int(math.ceil((net.width - self.wref) / 2.0 / m.pitch))
            occ = np.stack([_max_disk(occ[k], rr) for k in range(L)])
        hist = self.hist.reshape(L, H, W)[sl]
        cell = (1.0 + hist) * (1.0 + pf * occ) * self.layer_cost[:, None, None]
        # ⚠ A RELAXED PAIR DIVES TO CROSS, THEN COMES BACK UP (optical USB_DP, 2026-11-08:
        # relaxed, it dived to swap sides with USB_DM and stayed down 13 mm, through the
        # room ULPI needed). Off its home layers it pays OFFRUN_COST a cell, so a dive is
        # as short as the crossing that needs it.
        home = net.run_layers or net.layers_only
        if net.relaxed and home:
            for k in range(L):
                if k not in home:
                    cell[k] = cell[k] * self.OFFRUN_COST
        # ⚠ PRICES APPLIED IN PLACE (2026-11-10): np.where(mask, cell * X, cell) built two
        # full (L, h, w) arrays per price, ~6 s of an optical route. Multiplied in place
        # where the mask holds -- the same product in the same dtype (X is a Python float,
        # so it keeps cell's), cell for cell.
        rn = m.region_net[sl]
        np.multiply(cell, self.REGION_COST, out=cell, where=(rn != 0) & (rn != nid))
        if getattr(m, "whole_any", False):
            wn = m.whole_net[sl]
            np.multiply(cell, self.WHOLE_COST, out=cell, where=(wn != 0) & (wn != nid))
        if self.ESC_COST > 1.0:
            es = self._escape_map()[sl]
            np.multiply(cell, self.ESC_COST, out=cell, where=(es != 0) & (es != nid))
        rg = m.ring_net[sl]
        np.multiply(cell, self.RING_COST, out=cell, where=(rg != 0) & (rg != nid))
        # over a slot in its return plane a signal pays VOID_COST a cell, so it crosses
        # square and short, never along (model._ref_voids)
        if not GROUND_RE.match(net.name):
            np.multiply(cell, self.VOID_COST, out=cell, where=m.ref_void[sl])
        # ⚠ A WIDE NET NECKS DOWN AT ITS OWN LANDS, as an engineer necks it: J1_VBUS at
        # 1.0 mm could not reach a USB-C pin between its neighbours and was left open. Within
        # NECK_MM of the net's own copper it may run at NECK_W where full width will not fit
        # (at a price, so it widens again as soon as it can); emit draws those cells narrow.
        neck_ok = np.zeros_like(legal)
        if net.width > self.NECK_W + 1e-6:
            from scipy.ndimage import distance_transform_edt
            own = np.zeros((L, h, w), bool)
            for p_ in net.pieces:
                kk = p_ // (H * W)
                rr = p_ % (H * W)
                ii, jj = rr // W - i0, rr % W - j0
                ok = (ii >= 0) & (ii < h) & (jj >= 0) & (jj < w)
                own[kk[ok], ii[ok], jj[ok]] = True
            narrow = fd >= self.NECK_W / 2.0 + m.clear + m.margin
            narrow &= (m.edge[i0:i1, j0:j1] >= self.NECK_W / 2.0 + m.edge_clear + m.margin)[None]
            for k in range(L):
                if own[k].any():
                    near = np.sqrt(S.edt_sq(own[k])) * m.pitch <= self.NECK_MM
                    neck_ok[k] = near & narrow[k] & ~legal[k]
            np.multiply(cell, 2.0, out=cell, where=neck_ok)
        cell[~(legal | neck_ok)] = np.inf
        if getattr(m, "frozen_any", False):
            # a frozen power band is a wall to every other net (model.frozen_net)
            fz = m.frozen_net[sl]
            fz_ban = (fz != 0) & (fz != nid)
            vz_ban = None
            if getattr(m, "frozen_d", None) is not None:
                # grown by the foreign copper's reach (model.frozen_d): a track's half width,
                # a via's radius, plus the band's own zone clearance
                # the nearest FOREIGN band: the net's own band must not hide a neighbour's
                fd_, fn_ = m.frozen_foreign(sl, nid)
                zc_ = m.frozen_zclr[fn_]
                foreign = (fn_ != 0) & (fn_ != nid)
                fz_ban = fz_ban | (foreign & (fd_ < net.width / 2.0 + zc_))
                vz_ban = (foreign & (fd_ < m.via_d / 2.0 + zc_)).any(axis=0)
            cell[fz_ban] = np.inf
        else:
            fz_ban = None
        cell = cell.astype(np.float32, copy=False)
        walls = getattr(self, "_walls", None)
        if walls:
            for o in walls:
                if o is net or not o.n_t:
                    continue
                f = o.rec_t[:o.n_t]
                kk, rr_ = f // (H * W), f % (H * W)
                ii, jj = rr_ // W - i0, rr_ % W - j0
                ok = (ii >= 0) & (ii < h) & (jj >= 0) & (jj < w)
                cell[kk[ok], ii[ok], jj[ok]] = np.inf
        self._neck_win = (neck_ok, h, w, i0, j0)
        # ⚠ A TWO-NET MATCH GROUP RUNS TOGETHER: its second net is drawn to the band one
        # pitch off its partner's centreline -- what an engineer does by routing the two as one
        if net.partner is not None and net.partner.paths:
            from scipy.ndimage import distance_transform_edt
            mine = np.zeros((L, h, w), bool)
            for pth in net.partner.paths:
                kk = pth // (H * W)
                rr = pth % (H * W)
                ii, jj = rr // W - i0, rr % W - j0
                ok = (ii >= 0) & (ii < h) & (jj >= 0) & (jj < w)
                mine[kk[ok], ii[ok], jj[ok]] = True
            sp = net.width / 2.0 + net.partner.width / 2.0 + m.clear + m.margin + self.wref / 2.0
            bc_ = int(math.ceil(sp / m.pitch + 2.5)) + 1
            for k in range(L):
                if mine[k].any():
                    # only round the partner's copper (the band is within sp of it)
                    ti, tj = np.nonzero(mine[k])
                    a0, a1 = max(0, ti.min() - bc_), min(h, ti.max() + bc_ + 1)
                    b0, b1 = max(0, tj.min() - bc_), min(w, tj.max() + bc_ + 1)
                    dd = distance_transform_edt(~mine[k][a0:a1, b0:b1]) * m.pitch
                    band = (dd >= sp - 1e-6) & (dd <= sp + 2.5 * m.pitch)
                    cell[k][a0:a1, b0:b1][band] *= self.PAIR_BAND
        occv = self.occ_v.reshape(H, W)[i0:i1, j0:j1].astype(np.float32)
        hv = self.hist_v.reshape(H, W)[i0:i1, j0:j1]
        vcell = np.where(vlegal, (1.0 + hv) * (1.0 + pf * occv), np.inf).astype(np.float32)
        if fz_ban is not None:
            vcell[fz_ban.any(axis=0)] = np.inf       # a via is on every layer, the band's too
            if vz_ban is not None:
                vcell[vz_ban] = np.inf
        if walls:
            for o in walls:
                if o is net or not o.n_v:
                    continue
                f = o.rec_v[:o.n_v]
                ii, jj = f // W - i0, f % W - j0
                ok = (ii >= 0) & (ii < h) & (jj >= 0) & (jj < w)
                vcell[ii[ok], jj[ok]] = np.inf
        # the net's own fixed vias: a layer change there is free, through the via itself
        for v in m.vias:
            if v["net"] == net.name:
                ci, cj = m.ij(v["x"], v["y"])
                if i0 <= ci < i1 and j0 <= cj < j1:
                    vcell[ci - i0, cj - j0] = 0.0

        # pieces as window-local flat indices (cells inside the window only)
        def local(cells):
            k = cells // (H * W)
            r = cells % (H * W)
            ii, jj = r // W, r % W
            ok = (ii >= i0) & (ii < i1) & (jj >= j0) & (jj < j1)
            return (k[ok] * h + (ii[ok] - i0)) * w + (jj[ok] - j0)

        pieces = [local(p) for p in net.pieces]
        if any(p.size == 0 for p in pieces[(1 if net.plane else 0):]):
            return None
        cellf = cell.ravel()
        # ⚠ A LAND WITH NO LEGAL CELL (a solder jumper's lands sit closer than track + rule)
        # starts from its DEEPEST cells only -- those furthest from foreign copper -- never
        # from all of it: the first version opened the whole land and the track left from
        # the edge facing the other land (JP1, 0.077 mm against 0.127).
        fdf = fd.ravel()
        for p in pieces:
            # a plane net's piece 0 (its pour) may have no cell in this window: nothing to open
            if p.size and not np.isfinite(cellf[p]).any():
                best = p[fdf[p] >= fdf[p].max() - 1e-6]
                cellf[best] = 1.0
        # ⚠ A PATH STARTS ON A LEGAL CELL OF ITS LAND (output_board U220, 2026-11-14: all 17
        # clearance faults). The search seeds every cell of a piece at cost 0, illegal ones
        # too, so a join began in a 0.65-pitch pad's corner -- 0.035 inside the copper, 0.265
        # from the next pad -- and left it diagonally: the track's width stood 0.165 off the
        # neighbour. A land's own cells are not a licence to sit too near another's; the
        # path starts and ends where the track itself is legal (the land's deepest cells
        # when none is, above).
        pieces = [p[np.isfinite(cellf[p])] if p.size and np.isfinite(cellf[p]).any() else p
                  for p in pieces]
        n = L * h * w
        if net.plane:
            self._occv_win = occv
            return self._to_plane(net, pieces, cellf, vcell, L, h, w, win)
        paths = []
        if circle is not None and not net.fixed:
            inside = np.tile(circle.ravel(), L)
            at = [q for q, p in enumerate(pieces) if inside[p].any()]
            if len(at) >= 2:
                cf = np.where(inside, cellf, np.inf).astype(np.float32)
                vc = np.where(circle, vcell, np.inf).astype(np.float32)
                msrc = np.zeros(n, np.bool_)
                msrc[pieces[at[0]]] = True
                todo = at[1:]
                while todo:
                    tgt = np.zeros(n, np.bool_)
                    for q in todo:
                        tgt[pieces[q]] = True
                    tk = np.nonzero(tgt)[0] % (h * w)
                    tb = np.array([(tk // w).min(), (tk // w).max(), (tk % w).min(), (tk % w).max()], np.int64)
                    # vias inside the merge circle are the crossing itself, not the run's:
                    # verify does not count them, so they cost what any via costs (at the
                    # pair's x20 budget price the two merges wrapped round each other's
                    # lands and shared space forever rather than one of them diving)
                    path = self._astar(cf, vc.ravel(), msrc, tgt, L, h, w, tb, self.dir_cost, 1.0)
                    if path.size == 0:
                        break                   # leave the rest to the open search
                    hit = next(q for q in todo if np.isin(path[0], pieces[q]))
                    todo.remove(hit)
                    self._claim_vias(path, vcell, h, w)
                    msrc[path] = True
                    msrc[pieces[hit]] = True
                    self._necks.append(self._neck_win[0].ravel()[path])
                    k_ = path // (h * w)
                    r_ = path % (h * w)
                    paths.append((k_ * H + (r_ // w + i0)) * W + (r_ % w + j0))
                joined = [q for q in at if q not in todo]
                merged = np.nonzero(msrc)[0]
                pieces = [merged] + [p for q, p in enumerate(pieces) if q not in joined]
        src = np.zeros(n, np.bool_)
        src[pieces[0]] = True
        rest = list(range(1, len(pieces)))
        label = np.full(n, -1, np.int64)
        for q in rest:
            label[pieces[q]] = q
        while rest:
            tgt = np.zeros(n, np.bool_)
            for q in rest:
                tgt[pieces[q]] = True
            tk = np.nonzero(tgt)[0] % (h * w)
            tb = np.array([(tk // w).min(), (tk // w).max(), (tk % w).min(), (tk % w).max()], np.int64)
            path = self._astar(cellf, vcell.ravel(), src, tgt, L, h, w,
                           tb, self.dir_cost, net.via_mult)
            if path.size == 0:
                return None
            q = int(label[path[0]])
            rest.remove(q)
            self._claim_vias(path, vcell, h, w)
            src[path] = True
            src[pieces[q]] = True
            label[pieces[q]] = -1
            # back to full-board flat indices
            self._necks.append(self._neck_win[0].ravel()[path])
            k = path // (h * w)
            r = path % (h * w)
            paths.append((k * H + (r // w + i0)) * W + (r % w + j0))
        return paths

    def pair_measure(self, net):
        """{name: (length mm, {layer index: mm}, vias)} for a net of a two-net match group
        and its mate, as verify.py measures them: copper whose midpoint is within the
        group's merge_r of the merge connector is not counted. None if the net has no mate.
        (Declared pairs are not routed and never get here: model.pair_groups.)"""
        mate = getattr(net, "mate", None)
        if mate is None or net.group is None:
            return None
        H, W = self.H, self.W
        cx, cy, p = self.m.cx, self.m.cy, self.m.pitch
        ctr = None
        if net.merge is not None:
            ctr = (net.merge[0], net.merge[1], float(net.group.get("merge_r", 4.0)))
        out = {}
        for x in (net, mate):
            tot, per, nv = 0.0, {}, 0
            for pth in x.paths:
                if pth.size < 2:
                    continue
                k = pth // (H * W)
                r_ = pth % (H * W)
                X, Y = cx[r_ % W], cy[r_ // W]
                mx, my = (X[1:] + X[:-1]) / 2.0, (Y[1:] + Y[:-1]) / 2.0
                keep = np.ones(mx.size, bool) if ctr is None else                     np.hypot(mx - ctr[0], my - ctr[1]) >= ctr[2]
                via = (k[1:] != k[:-1]) & keep
                nv += int(via.sum())
                st = np.hypot(X[1:] - X[:-1], Y[1:] - Y[:-1]) * ~via * keep
                for lay in np.unique(k[:-1][st > 0]).tolist():
                    mm = float(st[k[:-1] == lay].sum())
                    per[lay] = per.get(lay, 0.0) + mm
                    tot += mm
            out[x.name] = (tot, per, nv)
        return out

    def pair_faults(self, net):
        """verify.py's match rules on a two-net group as laid: a list of (fault, net names)."""
        ms = self.pair_measure(net)
        if not ms or net.failed or net.mate.failed:
            return []
        g = net.group
        bad = []
        if g.get("same_layer") and len({frozenset(v[1]) for v in ms.values()}) != 1:
            bad.append(("layers", tuple(ms)))
        mv = g.get("max_vias")
        if mv is not None:
            over = tuple(n for n, v in ms.items() if v[2] > mv)
            if over:
                bad.append(("vias", over))
        sk = g.get("max_skew_mm")
        ls = [v[0] for v in ms.values()]
        if sk is not None and max(ls) - min(ls) > sk:
            bad.append(("skew", tuple(ms)))
        return bad

    # ----------------------------------------------------------------- pour islands
    FILL_MIN_W = 0.2                 # the refill's thinnest copper: narrower necks are cut
    # _islands: the judged fill stands this much further off other copper (routed and fixed).
    # CHOSEN BY ROUTE OUTCOME, NOT A KICAD MATCH (mL2 router-alone 2026-11-14: 0.03 on both
    # tests 2 open / 0 clearance; pitch/sqrt2 on routed copper and 0 on fixed 7 open). No
    # constant reproduces KiCad -- FILL_EXACT is the exact judge (ROUTER.md traps).
    FILL_SLACK = float(os.environ.get("OWNROUTE_FILL_SLACK", "0.03"))
    FILL_SLACK_FD = float(os.environ.get("OWNROUTE_FILL_SLACK_FD", "0.03"))   # the fixed-copper test's
    FILL_EXACT = os.environ.get("OWNROUTE_FILL_EXACT", "0") != "0"   # _islands: exact distances in the error band
    EXACT_PIECE = 0.4        # _exact_keepout: segments split to this length for the neighbour search

    def _exact_keepout(self, net, occ, on, zc, sl, i0, j0, grow=0.0):
        """The routed-copper keep-out of `net`'s pour, exact where the grid is unsure.

        The grid reads a cell's distance to other nets' routed copper as the EDT to their
        stamped cells plus the stamp radius: never short, and long by at most the covering
        radius (pitch/sqrt2) plus emit.STRAIGHT_TOL (the emitted copper's distance off the
        stamped centres). So a cell the grid puts inside zc is inside; one past zc + that
        bound is outside; the cells between are measured against the copper as emit will
        draw it (segments at their widths, vias at via_d) -- KiCad's own geometry."""
        from scipy.spatial import cKDTree
        from .emit import _grid_items, STRAIGHT_TOL
        from .model import _d_pts_seg
        m = self.m
        L = self.L
        # the grid's distance D_est = EDT + base overstates the stamped disk's by up to the
        # covering radius, and the emitted copper sits up to STRAIGHT_TOL either side of
        # the stamped centres: the true distance is in [D_est - cover - tol, D_est + tol]
        cover, tol = m.pitch / math.sqrt(2.0), STRAIGHT_TOL
        base = self.wref / 2.0 + m.clear + m.margin          # R0 less the copper's half-width
        lo_e, hi_e = zc - base - tol, zc + grow - base + cover + tol  # EDT band [lo_e, hi_e)
        segs = {k: [] for k in range(L)}
        vias = []
        lid = {n_: k for k, n_ in enumerate(m.route_layers)}
        cache = self.__dict__.setdefault("_emit_cache", {})   # (id, size) -> drawn copper
        live = set()
        for o in self.nets:
            if o is net or not o.paths:
                continue
            for q, pth in enumerate(o.paths):
                if not pth.size:
                    continue
                nk = o.necks[q] if q < len(o.necks) else None
                key = (id(pth), pth.size, o.width, None if nk is None else id(nk))
                live.add(key)
                got = cache.get(key)
                if got is None or got[0] is not pth:
                    # stored as ARRAYS per layer: gathering per segment in Python was most
                    # of this function's own time once the neighbour search was bounded
                    items, _ = _grid_items(m, pth, nk, o.width, self.NECK_W)
                    per = {}
                    for it in items:
                        if it[0] == "seg":
                            per.setdefault(lid[it[1]], []).append(it[2:7])
                    got = (pth, {k_: np.array(v_, float).reshape(-1, 5) for k_, v_ in per.items()},
                           np.array([it[1:3] for it in items if it[0] == "via"], float).reshape(-1, 2))
                    cache[key] = got
                for k_, a_ in got[1].items():
                    segs[k_].append(a_)
                if got[2].size:
                    vias.append(got[2])
        for key in [k_ for k_ in cache if k_ not in live]:
            del cache[key]
        vias = np.concatenate(vias) if vias else np.zeros((0, 2))
        segs = {k: (np.concatenate(v) if v else np.zeros((0, 5))) for k, v in segs.items()}
        out = np.zeros_like(occ)
        out2 = np.zeros_like(occ)                 # within zc + grow: the eroded fill's keep-out
        # S.edt_to: the numba EDT (scipy's to float32), 2.2x scipy's on a board-sized layer
        for k in range(L):
            if not (on[k] and occ[k].any()):
                out[k] = occ[k]
                out2[k] = occ[k] if not grow else (
                    S.edt_to(np.ascontiguousarray(occ[k])) * m.pitch < grow if occ[k].any() else occ[k])
                continue
            e = S.edt_to(np.ascontiguousarray(occ[k])).astype(np.float64) * m.pitch
            out[k] = e < lo_e
            out2[k] = e < lo_e
            bi, bj = np.nonzero((e >= lo_e) & (e < hi_e))
            if not bi.size:
                continue
            px, py = m.cx[bj + j0], m.cy[bi + i0]
            d = np.full(bi.size, np.inf)
            sg = segs[k]
            if sg.size:
                # ⚠ BOUNDED PIECES, OR ONE LONG TRACK SETS EVERY CELL'S REACH. The search
                # radius carries the longest segment's half-length, so a single 30 mm run made
                # each band cell gather every segment within ~15 mm: 33.7 M candidate pairs
                # and 85 % of the call on mL2 GND (2026-11-14). A segment's distance is the
                # least over its pieces, so splitting changes no distance.
                ln = np.hypot(sg[:, 2] - sg[:, 0], sg[:, 3] - sg[:, 1])
                npc = np.maximum(1, np.ceil(ln / self.EXACT_PIECE)).astype(np.int64)
                if (npc > 1).any():
                    src = np.repeat(np.arange(len(sg)), npc)
                    kk = np.arange(len(src)) - np.repeat(np.cumsum(npc) - npc, npc)
                    t0, t1 = kk / npc[src], (kk + 1) / npc[src]
                    a, b_ = sg[src, 0:2], sg[src, 2:4]
                    sg = np.c_[a + (b_ - a) * t0[:, None], a + (b_ - a) * t1[:, None], sg[src, 4]]
                mx_, my_ = (sg[:, 0] + sg[:, 2]) / 2, (sg[:, 1] + sg[:, 3]) / 2
                half = np.hypot(sg[:, 2] - sg[:, 0], sg[:, 3] - sg[:, 1]) / 2
                tree = cKDTree(np.c_[mx_, my_])
                reach = zc + grow + half.max() + sg[:, 4].max() / 2 + 1e-6
                # the pairs as arrays (no Python lists to flatten: 0.5 s of mL2 GND's call)
                sp = cKDTree(np.c_[px, py]).sparse_distance_matrix(tree, reach, output_type="ndarray")
                if sp.size:
                    u, hit = sp["i"].astype(np.int64), sp["j"].astype(np.int64)
                    x1, y1, x2, y2 = sg[hit, 0], sg[hit, 1], sg[hit, 2], sg[hit, 3]
                    dx, dy = x2 - x1, y2 - y1
                    ll = np.maximum(dx * dx + dy * dy, 1e-18)
                    t_ = np.clip(((px[u] - x1) * dx + (py[u] - y1) * dy) / ll, 0.0, 1.0)
                    dd = np.hypot(px[u] - (x1 + t_ * dx), py[u] - (y1 + t_ * dy)) - sg[hit, 4] / 2
                    np.minimum.at(d, u, dd)
            if vias.size:
                vt = cKDTree(vias)
                dv, _ = vt.query(np.c_[px, py], k=1, distance_upper_bound=zc + grow + m.via_d / 2 + 1e-6)
                np.minimum(d, dv - m.via_d / 2, out=d)
            out[k, bi, bj] = d < zc
            out2[k, bi, bj] = d < zc + grow
        return (out, out2) if grow else out

    def _islands(self, net, stranded=False):
        """Where a regional-pour net's pieces stand after the negotiation, judged as the
        refill will lay the pour: its region minus every other net's keep-out, opened by
        the fill's minimum width, then joined to the net's own pads and tracks.

        Returns (pieces that do not reach the main body, main body's fill as bool[H, W]),
        or None when the net has no regional pour on a routed layer to judge. With
        `stranded`, returns instead the lands of pieces[0] left on a cut-off fill (see
        _split_stranded) as [cell arrays]."""
        m = self.m
        L, H, W = self.L, self.H, self.W
        # the exact judge where a verdict lands on the board (the island pass); the grid in
        # the negotiation's rounds, where it runs every round (ROUTER.md traps)
        exact = self.FILL_EXACT and getattr(self, "_exact_now", False)
        lid = {n_: k for k, n_ in enumerate(m.route_layers)}
        pl = m.pours.get(net.name) or []
        if not pl or any(L_ not in lid for L_, _ in pl):
            return None                 # a plane layer the router does not route: not judged
        reg = m.region_net == net.id     # [L, H, W]
        pc = getattr(m, "plane_cells", {}).get(net.id)
        if pc is not None:
            reg = reg | pc               # a whole-layer plane is judged too (model.plane_cells)
        if not reg.any():
            return None
        ks, ii, jj = np.nonzero(reg)
        i0, i1 = max(int(ii.min()) - 2, 0), min(int(ii.max()) + 3, H)
        j0, j1 = max(int(jj.min()) - 2, 0), min(int(jj.max()) + 3, W)
        sl = (slice(None), slice(i0, i1), slice(j0, j1))
        from scipy.ndimage import binary_opening, label
        fd = np.where(m.n1[sl] == net.id, m.d2[sl], m.d1[sl])
        self._unmark(net)
        other = self.occ_t.reshape(L, H, W)[sl] > 0
        self._mark(net)
        # the zone's own clearance and width (model._zone_rules), never less than the rules
        zc, zt = getattr(m, "zone_rule", {}).get(net.name, (0.0, 0.0))
        zc, zt = max(zc, m.clear), max(zt, self.FILL_MIN_W)
        # other nets' keep-out was stamped for a track beside them; the fill stands off
        # further, by the difference
        # ⚠ THE JUDGED FILL KEEPS A SLACK, AND A VIA TOUCHES IT ANYWHERE UNDER ITS PAD
        # (output_board mL2 C237.2 and fret_led_key +14V5, 2026-11-14). Checked against
        # KiCad's own refill: KiCad joins a via to a fill wherever the fill overlaps the via's
        # pad (eight join vias on mL2 had their centres 0.467-0.491 from other copper, outside
        # the 0.5 zone clearance, six joined), so a via reads the fill under its whole pad
        # (comps). Routed copper is stamped as the cell centres within R0 = w/2 + wref/2 +
        # clear + margin of its centreline, and the keep-out grows that set by `extra`; the
        # margin cancels, so R0 + extra = w/2 + zc exactly -- but a grid distance to the
        # nearest stamped centre overstates the distance to the stamped disk by up to the
        # grid's covering radius, pitch/sqrt(2) (0.035 at 0.05). Uncorrected, the fill ran that
        # generous and carried necks KiCad does not have (C237.2's 0.9 + 0.6 mm2 fragment
        # behind a +3V3D via read as joined). So the keep-out stands a slack further off --
        # FILL_SLACK on routed copper and FILL_SLACK_FD on fixed copper, 0.03 on both, CHOSEN
        # BY ROUTE OUTCOME (mL2 router-alone: 0.03 / 0.03 -> 2 open, 0 clearance; the derived
        # pitch/sqrt(2) / 0 -> 7 open), not by a KiCad match. NO CONSTANT IS EXACT: the
        # emitted copper also sits up to emit.STRAIGHT_TOL off the stamped centres, so the
        # error varies by place, and the min-width opening is a grid one too (fret_led_key's
        # +14V5 island reads as joined). Do not tune it to a KiCad count: FILL_EXACT is the
        # exact judge (ROUTER.md traps).
        slack = self.FILL_SLACK
        extra = zc - (self.wref / 2.0 + m.clear + m.margin) + slack
        if extra > m.pitch / 2.0:
            from scipy.ndimage import distance_transform_edt
            # only on the pour's own layers (a whole plane's judge runs every round: GND is
            # on 2 of output_board's 4)
            on = reg[sl].reshape(L, -1).any(axis=1)
            if exact:
                other, other_ero = self._exact_keepout(net, other, on, zc, sl, i0, j0,
                                                       grow=zt / 2.0)
            else:
                other = np.stack([distance_transform_edt(~other[k]) * m.pitch < extra
                                  if (on[k] and other[k].any()) else other[k] for k in range(L)])
        fill = reg[sl] & (fd >= zc + self.FILL_SLACK_FD) & ~other
        fill &= (m.edge[i0:i1, j0:j1] >= m.edge_clear)[None]
        rr = max(1, int(round(zt / 2.0 / m.pitch)))
        yy, xx = np.mgrid[-rr:rr + 1, -rr:rr + 1]
        disk = (yy * yy + xx * xx) <= rr * rr
        if exact:
            # the zone's own radius (0.125 = 2.5 cells), not round()'s 2
            rf = zt / 2.0 / m.pitch
            rr = max(1, int(math.floor(rf + 1e-9)))
            yy, xx = np.mgrid[-rr:rr + 1, -rr:rr + 1]
            disk = (yy * yy + xx * xx) <= rf * rf + 1e-9
        h, w = i1 - i0, j1 - j0
        labs, base = np.zeros((L, h, w), np.int64), 0
        if exact and extra > m.pitch / 2.0:
            # ⚠ THE MIN-WIDTH TRIM, EXACT (fret_led_key +14V5, 2026-11-14): KiCad deflates the
            # fill by zt/2 and inflates it back, so two parts stay one only where some path
            # stands zt/2 inside the fill all the way -- every point of it zc + zt/2 from
            # other copper. A grid opening reads that to half a cell: a 0.226 neck (via and
            # track bands at a strip's end) passed it against 0.25 and joined a 21.7 mm2
            # strip, and the fragment hanging off it, to the plane. The eroded set is taken
            # from the exact distances (routed copper, fixed copper's fd, the region's edge)
            # and labelled; the fill takes the labels within zt/2 of it.
            from scipy.ndimage import grey_dilation, distance_transform_edt as _edt
            g_ = zt / 2.0
            ero = (reg[sl] & (fd >= zc + g_) & ~other_ero
                   & (m.edge[i0:i1, j0:j1] >= m.edge_clear + g_)[None])
            # a solid-connected land is put back after the trim: KiCad's fill over the net's
            # own pads survives however thin the neck it makes (mL2 J240.21/.23, C127/R258:
            # KiCad joined, the eroded set alone cut them off)
            own_land = reg[sl] & (m.n1[sl] == net.id) & (m.d1[sl] <= 0.0)
            for k in range(L):
                if ero[k].any() or own_land[k].any():
                    ero[k] &= _edt(reg[sl][k]) * m.pitch >= g_
                    ero[k] |= own_land[k]
                    lk, nk = label(ero[k], structure=np.ones((3, 3), bool))
                    lk = np.where(lk > 0, lk + base, 0)
                    labs[k] = np.where(fill[k], grey_dilation(lk, footprint=disk), 0)
                    base += nk
        else:
            for k in range(L):
                if fill[k].any():
                    f_ = binary_opening(fill[k], structure=disk)
                    lk, nk = label(f_, structure=np.ones((3, 3), bool))
                    labs[k] = np.where(lk > 0, lk + base, 0)
                    base += nk
        # union-find over: fill components 1..base, pieces, paths
        items = [p for p in net.pieces] + [p for p in net.paths]
        npc = len(net.pieces)
        up = list(range(base + 1 + len(items)))

        def find(a):
            while up[a] != a:
                up[a] = up[up[a]]
                a = up[a]
            return a

        def union(a, b):
            up[find(a)] = find(b)

        def comps(cells, via_all):
            k = cells // (H * W)
            r = cells % (H * W)
            ci, cj = r // W - i0, r % W - j0
            ok = (ci >= 0) & (ci < h) & (cj >= 0) & (cj < w)
            k, ci, cj = k[ok], ci[ok], cj[ok]
            plain = np.ones(k.size, bool)
            if via_all is not None:
                plain = ~via_all[ok]
            got = set(labs[k[plain], ci[plain], cj[plain]].tolist())
            if via_all is not None:              # a via pierces every pour layer, its whole pad
                vi = via_all[ok]
                if vi.any():
                    vr_ = int(math.floor(m.via_d / 2.0 / m.pitch))
                    for di in range(-vr_, vr_ + 1):
                        for dj in range(-vr_, vr_ + 1):
                            if (di * di + dj * dj) * m.pitch * m.pitch > (m.via_d / 2.0) ** 2:
                                continue
                            a_ = np.clip(ci[vi] + di, 0, h - 1)
                            b_ = np.clip(cj[vi] + dj, 0, w - 1)
                            for kk in range(L):
                                got |= set(labs[kk, a_, b_].tolist())
            got.discard(0)
            return got

        for q, cells in enumerate(items):
            node = base + 1 + q
            if q < npc:
                # a land touches the fill only where it is copper on that layer; pieces[0]
                # is everything the planes reach, so it is judged per fill component only
                if q == 0:
                    continue
                for c in comps(cells, None):
                    union(node, c)
            else:
                k = cells // (H * W)
                via = np.zeros(cells.size, bool)
                ch = np.nonzero(k[1:] != k[:-1])[0]
                via[ch] = True
                via[ch + 1] = True
                for c in comps(cells, via):
                    union(node, c)
        # tracks join the pieces and each other where they share cells
        cs = [set(c.tolist()) for c in items]
        # a track ending in pieces[0] (a via or land the planes reach) is joined to the
        # fill there, on whatever layer that copper meets it
        if npc and net.pieces[0].size:
            for q in range(npc, len(items)):
                sh = np.array(sorted(cs[q] & cs[0]), np.int64)
                if sh.size:
                    for c in comps(sh, np.ones(sh.size, bool)):
                        union(base + 1 + q, c)
        for a in range(1, len(items)):
            for b in range(a + 1, len(items)):
                if a < npc and b < npc:
                    continue
                if not cs[a].isdisjoint(cs[b]):
                    union(base + 1 + a, base + 1 + b)
        # pieces[0]: each fill component it stands on is planed (that is what it is)
        p0c = comps(net.pieces[0], None) if npc and net.pieces[0].size else set()
        roots = {}
        for q in range(1, npc):
            roots.setdefault(find(base + 1 + q), []).append(q)
        for c in p0c:
            roots.setdefault(find(c), [])
        if not roots:
            return [] if stranded else ([], None)
        score = {r_: len(qs) + 10 * sum(find(c) == r_ for c in p0c) for r_, qs in roots.items()}
        main = max(score, key=score.get)
        if stranded:
            # each LAND of pieces[0] (its cells grouped by where they stand on the board: a
            # through-hole land spans the layers) is on the plane if a fill component under it,
            # or a track of the net sharing its cells, reaches the main body
            from scipy.ndimage import label as _lab2
            p0 = net.pieces[0] if npc else np.empty(0, np.int64)
            if not p0.size:
                return []
            rr_ = p0 % (H * W)
            pi_, pj_ = rr_ // W, rr_ % W
            msk = np.zeros((H, W), bool)
            msk[pi_, pj_] = True
            lab2, nl = _lab2(msk, structure=np.ones((3, 3), bool))
            gid = lab2[pi_, pj_]
            out = []
            for gi in range(1, nl + 1):
                cells = p0[gid == gi]
                under = comps(cells, None)
                if not under:
                    continue            # no fill judged under it: nothing to say either way
                if any(find(c) == main for c in under):
                    continue
                cset = set(cells.tolist())
                if any(find(base + 1 + q) == main for q in range(npc, len(items))
                       if not cs[q].isdisjoint(cset)):
                    continue
                out.append(cells)
            return out
        bad = [q for r_, qs in roots.items() if r_ != main for q in qs]
        mlab = [c for c in range(1, base + 1) if find(c) == main]
        mx = np.zeros((H, W), bool)
        if mlab:
            mx[i0:i1, j0:j1] = np.isin(labs, mlab).any(axis=0)
        return bad, mx

    def _pour_islands(self):
        """⚠ A VIA INTO A REGIONAL POUR IS ONLY A JOIN IF THE REFILL REACHES IT (optical
        +3V3D under U6, 2026-11-09: other nets may cross the region -- priced, not banned --
        and on 16 of 19 nudged placements one piece's join via landed on a fill island the
        crossings had cut off, so close_last closed it the long way round, 13.5 mm across
        a 1.7 mm gap, quality A23). After the negotiation each such net is judged as the
        refill will lay it; a piece off the main body is re-joined to the main body only,
        everything else re-negotiating round it, and kept only if no more nets end open."""
        lock = {n for n in self.nets if n.group is not None}
        for net in self.nets:
            if not net.plane or net.failed:
                continue
            if self._only is not None and net not in self._only:
                continue
            # ⚠ ONE PIECE AT A TIME (optical +3V3D, 2026-11-09: three pieces were cut off;
            # the one at 118.8,150.3 could only re-join through ULPI_CK/STP, a locked group,
            # and re-joining all three together put all three back). Each cut-off piece is
            # re-joined on its own, the others held, and each success kept.
            tried = set()
            self._split_stranded(net)

            def _at(q):
                r_ = net.pieces[q] % (self.H * self.W)
                return "(%.1f, %.1f)" % (float(self.m.cx[int(np.median(r_ % self.W))]),
                                         float(self.m.cy[int(np.median(r_ // self.W))]))
            for attempt in range(12):
                self._exact_now = True
                try:
                    got = self._islands(net)
                finally:
                    self._exact_now = False
                if got is None:
                    break
                bad, mx = got
                if not bad or mx is None or not mx.any():
                    break
                if not tried:
                    self.log("  %s: %d piece(s) join the pour on an island the crossings cut off,"
                             " at %s -- re-joining each to the main body"
                             % (net.name, len(bad), ", ".join(_at(q) for q in bad[:4])))
                todo_q = [q for q in bad if q not in tried]
                if not todo_q:
                    break
                q1 = todo_q[0]
                tried.add(q1)
                self._rejoin(net, q1, bad, mx, lock, _at)

    def _split_stranded(self, net):
        """⚠ A LAND THE PLANE REACHED AT THE START CAN BE CUT OFF BY THE ROUTING (connector
        board, two rows of terminals, 2026-11-14). pieces[0] is every land the pour touched
        before anything was routed, and _islands took each fill component under it as the
        plane. Then the tracks of pins 1 / 3 boxed each terminal's GND pin 2 into its own
        10 mm2 fragment of the B.Cu pour: KiCad counted 4-7 unconnected, the judge 0, and
        nothing re-joined them. Such a land is split out of pieces[0] into a piece of its
        own, with an empty path and counted open, so the re-join below routes it like any
        other cut-off piece."""
        self._exact_now = True
        try:
            st = self._islands(net, stranded=True)
        finally:
            self._exact_now = False
        if not st:
            return 0
        drop = np.concatenate(st)
        k0 = len(net.pieces)
        net.pieces[0] = np.setdiff1d(net.pieces[0], drop)
        net.pieces += st
        net.paths = list(net.paths) + [np.empty(0, np.int64) for _ in st]
        if len(net.necks) == len(net.paths) - len(st):       # necks run one per path
            net.necks = list(net.necks) + [np.zeros(0, bool) for _ in st]
        net.n_open = getattr(net, "n_open", 0) + len(st)
        allc = np.concatenate(net.pieces[1:])
        r = allc % (self.H * self.W)
        ii, jj = r // self.W, r % self.W
        net.bbox = (int(ii.min()), int(ii.max()), int(jj.min()), int(jj.max()))
        self.log("  %s: %d land(s) the plane reached at the start are on a fill the routing cut"
                 " off -- each split out to be re-joined (pieces %d..%d)"
                 % (net.name, len(st), k0, len(net.pieces) - 1))
        return len(st)

    def _rejoin(self, net, q1, bad, mx, lock, _at):
        """One island piece q1 of plane net `net` re-joined to the main body mx, everything
        else re-negotiating round it; kept (True) only if no more nets end open and fewer
        pieces stand on islands, else everything put back (False)."""
        saved = {n: (n.paths, n.necks, n.failed) for n in self.nets}
        fail0 = self._open_w()
        net.main_xy = mx
        # ⚠ ONLY THE CUT-OFF PIECES ARE RE-JOINED (optical +3V3D, 2026-11-09: the
        # piece at 77.5,163.9 re-joined cleanly, but re-routing the whole net moved a
        # good join under U6 onto ULPI_D5/D6 -- a locked matched group -- and the
        # re-join was put back on every run). The good pieces keep their joins.
        if len(net.paths) == len(net.pieces) - 1:
            net.keep_paths = {q: (net.paths[q - 1], net.necks[q - 1] if q - 1 < len(net.necks) else None)
                              for q in range(1, len(net.pieces)) if q != q1 and net.paths[q - 1].size}
        try:
            left, _ = self._rounds([net], getattr(self, "_pf_last", 1.0), 12, 600, locked=lock)
        finally:
            net.main_xy = None
            net.keep_paths = None
        fail1 = self._open_w(left=left)
        self._exact_now = True
        try:
            again = self._islands(net) if not net.failed else None
        finally:
            self._exact_now = False
        nbad = len(again[0]) if again else len(bad) + 1
        if fail1 <= fail0 and not net.failed and nbad < len(bad):
            self._rip(left)
            self.log("  %s: piece at %s re-joined" % (net.name, _at(q1)))
            return True
        self.log("  %s: re-joining the piece at %s left %d net(s) open (was %d), %d island"
                 " piece(s) -- put back%s" % (net.name, _at(q1), fail1, fail0, nbad,
                                             "".join(self._where(x) for x in left[:2])))
        for n in self.nets:
            self._unmark(n)
        for n in self.nets:
            n.paths, n.necks, n.failed = saved[n]
            self._mark(n)
        return False

    def _where(self, x):
        """ " (first at x,y on layer, beside nets)" for a net's first shared cell."""
        H, W = self.H, self.W
        for pth in x.paths:
            c = self._shared(x, pth)
            if c.size:
                r_ = c[0] % (H * W)
                cxx, cyy = float(self.m.cx[r_ % W]), float(self.m.cy[r_ // W])
                near = sorted({o.name for o in self.nets if o is not x and any(
                    (np.hypot(self.m.cx[(op % (H * W)) % W] - cxx,
                              self.m.cy[(op % (H * W)) // W] - cyy) < 0.6).any()
                    for op in o.paths)})
                return " (first at %.2f,%.2f on %s, beside %s)" % (
                    cxx, cyy, self.m.route_layers[c[0] // (H * W)], ", ".join(near[:4]) or "?")
        return ""

    def _premerge(self):
        """⚠ THE PAD-MERGE CROSSING IS DRAWN ONCE, BEFORE NEGOTIATION, as an engineer draws
        it (optical USB_HS, 2026-11-08). On a USB-C, D+ lands A6 and B6 either side of D-'s
        A7 and D- lands B7 and A7 either side of D+'s A6: each rail's join wraps round the
        other's land, and negotiated freely the two wrapped round each other for twenty
        rounds and were ripped out. The fix is a decision, not a price: ONE rail dives --
        leaves each of its lands on the surface only within DIVE_STUB of it, links them on
        an inner layer -- and the OTHER wraps on the surface round that copper. Both role
        orders are tried; the shorter that works is kept. The result is each net's fixed
        copper: its lands at the connector are one piece from then on."""
        from scipy.ndimage import distance_transform_edt
        m = self.m
        L, H, W = self.L, self.H, self.W
        groups = {}
        for net in self.nets:
            if net.merge is not None:
                groups.setdefault(net.merge, []).append(net)
        for (x, y, rad), nets in groups.items():
            if len(nets) != 2:
                continue
            ci, cj = m.ij(x, y)
            R = int(math.ceil((rad + 1.0) / m.pitch))
            i0, i1, j0, j1 = (max(0, ci - R), min(H, ci + R + 1), max(0, cj - R), min(W, cj + R + 1))
            h, w = i1 - i0, j1 - j0
            n = L * h * w
            X, Y = np.meshgrid(m.cx[j0:j1], m.cy[i0:i1])
            circle = np.hypot(X - x, Y - y) < rad

            def local(cells):
                k = cells // (H * W)
                r = cells % (H * W)
                ii, jj = r // W, r % W
                ok = (ii >= i0) & (ii < i1) & (jj >= j0) & (jj < j1)
                return (k[ok] * h + (ii[ok] - i0)) * w + (jj[ok] - j0)

            def lands(net):
                inside = np.tile(circle.ravel(), L)
                return [q for q, p in enumerate(net.pieces) if inside[local(p)].any()]

            def base(net):
                sl = (slice(None), slice(i0, i1), slice(j0, j1))
                fd = np.where(m.n1[sl] == net.id, m.d2[sl], m.d1[sl])
                legal = fd >= net.width / 2.0 + m.clear + m.margin
                legal &= (m.edge[i0:i1, j0:j1] >= net.width / 2.0 + m.edge_clear + m.margin)[None]
                legal &= circle[None]
                vl = np.all(fd >= m.via_d / 2.0 + m.clear + m.margin, axis=0)
                vl &= m.edge[i0:i1, j0:j1] >= m.via_d / 2.0 + m.edge_clear + m.margin
                vl &= ~via_ban_for(m, net.id, (i0, i1, j0, j1), m.via_d) & circle
                return fd, legal, vl

            def route(net, legal, vl, fd):
                qs = lands(net)
                if len(qs) != 2:
                    return None
                a, b = (local(net.pieces[q]) for q in qs)
                cell = np.where(legal, 1.0, np.inf).astype(np.float32) * self.layer_cost[:, None, None]
                cf = cell.ravel()
                fdf = fd.ravel()
                for p_ in (a, b):           # walled lands start from their deepest cells
                    if not np.isfinite(cf[p_]).any():
                        cf[p_[fdf[p_] >= fdf[p_].max() - 1e-6]] = 1.0
                vc = np.where(vl, 1.0, np.inf).astype(np.float32)
                src = np.zeros(n, np.bool_)
                src[a] = True
                tgt = np.zeros(n, np.bool_)
                tgt[b] = True
                tk = np.nonzero(tgt)[0] % (h * w)
                tb = np.array([(tk // w).min(), (tk // w).max(), (tk % w).min(), (tk % w).max()], np.int64)
                path = self._astar(cf, vc.ravel(), src, tgt, L, h, w, tb, self.dir_cost, 1.0)
                return path if path.size else None

            def keepout(path, other, legal, vl):
                """Clear `other` of this copper: tracks per layer, vias on every layer."""
                k = path // (h * w)
                r = path % (h * w)
                legal = legal.copy()
                vl = vl.copy()
                vias = np.zeros((h, w), bool)
                at = np.nonzero(k[1:] != k[:-1])[0]
                vias.ravel()[r[at]] = True
                dv = distance_transform_edt(~vias) * m.pitch if vias.any() else None
                for kk in range(L):
                    mask = np.zeros((h, w), bool)
                    mask.ravel()[r[k == kk]] = True
                    if mask.any():
                        d = distance_transform_edt(~mask) * m.pitch
                        legal[kk] &= d >= (other.width + self.wref) / 2.0 + m.clear + m.margin
                        vl &= d >= (m.via_d + self.wref) / 2.0 + m.clear + m.margin
                    if dv is not None:
                        legal[kk] &= dv >= (m.via_d + other.width) / 2.0 + m.clear + m.margin
                if dv is not None:
                    vl &= dv >= m.via_d + m.hole_to_hole
                return legal, vl

            if any(len(lands(n_)) != 2 for n_ in nets):
                continue                    # already joined (layout's flip merge laid it)
            best = None
            for diver, wrapper in ((nets[0], nets[1]), (nets[1], nets[0])):
                fd_d, lg_d, vl_d = base(diver)
                # the diver keeps to the surface only beside its own lands
                own = np.zeros((h, w), bool)
                for q in lands(diver):
                    own.ravel()[local(diver.pieces[q]) % (h * w)] = True
                theirs = np.zeros((h, w), bool)
                for q in lands(wrapper):
                    theirs.ravel()[local(wrapper.pieces[q]) % (h * w)] = True
                d_own = distance_transform_edt(~own) * m.pitch
                d_theirs = distance_transform_edt(~theirs) * m.pitch
                # nearer its own lands than the wrapper's: "within 1 mm of its lands" alone
                # still let it run under the wrapper's land tip and wrap on the surface
                near = (d_own <= self.DIVE_STUB) & (d_own < d_theirs)
                lg_d = lg_d.copy()
                lg_d[0] &= near
                # ...and drops its vias a lane clear of the wrapper's lands, or the two dive
                # vias either side of a wrapper land (1.0 mm apart on a USB-C) leave 0.4 mm
                # for a track that needs 0.5 and the wrapper cannot get back in
                lane = (m.via_d / 2.0 + wrapper.width + 2.0 * (m.clear + m.margin))
                vl_d = vl_d & (d_theirs >= lane)
                pd = route(diver, lg_d, vl_d, fd_d)
                if pd is None:
                    self.log("    (%s cannot dive: %d land(s) in the circle, %d via site(s) near them)"
                             % (diver.name, len(lands(diver)), int((vl_d & near).sum())))
                    continue
                fd_w, lg_w0, vl_w0 = base(wrapper)
                lg_w, vl_w = keepout(pd, wrapper, lg_w0, vl_w0)
                pw = route(wrapper, lg_w, vl_w, fd_w)
                if pw is None:
                    # the dive's vias closed the wrapper's way out (two vias either side of
                    # its land, side by side): route the wrapper past the dive's SURFACE
                    # stubs only, then re-drop the dive's vias clear of the wrapper --
                    # staggered, as an engineer staggers them
                    stubs = pd[(pd // (h * w)) == 0]
                    lg_s, vl_s = keepout(stubs, wrapper, lg_w0, vl_w0)
                    pw = route(wrapper, lg_s, vl_s, fd_w)
                    if pw is not None:
                        lg_d2, vl_d2 = keepout(pw, diver, lg_d, vl_d)
                        pd = route(diver, lg_d2, vl_d2, fd_d)
                        if pd is None:
                            self.log("    (%s wraps past the stubs, but %s cannot then re-dive clear of it)"
                                     % (wrapper.name, diver.name))
                            if self.DEBUG_MERGE:
                                kk = pw // (h * w); rr = pw % (h * w)
                                self.log("      wrapper path: %s" % [(round(float(m.cx[j0 + c % w]), 2), round(float(m.cy[i0 + c // w]), 2), int(k_)) for c, k_ in zip(rr.tolist(), kk.tolist())][::4])
                            pw = None
                if pw is None:
                    self.log("    (%s dives, but %s cannot wrap round it)" % (diver.name, wrapper.name))
                    if self.DEBUG_MERGE and pd is not None:
                        fd0, lg0, vl0 = base(wrapper)
                        alone = route(wrapper, lg0, vl0, fd0)
                        kk = pd // (h * w); rr = pd % (h * w)
                        pts = [(round(float(m.cx[j0 + c % w]), 2), round(float(m.cy[i0 + c // w]), 2), int(k_))
                               for c, k_ in zip(rr.tolist(), kk.tolist())]
                        self.log("      diver path (every 6th): %s" % pts[::6])
                        self.log("      wrapper alone: %s" % ("no path" if alone is None else "%d cells, layers %s"
                                 % (alone.size, sorted(set((alone // (h * w)).tolist())))))
                    continue
                tot = pd.size + pw.size
                if best is None or tot < best[0]:
                    best = (tot, diver, pd, wrapper, pw)
            if best is None:
                self.log("  %s / %s: no clean crossing at the merge connector -- left to the "
                         "negotiation" % (nets[0].name, nets[1].name))
                continue
            _, diver, pd, wrapper, pw = best
            for net, path in ((diver, pd), (wrapper, pw)):
                k = path // (h * w)
                r = path % (h * w)
                full = (k * H + (r // w + i0)) * W + (r % w + j0)
                qs = lands(net)
                joined = np.unique(np.concatenate([full] + [net.pieces[q] for q in qs]))
                net.pieces = [joined] + [p for q, p in enumerate(net.pieces) if q not in qs]
                net.fixed = [full]
            self.log("  %s dives, %s wraps: the crossing at the merge connector is drawn"
                     % (diver.name, wrapper.name))

    def _claim_vias(self, path, vcell, h, w):
        """⚠ ONE NET, ONE VIA PER SPOT (optical I2C2_SCL, 2026-11-08): two branches of a
        net each dropped a via, 0.10 mm apart wall to wall; the tidy merged them and the
        net came back open. After each branch its vias are claimed: no new via of this
        net within hole-to-hole of one, and the via itself is free to reuse -- a later
        branch changes layer THROUGH it, as an engineer would."""
        hw = h * w
        r = path % hw
        k = path // hw
        at = np.nonzero((r[1:] == r[:-1]) & (k[1:] != k[:-1]))[0]
        if at.size == 0:
            return
        m = self.m
        rad = (m.via_drill + m.hole_to_hole) / m.pitch
        R = int(math.ceil(rad))
        for c in np.unique(r[at]).tolist():
            ci, cj = c // w, c % w
            a0, a1 = max(0, ci - R), min(h, ci + R + 1)
            b0, b1 = max(0, cj - R), min(w, cj + R + 1)
            yy, xx = np.mgrid[a0:a1, b0:b1]
            near = (yy - ci) ** 2 + (xx - cj) ** 2 < rad * rad
            sub = vcell[a0:a1, b0:b1]
            sub[near & (sub > 0)] = np.inf
            vcell[ci, cj] = 0.0

    def _to_plane(self, net, pieces, cellf, vcell, L, h, w, win):
        """A pour net: pieces[0] is everything the planes already reach (vias, through-hole
        lands, copper on the net's own pour layers); every other piece is joined to it OR
        to the nearest legal via site, where a via drops into the plane -- what an engineer
        does with a ground pad the stitcher could not via."""
        H, W = self.H, self.W
        i0, i1, j0, j1 = win
        n = L * h * w
        site = np.isfinite(vcell)                       # [h, w]
        # a via joins the plane only where one of the net's pours is (a regional pour,
        # optical's +3V3D under U6, covers a corner of the board, not all of it)
        from .model import _in_poly
        X, Y = np.meshgrid(self.m.cx[j0:j1], self.m.cy[i0:i1])
        # (the fill does not move between rounds: computed once per net and window)
        ck = (net.name, win)
        cache = self.__dict__.setdefault("_under_cache", {})
        if ck not in cache:
            under = np.zeros(site.shape, bool)
            for pts in getattr(net, "pour_polys", ()):
                under |= _in_poly(X, Y, pts)
            # ...and only where the WHOLE via pad sits in that copper: a site at a fill's
            # edge or across one of its slivers is no join at all
            from scipy.ndimage import distance_transform_edt
            under &= distance_transform_edt(under) * self.m.pitch >= self.m.via_d / 2.0 + self.FILL_MARGIN
            cache[ck] = under
        under = cache[ck].copy()
        # after an island check (_pour_islands): only the fill the net's other copper
        # really reaches is a join; an island is a via into nothing
        mx = getattr(net, "main_xy", None)
        if mx is not None:
            under &= mx[i0:i1, j0:j1]
        site = (site & under).ravel()
        tgt0 = np.zeros(n, np.bool_)
        p0 = pieces[0]
        if mx is not None and p0.size:
            r0_ = p0 % (h * w)
            p0 = p0[mx[i0:i1, j0:j1].ravel()[r0_]]
        tgt0[p0] = True
        vs = np.tile(site, L) & np.isfinite(cellf)
        paths = []
        cell3 = cellf.reshape(L, h, w)
        vs3 = vs.reshape(L, h, w)
        tg3 = tgt0.reshape(L, h, w)
        pitch = self.m.pitch
        kp = getattr(net, "keep_paths", None) or {}
        # ⚠ EVERY KEPT JOIN'S VIAS ARE CLAIMED BEFORE ANY FRESH JOIN IS SEARCHED (output_board
        # mL2, 2026-11-14): kept joins were claimed in piece order, so a fresh join searched
        # for an EARLIER piece never saw a later kept join's via and dropped its own 0.20 mm
        # from it -- two AGND plane vias at U3.10, drills overlapping 0.10 mm (quality A12).
        # ONLY the via claims move up: making the kept paths TARGETS early as well let fresh
        # joins end on them out of order and cost fret_led_key GND at U10 (3 -> 6 open).
        kept_in = {}
        for q, (fp_, nk_) in kp.items():
            if not (1 <= q < len(pieces)):
                continue
            k_, r_ = fp_ // (H * W), fp_ % (H * W)
            ii_, jj_ = r_ // W - i0, r_ % W - j0
            if ((ii_ >= 0) & (ii_ < h) & (jj_ >= 0) & (jj_ < w)).all():
                lp_ = (k_ * h + ii_) * w + jj_
                self._claim_vias(lp_, vcell, h, w)       # its vias keep every re-join's off
                kept_in[q] = (fp_, nk_, lp_)
        for q in range(1, len(pieces)):
            if q in kept_in:                            # a good piece's join, kept (_pour_islands)
                fp_, nk_, lp_ = kept_in[q]
                tgt0[lp_] = True
                self._necks.append(nk_ if nk_ is not None else np.zeros(fp_.size, bool))
                paths.append(fp_)
                continue
            pk = pieces[q] % (h * w)
            pkk = pieces[q] // (h * w)
            pi_, pj_ = pk // w, pk % w
            # ⚠ LOOK BESIDE THE PAD FIRST, as an engineer drops a plane via (optical
            # +3V3D, 2026-11-09): the heuristic aims at the piece itself, so a join searched
            # in the whole-board window with no site near flooded it like Dijkstra -- 5-6 M
            # states for a 6 mm join, the dearest searches of a round. Small boxes round the
            # piece first, the whole window only if they hold no way in.
            path = None
            # ⚠ THE JOIN'S LAST VIA IS NEVER PRICED (optical +3V3D, coupled USB_HS,
            # 2026-11-10): a join ends ON a via site and the via is added after the search,
            # so a site inside another net's keep-out cost nothing -- the join sat on
            # USB_DP's track through 12 rounds of negotiation and the coupled pair went
            # back. Sites another net already claims are targets only when no clean one
            # is reachable at all.
            occv_ = getattr(self, "_occv_win", None)
            clean = (occv_ <= 0)[None] if occv_ is not None and occv_.shape == (h, w) else None
            passes = [(mg, True) for mg in self.PLANE_JOIN_MM] + [(None, True)]
            if clean is not None:
                passes.append((None, False))
            for marg, use_clean in passes:
                if marg is None:
                    a0, a1, b0, b1 = 0, h, 0, w
                else:
                    mc = int(math.ceil(marg / pitch))
                    a0, a1 = max(0, int(pi_.min()) - mc), min(h, int(pi_.max()) + mc + 1)
                    b0, b1 = max(0, int(pj_.min()) - mc), min(w, int(pj_.max()) + mc + 1)
                    if (a0, a1, b0, b1) == (0, h, 0, w):
                        continue
                hs, ws = a1 - a0, b1 - b0
                # ⚠ a via site an earlier piece's via has claimed is no target (optical
                # +3V3D, 2026-11-09: the sites were fixed before the loop, _claim_vias
                # closed them in vcell only, and two joins dropped vias 0.25 mm apart --
                # drills overlapping by 0.05 mm)
                free = np.isfinite(vcell.reshape(h, w)[a0:a1, b0:b1])[None]
                if use_clean and clean is not None:
                    free = free & clean[:, a0:a1, b0:b1]
                tg = np.ascontiguousarray(tg3[:, a0:a1, b0:b1] | (vs3[:, a0:a1, b0:b1] & free))
                sidx = (pkk * hs + (pi_ - a0)) * ws + (pj_ - b0)
                tg = tg.ravel()
                tg[sidx] = False
                if not tg.any():
                    continue
                src = np.zeros(L * hs * ws, np.bool_)
                src[sidx] = True
                cs = np.ascontiguousarray(cell3[:, a0:a1, b0:b1]).ravel()
                vcs = np.ascontiguousarray(vcell.reshape(h, w)[a0:a1, b0:b1]).ravel()
                tb = np.array([int(pi_.min()) - a0, int(pi_.max()) - a0,
                               int(pj_.min()) - b0, int(pj_.max()) - b0], np.int64)
                p = self._astar(cs, vcs, src, tg, L, hs, ws, tb, self.dir_cost)
                if p.size:
                    kk = p // (hs * ws)
                    rr = p % (hs * ws)
                    path = (kk * h + (rr // ws + a0)) * w + (rr % ws + b0)
                    break
            if path is None:
                # ⚠ ONE PAD WITH NO WAY TO THE PLANE IS ONE OPEN JOIN, NOT THE WHOLE PLANE NET
                # (brain_board mV22a/b, mV23a/b, 2026-11-17): U35.10, a GND pin boxed in at
                # 0.4 pitch by the board edge, had no join to any plane site on the whole
                # board, and this returned None -- GND, 326 other joins routable, came back
                # with NO paths four routes running ("1 with no path" from round 1), and the
                # finish had 322-362 unconnected against mV18's 0. Searched over the whole
                # board and still cut off, the piece is left open (an empty join, as _rip
                # leaves one) and counted in n_open; the rest of the net routes.
                if self.PLANE_OPEN_PIECE and win == (0, self.H, 0, self.W):
                    self._necks.append(np.zeros(0, bool))
                    paths.append(np.empty(0, np.int64))
                    self._partial_open += 1
                    c0 = int(net.pieces[q][0]) % (self.H * self.W)
                    self.log("  %s: piece %d at (%.2f, %.2f) has no way to the plane on the whole "
                             "board -- left open, the rest routed"
                             % (net.name, q, self.m.cx[c0 % self.W], self.m.cy[c0 // self.W]))
                    continue
                return None
            # ⚠ A THROUGH VIA ON THE WAY IS ALREADY THE JOIN (optical replay, 2026-11-14): a join
            # from Cd2.2 changed layer F.Cu -> In2 at a plane via site, ran 0.35 mm on In2 and
            # ended on another site, where the join's via went in -- two vias 0.35 mm apart,
            # drills 0.05 mm apart (A12), since claims come after the search. A via is a
            # through via: the first layer change on the way that stands on a free plane site
            # reaches the plane, so the join ends there (source side kept, its via added below).
            kk_, rr_ = path // (h * w), path % (h * w)
            at_ = np.nonzero((rr_[1:] == rr_[:-1]) & (kk_[1:] != kk_[:-1]))[0]
            if at_.size > 0:
                free_ = np.isfinite(vcell.reshape(-1))
                for t_ in at_[::-1]:                     # from the source end
                    if site[rr_[t_]] and free_[rr_[t_]] and not tgt0[path[t_ + 1]]:
                        if t_ + 1 > 0:
                            path = path[t_ + 1:]
                        break
            # ⚠ A JOIN THAT ARRIVES ON THE POUR'S OWN LAYER NEEDS NO VIA (optical +3V3D,
            # 2026-11-09: the regional pour is on B.Cu, a join's track came in on B.Cu, and
            # the layer change always added here dropped a via touching B.Cu only -- the
            # tidy pass removed two such "dangling" vias every run). The track ends in the
            # pour and the refill takes it; only a join on another layer changes layer.
            pour_k = {k_ for k_, n_ in enumerate(self.m.route_layers)
                      if any(L_ == n_ for L_, _ in self.m.pours.get(net.name, ()))}
            if not tgt0[path[0]] and (path[0] // (h * w)) not in pour_k:
                # ended on a via site: the via is a layer change at the same cell
                k0 = path[0] // (h * w)
                r0 = path[0] % (h * w)
                path = np.concatenate([[((k0 + 1) % L) * h * w + r0], path])
            self._claim_vias(path, vcell, h, w)
            tgt0[path] = True
            self._necks.append(self._neck_win[0].ravel()[path])
            k = path // (h * w)
            r = path % (h * w)
            paths.append((k * H + (r // w + i0)) * W + (r % w + j0))
        self._join_via_gaps(net, paths)
        return paths

    def _join_via_gaps(self, net, paths):
        """Say so when two of a pour net's plane-join vias sit inside hole-to-hole (the
        mL2 U3.10 pair): the claims are meant to make it impossible."""
        H, W, m = self.H, self.W, self.m
        cs = []
        for p in paths:
            p = np.asarray(p)
            k, r = p // (H * W), p % (H * W)
            at = np.nonzero((r[1:] == r[:-1]) & (k[1:] != k[:-1]))[0]
            cs.extend(int(c) for c in np.unique(r[at]))
        cs = sorted(set(cs))
        if len(cs) < 2:
            return
        ij = np.array([(c // W, c % W) for c in cs], float)
        d = np.hypot(ij[:, None, 0] - ij[None, :, 0], ij[:, None, 1] - ij[None, :, 1]) * m.pitch
        lim = m.via_drill + m.hole_to_hole
        for a_, b_ in np.argwhere(np.triu(d < lim - 1e-9, 1)):
            self.log("  WARNING %s: plane-join vias %.2f mm apart (hole-to-hole wants %.2f) at "
                     "(%.2f, %.2f) / (%.2f, %.2f)"
                     % (net.name, d[a_, b_], lim, float(m.cx[int(ij[a_, 1])]), float(m.cy[int(ij[a_, 0])]),
                        float(m.cx[int(ij[b_, 1])]), float(m.cy[int(ij[b_, 0])])))

    # ----------------------------------------------------------------- occupancy
    def _mark(self, net):
        m = self.m
        L, H, W = self.L, self.H, self.W
        self.gval += 1
        rt = (net.width / 2.0 + self.wref / 2.0 + m.clear + m.margin) / m.pitch
        nvd = getattr(net, "via_d", None) or m.via_d     # its own via's size: the others keep clear of it
        rvt = (nvd / 2.0 + self.wref / 2.0 + m.clear + m.margin) / m.pitch
        rtv = (net.width / 2.0 + m.via_d / 2.0 + m.clear + m.margin) / m.pitch
        # ...and against the LARGEST via on the board: two power vias each stamping for a
        # standard neighbour stood 0.3 mm short of each other (mV3 PB_VBUS / PB_VCC). One
        # side's stamp is enough for the conflict to be seen, so only a power via pays it.
        vmax = max([d_ for d_, _ in getattr(m, "via_size", {}).values()] + [m.via_d])
        rvv = (nvd / 2.0 + (vmax if nvd > m.via_d + 1e-9 else m.via_d) / 2.0 + m.clear + m.margin) / m.pitch
        ks, iis, jjs, al, rads = [], [], [], [], []
        vk, vi, vj, vr = [], [], [], []
        rtn = (self.NECK_W / 2.0 + self.wref / 2.0 + m.clear + m.margin) / m.pitch
        rtvn = (self.NECK_W / 2.0 + m.via_d / 2.0 + m.clear + m.margin) / m.pitch
        for q_, path in enumerate(net.paths):
            # ⚠ an EMPTY path stamps nothing (brain_board esc9n, 2026-11-21): a +5V_RAW piece with
            # "no way to the plane on the whole board" left [] in net.paths, R.max() of nothing
            # raised, and the whole route died 9 s in with the traceback in a subprocess nobody read
            if path.size == 0:
                continue
            k = path // (H * W)
            r = path % (H * W)
            ii, jj = r // W, r % W
            nk = net.necks[q_] if q_ < len(net.necks) else np.zeros(k.size, bool)
            ks.append(k); iis.append(ii); jjs.append(jj)
            al.append(np.zeros(k.size, np.bool_)); rads.append(np.where(nk, rtn, rt))
            vk.append(np.zeros(k.size, np.int64)); vi.append(ii); vj.append(jj)
            vr.append(np.where(nk, rtvn, rtv))
            via = np.nonzero(k[1:] != k[:-1])[0]
            if via.size:
                ks.append(k[via]); iis.append(ii[via]); jjs.append(jj[via])
                al.append(np.ones(via.size, np.bool_)); rads.append(np.full(via.size, rvt))
                vk.append(np.zeros(via.size, np.int64)); vi.append(ii[via]); vj.append(jj[via])
                vr.append(np.full(via.size, rvv))
        if not ks:
            net.n_t = net.n_v = 0
            return
        K, I, J = np.concatenate(ks), np.concatenate(iis), np.concatenate(jjs)
        AL, R = np.concatenate(al), np.concatenate(rads)
        cap = int(K.size * (2 * R.max() + 2) ** 2 * 1.1) + 16
        net.rec_t = np.empty(cap, np.int64)
        net.n_t = S.stamp(self.occ_t, self.gen_t, self.gval, L, H, W, K, I, J, R, AL, net.rec_t)
        VK, VI, VJ, VR = np.concatenate(vk), np.concatenate(vi), np.concatenate(vj), np.concatenate(vr)
        cap = int(VK.size * (2 * VR.max() + 2) ** 2 * 1.1) + 16
        net.rec_v = np.empty(cap, np.int64)
        net.n_v = S.stamp(self.occ_v, self.gen_v, self.gval, 1, H, W, VK, VI, VJ, VR,
                          np.zeros(VK.size, np.bool_), net.rec_v)

    def _unmark(self, net):
        if net.n_t:
            S.unstamp(self.occ_t, net.rec_t, net.n_t)
        if net.n_v:
            S.unstamp(self.occ_v, net.rec_v, net.n_v)
        net.n_t = net.n_v = 0

    # ⚠ A WIDE NET SHARES SPACE AT ITS EDGE, NOT ONLY ON ITS CENTRELINE (brain_board esc11,
    # 2026-11-22). Every net stamps the cells within its own w/2 + wref/2 + clearance -- room
    # for a REFERENCE-width neighbour -- and "shares" was read on the centreline alone, so two
    # nets wider than wref could stand (wa + wb)/2 - (max(wa, wb) + wref)/2 too close and the
    # negotiation call them clean. route.py's import then took them up as shorts: VIN_BRAIN 4.0
    # against VIN_BUS 3.79 and +24V 0.9, PA_VCC 1.27 against PA_VOUT 1.03 and VSTBY 0.76 -- 7 to
    # 10 router tracks on every esc11 seed, each an open net after the finish. A wide net's
    # full-width cells read the stamps within (w - wref)/2 of the centreline (a necked cell is
    # at NECK_W = wref: the centreline); that disk plus the neighbour's stamp is exactly
    # (wa + wb)/2 + clearance.

    def _disk(self, rr):
        cache = self.__dict__.setdefault("_disk_cache", {})
        if rr not in cache:
            d = np.arange(-rr, rr + 1)
            di, dj = np.meshgrid(d, d, indexing="ij")
            keep = di * di + dj * dj <= rr * rr
            cache[rr] = (di[keep].astype(np.int64), dj[keep].astype(np.int64))
        return cache[rr]

    def _shared(self, net, path, q=None):
        """The cells of `path` (one of `net`'s) whose copper comes nearer another net's than
        the rules allow: another stamp on the centreline, or for a net wider than wref,
        within (w - wref)/2 of it."""
        hit = self.occ_t[path] >= 2
        if (net is None or not path.size
                or net.width <= self.wref + 1e-6):
            return path[hit]
        m = self.m
        rr = int(math.ceil((net.width - self.wref) / 2.0 / m.pitch - 1e-9))
        if rr <= 0:
            return path[hit]
        nk = None
        if q is None:
            for q_, p_ in enumerate(net.paths):
                if p_ is path:
                    q = q_
                    break
        if q is not None and q < len(getattr(net, "necks", ())) and len(net.necks[q]) == path.size:
            nk = np.asarray(net.necks[q], bool)
        H, W = self.H, self.W
        k = path // (H * W)
        r = path % (H * W)
        i, j = r // W, r % W
        sel = np.nonzero(~hit & (~nk if nk is not None else True))[0]
        di, dj = self._disk(rr)
        step = max(1, 4_000_000 // max(1, di.size))
        for s0 in range(0, sel.size, step):
            b = sel[s0:s0 + step]
            ii = np.clip(i[b, None] + di[None, :], 0, H - 1)
            jj = np.clip(j[b, None] + dj[None, :], 0, W - 1)
            hit[b] |= (self.occ_t[k[b, None] * (H * W) + ii * W + jj] >= 2).any(axis=1)
        return path[hit]

    def _conflicts(self, net):
        """Path cells another net's keep-out covers (own stamp counts 1 there)."""
        H, W = self.H, self.W
        bad = []
        for q_, path in enumerate(net.paths):
            c = self._shared(net, path, q_)
            if c.size:
                bad.append(c)
            k = path // (H * W)
            via = np.nonzero(k[1:] != k[:-1])[0]
            if via.size:
                r = path[via] % (H * W)
                rv = r[self.occ_v[r] >= 2]
                if rv.size:
                    bad.append(rv)       # 2-D index: handled by caller via hist_v
        return bad

    # ----------------------------------------------------------------- the loop
    # ⚠ THE BUDGET WAS PER CALL, NOT PER RUN (output_board mF, 2026-11-13): run() handed
    # _rounds its budget_s and checked it between rounds only, then the pair finish (since removed) and the
    # repairs each called _rounds again with a fresh 600 s of their own. A 300 s replay of
    # mF's placement: main rounds 406 s, then 602 + 378 + ... in that finish -- the
    # placement score's 900 s became 3017 s and the flow's timeout. ONE deadline per run():
    # the main negotiation gets budget_s, everything after it shares at most one more, and
    # every _rounds call stops at the deadline (between nets, not only between rounds).
    # A route that finished inside 2 x budget before is unchanged.
    DEADLINE_MUL = 2.0

    def _left(self, want):
        dl = getattr(self, "_deadline", None)
        return want if dl is None else max(0.0, min(want, dl - _clock()))

    def run(self, iters=40, pf0=0.5, pf_mul=1.6, hf=0.4, budget_s=1800):
        self._deadline = _clock() + self.DEADLINE_MUL * budget_s
        self._premerge()
        self._neg = (pf_mul, hf)
        if self.USE_GLOBAL and os.environ.get("OWNROUTE_GLOBAL", "1") != "0":
            from .globalroute import GlobalRouter
            self._gr = GlobalRouter(self, log=self.log).run()
            self._gr.report()
        if os.environ.get("OWNROUTE_RAILS_EARLY", "1") != "0":
            todo, pf = self._rails_early(pf0, iters, budget_s)
        else:
            todo, pf = self._rounds(list(self.nets), pf0, iters, budget_s)
        self._pf_last = pf
        self.frozen_audit("after the rounds")
        todo = self._priority_repair(todo, pf)
        self.frozen_audit("after priority repair")
        self._rip(todo)
        if os.environ.get("OWNROUTE_SNAPSHOT_ISLANDS"):  # island-pass development (replay_islands.py)
            import pickle
            with open(os.environ["OWNROUTE_SNAPSHOT_ISLANDS"], "wb") as fh:
                pickle.dump({"pf": self._pf_last, "nets": {
                    n.name: (n.paths, n.necks, n.failed, n.relaxed, getattr(n, "n_open", 0))
                    for n in self.nets}}, fh)
        self._pour_islands()
        self.frozen_audit("after the island pass")
        self._no_shorts()
        if os.environ.get("OWNROUTE_WORK_LOG"):
            cpu = time.process_time()
            self.log("  work clock: %.4g cells in %.1f cpu s = %.4g cells/s%s"
                     % (_WORK[0], cpu, _WORK[0] / max(cpu, 1e-9),
                        " (OWNROUTE_WORK_CLOCK=%g on)" % _WORK_RATE if _WORK_RATE > 0 else ""))
        return [n for n in self.nets if n.failed] + list(getattr(self, "unreachable", ()))

    def _rail_w(self, n):
        """A net's width as a rail: its bare current need (model.need) where it has one, else its
        drawn width. Power copper is drawn a raster step over its need (copper.draw_mm); which
        nets are rails, and their order, is judged on the need."""
        need = getattr(getattr(self, "m", None), "need", None) or {}
        return need.get(n.name, n.width)

    def _rails_early(self, pf0, iters, budget_s):
        """Rails early (default; OWNROUTE_RAILS_EARLY=0 off): rails alone, then signals round the held rails, then everyone.
        Returns what _rounds returns for the whole board."""
        span = lambda n: (n.bbox[1] - n.bbox[0]) + (n.bbox[3] - n.bbox[2])
        rails = sorted((n for n in self.nets if not n.plane and self._rail_w(n) >= self.RAIL_W_MIN - 1e-6),
                       key=lambda n: (-self._rail_w(n), span(n), n.name))
        if not rails:
            return self._rounds(list(self.nets), pf0, iters, budget_s)
        self.log("  RAILS_EARLY: %d rail(s) >= %.2f mm first: %s"
                 % (len(rails), self.RAIL_W_MIN, " ".join("%s %.2f" % (n.name, n.width) for n in rails)))
        left, pf = self._rounds(rails, pf0, self.RAILS_ROUNDS, self.RAILS_BUDGET * budget_s)
        self.log("  RAILS_EARLY: rails alone left %d sharing or failed" % len(left))
        held = set(rails)
        sig = [n for n in self.nets if n not in held]
        left, pf = self._rounds(sig, pf, self.RAILS_HOLD_ROUNDS, self.RAILS_BUDGET * budget_s, locked=held)
        self.log("  RAILS_EARLY: %d signal round(s) round the held rails left %d sharing or failed"
                 % (self.RAILS_HOLD_ROUNDS, len(left)))
        # everyone negotiates from here; copper that shares nothing keeps its place
        todo = [n for n in self.nets if n.failed or not n.paths or any(c.size for c in self._conflicts(n))]
        return self._rounds(todo, pf, iters, budget_s)

    def _frozen_hits(self, net):
        """Path indices whose copper enters a FOREIGN frozen band's reach (model.frozen_d):
        a track cell nearer than its half width + the band's zone clearance, a via nearer
        than its radius + that clearance on any layer. The net's own land cells are not
        counted (the pad is there whatever is drawn on it)."""
        m = self.m
        if getattr(m, "frozen_d", None) is None or not net.paths:
            return []
        H, W = self.H, self.W
        nid = net.id
        nvd = getattr(net, "via_d", None) or m.via_d
        out = []
        for q, p in enumerate(net.paths):
            p = np.asarray(p)
            if p.size == 0:
                continue
            k, rc = p // (H * W), p % (H * W)
            i, j = rc // W, rc % W
            land = (m.n1[k, i, j] == nid) & (m.d1[k, i, j] <= 1e-6)
            fd, fn = m.frozen_foreign((k, i, j), nid)
            nk = net.necks[q] if q < len(net.necks) and np.asarray(net.necks[q]).size == p.size \
                else np.zeros(p.size, bool)
            half = np.where(nk, self.NECK_W, net.width) / 2.0
            bad = (fn != 0) & (fn != nid) & ~land & (fd < half + m.frozen_zclr[fn] - 1e-6)
            via = np.nonzero(k[1:] != k[:-1])[0]
            if via.size:
                vi, vj = i[via], j[via]
                fdv, fnv = m.frozen_foreign((slice(None), vi, vj), nid)
                vb = ((fnv != 0) & (fnv != nid) & (fdv < nvd / 2.0 + m.frozen_zclr[fnv] - 1e-6)).any(axis=0)
                if vb.any():
                    bad[via[vb]] = True
            if bad.any():
                c = int(rc[np.nonzero(bad)[0][0]])
                out.append((q, float(m.cx[c % W]), float(m.cy[c // W]),
                            [n_ for n_, i_ in m.net_id.items() if i_ == int(fn[np.nonzero(bad)[0][0]])][:1]))
        return out

    def frozen_audit(self, stage, rip=False):
        """⚠ A FROZEN BAND IS A WALL AT THE END TOO (brain_board esc10 rPS_10a1/10a4, 2026-11-22):
        negotiate walls the bands (model.frozen_d), yet a GND plane-join via landed INSIDE
        +5V_BB's band at (90.33, 133.20) from R211.2, and GND / PG_5V copper crossed VIN_CM5's
        band at U205 -- frozen_check stopped both finishes. _no_shorts only compares nets with
        nets (occupancy); a band is a zone, not a net, so nothing checked it after the rounds.
        Called after every copper-writing stage of run() it names the stage that broke the
        wall (rip=False, a log line); before emit (ownroute._write) it rips what still does:
        a plane net loses that join, a signal net comes out -- an open beats a cut band."""
        if getattr(self.m, "frozen_d", None) is None:
            return 0
        n_hit = 0
        for net in self.nets:
            if net.failed or not net.paths:
                continue
            hits = self._frozen_hits(net)
            if not hits:
                continue
            n_hit += 1
            q, x, y, band = hits[0]
            self.log("  FROZEN WALL %s: %s, %d path(s) into %s's band, first at (%.2f, %.2f)%s"
                     % (stage, net.name, len(hits), band[0] if band else "?", x, y,
                        " -- ripped" if rip else ""))
            if not rip:
                continue
            self._unmark(net)
            if net.plane:
                for q, *_ in hits:
                    net.paths[q] = np.empty(0, np.int64)
                    if q < len(net.necks):
                        net.necks[q] = np.zeros(0, bool)
                net.n_open = getattr(net, "n_open", 0) + len(hits)
                self._mark(net)
            else:
                net.paths, net.necks, net.failed = [], [], True
        return n_hit

    def _no_shorts(self):
        """⚠ NOTHING LEAVES SHARING (output_board mK finish, 2026-11-13): _rip runs after the
        negotiation, but the stages after it (the island pass) lay copper of their own;
        FLASH_DM sat 0.055 mm from a re-routed VIN_BRAIN join on F.Cu -- a signal
        shorted to a 10 A rail, written to the board and only caught by the post-route's
        short rip. A legal board with a net open beats a short: whatever still shares
        after the last stage comes out, one net at a time (a plane net's shared joins
        first, then signals), re-checked after each so only one side of a clash goes."""
        done = set()
        for _ in range(2 * len(self.nets) + 2):
            sharing = [n for n in self.nets if not n.failed and n.paths
                       and any(c.size for c in self._conflicts(n))]
            if not sharing:
                return
            # ⚠ RIP THE NET IN THE MOST CONFLICTS FIRST (brain_board mV40, 2026-11-18): by the
            # order above, non-pair signals went first, so GADGET_DP -- beside ten other nets --
            # cost SW_PU_MID, U15_ILIM, MCU_TX, SEL_PED, +3V3_UI, HUB2_DP/DM... and then went
            # itself: 26 nets ripped here. With ROUTER_NO_SHORTS_COVER=1, after the plane
            # nets (their shared joins only), the signal that shares with the most others goes
            # first -- a greedy cover; ties as before.
            if self.NO_SHORTS_COVER:
                deg = {n: (0 if n.plane else len(self._sharers([n]))) for n in sharing}
                sharing.sort(key=lambda n: (not n.plane, -deg[n], n.mate is not None, n in done))
            else:
                sharing.sort(key=lambda n: (not n.plane, n.mate is not None, n in done))
            n = sharing[0]
            self.log("  still sharing after the finish: %s -- ripped (a short is worse than "
                     "an open)" % n.name)
            if n in done:                # its shared joins came out and it still shares
                self._unmark(n)
                n.paths, n.necks, n.failed = [], [], True
            else:
                done.add(n)
                self._rip([n])

    PRIORITY_REPAIR = True
    _only = None                     # rescore.delta_run: the finish looks only at these nets
    PRIO_MAX = 8                     # stuck nets a repair takes on; more is a placement problem

    def _sharers(self, grp):
        """The other nets whose keep-out covers a cell of grp's paths."""
        bad = [c for n in grp for c in self._conflicts(n)]
        if not bad:
            return []
        bad = np.unique(np.concatenate(bad))
        out = []
        for o in self.nets:
            if o in grp or not o.n_t:
                continue
            if np.isin(bad, o.rec_t[:o.n_t], assume_unique=False).any():
                out.append(o)
        return out

    def _nbad(self):
        return sum(1 for n in self.nets if n.failed or any(c.size for c in self._conflicts(n)))

    def _priority_repair(self, todo, pf):
        """⚠ A STUCK NET IS ROUTED FIRST, THEN WHAT IT SHARED WITH (optical USB_DP/DM,
        2026-11-09). Ten resistors moved 20 mm away from the USB pair and the negotiation
        ended with D+/D- sharing space with ULPI_D0 and VBUS for good: ripped out, the pair
        open on a placement every neighbour of which routes. PathFinder prices everyone at
        once; an engineer routes the critical net first and pushes the rest aside. So: for
        each net still sharing when negotiation stops, lift it (with its pair partner) and
        the nets it shares with, route it first, then route them round it. Kept only if the
        board has fewer nets sharing or open than before; otherwise put back."""
        stuck = [n for n in todo if not n.failed]
        if not self.PRIORITY_REPAIR or not stuck or len(stuck) > self.PRIO_MAX:
            return todo
        seen = set()
        for net in stuck:
            if net in seen or net.failed or not any(c.size for c in self._conflicts(net)):
                continue
            grp = [net] + [o for o in (net.partner,) + tuple(x for x in self.nets if x.partner is net)
                           if o is not None and o is not net]
            seen.update(grp)
            nb = [o for o in self._sharers(grp) if o not in grp]
            lift = grp + nb
            before = self._nbad()
            save = {n: (n.paths, n.necks, n.failed) for n in lift}
            # ⚠ ORDER IS THE DECISION (v109: D+ and D- each wanted the one via site beside
            # J1's lands; whichever went first got it, the other had nowhere to go). Each
            # order is tried -- the stuck net first, its partner first, the others first --
            # and the best kept.
            orders = [grp + nb, grp[::-1] + nb, nb + grp, nb + grp[::-1]]
            best, best_state = before, None
            for order in orders:
                if len(set(map(id, order))) != len(order):
                    continue
                for n in lift:
                    self._unmark(n)
                for n in order:
                    paths = self._route_net(n, pf)
                    n.failed = paths is None
                    n.paths = paths or []
                    if not paths:
                        n.necks = []
                    self._mark(n)
                after = self._nbad()
                if after < best:
                    best, best_state = after, ([n.name for n in order],
                                               {n: (n.paths, n.necks, n.failed) for n in lift})
                if after == 0:
                    break
            for n in lift:
                self._unmark(n)
            keep = best_state[1] if best_state else save
            for n, (p, k, f) in keep.items():
                n.paths, n.necks, n.failed = p, k, f
                self._mark(n)
            if best_state:
                self.log("  priority repair, order %s: %d net(s) sharing or open, was %d"
                         % (" > ".join(best_state[0]), best, before))
            if self.PRIO_WALL and any(n.failed or any(c.size for c in self._conflicts(n)) for n in lift):
                self._wall_repair(lift, pf)
        return [n for n in self.nets if n.failed or any(c.size for c in self._conflicts(n))]

    PRIO_WALL = True

    def _wall_repair(self, lift, pf):
        """⚠ NETS STUCK ON EACH OTHER ARE WALLS TO EACH OTHER, AND THE REST MOVE (optical
        ONX12, ULPI_D1/D2 at U7, 2026-11-10): D2's via sat one grid cell inside D1's track
        keep-out, for eight rounds to pf 2361, and every order of the priority repair left it
        there -- at any price every other way out crossed some third net's keep-out, which
        cost the same, so the search could not tell D1 from the rest. Both were ripped out:
        two signals open on a valid placement. An engineer lays one, then routes the other
        AROUND it -- through whatever else is in the way -- and moves those. So: each net of
        the stuck group is routed with the group's copper already laid as a wall, the group
        is locked, and everyone it now crosses is re-negotiated round it. Kept only if the
        board ends with fewer connections open than ripping the group now would leave."""
        saved = {n: (n.paths, n.necks, n.failed) for n in self.nets}
        lock0 = set(lift)
        for x in self.nets:
            if (x.mate is not None and x.partner is None and x.group is not None and x not in lock0
                    and not x.failed and not x.mate.failed and not self.pair_faults(x)):
                lock0 |= {x, x.mate}

        def sharing():
            return [n for n in self.nets if not n.failed and any(c.size for c in self._conflicts(n))]

        def restore():
            for n in self.nets:
                self._unmark(n)
            for n in self.nets:
                n.paths, n.necks, n.failed = saved[n]
                self._mark(n)

        before = self._open_w((), sharing())
        best, best_state = before, None
        for order in (list(lift), list(lift)[::-1]):
            for n in lift:
                self._unmark(n)
            laid = []
            for n in order:
                self._walls = laid
                try:
                    paths = self._route_net(n, pf)
                finally:
                    self._walls = None
                n.failed = paths is None
                n.paths = paths or []
                if not paths:
                    n.necks = []
                self._mark(n)
                laid.append(n)
            if any(n.failed for n in lift):
                restore()
                continue
            todo = [n for n in self.nets if n not in lock0 and not n.failed and self._conflicts(n)]
            left, _ = self._rounds(todo, pf, 12, 600, locked=lock0)
            left = left + [n for n in lift if any(c.size for c in self._conflicts(n))]
            after = self._open_w((), left)
            if after < best:
                best, best_state = after, ([n.name for n in order],
                                           {n: (n.paths, n.necks, n.failed) for n in self.nets})
            restore()
            if best == 0:
                break
        if best_state is None:
            self.log("  wall repair of %s: no order left fewer connections open than %d -- put back"
                     % (", ".join(n.name for n in lift), before))
            return False
        for n in self.nets:
            self._unmark(n)
        for n, (p, k, f) in best_state[1].items():
            n.paths, n.necks, n.failed = p, k, f
            self._mark(n)
        self.log("  wall repair, order %s: %d connection(s) open if ripped, was %d"
                 % (" > ".join(best_state[0]), best, before))
        return True

    # ⚠ OPEN IS COUNTED IN CONNECTIONS, NOT NETS (optical, C102 +0.12/+0.48, 2026-11-10): a
    # displacement re-routed the ripped USB pair and left +3V3D sharing, so it was ripped --
    # "3 nets open -> 1" read as better, and a rail of ~55 joins went open for two signals.
    # A net ripped out leaves len(pieces) - 1 connections open, as KiCad would count them.
    def _w_open(self, n):
        return max(1, len(n.pieces) - 1)

    def _via_shares(self, path):
        """whether any via on `path` stands in another net's via keep-out"""
        H, W = self.H, self.W
        k = path // (H * W)
        via = np.nonzero(k[1:] != k[:-1])[0]
        return bool(via.size and (self.occ_v[path[via] % (H * W)] >= 2).any())

    def _bad_joins(self, net):
        """A plane net's sharing joins, if _rip would take only those (else None).

        ⚠ ...AND A BIG TREE NET'S (brain_board mV31, 2026-11-18) -- ROUTER_TREE_PARTIAL=1 while
        measured. +3V3D (87 pads, not a pour) shared space somewhere at the deadline and was
        ripped whole: 87 unconnected for one crossing, and close_last cannot rebuild a rail
        that size. A tree net's copper is one path per piece it joined, so taking out k
        sharing paths leaves k + 1 pieces of legal copper, k opens -- what the plane case
        counts. Its declared copper (net.fixed, the first paths) is never taken."""
        nfix = len(net.fixed) if net.fixed else 0
        # (no path-count test for a tree: a merge circle makes one path join
        # several pieces, so paths != pieces - 1 on exactly the big nets this is for --
        # _tree_open counts what a rip leaves by connectivity instead)
        tree = (self.TREE_PARTIAL and not net.plane and not net.failed
                and len(net.pieces) >= self.TREE_PARTIAL_MIN and len(net.paths) > nfix)
        if not tree and not (self.PLANE_PARTIAL and net.plane and not net.failed and not net.fixed
                             and len(net.paths) == len(net.pieces) - 1):
            return None
        H, W = self.H, self.W
        bad = []
        for q, path in enumerate(net.paths):
            if q < nfix or not path.size:
                continue
            c = self._shared(net, path, q)
            k = path // (H * W)
            via = np.nonzero(k[1:] != k[:-1])[0]
            rv = (path[via] % (H * W)) if via.size else np.empty(0, np.int64)
            if c.size or (rv.size and (self.occ_v[rv] >= 2).any()):
                bad.append(q)
        if tree and not (bad and len(bad) < len(net.paths) - nfix):
            # why a big tree net goes out whole (mV33b: +3V3D did, EN5 / GND did not)
            self.log("  %s: tree partial declined -- %d of %d path(s) share (%d declared), %d piece(s)"
                     % (net.name, len(bad), len(net.paths), nfix, len(net.pieces)))
        return bad if bad and len(bad) < len(net.paths) - nfix else None

    @staticmethod
    def _tree_open(net, drop):
        """How many joins a tree net is short once the paths `drop` are taken out: the
        connected groups of its pieces and remaining paths (an item joins another when their
        cells meet), less one."""
        items = [np.unique(p) for p in net.pieces if p.size]
        npc = len(items)
        items += [np.unique(p) for q, p in enumerate(net.paths) if q not in drop and p.size]
        par = list(range(len(items)))

        def find(a):
            while par[a] != a:
                par[a] = par[par[a]]
                a = par[a]
            return a
        for a in range(len(items)):
            for b in range(a + 1, len(items)):
                if a < npc and b < npc:
                    continue                 # two pads' pieces meet only through copper
                if find(a) != find(b) and np.intersect1d(items[a], items[b], assume_unique=True).size:
                    par[find(a)] = find(b)
        return len({find(a) for a in range(npc)}) - 1

    def _open_w(self, lock=(), left=()):
        """Open connections on the board: nets ripped out, plane joins ripped (n_open), and
        nets in `left` -- still sharing, about to be ripped."""
        return (sum(self._w_open(n) for n in self.nets if n not in lock and n.failed)
                + sum(getattr(n, "n_open", 0) for n in self.nets if n not in lock and not n.failed)
                + sum(self._left_w(n) for n in left if n not in lock and not n.failed))

    def _left_w(self, n):
        """The open connections a net left sharing stands for.

        ⚠ A PLANE NET LEFT ONLY FOR ITS ISLANDS IS NOT WHOLLY OPEN (output_board mL2 island
        pass, 2026-11-14): _rounds counts a plane net with a piece cut off as sharing, with
        no join actually sharing space; _bad_joins found none and the net was weighed whole --
        GND's 279 joins against the 2 island pieces it had, so every re-join that left one
        island read as 279 nets open. Such a net stands for its island pieces."""
        b = self._bad_joins(n)
        if b is not None:
            return self._poured_open(n, b)
        if (self.LEFT_ISLANDS and n.plane and not n.fixed and len(n.paths) == len(n.pieces) - 1
                and not any(p.size and self._shared(n, p).size for p in n.paths)):
            got = self._islands(n)
            if got is not None and got[0]:
                return len(got[0])
        return self._w_open(n)

    def _poured_open(self, net, qs):
        """Of a plane net's joins qs, about to be ripped, how many leave a piece the pour
        does not reach either.

        ⚠ A JOIN THE POUR COVERS IS NOT OPEN (optical USB_HS, unmoved, 2026-11-10): the
        coupled pair laid to the rules, the board re-negotiated round it, and one +3V3D
        join was left sharing -- counted as an open connection, so the pair was put back,
        though that piece sat inside the +3V3D pour, which the island stage joins anyway."""
        if not qs:
            return 0
        before = self._islands(net)
        self._unmark(net)
        keep = [net.paths[q] for q in qs]
        for q in qs:
            net.paths[q] = np.empty(0, np.int64)
        self._mark(net)
        try:
            got = self._islands(net)
        finally:
            self._unmark(net)
            for q, pth in zip(qs, keep):
                net.paths[q] = pth
            self._mark(net)
        if got is None or before is None:
            return len(qs)
        new_off = set(got[0]) - set(before[0])
        if os.environ.get("PAIR_DEBUG"):
            self.log("      %s joins %s ripped: pieces newly cut off %s" % (net.name, qs, sorted(new_off)))
        return min(len(qs), len(new_off))

    def _rip(self, todo):
        """anything still sharing comes out: a legal board with a net open beats a short"""
        for net in todo:
            # ⚠ A PLANE NET LOSES ONLY THE JOINS THAT SHARE (optical C102 +0.12/+0.48,
            # 2026-11-10): one +3V3D join crossing a locked pair ripped the whole rail, ~55
            # joins, and made every trade that touched it look ruinous. An engineer moves the
            # one via in the way; the rest of the rail stands. Each ripped join is one open
            # connection (n_open), the path kept as an empty one so pieces and paths still line up.
            bad = self._bad_joins(net)
            if bad is not None:
                    self._unmark(net)
                    for q in bad:
                        net.paths[q] = np.empty(0, np.int64)
                        if q < len(net.necks):
                            net.necks[q] = np.zeros(0, bool)
                    if net.plane:
                        net.n_open = getattr(net, "n_open", 0) + len(bad)
                    else:
                        net.n_open = getattr(net, "n_open", 0) + self._tree_open(net, ())
                    self._mark(net)
                    self.log("  %s: %d of its %d joins still share space%s: those ripped out, the rest kept"
                             % (net.name, len(bad), len(net.paths), self._where(net) or ""))
                    continue
            # ⚠ A PLANE NET LEFT ONLY FOR ITS ISLANDS KEEPS ITS COPPER (output_board mL2
            # router-alone with pad clearances, 2026-11-14): _rounds lists a plane net with a
            # pour piece cut off as sharing though none of its joins shares space; _left_w
            # prices that as its island pieces, so a pair re-negotiation that left GND so was
            # accepted -- and _rip, finding no sharing join, took all of GND out: 260
            # connections open for 2 islands. Nothing of it shares, so nothing comes out;
            # the island pass re-joins the pieces.
            if (net.plane and not net.failed and not net.fixed and net.paths
                    and not any(p.size and (self._shared(net, p).size or self._via_shares(p))
                                for p in net.paths)):
                self.log("  %s: only pour pieces cut off, no join shares space -- kept for the "
                         "island pass" % net.name)
                continue
            # ⚠ THE LIST IS STALE BY THE TIME IT GETS HERE (brain_board mV33c, 2026-11-18):
            # +3V3D (94 paths) and +5V_CM5 (14) were handed to _rip as sharing, but at the rip
            # NONE of their paths shared space -- the repairs after the rounds
            # had moved the others away. Ripped anyway: 87 + 15 pads open for no conflict.
            # Re-read now; a net none of whose copper shares space keeps it.
            if (self.RIP_RECHECK and not net.failed and not net.plane and net.paths
                    and not any(p.size and (self._shared(net, p).size or self._via_shares(p))
                                for p in net.paths)):
                self.log("  %s: listed as sharing, but none of its copper shares space now -- kept"
                         % net.name)
                continue
            if not net.failed:
                if self.TREE_PARTIAL and not net.plane and len(net.pieces) >= self.TREE_PARTIAL_MIN:
                    self.log("  %s: tree partial n/a -- plane %s, failed %s, %d path(s), %d declared"
                             % (net.name, net.plane, net.failed, len(net.paths),
                                len(net.fixed) if net.fixed else 0))
                self.log("  %s still shares space%s: ripped out" % (net.name, self._where(net)))
            self._unmark(net)
            net.paths = []
            net.necks = []
            net.failed = True

    def _rounds(self, todo, pf, iters, budget_s, locked=()):
        """PathFinder rounds over `todo` until nobody shares; `locked` nets hold their copper
        (never re-routed). Returns (nets still sharing or failed, final pf)."""
        pf_mul, hf = getattr(self, "_neg", (1.6, 0.4))
        t0 = _clock()
        budget_s = self._left(budget_s)
        best, since = None, 0
        snap, snap_score, last_score = None, None, None
        self._stalled = False
        for n in self.nets:
            n.nopath = 0                 # each negotiation tries a no-path net afresh (NOPATH_RETRY)
        kept0 = {n: n.keep_paths for n in self.nets if n.plane}
        for it in range(1, iters + 1):
            for net in todo:
                if net in locked:
                    continue
                if _clock() - t0 > budget_s and it > 1:
                    break                # past the run's deadline: finish the round here
                # ⚠ A PLANE JOIN AIMS WHERE THE POUR WILL BE, EVERY ROUND (optical +3V3D by
                # U6, 2026-11-09): join targets were the pour's polygon, so a join ended in the
                # region's corner where a B.Cu track along its edge had cut the fill off; the
                # refill drops that sliver, and the island pass could not re-join the piece
                # past the locked ULPI group (close_last closed it the long way). The main
                # body's fill is judged against the copper as it stands, and joins aim at it.
                mx0 = getattr(net, "main_xy", None)
                if self.PLANE_MAIN and net.plane and mx0 is None:
                    got = self._islands(net)
                    if got is not None and got[1] is not None and got[1].any():
                        net.main_xy = got[1]
                self._unmark(net)
                paths = self._route_net(net, pf)
                net.main_xy = mx0
                net.n_open = getattr(self, "_partial_open", 0) if paths is not None else 0
                net.failed = paths is None
                net.nopath = (getattr(net, "nopath", 0) + 1) if net.failed else 0
                net.paths = paths or []
                if not paths:
                    net.necks = []
                self._mark(net)
            # who still shares space
            H, W = self.H, self.W
            todo = []
            nbad = 0
            for net in self.nets:
                if net in locked:
                    continue
                if net.failed:
                    # ⚠ NO PATH THREE ROUNDS RUNNING IS NO PATH (optical replay, 2026-11-14): 20
                    # nets found none in every round, each a failed search flooding the whole
                    # 3 x 3595 x 1146 grid -- ~96 s a round, the 1800 s budget gone in 19. Other
                    # nets are priced, not walls, so pricing harder does not open a way: a net
                    # with no path NOPATH_RETRY rounds running is not searched again this
                    # negotiation (still counted failed; a later negotiation tries it afresh).
                    if getattr(net, "nopath", 0) < self.NOPATH_RETRY:
                        todo.append(net)
                    continue
                shared = False
                bad_q = set()
                for q, path in enumerate(net.paths):
                    c = self._shared(net, path, q)
                    if c.size:
                        self.hist[c] += hf
                        shared = True
                        bad_q.add(q)
                    k = path // (H * W)
                    via = np.nonzero(k[1:] != k[:-1])[0]
                    if via.size:
                        r = path[via] % (H * W)
                        rv = r[self.occ_v[r] >= 2]
                        if rv.size:
                            self.hist_v[rv] += hf
                            shared = True
                            bad_q.add(q)
                # ⚠ A PIECE CUT OFF THE POUR IS AS UNFINISHED AS ONE SHARING SPACE (optical
                # +3V3D by U6, 2026-11-09): PLANE_MAIN aims a join at the main body when the net
                # is routed, but a net routed later in the round can still cut its target off;
                # the plane net was not sharing, so never re-routed, and the island showed only
                # at the end, where the island pass could not undo it past the locked ULPI
                # group. Cut-off pieces count as shared and are re-joined next round.
                if self.PLANE_MAIN and net.plane and not net.fixed and len(net.paths) == len(net.pieces) - 1:
                    got = self._islands(net)
                    if got is not None and got[0]:
                        shared = True
                        bad_q.update(q - 1 for q in got[0])
                # ⚠ A PLANE NET RE-JOINS ONLY THE PIECES THAT SHARE (optical +3V3D,
                # 2026-11-09: ~55 pieces, each its own join to the pour, and one or two
                # sharing space re-searched all of them every round -- 220 searches, a third
                # of the negotiation). An engineer moves the via that is in the way, not
                # every via on the rail; the others keep their joins as laid.
                if (shared and self.PLANE_KEEP and net.plane and not net.fixed
                        and len(net.paths) == len(net.pieces) - 1):
                    net.keep_paths = {q + 1: (net.paths[q], net.necks[q] if q < len(net.necks) else None)
                                      for q in range(len(net.paths)) if q not in bad_q and net.paths[q].size}
                if shared:
                    todo.append(net)
                    nbad += 1
                    net.stuck += 1
                    # ⚠ A RULE THAT CANNOT BE MET IS DROPPED, NOT ENFORCED INTO AN OPEN NET
                    # (optical USB_HS, 2026-11-08: held to F.Cu, the pair shared space to
                    # the end and was ripped out -- A* always finds a path, so "no path"
                    # never came to relax it). A pair still sharing after RELAX_AFTER
                    # rounds is routed on any layer from then on, partner included.
                    if ((net.run_layers or net.layers_only or net.same_layer) and not net.relaxed
                            and not net.layers_hard and net.stuck >= self.RELAX_AFTER):
                        for x in (net, net.partner) + tuple(o for o in self.nets if o.partner is net):
                            if x is not None and not x.relaxed:
                                x.relaxed = True
                                where = self._where(x)
                                self.log("  %s: kept to its layers it still shares space "
                                         "after %d rounds%s -- routing it on any layer"
                                         % (x.name, net.stuck, where))
                else:
                    net.stuck = 0
            nfail = sum(n.failed for n in self.nets)
            self.log("  round %2d: %3d net(s) sharing, %d with no path, pf %.2f, %.0f s"
                     % (it, nbad, nfail, pf, _clock() - t0))
            if not todo:
                break
            # a negotiation that has stopped improving will not start again by pricing harder
            score = nbad + nfail
            last_score = score
            if best is None or score < best:
                best, since = score, 0
                if self.BEST_ROUND:
                    snap = {n: (list(n.paths), list(n.necks), n.failed, getattr(n, "n_open", 0),
                                getattr(n, "nopath", 0)) for n in self.nets if n not in locked}
                    snap_score = score
            else:
                since += 1
                # ⚠ A RE-NEGOTIATION ROUND LOCKED COPPER GIVES UP SOONER (output_panel with
                # J1's CC/VBUS re-drawn, 2026-11-10: 28 min against 5). With CC1/CC2 boxed in,
                # every wall repair and pair displacement ran to the 8-round stop at ~12 s a
                # round -- fourteen of them, none ever better than its first round. Pricing
                # harder at pf in the tens of thousands moves nothing; three rounds without
                # gain end a sub-negotiation (the main one keeps eight). Series gate: no board
                # changed, J1 board 1698 -> 833 s.
                lim = self.SUB_STALL_STOP if locked else 8
                if since >= lim:
                    self.log("  no better in %d rounds: stopping" % lim)
                    break
            self._stalled = since >= self.STALL_ROUNDS
            if _clock() - t0 > budget_s:
                self.log("  out of time")
                break
            pf *= pf_mul
            if self.PF_MAX > 0:
                pf = min(pf, self.PF_MAX)
        if (self.BEST_ROUND and snap is not None and todo and last_score is not None
                and snap_score < last_score):
            for n, (pp, nk, fl, no, npth) in snap.items():
                self._unmark(n)
                n.paths, n.necks, n.failed, n.n_open, n.nopath = pp, nk, fl, no, npth
            for n in snap:
                self._mark(n)
            todo = [n for n in self.nets if n not in locked
                    and (n.failed or any(c.size for c in self._conflicts(n)))]
            self.log("  ended on the best round's copper: %d sharing or failed (the last round "
                     "left %d)" % (len(todo), last_score))
        self._stalled = False
        for n, kp in kept0.items():
            n.keep_paths = kp
        return todo, pf
