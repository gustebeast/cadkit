"""place_spread.py: move loose parts out of the squares the global plan overflows.

What an engineer does when a ratsnest will not fit: the parts jammed round a dense IC stay
where their pins want them only while the vias and escapes still fit; past that, the loose
ones (pull-ups, series resistors, small caps that are not a pin's decap) slide a few
millimetres into the empty board beside the jam. place_init's local pass only ever pulls a
part toward its nets, so nothing on the placement side ever does this.

⚠ WHY NOT A DENSITY TERM (place_init PCBFLOW_SPREAD, brain_board mV31, 2026-11-17): RUDY box
demand as a crowd price made the global plan WORSE (8.49 -> 9.57 / 14.69) -- this board's
overflow is pin escape at a few parts, and a wire-density estimate moved each jam somewhere
else. Here the map is the global plan's OWN overflow (router.globalroute, the number the
placement is judged on), and place_flow keeps a batch of moves only when a fresh plan of the
moved board overflows less: a move that shifts the jam is measured, not assumed.

A move must be legal and keep every rule:
  * courtyard + halo free on place_init's occupancy grid (outline, holes, keep-outs, every
    other part's halo both ways, declared copper);
  * every region keeps the same parts inside it (in_region and exclusive regions alike);
  * no HARD rule naming the part ends worse than it was, and none in the gate kinds below
    -0.05 (decap distance, hot loop, access, pairs...: a spread that breaks one is a FAIL, not
    a trade, lead 2026-11-22); no soft rule met before is broken after;
  * no pad on declared copper (place_intent.pad_copper);
  * its nets grow by at most WL_MAX mm (half-perimeter, nets of 2..WIDE pins).
Only parts of at most MAX_PADS pads move, never fixed / pin / panel / back-side parts or a
part on a declared diff pair's net. ICs stay: their escapes are what the room is for.
"""
from __future__ import annotations

import math
import os

import numpy as np
from scipy.ndimage import gaussian_filter

import place_init as PI
import place_intent as pi

MAX_PADS = int(os.environ.get("PCBFLOW_OSPREAD_PADS", "4"))
RADIUS = float(os.environ.get("PCBFLOW_OSPREAD_R", "3.0"))      # mm a part may move in one batch
SIGMA = 1.0                    # G-cells: the fill map is smoothed into a pressure field
FULL = 0.7                     # a square fuller than this (use / capacity) counts toward pressure
GAIN = 0.15                    # pressure is 0..1 (the board's worst = 1): a move must lower it this much
WL_MAX = 3.0                   # mm of half-perimeter a move may add to the part's nets
WL_W = 0.05                    # pressure units per mm of wirelength, ranking candidates
BUMP = 0.4                     # pressure added round a destination (the moved part's own demand)
SHEET = (100.0, 100.0)         # layout.SHEET_ORIGIN: KiCad x = 100 + x, y = 100 - y


def overflow_map(stem):
    """The global plan's overflow (tracks over capacity per G-cell, summed over layers) in the
    KiCad frame, and the plan's score -- the same plan place_flow's ROUTABILITY line reports."""
    from router.globalroute import GlobalRouter, SCORE_UTIL
    from router.model import Model
    from router.negotiate import Router
    m = Model(stem)
    r = Router(m)
    r.log = lambda s: None
    r.build_nets(pours=m.fills)
    g = GlobalRouter(r, log=lambda *a: None, util=SCORE_UTIL).run()
    # ⚠ OVERFLOW ALONE IS TOO SPARSE TO STEER BY (osp screen, 2026-11-22): 37 single G-cells
    # about one track over, smoothed to a 0.08 peak -- no part saw any pressure. The squares
    # round a jam are nearly full too; pressure is how far each square's use runs past FULL of
    # its capacity (all layers), smoothed and scaled so the board's worst square is 1.
    use, cap = g.use.sum(axis=0), g.cap.sum(axis=0)
    fill = np.where(cap > 0, use / np.maximum(cap, 1e-9), np.where(use > 0, 2.0, 0.0))
    return np.clip(fill - FULL, 0.0, None), g.score(), float(m.x0), float(m.y0), float(g.gc_mm)


