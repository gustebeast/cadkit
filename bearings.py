"""Bought bearings, drawn as the part: a shielded ball bearing and a linear ball bushing.

    from cadkit.bearings import ball_bearing, linear_bushing, BEARINGS

    ball_bearing("608")                                   # axis +Z, its first face on z = 0
    ball_bearing("608", (x, y, z), (1, 0, 0))             # that face at the point, the bearing running on along +X
    ball_bearing((16.0, 8.0, 5.0))                        # any size: (od, bore, width)
    linear_bushing("LM8UU", (x, y, z), (1, 0, 0))
    printed_pin_d("608")                                  # 8.2: a PRINTED pin's drawn diameter for that bore
    bearing_axle("608", (x, y, z), (1, 0, 0), screw=M4)   # the PRINTED AXLE a bearing runs on: shoulder + pin

EACH IS ITS ENVELOPE WITH MATERIAL TAKEN OFF: a ball bearing is the od x bore x width tube with
its corners broken and its shields set back, a bushing the od x bore x length tube with its
retaining-ring grooves cut. Whatever clears the plain tube clears the drawn part, so a pocket
sized on the catalogue numbers needs no second check against the drawing.

⚠ FOR THE LOOK ONLY. The ring thicknesses, the shield's setback and the corner break are
proportions read off a 688ZZ, not a maker's drawing; the bushing's grooves are LM8UU's
catalogue positions scaled by length for any other size. Size pockets and seats on od / bore /
width, never on a face of these solids.

Both say what they are made of as they are made (cadkit.web.finishes): a project cannot show a
bearing as plastic by forgetting to name it.
"""
from __future__ import annotations

import cadquery as cq

# name -> (od, bore, width): deep-groove ball bearings, ISO sizes
BEARINGS = {
    "608": (22.0, 8.0, 7.0),         # the skate bearing
    "688": (16.0, 8.0, 5.0),
    "695": (13.0, 5.0, 4.0),
    "625": (16.0, 5.0, 5.0),
    "6809": (58.0, 45.0, 7.0),
}
# name -> (od, bore, length, groove spacing (outer faces), groove width, groove diameter)
BUSHINGS = {
    "LM8UU": (15.0, 8.0, 24.0, 17.5, 1.1, 14.3),
    "LM6UU": (12.0, 6.0, 19.0, 13.5, 1.1, 11.5),
    "LM10UU": (19.0, 10.0, 29.0, 22.0, 1.3, 18.0),
}


# A PRINTED PIN THROUGH A BEARING'S BORE: the pin is drawn this much OVER the bore. MEASURED, 2026-12-01,
# on 608s (bore 8.0), pins printed standing upright in PETG-GF on a 0.8 nozzle, 0.4 layers: drawn 8.0 the
# bearing went on "well" but loose, 8.1 still loose, 8.2 "fits great" (pushed on by hand, no play, comes
# off again). An upright printed cylinder comes out UNDER its drawn size, so the drawn pin is over the bore.
# ONE bore size and one material measured: for a much smaller or larger bore, or another material or
# nozzle, print a pin first.
PRINTED_PIN_OVER = 0.2


def printed_pin_d(size, over=PRINTED_PIN_OVER) -> float:
    """The diameter to DRAW an upright printed pin that a bearing's bore pushes onto: its bore +
    PRINTED_PIN_OVER (see there for what was measured). `size` is a name in BEARINGS or BUSHINGS'
    style tuple (od, bore, width)."""
    return _size(BEARINGS, size)[1] + over


def bearing_axle_l(size, count=1, shoulder_l=1.6, end_gap=0.2) -> float:
    """A bearing_axle's whole length: its shoulder and its pin."""
    return shoulder_l + count * _size(BEARINGS, size)[2] - end_gap


