"""place_cells.py: turn each free-anchor cell to the rotation the ROUTER likes (PLACEMENT.md).

    python3.12 place_cells.py <dir> <intent.json> [--parts <parts.json>] [--jobs 4]

<dir> holds one board (<stem>.net, <stem>.board.json with the placements to start from --
place_init's output); <stem>.parts.json is the parts geometry unless --parts says where.

For every `group` rule whose anchor is NOT fixed (a cell place_init placed whole), in
intent order:

  1. the parent -- the board as it stands -- is laid out and routed in full (score.py
     --save auto --intent), unless <dir>/cells/parent already holds that route;
  2. the cell's three other quarter turns: the whole cell turned about its anchor and
     dropped as one composite at the free spot nearest the anchor (place_init's
     legaliser, halos, the anchor's region); a turn with no room is skipped;
  3. each candidate is laid out (layout.py) and re-scored as a change of the parent
     (router/rescore.py, --parent), `jobs` at a time, floor breaches reported (--intent);
  4. the best TWO by place_refine's key (CONFIRM_TOP) that beat the parent's are each routed
     IN FULL, and the better full route is kept if it beats the parent too -- the confirm
     rule place_refine earned (a re-score is one sample of "what this change does"; optical's
     U7_90 re-scored 2.34 and full-routed 5.52, U7_0 6.49 and 3.11). It is the next cell's
     parent.

A FORBID ZONE IS HARD (lead ruling, 2026-11-11). A turn that breaks more `forbid` zones
than its parent gets ONE repair: the unit breaking it -- a free-anchor cell or a free part,
never the cell being turned -- is re-dropped at its turn, at the free spot nearest where it
is, clear of every zone it breaks; laid out and re-scored like any candidate. A turn the
repair cannot clear is not eligible, said loudly (FORBID: ...). --soft-forbid keeps the
best route and only reports the breach, for an author who wants that trade. (Optical's
PHY: the only turn that routed 0 open put the buck's switch node 9.2 mm from the PHY
crystal, zone 10.)

A POWER POUR IS HARD TOO (lead 2026-11-28). Each eligible turn's laid-out (unrouted) board is
put through the power gate (power_gate.run under KiCad's python, report .power_gate.cells.txt):
a turn that FAILs a power path its parent does not is not eligible (POUR: ...). The route never
measures a declared pour's width; brain_board's R70 Kelvin cell turned to 270 on route score and
PA_VCC fell to 0.21 mm of 1.00 after the route.

Bounded: at most 3 candidates + 3 repairs + 1 confirm per cell. Writes <dir>/cells/<anchor>_<rot>/,
<dir>/cells/cells.json (every candidate's score) and <dir>/<stem>.cells.json (the
placements kept).

⚠ WHY (optical, 2026-11-11): the PHY cell, placed whole, landed at 270 from place_init's
turn stage -- the turn that let layout lay the USB pair coupled (0.0 mm) but walled in the
ULPI fan (ULPI_D5/D6 open). A cell's turn decides how its whole pin field meets the board;
no pad-pull heuristic weighs a pre-laid pair against a 12-line bus. The route does, and
four turns of one cell is a measurement, not a sweep.
"""
from __future__ import annotations

import _nowindow  # noqa: F401  (no console windows on Windows: _nowindow.py)
import argparse
import json
import os
import copy
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import place_init as pin  # noqa: E402
import place_intent as pi  # noqa: E402
from place_refine import KICAD_PY, _better, _key, _layout, _stem  # noqa: E402
import subprocess  # noqa: E402


def _score(stem, intent, parts_path, parent=None, save=False, budget=900):
    cmd = [sys.executable, "-m", "router.score", stem, "--jobs", "1", "--budget", str(budget),
           "--intent", intent, "--parts", parts_path]
    if parent:
        cmd += ["--parent", parent]
    if save:
        cmd += ["--save", "auto"]
    p = subprocess.run(cmd, capture_output=True, text=True, cwd=HERE, env=dict(os.environ, PYTHONIOENCODING="utf-8"))
    for line in reversed(p.stdout.strip().splitlines()):
        try:
            return json.loads(line)
        except ValueError:
            continue
    return {"error": (p.stderr or p.stdout)[-600:]}


