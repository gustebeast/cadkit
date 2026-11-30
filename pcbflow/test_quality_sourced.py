"""M12 / M42: a part bought ahead into the buyer's own stock at the fab (quality.sourced).

    "C:/Program Files/KiCad/10.0/bin/python.exe" cadkit/pcbflow/test_quality_sourced.py

  1  a short shelf, code not declared      -> M12 finding
  2  the same code in quality.sourced      -> no finding; a line for a person to confirm
  3  another code short, not declared      -> still a finding beside the declared one
  4  a declared code the fab does not sell -> M42 says nothing of it; an undeclared one is found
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


tmp = tempfile.mkdtemp()
stem = os.path.join(tmp, "b")
rows = [{"value": "IC-A", "footprint": "QFN", "refs": ["U1", "U2"], "code": "C1", "need": 20, "model": "IC-A",
         "stock": 0, "buyable": False, "no_buy": "no stock"},
        {"value": "IC-B", "footprint": "SOT", "refs": ["U3"], "code": "C2", "need": 10, "model": "IC-B",
         "stock": 500, "buyable": True}]
json.dump({"board": "b", "checked": datetime.date.today().isoformat(), "builds": 10, "per_build": 1, "rows": rows},
          open(stem + ".order.json", "w"))
BAD = []


def want(ok, text):
    print(("ok   " if ok else "FAIL ") + text)
    if not ok:
        BAD.append(text)


f, _a, _r = Q._ev_m12(Ctx(stem, {}))
want(len(f) == 1 and "C1" in f[0], "1 a short shelf is a finding (%s)" % f)
f, _a, r = Q._ev_m12(Ctx(stem, {"sourced": {"C1": "global sourcing, pre-ordered"}}))
want(not f and r and "20 x C1" in r and "pre-ordered" in r, "2 declared: no finding, a line to confirm (%s)" % r)
rows[1]["stock"] = 3
json.dump({"board": "b", "checked": datetime.date.today().isoformat(), "builds": 10, "per_build": 1, "rows": rows},
          open(stem + ".order.json", "w"))
f, _a, r = Q._ev_m12(Ctx(stem, {"sourced": {"C1": "global sourcing"}}))
want(len(f) == 1 and "C2" in f[0], "3 the undeclared short code is still found (%s)" % f)
f, _a, _r = Q._ev_m42(Ctx(stem, {"sourced": {"C1": "global sourcing"}, "alternates": {"IC-A": "x", "IC-B": "y"}}))
want(not f, "4 M42 leaves a declared code alone (%s)" % f)
f, _a, _r = Q._ev_m42(Ctx(stem, {"alternates": {"IC-A": "x", "IC-B": "y"}}))
want(len(f) == 1 and "C1" in f[0], "4 and finds it when it is not declared (%s)" % f)
print("PASS" if not BAD else "FAIL: %d" % len(BAD))
sys.exit(1 if BAD else 0)