def rule_refs(r, parts):
    out = set()
    for k in ("ref", "cap", "anchor"):
        if isinstance(r.get(k), str):
            out.add(r[k])
    for k in ("pin", "target"):
        if isinstance(r.get(k), str):
            out.add(r[k].split(".")[0])
    for k in ("refs", "a", "b", "others"):
        v = r.get(k)
        if isinstance(v, list):
            out |= set(v)
        elif isinstance(v, str):
            out |= set(pi._refs(v, parts)) if k == "refs" else {v.split(".")[0]}
    out |= set(r.get("members") or ())
    return out


def _slacks(rules_, P, notes):
    out = []
    for r in rules_:
        try:
            s = [x[0] for x in pi.check(r, P, notes)]
        except (KeyError, ValueError, IndexError):
            s = []
        out.append(min(s) if s else 0.0)
    return out


def _hpwl(parts, pl, nets, members):
    P = pi.Placed(parts, pl)
    c = 0.0
    for nm in nets:
        pts = [p for r in members[nm] if r in pl for p in P.pads_on(r, nm)]
        if len(pts) >= 2:
            a = np.asarray(pts)
            c += float(np.ptp(a[:, 0]) + np.ptp(a[:, 1]))
    return c


def propose(stem, parts, pl, rules, notes, max_moves=12, log=print):
    """[(ref, old pose, new pose, pressure before, after, mm of net added)] for this batch, and
    the plan's score the map came from. pl is not touched."""
    over, sc, x0, y0, gc = overflow_map(stem)
    Pm = gaussian_filter(over, SIGMA)
    Pm /= max(float(Pm.max()), 1e-9)

    def press(x, y):
        """pressure at board-frame points (arrays)"""
        j = np.clip(((SHEET[0] + np.asarray(x)) - x0) / gc, 0, Pm.shape[1] - 1).astype(int)
        i = np.clip(((SHEET[1] - np.asarray(y)) - y0) / gc, 0, Pm.shape[0] - 1).astype(int)
        return Pm[i, j]

    back = set(pi.back_refs(rules))
    held = set(back)
    # a snapshot hold (pi.is_snapshot) is a remembered position, not a constraint: it moves
    for r in rules:
        if pi.is_snapshot(r):
            continue
        if r["kind"] in ("fixed", "pin", "panel"):
            held |= rule_refs(r, parts) if r["kind"] != "pin" else {r.get("ref")}
    pair_nets = {nm for sp in notes.get("diff_pairs", ()) or () for nm in sp.get("nets") or ()}
    members = {}
    for ref, p in parts.items():
        for q in p["pads"]:
            if q.get("net"):
                members.setdefault(q["net"], set()).add(ref)
    scope = {nm for nm, m in members.items() if 2 <= len(m) <= PI.WIDE}
    by_ref = {}
    for r in rules:
        if pi.is_snapshot(r):
            continue                     # nor a rule the move must keep
        for x in rule_refs(r, parts):
            by_ref.setdefault(x, []).append(r)
    regions = {r["name"]: np.asarray(r["poly"], float) for r in rules if r["kind"] == "region" and r.get("poly")}
    notes_k = dict(notes, _panel=[r for r in rules if r["kind"] == "panel"])
    items = pi.declared_items(rules, notes)

    poly = np.asarray(notes.get("outline_poly") or pi._rect(notes["outline_mm"]), float)
    G = PI.Grid(poly, [dict(c) for c in notes.get("cutouts", ())] +
                [{"xy": r["xy"], "d": r["d"], "keepout": r.get("keepout", 0.0)} for r in rules if r["kind"] == "hole"],
                [r["poly"] for r in rules if r["kind"] == "keepout" and not r.get("except")])
    PI.cu_grids(G, items)
    masks = {}
    for ref, pose in pl.items():
        if ref in back or ref not in parts:
            continue
        m, ai, aj = PI.mask(parts[ref], pose[2])
        masks[ref] = (m, ai, aj)
        PI._stamp(G, m, ai, aj, *G.ij(*pose[:2]), force=True, grow=PI.halo(parts[ref]))

    cand = []
    for ref, pose in pl.items():
        p = parts.get(ref)
        if p is None or ref in held or len(p["pads"]) > MAX_PADS or ref not in masks:
            continue
        if any(q.get("net") in pair_nets for q in p["pads"]):
            continue
        pv = float(press(pose[0], pose[1]))
        if pv > GAIN:
            cand.append((pv, ref))
    cand.sort(reverse=True)
    st = dict(cand=len(cand), nofree=0, nolower=0, region=0, rule=0, copper=0, wl=0)
    st_rules = {}
    pl2 = {k: list(v) for k, v in pl.items()}
    moves = []
    for pv, ref in cand:
        if len(moves) >= max_moves:
            break
        pose = pl2[ref]
        pv = float(press(pose[0], pose[1]))         # bumps from earlier moves count
        m, ai, aj = masks[ref]
        ti, tj = G.ij(*pose[:2])
        PI._unstamp(G, m, ai, aj, ti, tj, grow=PI.halo(parts[ref]))
        R = int(RADIUS / G.g)
        i0, i1 = max(0, ti - R), min(G.H, ti + R + 1)
        j0, j1 = max(0, tj - R), min(G.W, tj + R + 1)
        col = PI._collide((G.occ[i0:i1, j0:j1] > 0).astype(np.float32), m, ai, aj)
        mg, gi, gj = PI._grow(m, ai, aj, PI.halo(parts[ref]), G.g)
        col2 = PI._collide((G.occ_p[i0:i1, j0:j1] > 0).astype(np.float32), mg, gi, gj)
        free = (col < 0.5) & (col2 < 0.5)
        cf = PI._cu_free(G, parts[ref], ref, pose[2], m, ai, aj, i0, i1, j0, j1)
        if cf is not None:
            free &= cf
        fi, fj = np.nonzero(free)
        done = False
        if not fi.size:
            st["nofree"] += 1
        if fi.size:
            xs, ys = G.x0 + (fj + j0) * G.g, G.y0 + (fi + i0) * G.g
            pp = press(xs, ys)
            order = np.argsort(pp + 0.01 * np.hypot(xs - pose[0], ys - pose[1]))
            rs = by_ref.get(ref, [])
            P0 = pi.Placed(parts, pl2)
            s0 = _slacks(rs, P0, notes_k)
            nets = {q["net"] for q in parts[ref]["pads"] if q.get("net") in scope}
            w0 = _hpwl(parts, pl2, nets, members)
            reg0 = {n: bool(pi._inside(pg, np.asarray([pose[:2]])).any()) for n, pg in regions.items()}
            tried = 0
            for k in order:
                if pp[k] > pv - GAIN or tried >= 40:
                    if not tried:
                        st["nolower"] += 1
                    break
                tried += 1
                nx, ny = float(xs[k]), float(ys[k])
                if any(bool(pi._inside(pg, np.asarray([[nx, ny]])).any()) != reg0[n] for n, pg in regions.items()):
                    st["region"] += 1
                    continue
                trial = dict(pl2)
                trial[ref] = [round(nx, 3), round(ny, 3), pose[2]]
                P1 = pi.Placed(parts, trial)
                s1 = _slacks(rs, P1, notes_k)
                bad = False
                for r, a, b in zip(rs, s0, s1):
                    if pi.is_hard(r):
                        if b < min(a, 0.0) - 1e-6 or (r["kind"] in pi.GATE_KINDS and b < -0.05):
                            bad = r["kind"]
                            break
                    elif a >= 0.0 > b:
                        bad = r["kind"]
                        break
                if bad:
                    st["rule"] += 1
                    st_rules[bad] = st_rules.get(bad, 0) + 1
                    continue
                if any(v < -0.005 for v, _, _ in pi.pad_copper(P1, items, refs={ref})):
                    st["copper"] += 1
                    continue
                dw = _hpwl(parts, trial, nets, members) - w0
                if dw > WL_MAX:
                    st["wl"] += 1
                    continue
                pl2[ref] = trial[ref]
                PI._stamp(G, m, ai, aj, *G.ij(nx, ny), grow=PI.halo(parts[ref]))
                ci = int(((SHEET[1] - ny) - y0) / gc)
                cj = int(((SHEET[0] + nx) - x0) / gc)
                Pm[max(0, ci - 1):ci + 2, max(0, cj - 1):cj + 2] += BUMP
                moves.append((ref, list(pose), pl2[ref], pv, float(pp[k]), round(dw, 2)))
                done = True
                break
        if not done:
            PI._stamp(G, m, ai, aj, ti, tj, force=True, grow=PI.halo(parts[ref]))
    log("spread: %d candidate(s), %d moved; no free spot %d, no lower spot %d; rejected: region %d, "
        "rule %d %s, copper %d, wirelength %d" % (st["cand"], len(moves), st["nofree"], st["nolower"],
                                                  st["region"], st["rule"], st_rules, st["copper"], st["wl"]))
    return moves, sc


