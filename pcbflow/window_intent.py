"""Window re-seat intent: keep a finished placement, free only the small parts inside some windows.

    py -3.12 window_intent.py BASE.json SRC_DIR OUT.json --win x0,x1,y0,y1 [--win ...]
        [--small 8] [--keep-net OSC_IN --keep-net OSC_OUT] [--keep-prefix Y]

BASE.json  the intent rules to start from. Holds marked "transient" (a previous window round's) are
           dropped first, so rounds stack: the new source placement replaces them.
SRC_DIR    a place_flow output dir (output_board.board.json + .parts.json) whose placement is kept.
--win      KiCad coordinates (x0, x1, y0, y1); the intent's local frame is x-100, 100-y.

Every placed part outside the windows gets a hard, transient "fixed" hold at its SRC_DIR position
(transient: region_leaks does not count it as bound, see place_intent). Inside a window, parts with
<= --small pads go free unless they touch a --keep-net or their ref starts with --keep-prefix; old
"mR: held where mP0 put it" holds on such parts are released, since they pin the very cluster that
fails. Use it for placement-list rounds: screen with place_flow --to-routability, then replays.
"""
import argparse
import json
import os


def build(base, src, wins, small=8, keep_nets=("OSC_IN", "OSC_OUT"), keep_prefix=("Y",),
          stem="output_board", why="window hold: source placement outside the re-seat windows",
          by="window_intent"):
    R = [r for r in base if not r.get("transient")]
    pl = json.load(open(os.path.join(src, stem + ".board.json")))["placements"]
    parts = json.load(open(os.path.join(src, stem + ".parts.json")))["parts"]
    pads, nets = {}, {}
    for ref, p in parts.items():
        pp = p.get("pads", [])
        pads[ref] = len(pp)
        nets[ref] = {q.get("net") for q in pp if isinstance(q, dict)}
    keep_nets = set(keep_nets)

    def inwin(x, y):
        xk, yk = x + 100.0, 100.0 - y
        return any(a <= xk <= b and c <= yk <= d for a, b, c, d in wins)

    def freeable(ref):
        x, y = pl[ref][:2]
        return (inwin(x, y) and pads.get(ref, 99) <= small and not (nets.get(ref, set()) & keep_nets)
                and not ref.startswith(tuple(keep_prefix)))

    rel = {r["ref"] for r in R if r["kind"] == "fixed" and r.get("ref") in pl
           and str(r.get("why", "")).startswith("mR: held where mP0 put it") and freeable(r["ref"])}
    R = [r for r in R if not (r["kind"] == "fixed" and r.get("ref") in rel)]
    held = {r["ref"] for r in R if r["kind"] in ("fixed", "pin", "panel") and r.get("ref")}
    free, add = [], []
    for ref, (x, y, rot) in pl.items():
        if ref in held:
            continue
        if freeable(ref):
            free.append(ref)
            continue
        add.append(dict(kind="fixed", ref=ref, xy=[x, y], rot=rot, hard=True, transient=True,
                        why=why, src=by))
    return R + add, sorted(rel), sorted(free), len(held)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("base"); ap.add_argument("src"); ap.add_argument("out")
    ap.add_argument("--win", action="append", required=True)
    ap.add_argument("--small", type=int, default=8)
    ap.add_argument("--keep-net", action="append")
    ap.add_argument("--keep-prefix", action="append")
    ap.add_argument("--stem", default="output_board")
    a = ap.parse_args()
    wins = [tuple(float(v) for v in w.split(",")) for w in a.win]
    rules, rel, free, nheld = build(json.load(open(a.base)), a.src, wins, a.small,
                                    a.keep_net or ("OSC_IN", "OSC_OUT"), a.keep_prefix or ("Y",), a.stem)
    json.dump(rules, open(a.out, "w"), indent=0)
    print("released mP0 holds:", " ".join(rel))
    print("held already", nheld, "added holds", sum(1 for r in rules if r.get("transient")), "free", len(free))
    print("free:", " ".join(free))


if __name__ == "__main__":
    main()
