"""M30: the cheaper assembly tier takes a limited number of extended part TYPES.

    "C:/Program Files/KiCad/10.0/bin/python.exe" cadkit/pcbflow/test_quality_tier.py

  1  80 extended types, all on top, green  -> economic; costed economic is no finding
  2  81 extended types                     -> standard; costed economic is a finding
  3  81 types costed standard              -> no finding
  4  the same code on two rows counts once
Exit 0 = PASS.
"""
import datetime
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import quality as Q  # noqa: E402


class Ctx:
    def __init__(self, stem, q):
        self.stem, self.name, self.q, self.notes, self.fps = stem, os.path.basename(stem), q, {}, {}


BAD = []


def want(ok, text):
    print(("ok   " if ok else "FAIL ") + text)
    if not ok:
        BAD.append(text)


def run(codes, tier):
    tmp = tempfile.mkdtemp()
    stem = os.path.join(tmp, "b")
    rows = [{"value": "V%d" % i, "footprint": "F", "refs": ["U%d" % i], "code": c, "need": 10,
             "model": "V%d" % i, "stock": 500, "buyable": True, "library": "expand"}
            for i, c in enumerate(codes)]
    json.dump({"board": "b", "checked": datetime.date.today().isoformat(), "builds": 10,
               "per_build": 1, "rows": rows}, open(stem + ".order.json", "w"))
    return Q._ev_m30(Ctx(stem, {"assembly_tier": tier}))


N = Q.ECONOMIC_MAX_EXTENDED
f, a, _r = run(["C%d" % i for i in range(N)], "economic")
want(not f and "economic tier" in a, "1 %d extended types stay economic (%s)" % (N, f))
f, a, _r = run(["C%d" % i for i in range(N + 1)], "economic")
want(len(f) == 1 and "needs standard" in f[0] and "extended part types" in f[0], "2 one more is standard (%s)" % f)
f, a, _r = run(["C%d" % i for i in range(N + 1)], "standard")
want(not f and "standard tier" in a, "3 costed standard, no finding (%s)" % f)
f, a, _r = run(["C%d" % i for i in range(N)] + ["C0"], "economic")
want(not f, "4 a repeated code counts once (%s)" % f)
print("PASS" if not BAD else "FAIL: %d" % len(BAD))
sys.exit(1 if BAD else 0)