# ----------------------------------------------------------------------------- blocks
# ONE PASSIVE FREES NOTHING (so_ovlo, 2026-11-22): the plan's overflow is 37 single G-cells
# about a track over, all at IC escapes (U220, the R91 / R261 row, U221); with the snapshots
# released only 8 loose parts stood in the pressure and 6 had no lower free spot within 3 mm.
# An engineer moves the BLOCK: the IC with the satellites its rules seat round it, rigidly,
# toward the side with room -- its escapes go with it and come out into board that is empty.
B_RADIUS = float(os.environ.get("PCBFLOW_OSPREAD_BR", "3.0"))   # mm a block may shift in one batch
B_STEP = 0.5
RING = 2.0                     # mm round the block's anchor courtyard judged for room
B_GAIN = 0.10                  # the ring must get at least this much emptier (fraction of its area)
B_WL_MAX = 8.0                 # mm of half-perimeter a block shift may add to its nets
SAT_KINDS = ("decap", "near", "tight", "between")
STRIP = os.environ.get("PCBFLOW_OSPREAD_STRIP", "1") == "1"   # push the lane ahead when a hop has no room
STRIP_LEN = 25.0               # mm ahead of the block a lane reaches


def _fits(G, m, ai, aj, mg, gi, gj, i, j):
    """m (plain) misses G.occ and mg (grown by the halo) misses G.occ_p, anchored at (i, j)."""
    for arr, mm_, a_, b_ in ((G.occ, m, ai, aj), (G.occ_p, mg, gi, gj)):
        i0, j0 = i - a_, j - b_
        h, w = mm_.shape
        if i0 < 0 or j0 < 0 or i0 + h > G.H or j0 + w > G.W:
            return False
        if np.any((arr[i0:i0 + h, j0:j0 + w] > 0) & mm_):
            return False
    return True


