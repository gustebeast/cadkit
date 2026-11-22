"""Snapshot holds (pi.is_snapshot, lead 2026-11-22): a remembered position, not a constraint.

    py -3.12 test_snapshot.py

1. is_snapshot: only a `fixed` rule with "snapshot": true is one.
2. window_intent tags every hold it writes snapshot=True (its holds are where a source
   placement left a part, never a mechanical need).
3. place_spread holds no snapshot part and keeps no snapshot rule, and the screening crutch
   PCBFLOW_OSPREAD_FREE_SRC is gone.
Exit 0 = PASS.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import place_intent as pi  # noqa: E402

bad = []
for r, want in ((dict(kind="fixed", ref="R1", xy=[0, 0], snapshot=True), True),
                (dict(kind="fixed", ref="R1", xy=[0, 0]), False),
                (dict(kind="fixed", ref="R1", xy=[0, 0], snapshot=False), False),
                (dict(kind="near", ref="R1", target="U1", snapshot=True), False)):
    if pi.is_snapshot(r) != want:
        bad.append("is_snapshot(%s) is %s" % (r, not want))
wi = open(os.path.join(HERE, "window_intent.py"), encoding="utf-8").read()
if "snapshot=True" not in wi:
    bad.append("window_intent no longer tags its holds snapshot=True")
sp = open(os.path.join(HERE, "place_spread.py"), encoding="utf-8").read()
if "PCBFLOW_OSPREAD_FREE_SRC" in sp:
    bad.append("place_spread still reads PCBFLOW_OSPREAD_FREE_SRC")
if sp.count("pi.is_snapshot(r)") < 4:
    bad.append("place_spread no longer skips snapshot rules in both passes (held set and rule index)")
print("\n".join(bad) if bad else "PASS")
sys.exit(1 if bad else 0)
