"""score.py: a placed board's routability, measured by routing it (router alone, no finish).

    python3.12 -m router.score <stem> [<stem> ...] [--jobs N] [--budget S]

One JSON line per board, keys in order of how much they matter:
  open        connections the router could not make (failed nets + open plane joins)
  pairs       faults of the two-net match groups the router routes (pair_faults)
  islands     pour pieces left unjoined
  uncoupled   always 0: the router lays no pair coupled (the key stays for the placement
              tools that sort on it)
  contention  the negotiation's history cost summed over the board (where nets fought)
  hot         the three most contested 2 mm squares and the parts beside them
  length_mm   routed track length, vias  routed via count, sec  wall time
  failed      the nets behind `open`, faulted  the pairs behind `pairs` (what a placement fix aims at)
  pairs_plain the declared pairs this route routed as plain partnered nets (verify.py judges
              their skew and coupling)
`key` is the tuple to sort placements by: smaller is better.

    --save auto            keep each board's route as <stem>.route.pkl (a parent)
    --intent <rules.json>  also check the placement's FLOORPLAN rules (apart, thermal,
                           in_region -- place_intent.auto_floorplan's noise rules among them):
                           `floor` = how many are broken, `floor_breaches` the worst ten,
                           and a FLOOR line on stderr. The router cannot see noise: a board
                           with the buck beside the PHY routes fine (optical, 2026-11-11), so
                           the breach is printed beside the route, never folded into `key`.
    --parts <parts.json>   place_geom's geometry for --intent (default <stem>.parts.json)
    --parent <route.pkl>   route each board as a CHANGE of that parent (rescore.py): nets
                           whose pads did not move and whose copper is still legal are kept;
                           `delta` says how many. contention is not comparable to a full route.

⚠ WHY THE ROUTE AND NOT A CHEAPER PROXY (ROUTER.md, "Pad-scale escape and RUDY", 2026-11-09).
Every cheap score tried failed to rank placements: per-part escape max-flow (every part
had 3-20x the lanes it needs; 0.24 correlation with its contention), RUDY over pad-scale
supply (Spearman 0.18-0.52, none of the router's top 10 blocks in its top 20), global
plan overflow (0.13-0.46), MST crossings and wirelength (flat across nudges). k-round
router proxies separate broken from fine but do not rank boards that close. With the
router at 15-75 s a board, the route itself is affordable -- and is the only measure
that agreed with the full chain. Several placements score at once, a process each
(negotiation does not parallelise inside one board: optical's 64 nets fall in 45 levels).
"""
from __future__ import annotations

try:
    import _nowindow  # noqa: F401  (no console windows on Windows: _nowindow.py)
except ImportError:
    pass
import json
import math
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def score(stem, budget_s=900.0, parent=None, save=None):
    sys.path.insert(0, HERE)
    import numpy as np
    from router.model import Model
    from router.negotiate import Router
    from router import congestion
    t0 = time.time()
    m = Model(stem)
    r = Router(m)
    # ⚠ THE ROUTER'S LOG WAS THROWN AWAY HERE (brain_board mV22/23, 2026-11-17): GND, 327
    # pieces, came back with no paths on three routes in a row, and nothing in any log said
    # why -- score() is the flow's main route and printed only its JSON. With
    # PCBFLOW_ROUTE_LOG=1 the log goes to <stem>.route.log (stdout stays the JSON).
    _lf = (open(stem + ".route.log", "w", encoding="utf-8")
           if os.environ.get("PCBFLOW_ROUTE_LOG", "0") == "1" else None)
    def _rlog(s):
        if _lf is not None:
            _lf.write("[%6.0f] %s\n" % (time.time() - t0, s))
            _lf.flush()
    r.log = _rlog
    nets = r.build_nets(pours=m.fills)
    delta = None
    if parent:
        # PLACEMENT.md (c): only what the placement change touched is routed
        import pickle
        from router import rescore
        with open(parent, "rb") as fh:
            failed, delta = rescore.delta_run(r, pickle.load(fh), budget_s=budget_s)
    else:
        failed = r.run(budget_s=budget_s)
        from router import rescore
        if rescore.CLOSE and rescore.n_open(nets):
            # the close pass (rescore.close_pass): the leftovers re-routed from this route
            import gc
            snap = rescore.snapshot(r)
            del r, m, nets, failed
            gc.collect()
            m, r, nets, info = rescore.close_pass(stem, snap, quiet=True,
                                                  log=_rlog if _lf is not None else None)
            failed = [n for n in nets if n.failed]
            delta = dict(close_pass=info)
    if save:
        from router import rescore
        rescore.save(r, save)
    pairs = sum(len(r.pair_faults(n) or ()) for n in nets
                if n.mate is not None and n.partner is None)
    isl = 0
    for n in nets:
        if n.plane and not n.failed:
            got = r._islands(n)
            if got is not None:
                isl += sum(1 for q in got[0] if q - 1 < len(n.paths) and n.paths[q - 1].size)
    part = sum(getattr(n, "n_open", 0) or 0 for n in nets if not n.failed)
    # length and vias straight off the cell paths: a step within a layer is one pitch
    # (or a diagonal), a step between layers at the same cell is a via
    hw = r.H * r.W
    length, vias = 0.0, 0
    for n in nets:
        for p in n.paths or ():
            if p is None or len(p) < 2:
                continue
            p = np.asarray(p, np.int64)
            k, rc = p // hw, p % hw
            i, j = rc // r.W, rc % r.W
            same = k[1:] == k[:-1]
            vias += int((~same).sum())
            d = np.hypot(np.diff(i), np.diff(j))[same]
            length += float(d.sum()) * m.pitch
    hot = [{"x": round(x, 1), "y": round(y, 1), "near": refs[:3]}
           for _s, x, y, _l, refs in congestion.hotspots(r, top=3)]
    # ⚠ "open" COUNTS A FAILED NET AS ONE, WHATEVER ITS SIZE (brain_board mV38a, 2026-11-18):
    # +3V3D ripped whole (94 joins short) scored 1, the same net kept less 3 joins scored 3,
    # so the A/B of a fix that keeps it read 37 -> 54 open where the connections short went
    # 180 -> 84. joins_open counts what DRC will: a failed net its pieces less one.
    joins = sum(max(1, len(n.pieces) - 1) for n in failed if hasattr(n, "pieces")) + part
    out = dict(open=len(failed) + part, joins_open=joins, pairs=pairs, islands=isl, uncoupled=0.0,
               contention=round(float(r.hist.sum()), 1), length_mm=round(length, 1),
               vias=vias, hot=hot, sec=round(time.time() - t0, 1),
               failed=sorted({getattr(n, "name", str(n)) for n in failed}
                             | {n.name for n in nets if not n.failed and (getattr(n, "n_open", 0) or 0)}),
               faulted=sorted(n.name for n in nets if n.mate is not None and n.partner is None
                              and (r.pair_faults(n) or ())),
               pairs_plain=list(r.pairs_plain))
    if delta:
        out["delta"] = delta
    out["key"] = [out["open"], out["pairs"], out["islands"], out["uncoupled"],
                  out["contention"], out["vias"], out["length_mm"]]
    return out


