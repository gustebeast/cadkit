"""widepath.py -- the widest-path core shared by rasterpath.py (the pre-order gate, on gerbers)
and close_last.py (CLOSE_POUR_GUARD=2, on the board being closed).

ONE implementation, so the gate and the guard cannot disagree about what "carries the current"
means (lead, 2026-11-20). Callers rasterise copper onto a grid of RES mm per layer and hand
this module boolean masks, the plated holes, and the two ENDS of each path, all in pixels.

THE MODEL
  width at a pixel  = 2 x distance to the nearest non-copper pixel (EDT) x RES. A drilled hole
                      stays copper in the plane (its barrel is copper all round it).
  ends              = every pad of the part on the net, not one pin's centre: the current
                      splits over a USB-C socket's four VBUS pins or a FET's four drain pins,
                      and a 0.3 mm pin is not the path's width. End pixels count as infinitely
                      wide, so the path is measured from the pad's EDGE.
  via fields        = plated holes joining the same two pieces of copper ADD: the pieces join
                      at t when the barrels between them sum to >= t (a hole of d carries
                      pi*d*25/35 mm, quality's derating). One 0.3 mm via is 0.67 mm; eight in
                      a field are 5.4.
  bottleneck        = the largest t at which the ends are joined (binary search, flood fill).
  neck length       = along the best path, the least total length of copper narrower than the
                      current needs (0-cost wide pixels, csgraph Dijkstra; a via field under
                      the need counts as a 1.6 mm neck -- its barrel is the board's thickness).

THE VERDICT (lead, 2026-11-20). IPC-2221 width is a heating proxy for a LONG track: a neck
shorter than about twice its own width inside a wide pour spreads its heat sideways and does
not run at the IPC temperature (R1 pi_cap's 1.0 mm neck in a 2.2 mm path). So:
  PASS  bottleneck >= need
  WARN  under need, but the narrow copper is no longer than NECK_RATIO x the bottleneck
  FAIL  under need and longer than that
If that rule proves wrong either way, the next model is path resistance (a Laplace solve for
drop and I^2R on a coarse local grid) -- held in reserve, not built.

CLI (KiCad's python has numpy and PIL but no scipy):
    py -3.12 widepath.py IN.npz OUT.json
IN.npz: res, layers, mask_<layer> (bool HxW), holes (N x 3: cx, cy, barrel_mm), specs (JSON:
[{name, need, a: {layer: [[x, y], ...polygon px...], ...}, b: {...}}, ...]).
OUT.json: {name: {width, neck, verdict}}.
"""
import json
import sys

import numpy as np

PLATING = 25.0 / 35.0          # quality's barrel derating: a hole of d carries pi*d*PLATING mm
NECK_RATIO = 2.0               # FAIL only a neck longer than this x its own width
VIA_LEN = 1.6                  # mm: a via field under the need is a neck this long
INF_W = 1e3


def widths(masks, res):
    """{layer: bool mask} -> {layer: float32 width map in mm}."""
    from scipy import ndimage   # lazily: KiCad's python imports this module and has no scipy
    return {k: (2.0 * ndimage.distance_transform_edt(m) * res).astype(np.float32)
            for k, m in masks.items()}


def end_masks(shape, end):
    """{layer: [polygon px]} -> {layer: bool mask} of the end's pads."""
    from PIL import Image, ImageDraw
    H, W = shape
    out = {}
    for k, polys in end.items():
        im = Image.new("1", (W, H), 0)
        d = ImageDraw.Draw(im)
        for p in polys:
            if len(p) >= 3:
                d.polygon([tuple(q) for q in p], fill=1)
            elif len(p) == 1:
                d.point(tuple(p[0]), fill=1)
        out[k] = np.array(im, dtype=bool)
    return out


class _UF:
    def __init__(self):
        self.up = {}

    def f(self, a):
        up = self.up
        up.setdefault(a, a)
        while up[a] != a:
            up[a] = up[up[a]]
            a = up[a]
        return a

    def u(self, a, b):
        self.up[self.f(a)] = self.f(b)


def _fields(lab, holes):
    """{(piece_a, piece_b): summed barrel} over the holes joining two pieces of copper."""
    sums = {}
    for (cx, cy, barrel) in holes:
        cx, cy = int(round(cx)), int(round(cy))
        on = []
        for k, L in lab.items():
            if 0 <= cy < L.shape[0] and 0 <= cx < L.shape[1] and L[cy, cx]:
                on.append((k, int(L[cy, cx])))
        for i in range(len(on)):
            for j in range(i + 1, len(on)):
                key = (on[i], on[j]) if on[i] < on[j] else (on[j], on[i])
                sums[key] = sums.get(key, 0.0) + barrel
    return sums


def joined(t, width, holes, A, B):
    """Are the ends A and B ({layer: bool mask}) linked through copper of width >= t?"""
    from scipy import ndimage
    lab = {k: ndimage.label(w >= t)[0] for k, w in width.items()}
    uf = _UF()
    for (a, b), s in _fields(lab, holes).items():
        if s >= t:
            uf.u(a, b)

    def seeds(E):
        out = set()
        for k, m in E.items():
            if k in lab:
                for v in np.unique(lab[k][m]):
                    if v:
                        out.add(uf.f((k, int(v))))
        return out
    return bool(seeds(A) & seeds(B))