def _ring(G, box, ring=RING):
    """Occupied fraction (other parts' plain courtyards, the outline) of the band `ring` mm wide
    round box = (x0, x1, y0, y1) in the board frame."""
    x0, x1, y0, y1 = box
    i0, j0 = G.ij(x0 - ring, y0 - ring)
    i1, j1 = G.ij(x1 + ring, y1 + ring)
    k0, l0 = G.ij(x0, y0)
    k1, l1 = G.ij(x1, y1)
    i0, j0, i1, j1 = max(0, i0), max(0, j0), min(G.H, i1 + 1), min(G.W, j1 + 1)
    occ = G.occ_p[i0:i1, j0:j1] > 0
    if getattr(G, "out", None) is not None:
        occ = occ | G.out[i0:i1, j0:j1]
    inner = np.zeros_like(occ, bool)
    inner[max(0, k0 - i0):max(0, k1 - i0 + 1), max(0, l0 - j0):max(0, l1 - j0 + 1)] = True
    band = ~inner
    return float(occ[band].sum()) / max(1, int(band.sum()))


def propose_blocks(stem, parts, pl, rules, notes, max_moves=4, log=print):
    """Rigid shifts of the hot ICs' blocks: [(anchor, [(ref, old, new), ...], ring before, after,
    mm of net added)], and the plan's score the map came from."""
    over, sc, x0, y0, gc = overflow_map(stem)
    Pm = gaussian_filter(over, SIGMA)
    Pm /= max(float(Pm.max()), 1e-9)
    back = set(pi.back_refs(rules))
    held = set(back)
    for r in rules:
        if pi.is_snapshot(r):
            continue
        if r["kind"] in ("fixed", "pin", "panel"):
            held |= rule_refs(r, parts) if r["kind"] != "pin" else {r.get("ref")}
    members = {}
    for ref, p in parts.items():
        for q in p["pads"]:
            if q.get("net"):
                members.setdefault(q["net"], set()).add(ref)
    scope = {nm for nm, m in members.items() if 2 <= len(m) <= PI.WIDE}
    by_ref = {}
    for r in rules:
        if pi.is_snapshot(r):
            continue
        for x in rule_refs(r, parts):
            by_ref.setdefault(x, []).append(r)
    regions = {r["name"]: np.asarray(r["poly"], float) for r in rules if r["kind"] == "region" and r.get("poly")}
    notes_k = dict(notes, _panel=[r for r in rules if r["kind"] == "panel"])
    items = pi.declared_items(rules, notes)
    # satellites: the parts a rule seats round an anchor (cap / ref at the anchor's pin or part)
    sats = {}
    for r in rules:
        if r["kind"] not in SAT_KINDS:
            continue
        sat = r.get("cap") or r.get("ref")
        tgt = r.get("target") or r.get("pin") or ""
        anc = tgt.split(".")[0] if isinstance(tgt, str) else ""
        if sat and anc and sat != anc:
            sats.setdefault(anc, set()).add(sat)
    groups = [set([r["anchor"]]) | set(r.get("members") or ()) for r in rules
              if r["kind"] == "group" and r.get("anchor")]

    poly = np.asarray(notes.get("outline_poly") or pi._rect(notes["outline_mm"]), float)
    G = PI.Grid(poly, [dict(c) for c in notes.get("cutouts", ())] +
                [{"xy": r["xy"], "d": r["d"], "keepout": r.get("keepout", 0.0)} for r in rules if r["kind"] == "hole"],
                [r["poly"] for r in rules if r["kind"] == "keepout" and not r.get("except")])
    masks = {}
    for ref, pose in pl.items():
        if ref in back or ref not in parts:
            continue
        m, ai, aj = PI.mask(parts[ref], pose[2])
        mg, gi, gj = PI._grow(m, ai, aj, PI.halo(parts[ref]), G.g)
        masks[ref] = (m, ai, aj, mg, gi, gj)
        PI._stamp(G, m, ai, aj, *G.ij(*pose[:2]), force=True, grow=PI.halo(parts[ref]))

    def press_box(c):
        c = np.asarray(c, float)
        j0 = int(np.clip((SHEET[0] + c[:, 0].min() - x0) / gc, 0, Pm.shape[1] - 1))
        j1 = int(np.clip((SHEET[0] + c[:, 0].max() - x0) / gc, 0, Pm.shape[1] - 1)) + 1
        i0 = int(np.clip((SHEET[1] - c[:, 1].max() - y0) / gc, 0, Pm.shape[0] - 1))
        i1 = int(np.clip((SHEET[1] - c[:, 1].min() - y0) / gc, 0, Pm.shape[0] - 1)) + 1
        return float(Pm[i0:i1, j0:j1].max())

    P0 = pi.Placed(parts, pl)
    anchors = []
    for ref in pl:
        p = parts.get(ref)
        if p is None or ref in held or ref not in masks or len(p["pads"]) <= MAX_PADS:
            continue
        pv = press_box(P0.crtyd(ref))
        if pv > GAIN:
            anchors.append((pv, ref))
    anchors.sort(reverse=True)
    st = dict(anchors=len(anchors), strip_held=0, held_sat=0, nofit=0, rule=0, copper=0, wl=0, region=0, noroom=0)
    st_rules = {}
    st_block = {}
    pl2 = {k: list(v) for k, v in pl.items()}
    moved = set()
    out = []
    dirs = [(math.cos(a), math.sin(a)) for a in np.arange(8) * math.pi / 4]
    for pv, anc in anchors:
        if len(out) >= max_moves:
            break
        blk = {anc} | (sats.get(anc, set()) & set(pl))
        for g_ in groups:
            if anc in g_:
                blk |= g_ & set(pl)
        if blk & moved:
            continue
        if any(x in held or x not in masks for x in blk):
            st["held_sat"] += 1
            continue
        for x in blk:
            m, ai, aj = masks[x][:3]
            PI._unstamp(G, m, ai, aj, *G.ij(*pl2[x][:2]), grow=PI.halo(parts[x]))
        c = np.asarray(pi.Placed(parts, pl2).crtyd(anc), float)
        box = (c[:, 0].min(), c[:, 0].max(), c[:, 1].min(), c[:, 1].max())
        r0 = _ring(G, box)
        rs = list({id(r): r for x in blk for r in by_ref.get(x, [])}.values())
        s0 = _slacks(rs, pi.Placed(parts, pl2), notes_k)
        nets = {q["net"] for x in blk for q in parts[x]["pads"] if q.get("net") in scope}
        w0 = _hpwl(parts, pl2, nets, members)
        reg0 = {(x, n): bool(pi._inside(pg, np.asarray([pl2[x][:2]])).any()) for x in blk for n, pg in regions.items()}
        best = None
        for d in np.arange(B_STEP, B_RADIUS + 1e-9, B_STEP):
            for ux, uy in dirs:
                dx, dy = round(ux * d, 3), round(uy * d, 3)
                box1 = (box[0] + dx, box[1] + dx, box[2] + dy, box[3] + dy)
                r1 = _ring(G, box1)
                if r1 > r0 - B_GAIN or (best is not None and r1 >= best[0]):
                    continue
                trial = dict(pl2)
                for x in blk:
                    trial[x] = [round(pl2[x][0] + dx, 3), round(pl2[x][1] + dy, 3), pl2[x][2]]
                if not all(_fits(G, *masks[x], *G.ij(*trial[x][:2])) for x in blk):
                    st["nofit"] += 1
                    continue
                if any(bool(pi._inside(pg, np.asarray([trial[x][:2]])).any()) != reg0[(x, n)]
                       for x in blk for n, pg in regions.items()):
                    st["region"] += 1
                    continue
                P1 = pi.Placed(parts, trial)
                s1 = _slacks(rs, P1, notes_k)
                bad = False
                for r, a, b in zip(rs, s0, s1):
                    if pi.is_hard(r):
                        if b < min(a, 0.0) - 1e-6 or (r["kind"] in pi.GATE_KINDS and b < -0.05):
                            bad = r["kind"]
                            break
                    elif a >= 0.0 > b:
                        bad = r["kind"]
                        break
                if bad:
                    st["rule"] += 1
                    st_rules[bad] = st_rules.get(bad, 0) + 1
                    continue
                if any(v < -0.005 for v, _, _ in pi.pad_copper(P1, items, refs=blk)):
                    st["copper"] += 1
                    continue
                dw = _hpwl(parts, trial, nets, members) - w0
                if dw > B_WL_MAX:
                    st["wl"] += 1
                    continue
                best = (r1, dx, dy, dw, trial)
        # ⚠ A PACKED BOARD TAKES A PUSH, NOT A HOP (so_ovlo, 2026-11-22: 7 hot blocks, every rigid
        # shift within 3 mm met a neighbour). An engineer slides the block AND the row ahead of it
        # toward the empty board: every movable part in the block's lane, ahead of it, moves with
        # it, and the gap opens behind -- where the jam was. A held part in the lane stops it.
        if best is None and STRIP:
            cb = np.asarray(pi.Placed(parts, pl2).crtyd(anc), float)
            for ax, sgn in ((0, 1), (0, -1), (1, 1), (1, -1)):
                lo_, hi_ = (box[2], box[3]) if ax == 0 else (box[0], box[1])
                front = box[1] if (ax == 0 and sgn > 0) else box[0] if ax == 0 else box[3] if sgn > 0 else box[2]
                lane_d = []                   # (distance ahead, ref, held)
                for x, pose in pl2.items():
                    if x in blk or x not in masks:
                        continue
                    cx = np.asarray(pi.Placed(parts, pl2).crtyd(x), float)
                    a0, a1 = (cx[:, 1].min(), cx[:, 1].max()) if ax == 0 else (cx[:, 0].min(), cx[:, 0].max())
                    if a1 < lo_ - RING or a0 > hi_ + RING:
                        continue
                    proj = cx[:, ax].mean()
                    if (proj - front) * sgn < 0:
                        continue
                    if (proj - front) * sgn > STRIP_LEN:
                        continue
                    lane_d.append(((proj - front) * sgn, x, x in held))
                # the lane runs up to the nearest held part (a wall): what lies before it is pushed
                # into whatever slack is left in front of the wall
                wall = min((dd for dd, _x, h in lane_d if h), default=None)
                lane = {x for dd, x, h in lane_d if not h and (wall is None or dd < wall)}
                if wall is not None:
                    st_block.setdefault(anc, []).append("%s%s:%s@%.1f" % (
                        "+-"[sgn < 0], "xy"[ax], next(x for dd, x, h in lane_d if h and dd == wall), wall))
                mv_set = blk | lane
                for x in lane:
                    m, ai, aj = masks[x][:3]
                    PI._unstamp(G, m, ai, aj, *G.ij(*pl2[x][:2]), grow=PI.halo(parts[x]))
                rs2 = list({id(r): r for x in mv_set for r in by_ref.get(x, [])}.values())
                s02 = _slacks(rs2, pi.Placed(parts, pl2), notes_k)
                nets2 = {q["net"] for x in mv_set for q in parts[x]["pads"] if q.get("net") in scope}
                w02 = _hpwl(parts, pl2, nets2, members)
                reg02 = {(x, n): bool(pi._inside(pg, np.asarray([pl2[x][:2]])).any())
                         for x in mv_set for n, pg in regions.items()}
                for d in np.arange(B_STEP, B_RADIUS + 1e-9, B_STEP):
                    dx, dy = (sgn * d, 0.0) if ax == 0 else (0.0, sgn * d)
                    trial = dict(pl2)
                    for x in mv_set:
                        trial[x] = [round(pl2[x][0] + dx, 3), round(pl2[x][1] + dy, 3), pl2[x][2]]
                    if not all(_fits(G, *masks[x], *G.ij(*trial[x][:2])) for x in mv_set):
                        st["nofit"] += 1
                        break                  # further is no freer
                    if any(bool(pi._inside(pg, np.asarray([trial[x][:2]])).any()) != reg02[(x, n)]
                           for x in mv_set for n, pg in regions.items()):
                        st["region"] += 1
                        break
                    # the ring after: the lane stamped where it went, the block judged at its new box
                    for x in lane:
                        m, ai, aj = masks[x][:3]
                        PI._stamp(G, m, ai, aj, *G.ij(*trial[x][:2]), force=True, grow=PI.halo(parts[x]))
                    r1 = _ring(G, (box[0] + dx, box[1] + dx, box[2] + dy, box[3] + dy))
                    for x in lane:
                        m, ai, aj = masks[x][:3]
                        PI._unstamp(G, m, ai, aj, *G.ij(*trial[x][:2]), grow=PI.halo(parts[x]))
                    if r1 > r0 - B_GAIN or (best is not None and r1 >= best[0]):
                        continue
                    P1 = pi.Placed(parts, trial)
                    s1 = _slacks(rs2, P1, notes_k)
                    bad = False
                    for r, a, b in zip(rs2, s02, s1):
                        if pi.is_hard(r):
                            if b < min(a, 0.0) - 1e-6 or (r["kind"] in pi.GATE_KINDS and b < -0.05):
                                bad = r["kind"]
                                break
                        elif a >= 0.0 > b:
                            bad = r["kind"]
                            break
                    if bad:
                        st["rule"] += 1
                        st_rules[bad] = st_rules.get(bad, 0) + 1
                        continue
                    if any(v < -0.005 for v, _, _ in pi.pad_copper(P1, items, refs=mv_set)):
                        st["copper"] += 1
                        continue
                    dw = _hpwl(parts, trial, nets2, members) - w02
                    if dw > B_WL_MAX * (1 + len(lane) / 4.0):
                        st["wl"] += 1
                        continue
                    best = (r1, dx, dy, dw, trial, frozenset(lane))
                for x in lane:
                    m, ai, aj = masks[x][:3]
                    PI._stamp(G, m, ai, aj, *G.ij(*pl2[x][:2]), force=True, grow=PI.halo(parts[x]))
            if best is not None and len(best) > 5:
                for x in best[5]:
                    m, ai, aj = masks[x][:3]
                    PI._unstamp(G, m, ai, aj, *G.ij(*pl2[x][:2]), grow=PI.halo(parts[x]))
                blk = blk | set(best[5])
                best = best[:5]
        if best is None:
            st["noroom"] += 1
            for x in blk:
                m, ai, aj = masks[x][:3]
                PI._stamp(G, m, ai, aj, *G.ij(*pl2[x][:2]), force=True, grow=PI.halo(parts[x]))
            continue
        r1, dx, dy, dw, trial = best
        mv = []
        for x in sorted(blk):
            mv.append((x, list(pl2[x]), trial[x]))
            pl2[x] = trial[x]
            m, ai, aj = masks[x][:3]
            PI._stamp(G, m, ai, aj, *G.ij(*pl2[x][:2]), force=True, grow=PI.halo(parts[x]))
        moved |= blk
        out.append((anc, mv, round(r0, 3), round(r1, 3), round(dw, 2)))
    log("spread blocks: %d hot anchor(s), %d shifted; held satellite %d, lane held %d, no room %d (no fit %d, region %d, "
        "rule %d %s, copper %d, wirelength %d)" % (st["anchors"], len(out), st["held_sat"], st["strip_held"], st["noroom"], st["nofit"],
                                                   st["region"], st["rule"], st_rules, st["copper"], st["wl"]))
    if st_block:
        log("spread blocks: lanes stopped by held parts: %s" % "; ".join("%s %s" % (k, " ".join(v)) for k, v in st_block.items()))
    return out, sc
