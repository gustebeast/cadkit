"""face_decaps: a decap seated crossed is turned to face its pins (brain_board fold15 / po25, 2026-11-28).

    python3.12 test_decap_face.py

No board: brain_board fold16's own geometry (U1's pins 125-128, U16, C129, C97 from its
parts.json) at fold16's poses.
1. C129 at rot 0 beside U1 (rot 270), rule near U1.127: its +3V3D pad sat under U1.126 (GND) --
   turned to 180, and the supply pad is then the nearer one to U1.127.
2. C129 already at rot 180: left alone.
3. C97 at rot 180 by U16 (a snapshot hold, no rule): its VIN_BRAIN pad pointed away from
   U16.8 / U16.9 -- turned to 0 (the served pin found as the nearest VIN_BRAIN pad).
4. C97 held "physical" at 180: not turned, a DECAP CROSSED (held physical) line instead.
5. C97 as a group member: not turned (a designed cell).
6. fold18's shape -- C97 snapshot-held with hard: true and no hold class: turned, and RELEASED
   (a SNAPSHOT RELEASED line, RELEASED_REFS names it, and place_flow._drop_released drops its
   rule), so the BROKEN gate does not grade it against the rot it left (fold18 stopped there).
7. C97 held by any other class ("transient"), or by a rot rule: not turned, DECAP CROSSED.
8. fold18 relaunch's C118 shape: C97's turn (case 3) would put C97.2 (GND) on a declared PWR
   pour leg (0.6 mm, running down x -22.435 between R900's pads) that the unturned cap kept its
   GND pad off: not turned, a DECAP CROSSED (pour leg) line naming C97.2 and the leg. The same
   leg on GND (C97.2 is then its own net) does not stop the turn.
Exit 0 = PASS.
"""
import copy
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np  # noqa: E402
import place_init as PI  # noqa: E402
import place_intent as pi  # noqa: E402

PARTS = json.loads('{"U1":{"pads":[{"num":"125","net":"VCAP2","xy":[12.675,7.25],"size":[1.5,0.3],"rot":0.0,"tht":false},{"num":"126","net":"GND","xy":[12.675,7.75],"size":[1.5,0.3],"rot":0.0,"tht":false},{"num":"127","net":"+3V3D","xy":[12.675,8.25],"size":[1.5,0.3],"rot":0.0,"tht":false},{"num":"128","net":"CAN1_TX","xy":[12.675,8.75],"size":[1.5,0.3],"rot":0.0,"tht":false}],"crtyd":[[11.145,13.675],[11.145,12.245],[12.245,12.245],[12.245,11.145],[13.675,11.145],[13.675,-11.145],[12.245,-11.145],[12.245,-12.245],[11.145,-12.245],[11.145,-13.675],[-11.145,-13.675],[-11.145,-12.245],[-12.245,-12.245],[-12.245,-11.145],[-13.675,-11.145],[-13.675,11.145],[-12.245,11.145],[-12.245,12.245],[-11.145,12.245],[-11.145,13.675]],"fab":[-12.05,12.05,-12.05,12.05]},"C129":{"pads":[{"num":"1","net":"+3V3D","xy":[-0.48,0.0],"size":[0.56,0.62],"rot":0.0,"tht":false},{"num":"2","net":"GND","xy":[0.48,0.0],"size":[0.56,0.62],"rot":0.0,"tht":false}],"crtyd":[[0.905,0.455],[0.905,-0.455],[-0.905,-0.455],[-0.905,0.455]],"fab":[-0.55,0.55,-0.3,0.3]},"U16":{"pads":[{"num":"1","net":"GND","xy":[-2.1,1.0],"size":[1.5,0.35],"rot":0.0,"tht":false},{"num":"2","net":"GND","xy":[-2.1,0.5],"size":[1.5,0.35],"rot":0.0,"tht":false},{"num":"3","net":"INA_ALERT_N","xy":[-2.1,0.0],"size":[1.5,0.35],"rot":0.0,"tht":false},{"num":"4","net":"I2C2_SDA","xy":[-2.1,-0.5],"size":[1.5,0.35],"rot":0.0,"tht":false},{"num":"5","net":"I2C2_SCL","xy":[-2.1,-1.0],"size":[1.5,0.35],"rot":0.0,"tht":false},{"num":"6","net":"+3V3D","xy":[2.1,-1.0],"size":[1.5,0.35],"rot":0.0,"tht":false},{"num":"7","net":"GND","xy":[2.1,-0.5],"size":[1.5,0.35],"rot":0.0,"tht":false},{"num":"8","net":"VIN_BRAIN","xy":[2.1,0.0],"size":[1.5,0.35],"rot":0.0,"tht":false},{"num":"9","net":"VIN_BRAIN","xy":[2.1,0.5],"size":[1.5,0.35],"rot":0.0,"tht":false},{"num":"10","net":"VIN_BUS","xy":[2.1,1.0],"size":[1.5,0.35],"rot":0.0,"tht":false}],"crtyd":[[1.745,1.595],[1.745,1.425],[3.095,1.425],[3.095,-1.425],[1.745,-1.425],[1.745,-1.595],[-1.745,-1.595],[-1.745,-1.425],[-3.095,-1.425],[-3.095,1.425],[-1.745,1.425],[-1.745,1.595]],"fab":[-1.55,1.55,-1.55,1.55]},"C97":{"pads":[{"num":"1","net":"VIN_BRAIN","xy":[-0.48,0.0],"size":[0.56,0.62],"rot":0.0,"tht":false},{"num":"2","net":"GND","xy":[0.48,0.0],"size":[0.56,0.62],"rot":0.0,"tht":false}],"crtyd":[[0.905,0.455],[0.905,-0.455],[-0.905,-0.455],[-0.905,0.455]],"fab":[-0.55,0.55,-0.3,0.3]}}')
POSE = {"U1": [9.785, 7.1, 270.0], "C129": [17.985, -7.4, 0.0], "U16": [-23.115, -12.9, 180.0],
        "C97": [-22.915, -9.7, 180.0]}