def bottleneck(width, holes, A, B, res, hi=12.0):
    """The widest t (mm) at which A and B are joined, to within res/2; 0.0 if never."""
    if not joined(res, width, holes, A, B):
        return 0.0
    lo = res
    while hi - lo > res / 2:
        mid = (lo + hi) / 2
        if joined(mid, width, holes, A, B):
            lo = mid
        else:
            hi = mid
    return lo


def neck_length(width, holes, A, B, res, t, need):
    """Least total length (mm) of copper narrower than `need` on any path of width >= t."""
    from scipy import ndimage
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import dijkstra
    lab = {k: ndimage.label(w >= t)[0] for k, w in width.items()}
    # keep only the pieces reachable from A (crop the problem to them)
    uf = _UF()
    fields = _fields(lab, holes)
    for (a, b), s in fields.items():
        if s >= t:
            uf.u(a, b)
    roots = set()
    for k, m in A.items():
        if k in lab:
            roots |= {uf.f((k, int(v))) for v in np.unique(lab[k][m]) if v}
    keep = {k: np.isin(lab[k], [v for v in range(1, int(lab[k].max()) + 1)
                                if uf.f((k, v)) in roots]) for k in lab}
    base, idx, cost = 0, {}, {}
    for k, m in keep.items():
        n = int(m.sum())
        ix = np.full(m.shape, -1, dtype=np.int64)
        ix[m] = np.arange(base, base + n)
        idx[k] = ix
        cost[k] = np.where(width[k] < need, res, 1e-6 * res)
        base += n
    if base == 0:
        return float("inf")
    rows, cols, ws = [], [], []
    for k, ix in idx.items():
        c = cost[k]
        for sl_a, sl_b in (((slice(None), slice(None, -1)), (slice(None), slice(1, None))),
                           ((slice(None, -1), slice(None)), (slice(1, None), slice(None)))):
            a, b = ix[sl_a], ix[sl_b]
            ok = (a >= 0) & (b >= 0)
            ca, cb = c[sl_a][ok], c[sl_b][ok]
            a, b = a[ok], b[ok]
            rows += [a, b]
            cols += [b, a]
            ws += [cb, ca]
    for (pa, pb), s in fields.items():
        if s < t or uf.f(pa) not in roots:
            continue
        # every hole of the field joins its two pieces; one edge per hole is enough
        for (cx, cy, _b) in holes:
            cx, cy = int(round(cx)), int(round(cy))
            ia = idx[pa[0]][cy, cx] if lab[pa[0]][cy, cx] == pa[1] else -1
            ib = idx[pb[0]][cy, cx] if lab[pb[0]][cy, cx] == pb[1] else -1
            if ia >= 0 and ib >= 0:
                w = VIA_LEN if s < need else 1e-6
                rows += [np.array([ia, ib])]
                cols += [np.array([ib, ia])]
                ws += [np.array([w, w])]
    src = np.concatenate([idx[k][m & (idx[k] >= 0)] for k, m in A.items() if k in idx] or [np.zeros(0, np.int64)])
    dst = np.concatenate([idx[k][m & (idx[k] >= 0)] for k, m in B.items() if k in idx] or [np.zeros(0, np.int64)])
    if not len(src) or not len(dst):
        return float("inf")
    # one super-source joined to every A pixel at (almost) zero cost
    S = base
    rows.append(np.full(len(src), S, dtype=np.int64))
    cols.append(src.astype(np.int64))
    ws.append(np.full(len(src), 1e-9))
    g = coo_matrix((np.concatenate(ws), (np.concatenate(rows), np.concatenate(cols))),
                   shape=(base + 1, base + 1)).tocsr()
    d = dijkstra(g, indices=S)
    return float(np.min(d[dst]))


def judge(width, holes, A, B, res, need):
    """{width, neck, verdict} for one path. A, B: {layer: bool mask} of the end pads."""
    saved = {}
    for E in (A, B):
        for k, m in E.items():
            if k in width:
                saved.setdefault(k, width[k].copy())
                width[k][m] = INF_W
    try:
        w = bottleneck(width, holes, A, B, res)
        if w <= 0.0:
            return dict(width=0.0, neck=float("inf"), verdict="FAIL")
        if w >= need:
            return dict(width=w, neck=0.0, verdict="PASS")
        n = neck_length(width, holes, A, B, res, w, need)
        return dict(width=w, neck=n, verdict="FAIL" if n > NECK_RATIO * w else "WARN")
    finally:
        for k, a in saved.items():
            width[k] = a


def _cli(inp, outp):
    z = np.load(inp, allow_pickle=False)
    res = float(z["res"])
    names = [str(s) for s in z["layers"]]
    width = widths({k: z["mask_" + k] for k in names}, res)
    if "scale" in z.files:                 # inner copper as outer-equivalent width
        for k, f in json.loads(str(z["scale"])).items():
            if k in width and f != 1.0:
                width[k] *= f
    holes = [tuple(h) for h in z["holes"].tolist()]
    shape = width[names[0]].shape
    out = {}
    for sp in json.loads(str(z["specs"])):
        A, B = end_masks(shape, sp["a"]), end_masks(shape, sp["b"])
        out[sp["name"]] = judge(width, holes, A, B, res, float(sp["need"]))
    json.dump(out, open(outp, "w"))


if __name__ == "__main__":
    _cli(sys.argv[1], sys.argv[2])