# PCBFLOW_CELLS_BY_PLAN (opt-in, bronner 2026-11-23, lead-approved): a cell's turns ranked by the
# GLOBAL PLAN (router.globalroute: seconds a board), not by 900 s routes.
# ⚠ WHY: one 900 s route is a noise-level judge -- tpC_s1 / tpC_s2 routed the SAME parent to 82 v
# 59 open and kept U205 at 90 v 270 -- and a cell with one legal turn cost three of them (7486-8712
# s of a 12600 s run). The plan is the placement protocol's screen (placement-ab-protocol).
#   =1        keep the plan's leader when it beats the parent's plan by PLAN_MARGIN; no route at all
#   =confirm  the parent and the plan's leader only are full-routed; the route decides, as before
BY_PLAN = os.environ.get("PCBFLOW_CELLS_BY_PLAN", "")
PLAN_MARGIN = 0.05           # overflow fraction a turn must win by (and at least 0.5 track)
# The PLAIN plan ranks the turns. A width-weighted plan (globalroute width_weight) was tried and
# dropped (calibration 2026-11-23, 183 finished brain_board trials: it picked the better-routing
# placement in 4/16 clear pairs where the plain plan picked 12/16) -- it is a diagnostic
# (router/bottleneck.py), not a score. Kept out of these plans explicitly.


def _plan(stem):
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    env.pop("GLOBALROUTE_WIDTH_WEIGHT", None)
    p = subprocess.run([sys.executable, "-m", "router.globalroute", stem], capture_output=True, text=True,
                       cwd=HERE, env=env)
    for line in reversed((p.stdout or "").strip().splitlines()):
        try:
            return json.loads(line)
        except ValueError:
            continue
    return {"error": "globalroute: " + ((p.stderr or p.stdout) or "")[-400:]}


def _pkey(s):
    return (s["overflow"], s["squares_over"], s["length_mm"], s["vias"])


def _plan_better(a, b):
    return a["overflow"] <= b["overflow"] - max(0.5, PLAN_MARGIN * b["overflow"])


def _write(d, src, stem, pl, parts, rules):
    """A board directory d holding src's netlist and notes with placements pl -- and the pours
    re-drawn at pl's pins (place_flow._pours, as the flow draws them after place_cells).
    ⚠ A TURN JUDGED ON ITS PARENT'S POURS IS NOT JUDGED (brain_board fold21_s2, 2026-11-29): src
    carries the parent's pour polygons, so R70_180 was scored and pour-gated with PA_VBUS and
    PA_VCC still drawn for R70 at 0 -- clean -- was kept, and layout then refused the flow's
    own board (PA_VBUS FL1.4-R70.1 cut by PA_VCC, PA_VCC Q4.5-R70.2 cut by R70.1) after 3 h."""
    os.makedirs(d, exist_ok=True)
    base = os.path.basename(stem)
    shutil.copy(stem + ".net", os.path.join(d, base + ".net"))
    notes = copy.deepcopy(dict(src, placements=pl))
    if any(r["kind"] == "pour" for r in rules):
        import place_flow
        # the parent's band escape stubs are drawn at the parent's pins: dropped, re-drawn here
        esc = [e_["pts"] for e_ in notes.pop("band_escapes", ())]
        notes["tracks"] = [t_ for t_ in notes.get("tracks", ()) if t_[3] not in esc]
        place_flow._pours(notes, parts, pl, rules, list(notes.get("zones", []) or []))
    json.dump(notes, open(os.path.join(d, base + ".board.json"), "w"), indent=0)
    return os.path.join(d, base)


