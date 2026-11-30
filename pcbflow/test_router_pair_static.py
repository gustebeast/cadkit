"""A declared pair is never routed: its copper stays, an open one is named "to lay by hand".

    py -3.12 test_router_pair_static.py

Pairs are laid by hand and judged by verify.py; the router keeps them static (model.pair_groups,
negotiate.Router.build_nets). On the committed fixture (testdata/pair_static, make.py):
USB_DP / USB_DM, a two-net same_layer match group, each two lands not joined; HUB_DP / HUB_DM,
a diff_pairs entry, laid whole as a wall across the board; SIG, an ordinary net with a land
either side of that wall. The notes carry keys the router no longer reads (run_layers, fallback).
1. Neither pair's nets are nets of the router; the open one is reported as its own category
   (pairs_open, pairs_note), not failed, and run() fails nothing.
2. SIG routes, and keeps a track's clearance from the HUB pair's copper.
3. ownroute's summary line names the pair apart: 0 net(s) left open, 1 pair(s) to lay by hand.
4. The written board holds every pair segment it had and no new copper on a pair net.
Exit 0 = PASS.
"""
import contextlib
import io
import os
import re
import shutil
import sys
import tempfile
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from router.model import Model, pair_groups  # noqa: E402
from router.negotiate import Router  # noqa: E402
import ownroute  # noqa: E402

FX = os.path.join(HERE, "testdata", "pair_static")
PAIRS = ("USB_DP", "USB_DM", "HUB_DP", "HUB_DM")


def segs(txt, net):
    return sorted(re.findall(r'\(segment\s+\(start [-\d. ]+\)\s+\(end [-\d. ]+\)\s+\(width [\d.]+\)\s+'
                             r'\(layer "[^"]+"\)\s+\(net "?%s"?\)' % re.escape(net), txt))


def main():
    bad = []
    tmp = tempfile.mkdtemp(prefix="pair_static_")
    for ext in (".kicad_pcb", ".kicad_pro", ".board.json"):
        shutil.copyfile(os.path.join(FX, "b" + ext), os.path.join(tmp, "b" + ext))
    stem = os.path.join(tmp, "b")
    before = open(stem + ".kicad_pcb", encoding="utf-8").read()
    m = Model(stem)
    got = pair_groups(m.notes)
    if got != [("USB", ["USB_DP", "USB_DM"]), ("HUB_DP/HUB_DM", ["HUB_DP", "HUB_DM"])]:
        bad.append("pair_groups reads the notes as %s" % (got,))
    r = Router(m)
    log = []
    r.log = log.append
    nets = r.build_nets(pours=m.fills)
    names = sorted(n.name for n in nets)
    print("router nets: %s; pairs open: %s" % (names, r.pairs_open))
    if names != ["SIG"]:
        bad.append("the router's nets are %s, wanted SIG alone" % names)
    if r.pairs_open != [("USB", ["USB_DP", "USB_DM"])]:
        bad.append("open pairs read %s, wanted USB (both rails), and not HUB (laid whole)" % (r.pairs_open,))
    if r.pairs_note() != "1 pair(s) to lay by hand: USB":
        bad.append("pairs_note says %r" % r.pairs_note())
    if not any("1 pair(s) to lay by hand: USB" in s for s in log):
        bad.append("the router's log does not name the open pair")
    failed = r.run(budget_s=60)
    sig = nets[0]
    if failed or sig.failed or not sig.paths:
        bad.append("SIG did not route beside the pairs (failed %s)" % [n.name for n in failed])
    # SIG against the HUB wall (F.Cu, x 10.0 and 10.4, y 2..10): centre to centre a track + clearance
    k0 = m.route_layers.index("F.Cu")
    need = 0.2 + m.clear
    worst = 1e9
    for p in sig.paths:
        k, rc = p // (r.H * r.W), p % (r.H * r.W)
        x, y = m.cx[rc % r.W][k == k0], m.cy[rc // r.W][k == k0]
        for hx in (10.0, 10.4):
            d = np.hypot(x - hx, y - np.clip(y, 2.0, 10.0))
            worst = min(worst, float(d.min()) if d.size else 1e9)
    print("SIG: %d path(s), nearest F.Cu approach to the HUB pair %.3f mm (needs %.3f)"
          % (len(sig.paths), worst, need))
    if worst < need - 1e-6:
        bad.append("SIG runs %.3f mm from the HUB pair's copper: the pair is not an obstacle" % worst)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        ownroute._write(stem, m, r, nets, failed, time.time())
    line = [s for s in out.getvalue().splitlines() if s.startswith("ownroute: wrote")]
    print(line[-1] if line else "(no summary line)")
    if not line or "0 net(s) left open (0 failed, 0 in part): none; 1 pair(s) to lay by hand: USB (" not in line[-1]:
        bad.append("the summary line does not name the open pair apart from the open nets")
    after = open(stem + ".kicad_pcb", encoding="utf-8").read()
    for n in PAIRS:
        if segs(before, n) != segs(after, n) or not segs(before, n):
            bad.append("%s: its copper changed (%d segment(s) before, %d after)"
                       % (n, len(segs(before, n)), len(segs(after, n))))
    if not len(segs(after, "SIG")) > len(segs(before, "SIG")):
        bad.append("SIG has no new copper on the written board")
    if re.search(r'\(via\b[^()]*(\([^()]*\)[^()]*)*\(net "?(%s)"?\)' % "|".join(PAIRS), after):
        bad.append("a via was written on a pair net")
    shutil.rmtree(tmp, ignore_errors=True)
    return bad


if __name__ == "__main__":
    bad = main()
    for x in bad:
        print("  FAIL:", x)
    print("PASS" if not bad else "FAIL")
    sys.stdout.flush()
    os._exit(1 if bad else 0)
