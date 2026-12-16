"""place_intent.unheld_copper: declared copper rides on held parts only (brain_board fold17, 2026-11-28).

    python3.12 test_copper_held.py

No board. U36's eco copper ("on" U36.5) with:
1. no hold on U36: one line naming U36.5, U36 and the copper's key;
2. U36 fixed, hold physical: nothing;
3. U36 fixed as a snapshot (a remembered position, movable): the line again;
4. U36 a member of a group whose anchor U38 is held physical: nothing;
   ...and of a group whose anchor is free: the line;
5. place_flow refuses the intent with "intent refused" when the check has lines.
Exit 0 = PASS.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import place_intent as pi  # noqa: E402

COPPER = {"kind": "copper", "net": "V5_PRE", "key": "eco U36.5 off-pad via", "frozen": True, "on": ["U36.5"],
          "tracks": [{"layer": "F.Cu", "width": 0.3, "pts": [[0, 0], [1, 0]]}], "vias": [[1, 0]]}
FIX = {"kind": "fixed", "ref": "U36", "xy": [24.985, 34.8], "rot": 0.0, "hold": "physical", "why": "test"}
bad = []

got = pi.unheld_copper([COPPER])
print("1:", got)
if len(got) != 1 or not all(s in got[0] for s in ("U36.5", "U36 is not held", "eco U36.5 off-pad via")):
    bad.append("1: wants one line naming U36.5, U36 and the key: %r" % got)

got = pi.unheld_copper([COPPER, FIX])
print("2:", got)
if got:
    bad.append("2: a physical hold still reported: %r" % got)

got = pi.unheld_copper([COPPER, dict(FIX, hold="snapshot", snapshot=True)])
print("3:", got)
if len(got) != 1:
    bad.append("3: a snapshot is not a hold: wants one line, got %r" % got)

grp = {"kind": "group", "anchor": "U38", "members": {"U36": [-3.8, -0.5, 0.0]}}
got = pi.unheld_copper([COPPER, grp, dict(FIX, ref="U38")])
got_free = pi.unheld_copper([COPPER, grp])
print("4:", got, got_free)
if got or len(got_free) != 1:
    bad.append("4: held anchor wants nothing (%r), free anchor one line (%r)" % (got, got_free))

src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "place_flow.py"), encoding="utf-8").read()
print("5:", "unheld_copper" in src)
if "pi.unheld_copper(rules)" not in src or "declared-copper pad(s) on parts that are not" not in src:
    bad.append("5: place_flow does not refuse on unheld_copper")

print("\n".join(bad) if bad else "PASS")
sys.exit(1 if bad else 0)