def _turned(parts, notes, rules, pl, anchor, members, turn, zone=(), at=None):
    """pl with the cell turned by `turn` about its anchor and dropped whole at the free spot
    nearest the anchor; None if it has no room. zone: [(refs, mm)] -- the cell's courtyards
    must stay mm clear of those parts' (a forbid zone being repaired)."""
    ax, ay, ar = pl[anchor]
    cell = [anchor] + list(members)
    comp = pin._composite(parts, anchor, members)
    P2 = {r: p for r, p in parts.items() if r not in members}
    P2[anchor] = comp
    poly = np.asarray(notes.get("outline_poly") or pi._rect(notes["outline_mm"]), float)
    G = pin.Grid(poly, [dict(c) for c in notes.get("cutouts", ())] +
                 [{"xy": r["xy"], "d": r["d"], "keepout": r.get("keepout", 0.0)} for r in rules if r["kind"] == "hole"],
                 [r["poly"] for r in rules if r["kind"] == "keepout"])
    for o, v in pl.items():
        if o in cell or o not in parts:
            continue
        m, ai, aj = pin.mask(parts[o], v[2])
        pin._stamp(G, m, ai, aj, *G.ij(*v[:2]), grow=pin.halo(parts[o]))
    forbid = None
    regions = {r["name"]: np.asarray(r["poly"], float) for r in rules if r["kind"] == "region"}
    for r in rules:
        if r["kind"] == "in_region" and set(pi._refs(r["refs"], parts)) & set(cell):
            out = ~pi._inside(regions[r["region"]], np.stack([G.X.ravel(), G.Y.ravel()], axis=1)).reshape(G.H, G.W)
            forbid = out if forbid is None else (forbid | out)
    from scipy.ndimage import distance_transform_edt
    for refs, mm in zone:
        occ = np.zeros((G.H, G.W), np.int16)
        for o in refs:
            if o in pl and o in parts and o not in cell:
                m, ai, aj = pin.mask(parts[o], pl[o][2])
                pin._put(occ, m, ai, aj, *G.ij(*pl[o][:2]))
        if occ.any():
            f = distance_transform_edt(occ == 0) * G.g < mm
            forbid = f if forbid is None else (forbid | f)
    out = {k: list(v) for k, v in pl.items() if k not in members}
    del out[anchor]
    if not pin._drop(G, P2, anchor, np.array([ax, ay]) if at is None else np.asarray(at, float),
                     [(ar + turn) % 360.0], out, forbid):
        return None
    nx, ny, nr = out[anchor]
    for m, (dx, dy, dr) in members.items():
        o = pi._rot([[dx, dy]], nr)[0]
        out[m] = [round(nx + float(o[0]), 4), round(ny + float(o[1]), 4), (nr + dr) % 360.0]
    return out


def _forbid_breaks(stem, rules, pl, parts_path):
    """How many `forbid` apart/thermal breaches pl has (the zones place_init keeps)."""
    fz = [r for r in rules if r["kind"] in ("apart", "thermal") and r.get("forbid", True)]
    return len(pi.floor_breaches(stem, fz + [r for r in rules if r["kind"] in ("fixed", "pin", "panel", "group")],
                                 placements=pl, parts_path=parts_path))


def _forbid_list(stem, rules, pl, parts_path):
    """[(subject, offender, rule)] for each broken `forbid` zone in pl."""
    fz = [r for r in rules if r["kind"] in ("apart", "thermal") and r.get("forbid", True)]
    fx = [r for r in rules if r["kind"] in ("fixed", "pin", "panel", "group")]
    out = []
    for r in fz:
        for sl, subj, det, _ in pi.floor_breaches(stem, [r] + fx, placements=pl, parts_path=parts_path):
            oth = det.split(" from ")[-1].split(",")[0].strip() if " from " in det else None
            out.append((subj, oth, r))
    return out


POUR_REPORT = ".power_gate.cells.txt"