def bearing_axle(size, pnt=None, direction=None, count=1, shoulder_l=1.6, shoulder_d=None, end_gap=0.2,
                 screw=None, over=PRINTED_PIN_OVER) -> cq.Workplane:
    """THE PRINTED AXLE A BALL BEARING RUNS ON, to union onto the part that carries it: a SHOULDER
    that bears on the bearing's INNER race only, then a PIN the bore pushes onto (printed_pin_d: the
    measured fit). Axis +Z, the shoulder's root on z = 0 (bury that face in the part), or its root at
    `pnt` running along `direction`. Print it standing on its root: the fit was measured upright.

    count        bearings stacked on the pin
    shoulder_l   how far the shoulder stands the bearing off the part
    shoulder_d   default: half way across the bearing's ring section, inside its inner race's rim
    end_gap      the pin stops this short of the last bearing's far face, so whatever clamps the stack
                 (a screw's head, a nut, the facing axle of a second part) lands on the RACE, not the pin
    screw        a cadkit.fasteners spec: its round clearance hole (shaft_clr_d) down the middle, for the
                 screw that clamps the races. Cut it through the carrying part yourself; this one is the
                 axle's own length only

    The bearing's first face is then at z = shoulder_l: ball_bearing(size, <that point>, direction)."""
    od, bore, w = _size(BEARINGS, size)
    sd = shoulder_d if shoulder_d is not None else bore + 0.5 * (od - bore) / 2.0
    L = bearing_axle_l((od, bore, w), count, shoulder_l, end_gap)
    a = cq.Workplane("XY").circle(sd / 2.0).extrude(shoulder_l)
    a = a.union(cq.Workplane("XY").circle((bore + over) / 2.0).extrude(L))
    if screw is not None:
        a = a.cut(cq.Workplane("XY").workplane(offset=-0.01).circle(screw.shaft_clr_d / 2.0).extrude(L + 0.02))
    return _placed(a, pnt, direction)


def _size(table, what):
    if isinstance(what, str):
        key = what.upper().replace("ZZ", "").replace("-2RS", "")
        if key not in table:
            raise KeyError("%r is no size cadkit.bearings knows (%s): pass its dimensions as a tuple"
                           % (what, ", ".join(sorted(table))))
        return table[key]
    return tuple(float(v) for v in what)


def _placed(w, pnt, direction):
    """`w` (axis +Z from z = 0) with its z = 0 face at `pnt`, running on along `direction`."""
    if pnt is None and direction is None:
        return w
    from .fasteners import _rot_z_onto
    return _rot_z_onto(w, direction or (0, 0, 1)).translate(cq.Vector(*(pnt or (0, 0, 0))).toTuple())


def ball_bearing(size, pnt=None, direction=None) -> cq.Workplane:
    """A shielded (ZZ) deep-groove ball bearing as it looks: two rings with broken corners and a
    pressed shield set back between them on each face. `size` is a name in BEARINGS or
    (od, bore, width). Axis +Z from z = 0, or its first face at `pnt` running along `direction`."""
    od, bore, w = _size(BEARINGS, size)
    rb, R = bore / 2.0, od / 2.0
    t = R - rb
    ri, ro = rb + 0.26 * t, R - 0.24 * t          # the shield spans ri..ro
    c, s = min(0.3, 0.08 * t), 0.08 * w           # corner break; shield setback
    pts = [(rb + c, 0.0), (ri, 0.0), (ri, s), (ro, s), (ro, 0.0), (R - c, 0.0), (R, c),
           (R, w - c), (R - c, w), (ro, w), (ro, w - s), (ri, w - s), (ri, w),
           (rb + c, w), (rb, w - c), (rb, c)]
    from .web.finishes import made_of
    b = cq.Workplane("XZ").polyline(pts).close().revolve(360.0, (0, 0, 0), (0, 1, 0))
    return made_of(_placed(b, pnt, direction), "polished")


def linear_bushing(size, pnt=None, direction=None) -> cq.Workplane:
    """A linear ball bushing (LM..UU) as it looks: a steel sleeve with its two retaining-ring
    grooves and a seal set back in each end. `size` is a name in BUSHINGS or (od, bore, length)
    (grooves then at LM8UU's proportions). Axis +Z from z = 0, or placed as ball_bearing."""
    dims = _size(BUSHINGS, size)
    if len(dims) == 3:
        od, bore, L = dims
        k = L / 24.0
        gs, gw, gd = 17.5 * k, 1.1, od - 0.7
    else:
        od, bore, L, gs, gw, gd = dims
    rb, R, g = bore / 2.0, od / 2.0, gd / 2.0
    z0, z1 = (L - gs) / 2.0, (L + gs) / 2.0       # the grooves' outer faces
    c = min(0.3, 0.1 * (R - rb))
    s, rs = 0.03 * L, rb + 0.45 * (R - rb)        # the seals: set back, out to rs
    pts = [(rb, s), (rs, s), (rs, 0.0), (R - c, 0.0), (R, c),
           (R, z0), (g, z0), (g, z0 + gw), (R, z0 + gw),
           (R, z1 - gw), (g, z1 - gw), (g, z1), (R, z1),
           (R, L - c), (R - c, L), (rs, L), (rs, L - s), (rb, L - s)]
    from .web.finishes import made_of
    b = cq.Workplane("XZ").polyline(pts).close().revolve(360.0, (0, 0, 0), (0, 1, 0))
    return made_of(_placed(b, pnt, direction), "polished")


