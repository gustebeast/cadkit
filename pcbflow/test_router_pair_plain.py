"""A declared pair is routed as two plain partnered nets, and the report names it.

    python3.12 test_router_pair_plain.py

The router lays no pair coupled: a pair (model.pair_groups) takes the path of a two-net match
group without same_layer -- partner order and band, nothing else -- and verify.py judges its
skew and coupling. On the committed fixture (testdata/pair_plain, make.py): USB_DP / USB_DM, a
two-net same_layer match group, and KEL_P / KEL_N, a diff_pairs entry with no match group, each
two lands not joined; HUB_DP / HUB_DM, a diff_pairs entry already laid whole as a wall across
the board; SIG, an ordinary net with a land either side of that wall. The notes carry keys the
router no longer reads (run_layers, fallback).
1. USB and KEL are nets of the router, partnered, with no same_layer / run_layers rule; HUB,
   already joined, is not; the log and pairs_note name the pairs routed.
2. Everything routes: nothing failed, every pair net joined, and the exact clearance check
   (geomcheck) finds no shortfall.
3. ownroute's summary line names the pairs after the open count.
4. The written board holds HUB's segments unchanged and new copper on USB, KEL and SIG.
5. A pair that cannot be joined is a failed net like any other (counted in rescore.n_open).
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

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from router.model import Model, pair_groups  # noqa: E402
from router.negotiate import Router  # noqa: E402
from router import geomcheck, rescore  # noqa: E402
import ownroute  # noqa: E402

FX = os.path.join(HERE, "testdata", "pair_plain")
ROUTED = ("KEL_N", "KEL_P", "SIG", "USB_DM", "USB_DP")
NOTE = "2 pair(s) routed as plain nets, verify.py judges skew and coupling: USB, KEL_P/KEL_N"


def segs(txt, net):
    return sorted(re.findall(r'\(segment\s+\(start [-\d. ]+\)\s+\(end [-\d. ]+\)\s+\(width [\d.]+\)\s+'
                             r'\(layer "[^"]+"\)\s+\(net "?%s"?\)' % re.escape(net), txt))


def main():
    bad = []
    tmp = tempfile.mkdtemp(prefix="pair_plain_")
    for ext in (".kicad_pcb", ".kicad_pro", ".board.json"):
        shutil.copyfile(os.path.join(FX, "b" + ext), os.path.join(tmp, "b" + ext))
    stem = os.path.join(tmp, "b")
    before = open(stem + ".kicad_pcb", encoding="utf-8").read()
    m = Model(stem)
    got = pair_groups(m.notes)
    if got != [("USB", ["USB_DP", "USB_DM"]), ("KEL_P/KEL_N", ["KEL_P", "KEL_N"]),
               ("HUB_DP/HUB_DM", ["HUB_DP", "HUB_DM"])]:
        bad.append("pair_groups reads the notes as %s" % (got,))
    r = Router(m)
    log = []
    r.log = log.append
    nets = r.build_nets(pours=m.fills)
    by = {n.name: n for n in nets}
    print("router nets: %s; pairs routed plain: %s" % (sorted(by), r.pairs_plain))
    if tuple(sorted(by)) != ROUTED:
        bad.append("the router's nets are %s, wanted %s" % (sorted(by), list(ROUTED)))
    if r.pairs_plain != ["USB", "KEL_P/KEL_N"] or r.pairs_note() != NOTE:
        bad.append("pairs_note says %r" % r.pairs_note())
    if not any(NOTE in s for s in log):
        bad.append("the router's log does not name the pairs it routes")
    for a, b in (("USB_DP", "USB_DM"), ("KEL_P", "KEL_N")):
        if a in by and b in by:
            if by[b].partner is not by[a] or by[a].mate is not by[b] or nets.index(by[b]) != nets.index(by[a]) + 1:
                bad.append("%s / %s are not partnered back to back" % (a, b))
            for x in (by[a], by[b]):
                if x.same_layer or x.run_layers or x.layers_only:
                    bad.append("%s carries a layer rule: a pair routes as a plain net" % x.name)
    failed = r.run(budget_s=60)
    for n in nets:
        if n.failed or not n.paths or getattr(n, "n_open", 0):
            bad.append("%s did not route" % n.name)
    if failed or rescore.n_open(nets):
        bad.append("run() left %s open" % [n.name for n in failed])
    short = geomcheck.check(m, [n for n in nets if not n.failed])
    print("routed %d net(s); clearance shortfalls: %d" % (sum(1 for n in nets if n.paths), len(short)))
    for s in short[:4]:
        bad.append("clearance short by %.3f mm: %s on %s at (%.2f, %.2f), %s against %s" % tuple(s))
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        ownroute._write(stem, m, r, nets, failed, time.time())
    line = [s for s in out.getvalue().splitlines() if s.startswith("ownroute: wrote")]
    print(line[-1] if line else "(no summary line)")
    if not line or ("0 net(s) left open (0 failed, 0 in part): none; " + NOTE + " (") not in line[-1]:
        bad.append("the summary line does not name the pairs routed as plain nets")
    after = open(stem + ".kicad_pcb", encoding="utf-8").read()
    for n in ("HUB_DP", "HUB_DM"):
        if segs(before, n) != segs(after, n) or not segs(before, n):
            bad.append("%s: an already-joined pair's copper changed (%d segment(s) before, %d after)"
                       % (n, len(segs(before, n)), len(segs(after, n))))
    for n in ROUTED:
        if not len(segs(after, n)) > len(segs(before, n)):
            bad.append("%s has no new copper on the written board" % n)
    # 5. a pair net with no way through is failed and counted, as any net is
    m2 = Model(os.path.join(FX, "b"))
    r2 = Router(m2)
    r2.log = lambda s: None
    nets2 = r2.build_nets(pours=m2.fills)
    usb = [n for n in nets2 if n.name == "USB_DP"]
    for n in usb:
        n.failed = True
    if not usb or rescore.n_open(nets2) != 1:
        bad.append("an open pair net is not counted as an open net (n_open %d)" % rescore.n_open(nets2))
    shutil.rmtree(tmp, ignore_errors=True)
    return bad


if __name__ == "__main__":
    bad = main()
    for x in bad:
        print("  FAIL:", x)
    print("PASS" if not bad else "FAIL")
    sys.stdout.flush()
    os._exit(1 if bad else 0)