def _pour_fails(stem):
    """{path name: (width, need)} for every power path the gate FAILs on <stem>.kicad_pcb as laid
    out (unrouted: declared pours and frozen copper only; a path with no copper yet is OPEN, not a
    FAIL), or None when the gate could not run. power_gate needs pcbnew, so it runs under KiCad's
    python; its verdict JSON is stamped with the board's hash and reused when the board is the same."""
    import power_gate
    jp = power_gate.json_path(stem, POUR_REPORT)

    def verdict():
        try:
            with open(jp, encoding="utf-8") as fh:
                d = json.load(fh)
        except (OSError, ValueError):
            return None
        return d if d.get("board_sha1") == power_gate.board_hash(stem) else None

    d = verdict()
    if d is None:
        subprocess.run([KICAD_PY, "-c",
                        "import sys, os; sys.path.insert(0, %r)\n"
                        "try:\n    import wx; wx.DisableAsserts()\nexcept ImportError:\n    pass\n"
                        "import power_gate; power_gate.run(%r, %r, quiet=True); sys.stdout.flush(); os._exit(0)"
                        % (HERE, stem, POUR_REPORT)], capture_output=True, text=True)
        d = verdict()               # (a gate that could not run leaves the old board's file there)
        if d is None:
            return None
    return {p["name"]: (p.get("width"), p.get("need")) for p in d.get("paths", []) if p.get("verdict") == "FAIL"}


def _pour_eligible(a, good, pf0, fails_of, rec, log):
    """The turns of cell `a` (good: [(tag, placements, score)]) whose laid-out board FAILs no
    power path that the parent's (pf0, from _pour_fails) does not. fails_of(tag) -> that turn's
    _pour_fails. A turn the gate cannot judge is not eligible; with no parent verdict the turns
    are kept and that is said loudly."""
    if pf0 is None:
        log("place_cells: ⚠ POUR GATE DID NOT RUN on the parent -- %s's turns not judged on their pours" % a)
        return good
    kept = []
    for tag, q, s in good:
        pf = fails_of(tag)
        if pf is None:
            log("place_cells: ⚠ POUR GATE DID NOT RUN on %s -- not eligible" % tag)
            rec.append({"cell": a, "cand": tag, "ineligible": "pour gate did not run"})
            continue
        new_ = sorted(set(pf) - set(pf0))
        s["pour_fails"] = new_
        if new_:
            log("place_cells: POUR: %s FAILs %s (parent does not) -- not eligible"
                % (tag, "; ".join("%s %.2f of %.2f mm" % (n, pf[n][0] or 0.0, pf[n][1] or 0.0) for n in new_)))
            rec.append({"cell": a, "cand": tag, "ineligible": "pour", "fails": new_})
            continue
        kept.append((tag, q, s))
    return kept


def _repair(stem, parts, notes, rules, pl, turning, cellmap, fixed, parts_path):
    """One forbid repair for a candidate: the first movable unit on a broken zone that is not
    the cell being turned -- a free-anchor cell or a free part -- re-dropped (same turn)
    at the free spot nearest where it is, clear of every zone it breaks. Returns
    (placements, unit) or (None, why)."""
    br = _forbid_list(stem, rules, pl, parts_path)
    owner = {m: a for a, ms in cellmap.items() for m in ms}
    for subj, oth, r in br:
        for x in (subj, oth):
            if x is None:
                continue
            unit = owner.get(x, x)
            if unit == turning or unit in fixed:
                continue
            members = cellmap.get(unit, {})
            mine = {unit} | set(members)
            # every zone the unit is in, not only the broken ones: the move that fixed the
            # buck's crystal zone first broke its 45 mm photodiode one (optical U7_90). Soft
            # apart rules are tried as zones too, and dropped only if there is no room with
            # them: with forbid zones alone the buck was re-dropped beside the USB socket.
            def zones(soft_too):
                z = []
                for r_ in rules:
                    if r_["kind"] not in ("apart", "thermal") or not (r_.get("forbid", True) or soft_too):
                        continue
                    a_ = set(pi._refs(r_.get("a") or [r_["ref"]], parts))
                    b_ = set(pi._refs(r_.get("b") or r_["others"], parts))
                    if (a_ | b_) & mine:
                        other = (b_ if a_ & mine else a_) - mine
                        z.append((sorted(other), float(r_.get("min_mm", r_.get("apart_mm", 0.0)))))
                return z
            # aimed where the unit WANTS to be -- its own `near` targets -- not where it was
            tg = []
            for r_ in rules:
                if r_["kind"] == "near" and r_.get("ref") in mine and r_["target"].split(".")[0] in pl:
                    tg.append(pl[r_["target"].split(".")[0]][:2])
            at = np.mean(tg, axis=0) if tg else None
            q = (_turned(parts, notes, rules, pl, unit, members, 0.0, zones(True), at=at)
                 or _turned(parts, notes, rules, pl, unit, members, 0.0, zones(False), at=at))
            if q is None:
                return None, "%s has no room clear of its zone" % unit
            return q, unit
    return None, "no movable unit on the broken zone (both sides fixed, or only the turned cell)"