if __name__ == "__main__":
    import math
    bad = 0

    def check(what, ok):
        global bad
        print(("ok  " if ok else "BAD ") + what)
        bad += not ok

    for name, (od, bore, w) in BEARINGS.items():
        b = ball_bearing(name).val()
        bb = b.BoundingBox()
        tube = math.pi * (od ** 2 - bore ** 2) / 4.0 * w
        check("%s: inside its %g x %g x %g tube" % (name, od, bore, w),
              abs(bb.xlen - od) < 1e-6 and abs(bb.zmin) < 1e-6 and abs(bb.zmax - w) < 1e-6 and 0.8 * tube < b.Volume() <= tube)
        hole = cq.Workplane("XY").circle(bore / 2.0 - 0.01).extrude(w)
        check("%s: its bore is open" % name, not b.intersect(hole.val()).Solids())
    for name, (od, bore, L, *_g) in BUSHINGS.items():
        b = linear_bushing(name).val()
        bb = b.BoundingBox()
        tube = math.pi * (od ** 2 - bore ** 2) / 4.0 * L
        check("%s: inside its %g x %g x %g tube" % (name, od, bore, L),
              abs(bb.xlen - od) < 1e-6 and abs(bb.zmax - L) < 1e-6 and 0.8 * tube < b.Volume() <= tube)
    p = ball_bearing("608", (10.0, 20.0, 30.0), (1, 0, 0)).val().BoundingBox()
    check("placed: first face at the point, running along the direction",
          abs(p.xmin - 10.0) < 1e-6 and abs(p.xmax - 17.0) < 1e-6 and abs((p.ymin + p.ymax) / 2 - 20.0) < 1e-6
          and abs((p.zmin + p.zmax) / 2 - 30.0) < 1e-6)
    check("a printed pin for a 608 is drawn 8.2", abs(printed_pin_d("608") - 8.2) < 1e-9
          and abs(printed_pin_d((16.0, 8.0, 5.0), over=0.1) - 8.1) < 1e-9)
    ax = bearing_axle("608", count=2).val()
    ab = ax.BoundingBox()
    check("an axle for two 608s: 11.5 shoulder, 8.2 pin, 15.4 long",
          abs(ab.xlen - 11.5) < 1e-6 and abs(ab.zmax - 15.4) < 1e-6 and abs(bearing_axle_l("608", 2) - 15.4) < 1e-9)
    check("an axle's shoulder is on the inner race only (under the shield's ring)",
          bearing_axle("608").val().BoundingBox().xlen / 2.0 < 4.0 + 0.26 * 7.0)
    from cadkit.fasteners import M4 as _M4t
    hollow = bearing_axle("608", screw=_M4t).val()
    check("an axle with its screw's hole: open down the middle",
          not hollow.intersect(cq.Workplane("XY").circle(_M4t.shaft_clr_d / 2.0 - 0.05).extrude(7.0).val()).Solids())
    pa = bearing_axle("608", (10.0, 0.0, 0.0), (1, 0, 0)).val().BoundingBox()
    check("an axle placed: root at the point, running along the direction", abs(pa.xmin - 10.0) < 1e-6 and abs(pa.xmax - 18.4) < 1e-6)
    check("a size by its numbers", abs(ball_bearing((16.0, 8.0, 5.0)).val().BoundingBox().xlen - 16.0) < 1e-6)
    from cadkit.web.finishes import material_made
    check("says it is polished steel", material_made(ball_bearing("608").val().wrapped) == "polished")
    raise SystemExit(bad)
