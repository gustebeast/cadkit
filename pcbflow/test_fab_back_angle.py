"""The angle a back-side part is sent to the fab at, against what the fab's order page drew.

Read on JLCPCB's placement preview 2026-12-03, an eight-layer board with parts on both faces.
Each row: (KiCad position-file angle, frame rotation from fab_frames.fit, the angle that PREVIEWED
RIGHT -- the fab's pin-1 dot, or its "-" mark for an LED, on our pad 1). The old rule
(old - rot + 180) gave 270 for the expander, which previewed a half turn out and right at 90.

THE EMITTER IS NOT A ROW HERE ANY MORE (2026-12-17). It was, as "right at 270", and that was a
misreading of the preview: the board was placed with its ten emitters at 270 and JLCPCB's engineer
found them reversed (order of 2026-12-15); at 90 they were right, read in the fab's viewer on
2026-12-16. Its frame is fitted on two lands that look the same turned round, so the fit's 180 could
as well be 0, and no rule about angles can be read off such a part. What is known of it is the last
check below: the rule's 270 with the project's hand turn of 180 is the 90 that was built. A part
like it now has to have its polarity read on the fab's picture (quality M2).

    python3.12 test_fab_back_angle.py
"""
import fab_frames as F

SEEN_BACK = [
    # part                         old   rot  right
    ("WQFN-24 converter",            0,    0,  180),   # dot on pad 1 at 180
    ("QFN-24 expander",              0,  270,   90),   # dot across from pad 1 at 270; right at 90
]
# the two rules agree wherever old and rot are 0 or 180 apart, which is all an order page had
# shown before; these pin that down so a change to one cannot silently move the other
AGREE_BACK = [(0, 0), (180, 0), (0, 180), (90, 90), (270, 270), (90, 270), (270, 90), (180, 180)]


def main():
    bad = []
    for name, old, rot, want in SEEN_BACK:
        got = F.placed_angle(old, rot, True)
        if abs(got - want) > 1e-9:
            bad.append("%s: old %d, frame %d -> %g, the preview was right at %d" % (name, old, rot, got, want))
    for old, rot in AGREE_BACK:
        if abs(F.placed_angle(old, rot, True) - (old - rot + 180.0) % 360.0) > 1e-9:
            bad.append("old %d frame %d: differs from the rule proven at 0 / 180 apart" % (old, rot))
    for old in (0, 90, 180, 270):                       # all four quarter turns, frame 0: 180 - old
        if abs(F.placed_angle(old, 0, True) - (180.0 - old) % 360.0) > 1e-9:
            bad.append("back, frame 0, old %d: want %g" % (old, (180.0 - old) % 360.0))
    for old, rot in ((0, 0), (90, 180), (270, 90)):     # the front is untouched: old + rot
        if abs(F.placed_angle(old, rot, False) - (old + rot) % 360.0) > 1e-9:
            bad.append("front old %d frame %d moved" % (old, rot))
    if abs(F.placed_angle(90, 180, True, 180) - 90.0) > 1e-9:   # a hand turn still turns a half turn (the emitter, as built)
        bad.append("a hand turn of 180 on the back did not turn the part half round")
    print(chr(10).join(bad) if bad else "ok: %d angles read on the fab's page, front unchanged" % len(SEEN_BACK))
    raise SystemExit(1 if bad else 0)


if __name__ == "__main__":
    main()