def cells(d, intent, parts_path=None, jobs=4, soft=False, log=print):
    stem = _stem(d)
    src = json.load(open(stem + ".board.json", encoding="utf-8"))
    parts_path = parts_path or stem + ".parts.json"
    parts = json.load(open(parts_path, encoding="utf-8"))["parts"]
    rules = json.load(open(intent, encoding="utf-8"))
    fixed = pi.fixed_refs(rules)
    todo = [r for r in rules if r["kind"] == "group" and r["anchor"] not in fixed]
    pl = {k: list(v) for k, v in src["placements"].items()}
    work = os.path.join(d, "cells")
    os.makedirs(work, exist_ok=True)
    rec = []
    if not todo:
        log("place_cells: no free-anchor cell in the intent -- nothing to turn")
        json.dump(pl, open(stem + ".cells.json", "w"), indent=0)      # unchanged, for a pipeline
        return pl, rec
    # 1. the parent, routed in full
    pstem = _write(os.path.join(work, "parent"), src, stem, pl, parts, rules)
    if not (os.path.exists(pstem + ".route.pkl") and os.path.exists(pstem + ".score.json")):
        ok, msg = _layout(pstem)
        if not ok:
            raise SystemExit("place_cells: the starting board does not lay out:\n" + msg)
        s = ({"by_plan": True} if BY_PLAN == "1" else _score(pstem, intent, parts_path, save=True))
        json.dump(s, open(pstem + ".score.json", "w"))
    parent = json.load(open(pstem + ".score.json"))
    pplan = None
    if BY_PLAN:
        if not os.path.exists(pstem + ".kicad_pcb"):
            ok, msg = _layout(pstem)
            if not ok:
                raise SystemExit("place_cells: the starting board does not lay out:\n" + msg)
        pplan = _plan(pstem)
        if "error" in pplan:
            raise SystemExit("place_cells: the parent's global plan failed: " + pplan["error"])
        log("place_cells: BY PLAN (%s): parent plan %s" % (BY_PLAN, {k: pplan.get(k) for k in
                                                                      ("overflow", "squares_over", "length_mm", "vias")}))
        if BY_PLAN == "1":
            parent = {"by_plan": True, "plan": {k: pplan.get(k) for k in ("overflow", "squares_over", "length_mm", "vias")}}
    if "error" in parent:
        raise SystemExit("place_cells: the parent did not route: " + parent["error"])
    if BY_PLAN != "1":
        log("place_cells: parent %s" % {k: parent.get(k) for k in ("open", "pairs", "uncoupled", "vias", "length_mm", "floor")})
    for g in todo:
        a, members = g["anchor"], g["members"]
        cands = []
        for turn in (90.0, 180.0, 270.0):
            q = _turned(parts, src, rules, pl, a, members, turn)
            tag = "%s_%d" % (a, int((pl[a][2] + turn) % 360))
            if q is None:
                log("place_cells: %s no room" % tag)
                rec.append({"cell": a, "cand": tag, "skipped": "no room"})
                continue
            cands.append((tag, q))

        def run(c):
            tag, q = c
            cs = _write(os.path.join(work, tag), src, stem, q, parts, rules)
            ok, msg = _layout(cs)
            if not ok:
                return tag, q, {"error": "layout: " + msg[-300:]}
            if BY_PLAN:
                return tag, q, _plan(cs)
            return tag, q, _score(cs, intent, parts_path, parent=pstem + ".route.pkl")

        with ThreadPoolExecutor(jobs) as ex:
            res = list(ex.map(run, cands))
        for tag, q, s in res:
            rec.append({"cell": a, "cand": tag, "score": s})
            log("place_cells:   %-10s %s" % (tag, s.get("error") or {k: s.get(k) for k in
                                                                    ("open", "pairs", "uncoupled", "vias", "length_mm",
                                                                     "floor", "failed", "overflow",
                                                                     "squares_over") if k in s}))
        good = [(tag, q, s) for tag, q, s in res if "error" not in s]
        # A FORBID ZONE IS HARD (lead ruling 2026-11-11): a turn that breaks more zones than
        # its parent gets ONE repair -- the unit breaking it (not this cell) re-dropped clear
        # of the zone, re-scored -- and is otherwise not eligible. --soft-forbid: reported only.
        fb0 = _forbid_breaks(stem, rules, pl, parts_path)
        cellmap = {r["anchor"]: r["members"] for r in todo}
        fixed_units = fixed | {m for r in rules if r["kind"] == "group" and r["anchor"] in fixed for m in r["members"]}
        keep, rep_ = [], []
        for tag, q, s in good:
            s["forbid"] = _forbid_breaks(stem, rules, q, parts_path)
            if s["forbid"] <= fb0 or soft:
                keep.append((tag, q, s))
                continue
            q2, unit = _repair(stem, parts, src, rules, q, a, cellmap, fixed_units, parts_path)
            if q2 is None or _forbid_breaks(stem, rules, q2, parts_path) > fb0:
                log("place_cells: FORBID: %s breaks %d zone(s) (parent %d) and the repair failed: %s -- not eligible"
                    % (tag, s["forbid"], fb0, unit if q2 is None else "%s moved, zones still broken" % unit))
                rec.append({"cell": a, "cand": tag, "ineligible": "forbid", "repair": str(unit)})
                continue
            rep_.append((tag + "r", q2, unit))

        def run2(c):
            tag, q, unit = c
            cs = _write(os.path.join(work, tag), src, stem, q, parts, rules)
            ok, msg = _layout(cs)
            if not ok:
                return tag, q, {"error": "layout: " + msg[-300:]}, unit
            if BY_PLAN:
                return tag, q, _plan(cs), unit
            return tag, q, _score(cs, intent, parts_path, parent=pstem + ".route.pkl"), unit

        with ThreadPoolExecutor(jobs) as ex:
            res2 = list(ex.map(run2, rep_))
        for tag, q, s, unit in res2:
            rec.append({"cell": a, "cand": tag, "repaired": unit, "score": s})
            log("place_cells:   %-10s (repaired: %s moved clear of its zone) %s" % (
                tag, unit, s.get("error") or {k: s.get(k) for k in ("open", "pairs", "uncoupled", "vias", "length_mm",
                                                                    "floor", "failed")}))
            if "error" not in s:
                s["forbid"] = _forbid_breaks(stem, rules, q, parts_path)
                keep.append((tag, q, s))
        good = keep
        # 3b. A TURN MUST NOT BREAK A POWER POUR (lead 2026-11-28). The route score never sees
        # the declared pours' width: brain_board fold17_s1 / fold19_off_s1 kept R70's Kelvin cell
        # at 270 on route score (open 45 < the parent's), which set NT11/NT12 and R72 between
        # R70.2 and Q4.5 -- PA_VCC 0.66 / 0.21 mm of 1.00 after the route; at 0 it passed on
        # every board (2.32, 2.08, 1.65). The gate on the laid-out, unrouted turn already read
        # it: 270 FAIL PA_VCC 0.34, 90 FAIL PA_VBUS 0.34, the parent neither. A turn that FAILs
        # a power path its parent does not is not eligible, as a forbid zone is.
        if good and not BY_PLAN:
            good = _pour_eligible(a, good, _pour_fails(pstem),
                                  lambda tag: _pour_fails(os.path.join(work, tag, os.path.basename(stem))), rec, log)
        # 4. confirm by a full route -- the TOP TWO by the re-score, the better full route kept
        # ⚠ ONE RE-SCORE IS ONE SAMPLE (optical, 2026-11-11): U7_90 re-scored 2.34 mm uncoupled,
        # best of the four, and full-routed at 5.52; opt6 had kept U7_0 (re-score 6.35, full
        # 3.11). The ranking between close candidates is noise, so the runner-up is routed too.
        if BY_PLAN:
            ranked = sorted([t for t in good if _plan_better(t[2], pplan)], key=lambda t: _pkey(t[2]))[:1]
        else:
            ranked = sorted([t for t in good if _better(t[2], parent)], key=lambda t: _key(t[2]))[:CONFIRM_TOP]
        if not ranked:
            log("place_cells: %s stays at %g" % (a, pl[a][2]))
            continue
        won = None
        if BY_PLAN == "1":
            tag, q, s = ranked[0]
            was = pplan["overflow"]
            pl, pplan, pstem = q, s, os.path.join(work, tag, os.path.basename(stem))
            json.dump({"by_plan": True, "plan": s}, open(pstem + ".score.json", "w"))
            rec.append({"cell": a, "cand": tag, "kept_by_plan": s})
            log("place_cells: %s turned to %g by the plan (overflow %.1f v parent %.1f; no route)"
                % (a, pl[a][2], s["overflow"], was))
            parent = {"by_plan": True, "plan": s}
            continue
        for tag, q, s in ranked:
            cs = os.path.join(work, tag, os.path.basename(stem))
            full = _score(cs, intent, parts_path, save=True)
            rec.append({"cell": a, "cand": tag, "confirm": full})
            log("place_cells:   %-10s full route %s" % (tag, full.get("error") or {k: full.get(k) for k in (
                "open", "pairs", "uncoupled", "vias", "length_mm", "floor", "failed")}))
            if "error" not in full and _better(full, parent) and (won is None or _key(full) < _key(won[1])):
                won = (q, full, cs)
        if won is not None:
            pl, parent, pstem = won
            if BY_PLAN:
                pplan = _plan(pstem)
            json.dump(parent, open(pstem + ".score.json", "w"))
            log("place_cells: %s turned to %g (kept)" % (a, pl[a][2]))
        else:
            log("place_cells: %s's best turns lost their full-route confirm; stays at %g" % (a, pl[a][2]))
    json.dump(rec, open(os.path.join(work, "cells.json"), "w"), indent=1)
    json.dump(pl, open(stem + ".cells.json", "w"), indent=0)
    log("place_cells: best %s -> %s" % (parent.get("plan") or {k: parent.get(k) for k in ("open", "pairs", "uncoupled", "vias", "floor")},
                                       stem + ".cells.json"))
    return pl, rec


CONFIRM_TOP = 2      # candidates full-routed per cell (one re-score is one sample)


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("dir")
    ap.add_argument("intent")
    ap.add_argument("--parts")
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--soft-forbid", action="store_true",
                    help="keep the best route even where it breaks a forbid zone (reported, not repaired)")
    a = ap.parse_args(argv)
    cells(os.path.abspath(a.dir), os.path.abspath(a.intent),
          os.path.abspath(a.parts) if a.parts else None, a.jobs, a.soft_forbid)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