NEAR = {"kind": "near", "ref": "C129", "target": "U1.127", "max_mm": 3.0, "hard": True}
bad = []


def run(pose, rules):
    pl = copy.deepcopy(pose)
    lines = PI.face_decaps(PARTS, rules, pl)
    return pl, [l for l, _ in lines]


def d(pl, a, b):
    P = pi.Placed(PARTS, pl)
    return float(np.hypot(*(P.pad(*a.split(".")) - P.pad(*b.split(".")))))


# 1.
pl, lines = run(POSE, [NEAR])
print("1:", lines)
if pl["C129"][2] != 180.0:
    bad.append("1: C129 left at %g, wants 180" % pl["C129"][2])
elif not d(pl, "C129.1", "U1.127") < d(pl, "C129.2", "U1.127"):
    bad.append("1: turned, but C129.1 (+3V3D) is still not the nearer pad to U1.127")
# 2.
p2 = dict(POSE, C129=[17.985, -7.4, 180.0])
pl, lines = run(p2, [NEAR])
print("2:", lines)
if pl["C129"][2] != 180.0 or any("C129" in l for l in lines):
    bad.append("2: C129 at 180 was touched: %r" % lines)
# 3.
snap = {"kind": "fixed", "ref": "C97", "xy": [-22.915, -9.7], "rot": 180.0, "hold": "snapshot", "snapshot": True}
pl, lines = run(POSE, [NEAR, snap])
print("3:", lines)
if pl["C97"][2] != 0.0:
    bad.append("3: C97 left at %g, wants 0" % pl["C97"][2])
elif not d(pl, "C97.1", "U16.8") < d(pl, "C97.2", "U16.8"):
    bad.append("3: turned, but C97.1 (VIN_BRAIN) is not the nearer pad to U16.8")
# 4.
phys = dict(snap, hold="physical", why="test")
phys.pop("snapshot")
pl, lines = run(POSE, [NEAR, phys])
print("4:", lines)
if pl["C97"][2] != 180.0 or not any(l.startswith("DECAP CROSSED (held physical): C97") for l in lines):
    bad.append("4: a physical hold wants no turn and a DECAP CROSSED line: rot %g, %r" % (pl["C97"][2], lines))
