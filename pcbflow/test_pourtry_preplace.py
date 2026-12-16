"""pourtry.preplace: place_flow's pre-placement stops, said before a launch (brain_board p28c,
2026-11-29: pourtry passed, then both seeds stopped in seconds at REGION LEAK pd on R70).

    python3.12 test_pourtry_preplace.py

No board. Two 2-pad resistors R1 / R2 and an IC U1 in a region `g` that binds U1 only:
  0  R1 held physical inside g, its net shared with U1    -> one REGION LEAK g: R1
  1  ... and bound by the in_region                       -> nothing
  2  R2 held on top of R1                                 -> held parts overlap: R1 x R2
  3  a fixed hold with no class / why                     -> hold without a reason
  4  copper on R2 while R2 is not held                    -> declared copper on an unheld part
Exit 0 = PASS.
"""
import copy
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import place_intent as pi  # noqa: E402
import pourtry  # noqa: E402


def two_pad(n1, n2):
    return {"pads": [{"num": "1", "net": n1, "xy": [-0.5, 0.0], "size": [0.6, 0.6], "rot": 0.0, "tht": False},
                     {"num": "2", "net": n2, "xy": [0.5, 0.0], "size": [0.6, 0.6], "rot": 0.0, "tht": False}],
            "crtyd": [[1.0, 0.5], [1.0, -0.5], [-1.0, -0.5], [-1.0, 0.5]], "fab": [-0.8, 0.8, -0.4, 0.4]}


PARTS = {"U1": two_pad("SIG_A", "SIG_B"), "R1": two_pad("SIG_A", "SIG_B"), "R2": two_pad("SIG_C", "SIG_D")}
REGION = {"kind": "region", "name": "g", "hard": True, "poly": [[-10, -10], [10, -10], [10, 10], [-10, 10]]}
BIND = {"kind": "in_region", "region": "g", "refs": ["U1"], "hard": True}
U1 = {"kind": "fixed", "ref": "U1", "xy": [5.0, 5.0], "rot": 0.0, "hard": True, "hold": "physical", "why": "t"}
R1 = {"kind": "fixed", "ref": "R1", "xy": [0.0, 0.0], "rot": 0.0, "hard": True, "hold": "physical", "why": "t"}
bad = []


def run(rules):
    return pourtry.preplace(pi, rules, PARTS, {})


def want(case, rules, prefix, extra=""):
    got = run(rules)
    print(case, got)
    if not (len(got) == 1 and got[0].startswith(prefix) and extra in got[0]):
        bad.append("%s: want one %r line%s, got %r" % (case, prefix, " naming " + extra if extra else "", got))


want(0, [REGION, BIND, U1, R1], "REGION LEAK g", "R1")
b1 = dict(BIND, refs=["U1", "R1"])
got = run([REGION, b1, U1, R1])
print(1, got)
if got:
    bad.append("1: R1 bound, want nothing: %r" % got)
want(2, [REGION, b1, U1, R1, dict(R1, ref="R2", xy=[0.3, 0.0])], "held parts overlap", "R1 x R2")
want(3, [REGION, b1, U1, R1, {"kind": "fixed", "ref": "R2", "xy": [-6.0, 0.0], "rot": 0.0, "hard": True}],
     "hold without a reason", "R2")
cu = {"kind": "copper", "net": "SIG_C", "layer": "F.Cu", "width_mm": 0.2, "on": ["R2.1"],
      "points": [[-6.5, 0.0], [-6.5, 2.0]]}
got = run([REGION, b1, U1, R1, cu])
print(4, got)
if not any(l.startswith("declared copper on an unheld part") and "R2" in l for l in got):
    bad.append("4: copper on unheld R2 not said: %r" % got)
print("\n".join(bad) if bad else "PASS")
sys.exit(1 if bad else 0)