def _one_proc(stem, budget_s, parent=None, save=None):
    """Score in its own process: numba state, and a crash, stay per board."""
    p = subprocess.run([sys.executable, os.path.abspath(__file__), "--one", stem,
                        "--budget", str(budget_s)] + (["--parent", parent] if parent else [])
                       + (["--save", save] if save else []), capture_output=True, text=True,
                       env=dict(os.environ, PYTHONIOENCODING="utf-8"), cwd=HERE)
    line = (p.stdout.strip().splitlines() or ["null"])[-1]
    try:
        res = json.loads(line)
    except ValueError:
        res = {"error": (p.stderr or p.stdout)[-400:]}
    return dict(res or {"error": "no output"}, stem=stem)


def _floor(r, stem, intent, parts_path):
    """r with the floorplan rules' breaches beside the route (see --intent)."""
    if not intent:
        return r
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    import place_intent as pi
    rules = json.load(open(intent, encoding="utf-8"))
    br = sorted(pi.floor_breaches(stem, rules, parts_path=parts_path))
    out = {}
    for k, v in r.items():
        out[k] = v
        if k == "islands":
            out["floor"] = len(br)
    out.setdefault("floor", len(br))
    out["floor_breaches"] = [[round(s, 2), subj, det] for s, subj, det, _ in br[:10]]
    if br:
        print("FLOOR %s: %d floorplan rule(s) broken, worst %s %s (%s)"
              % (os.path.basename(stem), len(br), br[0][1], br[0][2], br[0][3][:60]), file=sys.stderr)
    return out


def main(argv):
    jobs, budget, stems, one = max(1, (os.cpu_count() or 4) // 4), 900.0, [], False
    parent = save = intent = parts_path = None
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--jobs":
            jobs = int(argv[i + 1]); i += 2; continue
        if a == "--budget":
            budget = float(argv[i + 1]); i += 2; continue
        if a == "--parent":
            parent = os.path.abspath(argv[i + 1]); i += 2; continue
        if a == "--save":
            save = argv[i + 1]; i += 2; continue
        if a == "--intent":
            intent = os.path.abspath(argv[i + 1]); i += 2; continue
        if a == "--parts":
            parts_path = os.path.abspath(argv[i + 1]); i += 2; continue
        if a == "--one":
            one = True; i += 1; continue
        stems.append(os.path.abspath(a[:-len(".kicad_pcb")] if a.endswith(".kicad_pcb") else a))
        i += 1
    if not stems:
        raise SystemExit(__doc__)
    if one:
        print(json.dumps(_floor(score(stems[0], budget, parent, save), stems[0], intent, parts_path)))
        return 0
    with ThreadPoolExecutor(jobs) as ex:
        # --save names a file per board: <stem>.route.pkl when given as "auto"
        res = list(ex.map(lambda s: _one_proc(s, budget, parent,
                                              (s + ".route.pkl") if save == "auto" else save), stems))
    res = [_floor(r, s, intent, parts_path) for r, s in zip(res, stems)]
    for r in sorted(res, key=lambda r: r.get("key") or [math.inf]):
        print(json.dumps(r))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