# 5.
grp = {"kind": "group", "anchor": "U16", "members": {"C97": [0.2, -3.2, 0.0]}}
pl, lines = run(POSE, [NEAR, grp])
print("5:", lines)
if pl["C97"][2] != 180.0:
    bad.append("5: a group member was turned")
# 6.
f18 = {"kind": "fixed", "ref": "C97", "xy": [-22.915, -9.7], "rot": 180.0, "hard": True, "snapshot": True}
PI.RELEASED_REFS.clear()
PI._RELEASED.clear()
pl, lines = run(POSE, [NEAR, f18])
print("6:", lines, PI.RELEASED_REFS)
if pl["C97"][2] != 0.0 or "C97" not in PI.RELEASED_REFS or not any(l.startswith("SNAPSHOT RELEASED: C97") for l in lines):
    bad.append("6: a snapshot-held crossed cap wants turning and releasing: rot %g, released %r"
               % (pl["C97"][2], PI.RELEASED_REFS))
src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "place_flow.py"), encoding="utf-8").read()
a_ = src.index("def _drop_released")
ns = {"pi": pi}
exec(compile(src[a_:src.index("\n\n", a_)], "place_flow._drop_released", "exec"), ns)
kept, _ = ns["_drop_released"]([NEAR, f18], PI.RELEASED_REFS)
if f18 in kept:
    bad.append("6: place_flow._drop_released keeps the released snapshot")
PI.RELEASED_REFS.clear()
PI._RELEASED.clear()
# 7.
for other in ({"kind": "fixed", "ref": "C97", "xy": [-22.915, -9.7], "rot": 180.0, "hold": "transient", "why": "test"},
              {"kind": "rot", "ref": "C97", "rot": 180.0}):
    pl, lines = run(POSE, [NEAR, other])
    print("7:", other.get("hold") or other["kind"], lines)
    if pl["C97"][2] != 180.0 or not any(l.startswith("DECAP CROSSED (held") for l in lines) or PI.RELEASED_REFS:
        bad.append("7: a %s hold wants no turn: rot %g, %r" % (other.get("hold") or other["kind"], pl["C97"][2], lines))

# 8.
parts8 = dict(PARTS, R900={"pads": [{"num": "1", "net": "PWR", "xy": [0.0, -5.0], "size": [0.5, 0.5], "rot": 0.0, "tht": False},
                                    {"num": "2", "net": "PWR", "xy": [0.0, 5.0], "size": [0.5, 0.5], "rot": 0.0, "tht": False}],
                           "crtyd": [[0.5, 5.5], [0.5, -5.5], [-0.5, -5.5], [-0.5, 5.5]], "fab": [-0.3, 0.3, -5.3, 5.3]})
pose8 = dict(POSE, R900=[-22.435, -10.0, 0.0])
for net, want_turn in (("PWR", False), ("GND", True)):
    leg = {"kind": "pour", "net": net, "layer": "F.Cu", "along": ["R900.1", "R900.2"], "width_mm": 0.6}
    if net == "GND":
        parts8["R900"] = dict(parts8["R900"], pads=[dict(q, net="GND") for q in parts8["R900"]["pads"]])
    pl = copy.deepcopy(pose8)
    lines = [l for l, _ in PI.face_decaps(parts8, [NEAR, snap, leg], pl)]
    print("8:", net, lines)
    PI.RELEASED_REFS.clear()
    PI._RELEASED.clear()
    if want_turn and pl["C97"][2] != 0.0:
        bad.append("8: a GND leg (C97.2's own net) stopped the turn: rot %g" % pl["C97"][2])
    if not want_turn and (pl["C97"][2] != 180.0 or not any(
            l.startswith("DECAP CROSSED (pour leg): C97") and "puts C97.2 (GND) in PWR's F.Cu leg R900.1-R900.2 -- not turned" in l for l in lines)):
        bad.append("8: the turn onto PWR's leg wants refusing: rot %g, %r" % (pl["C97"][2], lines))

print("\n".join(bad) if bad else "PASS")
sys.exit(1 if bad else 0)
