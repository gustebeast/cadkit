"""Pour trial: an intent's pours laid on a finished run's placement, then layout.py (with its pour gate).

    python3.12 pourtry.py SRC_RUN_DIR INTENT.json OUT_DIR      (OUT_DIR must not exist)

A pour / layer-assignment change needs its fills, and place_flow lays pours only after placement
(--place-only stops before them) -- an hour per trial. This takes SRC's final placement (its
output_board.board.json placements; a --place-only run's flow/init.json when that is all there is)
and runs place_flow's own _intent, kelvin_seats, auto_pour, _raise_widths and _pours with the new
intent, writes OUT_DIR/output_board.{net,parts.json,kicad_pro,board.json}, and runs layout.py there:
POUR CUT lines, declared-copper refusals and the unrouted board in minutes. The placement is NOT
redone, so an intent that moves parts is refused where its declared copper names a pad that did
not move with it ("copper for X names P, but no track end lands on that pad") -- trial pours on a
run of the same placement intent.

Before the pours, place_flow's own pre-placement stops are run on the new intent -- holds
without a reason (check_holds), held parts that overlap (hold_overlaps), declared copper on an
unheld part (unheld_copper) and held parts a region owns that no in_region binds (region_leaks,
a stop whenever PCBFLOW_REGION_LEAK_STOP=1, as every launch script sets) -- each said as a
PREPLACE line. The pours and layout still run; the exit code is 3 when layout passed but a
PREPLACE stop would refuse the launch.

  ⚠ WHY (brain_board p28c, 2026-11-29): pourtry and pregate passed, both seeds launched and both
  stopped in seconds at REGION LEAK pd -- the new R70 hold sat in pd with no in_region binding.
  These checks are seconds; the launch is what they exist to protect.

Environment as for place_flow: PCBFLOW_FOOTPRINT_DIRS, PCBFLOW_PROJECT (and PYTHONPATH for a
headless pcbnew, if the project uses one). Two-sided boards (back_refs) are refused.
"""
import json
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def preplace(pi, rules, parts, values):
    """[line] for every pre-placement stop place_flow would make on RULES (same functions)."""
    out = []
    _hc, hbad = pi.check_holds(rules)
    out += ["hold without a reason: " + l for l in hbad]
    out += ["held parts overlap: " + l for l in pi.hold_overlaps(rules, parts, values)]
    out += ["declared copper on an unheld part: " + l for l in pi.unheld_copper(rules)]
    out += ["REGION LEAK %s: held, owned by the netlist, no in_region binds them -- bind them, or list "
            "them in the region's `free`: %s" % (g, " ".join(refs)) for g, refs in pi.region_leaks(parts, rules)]
    return out


def main(src, intent, out):
    sys.path.insert(0, HERE)
    cwd = os.getcwd()
    os.chdir(HERE)
    try:
        import place_flow as PF
        import place_intent as pi
    finally:
        os.chdir(cwd)
    os.makedirs(out)
    for f in ("output_board.net", "output_board.parts.json", "output_board.kicad_pro"):
        shutil.copy(os.path.join(src, f), out)
    stem = os.path.join(out, "output_board")
    notes = json.load(open(os.path.join(src, "flow", "input.board.json"), encoding="utf-8"))
    bj = os.path.join(src, "output_board.board.json")
    pl = json.load(open(bj, encoding="utf-8")).get("placements")
    if not pl:
        pl = {k: v for k, v in json.load(open(os.path.join(src, "flow", "init.json"), encoding="utf-8")).items()}
        print("pourtry: %s has no placements -- using flow/init.json (a --place-only run)" % bj)
    parts = json.load(open(stem + ".parts.json", encoding="utf-8"))["parts"]
    rules, _ = PF._intent(json.load(open(intent, encoding="utf-8")), parts, notes, stem + ".net", True)
    if pi.back_refs(rules):
        raise SystemExit("pourtry: a two-sided board (back_refs) -- not handled")
    rules, _kl, kb = pi.kelvin_seats(rules, parts, pi.read_values(stem + ".net"))
    if kb:
        raise SystemExit("pourtry: kelvin ties off their land:\n  " + "\n  ".join(kb))
    rules, _ap = pi.auto_pour(rules, parts, notes)
    stops = preplace(pi, rules, parts, pi.read_values(stem + ".net"))
    for l in stops:
        print("PREPLACE " + l)
    for w in PF._raise_widths(notes, parts, pl, False):
        print("WIDTH", w)
    for p in PF._pours(notes, parts, pl, rules, list(notes.get("zones", []) or [])):
        print("POUR", p)
    json.dump(dict(notes, placements=pl), open(stem + ".board.json", "w"), indent=0)
    r = subprocess.run([PF.KICAD_PY, os.path.join(HERE, "layout.py"), stem], cwd=HERE,
                       env=dict(os.environ, PYTHONIOENCODING="utf-8"), capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    print("\n".join(l for l in (r.stdout + r.stderr).splitlines() if "duplicate image handler" not in l))
    print("pourtry: layout rc %d -> %s.kicad_pcb" % (r.returncode, stem))
    if stops:
        print("pourtry: %d PREPLACE stop(s) -- the flow would refuse this intent before placement"
              % len(stops))
    return r.returncode or (3 if stops else 0)


if __name__ == "__main__":
    if len(sys.argv) != 4:
        raise SystemExit(__doc__.strip().splitlines()[2].strip())
    sys.exit(main(*(os.path.abspath(a) for a in sys.argv[1:4])))
