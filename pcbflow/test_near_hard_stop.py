"""A broken HARD near rule stops place_flow (lead 2026-11-21).

    py -3.12 cadkit/pcbflow/test_near_hard_stop.py RUN_DIR

RUN_DIR is a place_flow output (output_board.parts.json, flow/init.json, flow/intent.json)
whose placement breaks at least one hard `near` rule -- esc_pre16 left C230 2.54 mm from
U205.11 against a hard 1.5. Cases:

  0  the placement as it is                  -> _near_broken names the part, rule and distance
  1  that part moved onto its target pin     -> the rule is no longer reported
  2  the same rule made soft                 -> never reported, however far
  3  the gate                                -> _near_gate says stop (2) unless --place-only
                                                or PCBFLOW_NEAR_BROKEN_OK=1

Exit code 0 = every case answered as it should.
"""
from __future__ import annotations

import copy
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import place_flow as pf  # noqa: E402
import place_intent as pi  # noqa: E402


def main(d):
    parts = json.load(open(os.path.join(d, "output_board.parts.json"), encoding="utf-8"))["parts"]
    pl = json.load(open(os.path.join(d, "flow", "init.json")))
    pl = pl.get("placements", pl)
    rules = json.load(open(os.path.join(d, "flow", "intent.json")))
    notes = json.load(open(os.path.join(d, "output_board.board.json"), encoding="utf-8"))
    ok = True

    def say(c, good, msg):
        nonlocal ok
        ok &= good
        print("%s case %s: %s" % ("PASS" if good else "FAIL", c, msg))

    nb = pf._near_broken(rules, pi.Placed(parts, pl), notes)
    say(0, bool(nb), "%d hard near rule(s) broken%s" % (len(nb), (": " + nb[0][1]) if nb else ""))
    if not nb:
        return 1
    i_ = int(nb[0][1].split("rule ", 1)[1].split(":", 1)[0])
    r_ = rules[i_]
    ref = r_["ref"]

    # 1: the part moved onto its target (a pin target: onto that pad's centre)
    pl1 = copy.deepcopy(pl)
    tgt = r_["target"]
    if "." in tgt:
        tr, tp = tgt.split(".", 1)
        pad = next(p for p in parts[tr]["pads"] if p["num"] == tp)
        x, y = [float(v) for v in __import__("numpy").asarray(pi.Placed(parts, pl).world(tr, [pad["xy"]])).reshape(-1)[:2]]
    else:
        x, y = pl[tgt][:2]
    pl1[ref] = [float(x), float(y), pl[ref][2]]
    nb1 = [w for w in pf._near_broken([r_], pi.Placed(parts, pl1), notes)]
    say(1, not nb1, "%s on its target -> %d report(s)" % (ref, len(nb1)))

    # 2: soft rules never stop the flow
    soft = dict(r_, hard=False)
    nb2 = pf._near_broken([soft], pi.Placed(parts, pl), notes)
    say(2, not nb2, "the same rule soft -> %d report(s)" % len(nb2))

    # 3: the gate
    os.environ.pop("PCBFLOW_NEAR_BROKEN_OK", None)
    say("3a", pf._near_gate(nb, place_only=False) == 2, "hard near broken -> stop")
    say("3b", pf._near_gate(nb, place_only=True) is None, "--place-only reports, does not stop")
    say("3c", pf._near_gate([], place_only=False) is None, "nothing broken -> go on")
    os.environ["PCBFLOW_NEAR_BROKEN_OK"] = "1"
    say("3d", pf._near_gate(nb, place_only=False) is None, "PCBFLOW_NEAR_BROKEN_OK=1 (old-board replay) -> go on")
    os.environ.pop("PCBFLOW_NEAR_BROKEN_OK", None)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
