"""A35: the board declares how it is held, and the least hardware does it (owner 2026-12-03).

    PYTHONPATH=<headless> python3.12 cadkit/kicad.py \
        cadkit/pcbflow/test_quality_a35.py <stem of any routed board>

  0  no mounting                       -> one hard FAIL
  1  plastic only, three axes          -> all pass
  2  an axis missing                   -> hard FAIL naming it
  3  nothing retaining                 -> hard FAIL
  3r a retired board with its reason -> pass; with none -> hard FAIL
  4  one screw with a hole and a why   -> pass; without the why -> soft FAIL; no hole -> hard FAIL
  5  two screws                        -> soft FAIL until screws_why
  6  critical 0.15: play 0.30          -> soft FAIL; play 0.10 -> pass; two screws -> pass
Exit 0 = PASS. In memory only: the board's notes are replaced, nothing is written.
"""
import os
import sys
import _testargs  # noqa: E402
_testargs.need(1, '<stem> of any routed board')

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import quality as Q  # noqa: E402

ctx = Q.Ctx(sys.argv[1])
bad = []
LOC = {"x": {"by": "end walls", "play": 0.30}, "y": {"by": "rails", "play": 0.30}, "z": "lips under, skin over"}
PLASTIC = [{"by": "plastic", "what": "two lips under the long edges"}]


def run(m, cutouts=()):
    ctx.notes["mounting"] = m
    ctx.notes["cutouts"] = list(cutouts)
    ctx.notes.pop("mounting_holes", None)
    return Q.RULES["A35"](ctx)


def fails(rows):
    return [(s, t, Q.is_hard("A35", t)) for s, ok, t in rows if ok is False]


def want(case, rows, n, hard=None, word=None):
    f = fails(rows)
    print("case %s: %d FAIL %s" % (case, len(f), [t[:60] for _s, t, _h in f]))
    if len(f) != n:
        bad.append("case %s: %d FAIL, wanted %d" % (case, len(f), n))
    if hard is not None and any(h != hard for _s, _t, h in f):
        bad.append("case %s: hard should be %s" % (case, hard))
    if word and not any(word in t for _s, t, _h in f):
        bad.append("case %s: no finding says '%s'" % (case, word))


want("0", run(None), 1, True, "declares no mounting")
want("1", run({"locate": LOC, "retain": PLASTIC}), 0)
want("2", run({"locate": {"x": LOC["x"], "z": LOC["z"]}, "retain": PLASTIC}), 1, True, "not located in y")
want("3", run({"locate": LOC, "retain": []}), 1, True, "nothing keeps it")
want("3r", run({"retired": "superseded by the one-piece board"}), 0)
want("3s", run({"retired": ""}), 1, True, "declares no mounting")
HOLE = [{"xy": [10.0, 5.0], "d": 4.5}]
S1 = {"by": "screw", "what": "M4 into the deck boss", "xy": [10.0, 5.0], "why": "the board hangs under the deck: no lid"}
want("4a", run({"locate": LOC, "retain": [S1]}, HOLE), 0)
want("4b", run({"locate": LOC, "retain": [dict(S1, why="")]}, HOLE), 1, False, "no `why`")
want("4c", run({"locate": LOC, "retain": [S1]}, []), 1, True, "no hole at")
want("4d", run({"locate": LOC, "retain": [{"by": "glue", "what": "x"}]}), 1, True, "is not one of")
HOLE2 = HOLE + [{"xy": [-10.0, 5.0], "d": 4.5}]
S2 = dict(S1, xy=[-10.0, 5.0])
want("5a", run({"locate": LOC, "retain": [S1, S2]}, HOLE2), 1, False, "screws_why")
want("5b", run({"locate": LOC, "retain": [S1, S2], "screws_why": "the sensor's position"}, HOLE2), 0)
want("6a", run({"locate": LOC, "retain": PLASTIC, "critical_mm": 0.15}), 2, False, "two screws")
TIGHT = {"x": {"by": "end walls", "play": 0.10}, "y": {"by": "rails", "play": 0.10}, "z": "lips"}
want("6b", run({"locate": TIGHT, "retain": PLASTIC, "critical_mm": 0.15}), 0)
want("6c", run({"locate": LOC, "retain": [S1, S2], "screws_why": "position", "critical_mm": 0.15}, HOLE2), 0)
want("6d", run({"locate": {"x": "walls", "y": "rails", "z": "lips"}, "retain": PLASTIC, "critical_mm": 0.15}), 2, False, "states no `play`")
for x in bad:
    print("  FAIL:", x)
print("PASS" if not bad else "FAILED")
sys.exit(1 if bad else 0)
