"""M2's land-symmetry test (quality.half_turn_alike): a two-ended part whose lands are the
same turned round is one the frame fit cannot orient, and must be read in the fab's preview.

    "C:/Program Files/KiCad/10.0/bin/python.exe" test_quality_polarity.py   (quality.py needs pcbnew)
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def _load():
    import quality
    return quality


def main():
    q = _load()
    bad = []
    sod123 = [(-1.65, 0, 0.9, 1.2), (1.65, 0, 0.9, 1.2)]
    emitter = [(0, -2.5, 1.0, 1.7), (0, 2.5, 1.0, 1.7), (0, 0, 2.0, 2.0)]   # VSMB2000, middle GND
    sot23 = [(-0.95, 1.1, 0.6, 0.7), (0.95, 1.1, 0.6, 0.7), (0, -1.1, 0.6, 0.7)]
    smaller_k = [(-1.65, 0, 0.9, 1.2), (1.65, 0, 1.2, 1.2)]             # one land wider: fit can see it
    for name, lands, want in (("SOD-123", sod123, True), ("emitter", emitter, True),
                              ("SOT-23", sot23, False), ("unequal lands", smaller_k, False),
                              ("one land", sod123[:1], False)):
        if q.half_turn_alike(lands) != want:
            bad.append("%s: half_turn_alike should be %s" % (name, want))
    if bad:
        print("\n".join(bad))
        sys.exit(1)
    print("ok: M2 picks out lands that look the same turned round")


if __name__ == "__main__":
    main()
