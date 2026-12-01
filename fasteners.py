# -*- coding: utf-8 -*-
"""Shared fastener dimensions AND standard geometry for CadQuery projects.

Sized/drawn ONCE here so every project pulls the SAME numbers and the SAME
insert/screw geometry instead of keeping its own copy.

════════════════════════════════════════════════════════════════════════════
ONE APPROACH: self-tap now, heat-set insert later.
════════════════════════════════════════════════════════════════════════════
Every screw hole that threads into plastic is the same shape, at every size:

    mouth ─┬─ Ø insert_pilot_d × insert_depth   (empty pocket, waiting)
           └─ Ø selftap_d, continuing to `depth` (the screw bites HERE)

On the first build the pocket is just air and the screw self-taps its own
thread below it — no insert, no extra assembly step. When those plastic threads
eventually strip, melt a heat-set insert into the pocket that was there all
along and switch to it. No reprint, no redesign. That is `cut_anchor()`.

Sizes differ only by CONSTANTS, gathered in a `FastenerSpec` (M2, M4 below).
The geometry functions are generic and take a spec; the `cut_m2_*` / `cut_m4_*`
names are thin wrappers that bind the spec, kept so existing call sites and
other projects don't move.

Derived, not invented:
  * selftap_d  = screw_d + 0.2  — modelled 0.1 mm/side over the major Ø because
                 FDM holes print UNDERSIZE; the as-printed hole lands near the
                 major Ø, which is what lets the screw cut its own thread.
                 BUT ONLY A ROUND HOLE (along the build) prints undersize. A hole
                 SIDEWAYS to the build is a teardrop: its height is made by layers
                 and its peak is open, so it prints about as drawn -- at selftap_d a
                 CLEARANCE hole the screw slides through (public-steel-guitar's
                 counter yoke, 2026-11-10). So a sideways self-tap takes
                 selftap_td_d (default: holes.as_printed_d, selftap_d less
                 holes.TEARDROP_OVERSIZE -- the same 0.4 the M4 pocket measured).
                 tap_d(direction, print_up) picks; selftap_cutter uses it whenever
                 it is given print_up (anchor_cutter does NOT: its tail runs on past
                 an insert and stays selftap_d -- see there). Size a sideways self-tap
                 by hand (printable_bore, teardrop_hole) from spec.tap_d(...) too,
                 never from selftap_d.
  * shaft_clr_d= screw_d + 0.4  — 0.2 mm/side, screw spins free: the default. A size whose
                 PRINTED clearance was measured carries its own (M3: 3.7 round -- 3.6 gripped
                 the screw on the bench, 2026-11-17), and shaft_clr_td_d for a hole SIDEWAYS
                 to the build (a teardrop prints over). clr_d(direction, print_up) picks;
                 clearance_cutter / head_bore_cutter / insert_bore_cutter use it. CUT EVERY
                 SCREW'S FREE HOLE WITH THESE (user, 2026-11-17: "cutting holes for a given
                 screw thread, so we get consistent fit regardless of where the hole is").
  * min_bite    = 5 × pitch     — five engaged threads is the least worth
                 relying on. M2: 5×0.4 = 2.0. M4: 5×0.7 = 3.5.
  * anchor_min_wall = insert_depth + min_bite — SIZE WALLS/LUGS/BOSSES TO THIS.

════════════════════════════════════════════════════════════════════════════
DEVIATIONS — allowed, but you must say why (they are greppable).
════════════════════════════════════════════════════════════════════════════
The wall budget is insert_depth + min_bite. When a wall cannot afford both, you
drop ONE end — and each escape demands a written reason, so no compromise ships
silently:

  1. cut_anchor(..., pocket=False, reason="…")   keep the self-tap, forfeit the
     insert upgrade path. For walls too thin to hold the pocket at all.
  2. cut_insert_bore(..., reason="…")            keep the insert, forfeit the
     self-tap. Pocket + plain clearance beyond, which no screw can bite. For
     holes with < anchor_min_wall that must still take a real thread, and for
     SET SCREWS (which must never self-tap: they hold position under load).
  3. cut_anchor(..., short_bite="…")             an anchor whose bite lands
     under min_bite. Holds, but it is the weakest kind of joint here.

BEFORE deviating, try `cut_boss_anchor()` — grow a boss and MAKE the room. That
is not a deviation, and it is usually available.

Prefer measuring over trusting: `measured_bite(solid, …)` reports the real
self-tap length left in the finished solid. A nominal `depth` says nothing about
a through-bore crossing a thin wall — only the solid knows.

════════════════════════════════════════════════════════════════════════════
PRINT DIRECTION — pass the part's print_up and the hole shapes itself.
════════════════════════════════════════════════════════════════════════════
Every hole cutter takes `print_up`, the part's build direction as a vector. A
hole running ALONG it prints round and stays a plain bore; a hole SIDEWAYS or
oblique to it gets the peak `holes.teardrop_hole` sizes for its tilt — insert
pocket, self-tap and clearance alike. Cut with its part's print_up, a hole
follows the part if its print orientation ever changes. A step from a wide
bore to a narrow one drilled INTO the build (mouth on the bed side) is a flat
ceiling, so it also gets a 45 degree cone. print_up=None (the
default, so existing call sites are unchanged) draws the plain cylinder.

Import from the vendored package (no path hack — builds run via `-m` from the
project root, so `cadkit` is already importable):

    from cadkit.fasteners import M2, M4, cut_anchor, cut_boss_anchor, measured_bite
    from cadkit.fasteners import M2_SELFTAP_D, cut_m2_anchor, cut_m2_head_bore  # bound aliases
"""

import math
from dataclasses import dataclass
from typing import Optional

import cadquery as cq

from .web.finishes import made_of

try:
    from .holes import teardrop_hole
except ImportError:                    # run directly as a script
    from holes import teardrop_hole


# ════════════════════════════════════════════════════════════════════════════
# SPECS — the only thing that differs between sizes.
# ════════════════════════════════════════════════════════════════════════════
def _fit_d(round_d, td_d, direction, print_up):
    """A fit-sensitive hole's drawn Ø: `round_d` when it prints round, else `td_d` (measured), or
    holes.as_printed_d(round_d) when there is no measurement."""
    try:
        from .holes import as_printed_d, is_teardrop
    except ImportError:
        from holes import as_printed_d, is_teardrop
    if direction is None or print_up is None or not is_teardrop(direction, print_up):
        return round_d
    return td_d if td_d is not None else as_printed_d(round_d, direction, print_up)


@dataclass(frozen=True)
class FastenerSpec:
    """Everything the geometry below needs to draw one screw size."""
    name:           str
    screw_d:        float            # major thread Ø (nominal)
    pitch:          float            # thread pitch — sets min_bite
    selftap_d:      float            # modelled self-tap hole
    shaft_clr_d:    float            # clearance hole (screw spins free)
    insert_pilot_d: float            # heat-set insert pocket Ø, printed ROUND (along print_up)
    insert_depth:   float            # pocket DEPTH (>= insert_l)
    insert_l:       float            # physical insert LENGTH
    insert_bore_d:  float            # the dummy insert's through-bore Ø
    boss_prot:      float            # how far a thin-wall boss protrudes
    boss_wall:      float = 1.6      # material around the pocket in that boss: TWO BEADS
                                     # of the 0.8 nozzle these projects print with (user,
                                     # 2026-09-17: a zplate boss came out 1.0 thick and
                                     # broke the rule). 1.0 was neither tier -- over the
                                     # one-bead floor, under the two-bead quality size
                                     # every other printed wall in the library targets.
    # THE POCKET TAKES A DIFFERENT Ø WHEN IT IS TEARDROPPED (user, 2026-10-28). A pocket along
    # the build prints round and comes out UNDER its drawn Ø (M4 had to go 6.0 -> 6.1 to let the
    # insert drop in); a pocket sideways to the build prints as a teardrop, whose layer-made
    # sides come out OVER, and at 6.1 the keyhead's height-screw inserts dropped in loose. None:
    # the same Ø both ways. Use pilot_d() to pick.
    insert_pilot_td_d: Optional[float] = None
    # THE SELF-TAP HOLE TOO (user, 2026-11-10: "teardrops print with larger clearance than perfect
    # holes"): selftap_d relies on a round hole printing under; a teardrop does not, and at
    # selftap_d an M3 slid straight through one. None: holes.as_printed_d(selftap_d), as for
    # every fit-sensitive hole. Use tap_d() to pick.
    selftap_td_d: Optional[float] = None
    # THE CLEARANCE SIDEWAYS (a teardrop): None = shaft_clr_d both ways (as ever). Use clr_d().
    shaft_clr_td_d: Optional[float] = None
    # THE INSERT ITSELF, apart from its pocket: OD over the knurl (None: the smaller pocket Ø,
    # the historic dummy), and the validated ROUND pocket Ø when it is fitted AS A NUT (slid in
    # by hand, held by the screw, never melted; None: insert_od + NUT_SLIP). See FITTED INSERTS.
    insert_od:      Optional[float] = None
    insert_nut_d:   Optional[float] = None
    # ITS KNURLED LENGTH: the rest of insert_l is a plain pilot (the end that goes into a
    # heat-set pocket first). None: knurled all along. Only the knurl needs plastic round it
    # when the insert is a NUT (knurl_only=).
    insert_knurl_l: Optional[float] = None
    head_recess_d:  Optional[float] = None   # cap-head counterbore (None = headless)
    head_recess_h:  Optional[float] = None
    screw_l:        Optional[float] = None   # dummy screw length, if modelled

    @property
    def min_bite(self) -> float:
        """Shortest self-tap worth relying on: five engaged threads."""
        return 5.0 * self.pitch

    @property
    def anchor_min_wall(self) -> float:
        """Material an anchor wants: the pocket, plus a real bite under it."""
        return self.insert_depth + self.min_bite

    @property
    def boss_od(self) -> float:
        return self.insert_pilot_d + 2.0 * self.boss_wall

    def tap_d(self, direction=None, print_up=None) -> float:
        """The self-tap hole's Ø for a hole along `direction` in a part printing along
        `print_up`: selftap_d when it prints round (along the build, or either None), the
        teardrop's selftap_td_d (default holes.as_printed_d) when it is sideways."""
        return _fit_d(self.selftap_d, self.selftap_td_d, direction, print_up)

    def clr_d(self, direction=None, print_up=None) -> float:
        """THE screw's free hole for a hole along `direction` in a part printing along `print_up`:
        shaft_clr_d round (along the build, or either None), shaft_clr_td_d sideways when the spec
        has one (else shaft_clr_d: a clearance is not a fit, the teardrop's over-print is free)."""
        try:
            from .holes import is_teardrop
        except ImportError:
            from holes import is_teardrop
        if self.shaft_clr_td_d is not None and direction is not None and print_up is not None                 and is_teardrop(direction, print_up):
            return self.shaft_clr_td_d
        return self.shaft_clr_d

    def pilot_d(self, direction=None, print_up=None) -> float:
        """The insert pocket's Ø for a hole along `direction` in a part printing along
        `print_up`: insert_pilot_d when it prints round (along the build, or print_up None),
        insert_pilot_td_d when it is teardropped (see that field)."""
        return _fit_d(self.insert_pilot_d, self.insert_pilot_td_d, direction, print_up)

    def insert_pocket_d(self, mode, direction=None, print_up=None, material=None) -> float:
        """THE ONE PLACE an insert's pocket Ø comes from (see FITTED INSERTS): HEAT_SET -> pilot_d
        (the drop-in pocket the iron melts it home from), NUT -> the slide-in pocket, insert_nut_d
        (default insert_od + NUT_SLIP) round, holes.as_printed_d of it sideways, adjusted for the
        part's `material` by NUT_MATERIAL_ADJ (the nut fit was measured in PETG-GF)."""
        if mode == HEAT_SET:
            return self.pilot_d(direction, print_up)
        if mode == NUT:
            od = self.insert_od if self.insert_od is not None else self.insert_pilot_d
            nut_d = self.insert_nut_d if self.insert_nut_d is not None else od + NUT_SLIP
            nut_d += NUT_MATERIAL_ADJ.get((material or "").lower(), 0.0)
            return _fit_d(nut_d, None, direction, print_up)
        raise ValueError("insert mode %r: HEAT_SET or NUT" % (mode,))


# ════════════════════════════════════════════════════════════════════════════
# FITTED INSERTS — one pocket rule per MODE (user, 2026-11-17: "fitted inserts should be done
# via cadkit and have a parameter for whether they are acting as nuts or heat set ... so it's
# impossible ... that two M3 inserts have different size holes"; and the insert is RENDERED only
# by fitted_insert()). Cut every pocket with fitted_insert_cutter(spec, ..., mode) and draw every
# insert with fitted_insert(spec, ...): never a hand-rolled cylinder.
#   HEAT_SET  the insert drops into its pocket and the iron melts it home: spec.pilot_d
#             (validated: M4 6.1 round / 5.7 teardrop; M3 4.75 round: 4.8 nearly perfect, bench 2026-11-17).
#   NUT       slid in by hand, never melted, the screw pulls it onto a face: insert_nut_d round
#             (validated: M3 5.5, the collar clamps 2026-11-16), as_printed_d of it sideways.
# ════════════════════════════════════════════════════════════════════════════
HEAT_SET = "heat_set"
NUT = "nut"
NUT_SLIP = 0.8          # a nut pocket over the insert's OD when the spec has no measured one
NUT_END_SLIP = 0.3      # a nut pocket's depth over the insert's length (it slides home)
# A NUT pocket's Ø by the part's material, over the measured (PETG-GF) fit. PCTG -0.1 (user,
# 2026-11-24: the collar's M3 inserts at 5.5 "a hair too loose", they spin; "use this for all nut
# style inserts in PCTG"). Pass material= to insert_pocket_d / fitted_insert_cutter.
NUT_MATERIAL_ADJ = {"pctg": -0.1}


# M2 cap screw + McMaster 94459A110 heat-set insert.
M2 = FastenerSpec(
    name="M2", screw_d=2.0, pitch=0.4,
    selftap_d=2.2, shaft_clr_d=2.4,
    insert_pilot_d=3.3, insert_depth=3.5, insert_l=2.5, insert_bore_d=2.0,
    boss_prot=5.5,
    head_recess_d=4.1, head_recess_h=2.0,
)

# M4 set screw + heat-set insert. Headless (a set screw has no cap head);
# insert_depth == insert_l. A set screw must NEVER self-tap — it holds position under
# load — so M4 holes legitimately use cut_insert_bore(reason=...), the sanctioned
# deviation.
# THE POCKET IS 6.1, NOT 6.0 (user, 2026-10-20: "the fitted insert just doesn't slide
# into its pilot hole"). 6.0 was the insert's own size, no margin, and a printed hole
# comes out under its drawn size; the insert has to drop in before it is melted home.
# ...BUT ONLY ROUND: TEARDROPPED IT IS 5.7 (user, 2026-10-28: the keyhead's height-screw inserts,
# pockets sideways to the build, "go in too loose" at 6.1; 2026-10-30: still too loose at 6.0; 2026-11-02: still too loose at 5.9;
# 2026-11-05: an overtightened keyhead height screw pulled its 5.8 insert out of the plastic -- 5.7, the
# default for every teardropped pocket. It no longer drops in: start it square with the iron).
M4 = FastenerSpec(
    name="M4", screw_d=4.0, pitch=0.7,
    selftap_d=4.2, shaft_clr_d=4.7, shaft_clr_td_d=4.4,   # printed ROUND (along the build) 4.4 came out
                                    # under the thread's 3.9: the screw had to be threaded through (user,
                                    # 2026-12-01, the drill press's roller pins). 4.7 is M3's measured rule
                                    # (3.7: nominal + 0.7); sideways it stays the 4.4 that has been passing
    insert_pilot_d=6.1, insert_depth=5.0, insert_l=4.7, insert_bore_d=4.4,
    boss_prot=6.0, insert_pilot_td_d=5.7,
    # THE PART: McMaster 94459A150, its drawing (read 2026-12-01): 4.7 long, 6.3 over the knurl,
    # a 5.5 plain pilot. The drawing does not give the knurl's length, and draws the pilot
    # shorter than it is: by caliper (user, 2026-12-01) the knurl is 3.0, the pilot 1.6, 4.6 in
    # all. insert_l stays the published 4.7 (the envelope). insert_nut_d pins the nut pocket at the 6.9 that has been fitting (it was
    # insert_pilot_d + NUT_SLIP before the part's own OD was written down).
    insert_od=6.3, insert_nut_d=6.9, insert_knurl_l=3.0,
    head_recess_d=None, head_recess_h=None, screw_l=10.0,
)


# M3 cap screw + McMaster 94459A130 brass insert (OD 4.7 over the knurl, 4.3 long). Heat-set it
# drops into a 4.75 round pocket (user, 2026-11-17: the 4.0 pilot "much too small"; 4.8 "nearly perfect" -- 0.05 under it, the guide end still slides in and the knurl bites a touch more);
# as a nut it slides into 5.5 round, 5.1 teardrop (user, 2026-11-16, the collar clamps).
M3 = FastenerSpec(
    name="M3", screw_d=3.0, pitch=0.5,
    selftap_d=3.2, shaft_clr_d=3.7, shaft_clr_td_d=3.4,   # printed: 3.6 round gripped the screw
                                                        # (bench 2026-11-17); 3.4 sideways is free
    insert_pilot_d=4.75, insert_depth=4.3, insert_l=4.3, insert_bore_d=3.0,   # the bore at the
                                    # screw's major: a drawn screw through it does not overlap
    boss_prot=5.0, insert_od=4.7, insert_nut_d=5.5,
    head_recess_d=None, head_recess_h=None,
)


# ── Flat constant aliases (legacy; every project already imports these) ──────
M2_SCREW_D         = M2.screw_d
M2_SELFTAP_D       = M2.selftap_d
M2_SHAFT_CLR_D     = M2.shaft_clr_d
M2_HEAD_RECESS_D   = M2.head_recess_d
M2_HEAD_RECESS_H   = M2.head_recess_h
M2_INSERT_PILOT_D  = M2.insert_pilot_d
M2_INSERT_DEPTH    = M2.insert_depth
M2_INSERT_L        = M2.insert_l
M2_MIN_BITE        = M2.min_bite            # 2.0
M2_ANCHOR_MIN_WALL = M2.anchor_min_wall     # 5.5

M4_SCREW_D          = M4.screw_d
M4_SCREW_L          = M4.screw_l            # 10.0
M4_SELFTAP_D        = M4.selftap_d
M4_SHAFT_CLR_D      = M4.shaft_clr_d
M4_INSERT_D         = M4.insert_pilot_d     # historic name for the pocket Ø
M4_INSERT_L         = M4.insert_l
M4_INSERT_BOSS_PROT = M4.boss_prot
M4_MIN_BITE         = M4.min_bite           # 3.5
M4_ANCHOR_MIN_WALL  = M4.anchor_min_wall    # 8.5


# ════════════════════════════════════════════════════════════════════════════
# PRIMITIVES
# ════════════════════════════════════════════════════════════════════════════
# Holes take a direction VECTOR (it matches how a hole is actually drilled).
# Lengths measure from the nominal mouth face; `overshoot` extends the cutter
# backwards OUT of the material (dodging coincident-face booleans) without
# moving any real feature.

def _cyl(d, h, pnt, direction):
    return cq.Solid.makeCylinder(d / 2.0, h, cq.Vector(*pnt), cq.Vector(*direction))


def _bore(d, h, pnt, direction, print_up=None):
    """A HOLE of Ø d × h (see PRINT DIRECTION): the plain cylinder when print_up
    is None or the hole runs along it, otherwise holes.teardrop_hole's shape."""
    if print_up is None:
        return _cyl(d, h, pnt, direction)
    a, u = _unit(direction), _unit(print_up)
    if abs(a.dot(u)) > 1.0 - 1e-9:
        return _cyl(d, h, pnt, direction)
    return teardrop_hole(d, h, tuple(pnt), a.toTuple(), u.toTuple()).val()


def _step(big_d, small_d, pnt, direction, print_up=None):
    """Where a wide bore (a pocket, a head recess) steps down to a narrower one at
    `pnt`, drilled along `direction`. Drilled INTO the build (the mouth on the bed
    side), that step is a flat ceiling over the wide bore, so it gets a 45 degree
    cone down to the narrow one: the insert or the head still seats on its rim.
    Otherwise (sideways, drilled from the top, no print_up) the step prints as it is
    and this adds nothing (None)."""
    if print_up is None or big_d <= small_d:
        return None
    a, u = _unit(direction), _unit(print_up)
    if a.dot(u) <= 1e-9:
        return None
    h = (big_d - small_d) / 2.0
    return cq.Solid.makeCone(big_d / 2.0, small_d / 2.0, h, cq.Vector(*pnt), a)


def _with_step(bore, big_d, small_d, pnt, direction, print_up):
    cone = _step(big_d, small_d, pnt, direction, print_up)
    return bore if cone is None else bore.fuse(cone)


def _unit(direction):
    return cq.Vector(*direction).normalized()


def _back(pnt, direction, overshoot):
    """`pnt` moved `overshoot` backwards along -direction (out of the material)."""
    return (cq.Vector(*pnt) - _unit(direction).multiply(overshoot)).toTuple()


def _fwd(pnt, direction, dist):
    return (cq.Vector(*pnt) + _unit(direction).multiply(dist)).toTuple()


def _dir_from(axis, deg):
    """The direction local +Z maps to under the legacy (axis, deg) rotation."""
    v = cq.Workplane(obj=_cyl(0.001, 1.0, (0, 0, 0), (0, 0, 1))).rotate((0, 0, 0), axis, deg)
    b = v.val().BoundingBox()
    return _unit((b.xmax + b.xmin, b.ymax + b.ymin, b.zmax + b.zmin))


def _oriented(s, axis, deg, pt):
    return s.rotate((0, 0, 0), axis, deg).translate(pt)


# ════════════════════════════════════════════════════════════════════════════
# CUTTERS — each returns the bare solid; each has a `cut_*` sibling.
# ════════════════════════════════════════════════════════════════════════════
def pocket_cutter(spec, pnt, direction, overshoot=0.0, print_up=None):
    """The heat-set insert pocket alone: Ø insert_pilot_d × insert_depth."""
    mouth = _back(pnt, direction, overshoot)
    return cq.Workplane(obj=_bore(spec.pilot_d(direction, print_up),
                                  spec.insert_depth + overshoot, mouth, direction, print_up))


def selftap_cutter(spec, pnt, direction, length, overshoot=0.0, print_up=None):
    """The self-tap bore — the screw cuts its own thread in this. Ø spec.tap_d(): selftap_d
    round, the smaller teardrop size when sideways to print_up."""
    mouth = _back(pnt, direction, overshoot)
    return cq.Workplane(obj=_bore(spec.tap_d(direction, print_up), length + overshoot, mouth,
                                  direction, print_up))


def clearance_cutter(spec, pnt, direction, length, overshoot=0.0, print_up=None):
    """Ø shaft_clr_d bore — the screw spins free (it threads in the FAR part)."""
    mouth = _back(pnt, direction, overshoot)
    return cq.Workplane(obj=_bore(spec.clr_d(direction, print_up), length + overshoot, mouth, direction,
                                  print_up))


def head_bore_cutter(spec, pnt, direction, clr_len, overshoot=0.0, print_up=None):
    """Cap-head counterbore + shaft clearance, both opening at the mouth."""
    if spec.head_recess_d is None:
        raise ValueError("%s is headless (a set screw) — it has no head recess."
                         % spec.name)
    mouth = _back(pnt, direction, overshoot)
    recess = _bore(spec.head_recess_d, spec.head_recess_h + overshoot, mouth, direction,
                   print_up)
    clr = _bore(spec.clr_d(direction, print_up), clr_len + overshoot, mouth, direction, print_up)
    cut = _with_step(recess.fuse(clr), spec.head_recess_d, spec.clr_d(direction, print_up),
                     _fwd(pnt, direction, spec.head_recess_h), direction, print_up)
    return cq.Workplane(obj=cut)


def counterbore_cutter(big_d, big_h, small_d, small_len, pnt, direction,
                       print_up=None, overshoot=0.0):
    """A WIDE bore stepping down to a NARROW one at depth `big_h` -- a screw-head pocket
    over its shaft clearance -- both opening at the mouth `pnt` and running `direction`.

    THE POINT IS THE PRINT CHECK. Drilled INTO the build (mouth on the bed side), the step
    between the two diameters is a flat annular CEILING over the wide bore, and it prints as
    a bridge over air; `_step` turns it into a 45 degree cone, and the head still seats on
    its rim. Drilled the other way, or sideways, or with no print_up declared, the step
    prints as it is and nothing is added. Both bores are teardropped when the axis runs
    across the build, by the same `_bore` every other hole in this module uses.

    Diameters are the CALLER's, not a spec's: button heads, shoulder screws and dowels all
    land here, and FastenerSpec only carries a cap-head recess (head_bore_cutter is the
    spec-driven version of this for the fasteners that have one)."""
    steps = [(big_d, big_h)] + ([(small_d, small_len - big_h)] if small_len > big_h else [])
    return stepped_bore_cutter(steps, pnt, direction, print_up, overshoot)


def stepped_bore_cutter(steps, pnt, direction, print_up=None, overshoot=0.0):
    """ANY HOLE THAT CHANGES DIAMETER: `steps` is [(d, length), ...] from the mouth `pnt`
    inward along `direction` -- a head recess, an insert pocket, a clearance, as many as
    the hole has. Every step DOWN in diameter is coned at 45 degrees (`_step`) where it
    would print as a flat ring ceiling; a step up prints as a floor and is left square.

    WHY (2026-11-05): an endplate's side screws were drawn as three hand-chained
    `.circle().extrude()` bores -- recess, heat-set pocket, clearance -- along the build
    direction, and both rings printed as ceilings over air. Every cutter in this module
    cones its own step; a hole they do not cover goes through here, never hand-chained.
    Pass `print_up`: without it nothing can be coned (and a sideways hole is not
    teardropped)."""
    if not steps or any(d <= 0 or h <= 0 for d, h in steps):
        raise ValueError("stepped_bore_cutter: every step needs a positive (d, length)")
    cut, at = None, 0.0
    for k, (d, h) in enumerate(steps):
        back = overshoot if k == 0 else 0.01        # each bore laps the last: no coincident faces
        b = _bore(d, h + back, _back(_fwd(pnt, direction, at), direction, back), direction, print_up)
        cut = b if cut is None else cut.fuse(b)
        at += h
        if k + 1 < len(steps):
            cut = _with_step(cut, d, steps[k + 1][0], _fwd(pnt, direction, at), direction, print_up)
    return cq.Workplane(obj=cut)


def anchor_cutter(spec, pnt, direction, depth, pocket=True, overshoot=0.0,
                  reason=None, short_bite=None, print_up=None):
    """THE standard hole — self-tap now, heat-set insert later.

    Ø selftap_d running `depth` from the mouth `pnt` along `direction`, plus a
    concentric Ø insert_pilot_d × insert_depth pocket opening at the SAME mouth.
    `depth` is the full bore depth from the mouth face, pocket included, so the
    self-tapping length is (depth - insert_depth).

    The mouth is the face the INSERT enters — usually also the screw's entry
    face, but in a pinch clamp the screw arrives from the opposite side.

    Deviations must be justified in words (see module docstring):
      pocket=False  -> requires reason="…"
      bite<min_bite -> requires short_bite="…"
    """
    if depth <= 0:
        raise ValueError("anchor_cutter(%s): depth must be > 0, got %r"
                         % (spec.name, depth))
    if not pocket:
        if not reason:
            raise ValueError(
                "anchor_cutter(%s): pocket=False forfeits the heat-set-insert "
                "upgrade path. That is a last resort — pass reason='…' saying why "
                "the pocket will not fit (e.g. 'floor thinner than the pocket'). "
                "Try cut_boss_anchor() first: grow a boss and make the room."
                % spec.name)
        return selftap_cutter(spec, pnt, direction, depth, overshoot, print_up)

    bite = depth - spec.insert_depth
    if bite <= 0:
        raise ValueError(
            "anchor_cutter(%s): depth %.2f <= insert_depth %.2f — the pocket "
            "would consume the whole bore, leaving nothing to self-tap. Deepen "
            "the hole, grow a boss (cut_boss_anchor), or pass pocket=False with "
            "a reason." % (spec.name, depth, spec.insert_depth))
    if bite < spec.min_bite and not short_bite:
        raise ValueError(
            "anchor_cutter(%s): only %.2f mm of self-tap below the pocket "
            "(min_bite = %.2f = 5 threads). Give the wall %.2f mm "
            "(anchor_min_wall), grow a boss (cut_boss_anchor), or acknowledge it "
            "with short_bite='…' explaining why the thin bite is acceptable."
            % (spec.name, bite, spec.min_bite, spec.anchor_min_wall))

    mouth = _back(pnt, direction, overshoot)
    # THE TAIL PAST THE POCKET STAYS selftap_d, even sideways (unlike selftap_cutter's tap_d):
    # an anchor is drawn for its INSERT, the state the assemblies model, and past the insert
    # the screw only runs on -- tap_d's teardrop size is under the screw's major and buried
    # the output board's M4 3.4 mm3 in public-steel-guitar's bridge endplate (lead's gate,
    # 2026-11-10). So a SIDEWAYS anchor self-taps loosely before its insert goes in: fit the
    # insert, or use selftap_cutter where the screw must cut its own thread.
    td = spec.selftap_d
    bore = _bore(td, depth + overshoot, mouth, direction, print_up)
    pd = spec.pilot_d(direction, print_up)
    bore = bore.fuse(_bore(pd, spec.insert_depth + overshoot, mouth, direction, print_up))
    bore = _with_step(bore, pd, td,
                      _fwd(pnt, direction, spec.insert_depth), direction, print_up)
    return cq.Workplane(obj=bore)


def insert_bore_cutter(spec, pnt, direction, clr_len, overshoot=0.0, reason=None,
                       print_up=None):
    """DEVIATION — insert MANDATORY, no self-tap fallback.

    Pocket at the mouth, then Ø shaft_clr_d *clearance* running `clr_len` further
    (measured from the pocket's inner end). The screw threads into the melted-in
    insert; the clearance beyond is not something a screw can bite. Correct where
    the screw must pull two lugs together, where it passes on into a far part, or
    for a SET SCREW (which must not self-tap). Requires reason='…'.
    """
    if not reason:
        raise ValueError(
            "insert_bore_cutter(%s): this hole REQUIRES a heat-set insert from "
            "day one — there is no self-tap fallback. Prefer cut_anchor(). If you "
            "truly need it, pass reason='…' (e.g. 'set screw: must not self-tap', "
            "or 'only 3.6 mm of wall')." % spec.name)
    mouth = _back(pnt, direction, overshoot)
    inner = _fwd(pnt, direction, spec.insert_depth)
    pd = spec.pilot_d(direction, print_up)
    pocket = _bore(pd, spec.insert_depth + overshoot, mouth, direction, print_up)
    clr = _bore(spec.clr_d(direction, print_up), clr_len, inner, direction, print_up)
    cut = _with_step(pocket.fuse(clr), pd, spec.clr_d(direction, print_up), inner,
                     direction, print_up)
    return cq.Workplane(obj=cut)


# --- `cut_*` siblings: apply the cutter to a workplane. ----------------------
def cut_pocket(spec, w, pnt, direction, overshoot=0.0, print_up=None):
    return w.cut(pocket_cutter(spec, pnt, direction, overshoot, print_up))


def cut_selftap(spec, w, pnt, direction, length, overshoot=0.0, print_up=None):
    return w.cut(selftap_cutter(spec, pnt, direction, length, overshoot, print_up))


def cut_clearance(spec, w, pnt, direction, length, overshoot=0.0, print_up=None):
    return w.cut(clearance_cutter(spec, pnt, direction, length, overshoot, print_up))


def cut_head_bore(spec, w, pnt, direction, clr_len, overshoot=0.0, print_up=None):
    return w.cut(head_bore_cutter(spec, pnt, direction, clr_len, overshoot, print_up))


def cut_counterbore(w, big_d, big_h, small_d, small_len, pnt, direction,
                    print_up=None, overshoot=0.0):
    """counterbore_cutter, cut from `w`."""
    return w.cut(counterbore_cutter(big_d, big_h, small_d, small_len, pnt, direction,
                                    print_up, overshoot))


def cut_anchor(spec, w, pnt, direction, depth, pocket=True, overshoot=0.0,
               reason=None, short_bite=None, print_up=None):
    return w.cut(anchor_cutter(spec, pnt, direction, depth, pocket, overshoot,
                               reason, short_bite, print_up))


def cut_insert_bore(spec, w, pnt, direction, clr_len, overshoot=0.0, reason=None,
                    print_up=None):
    return w.cut(insert_bore_cutter(spec, pnt, direction, clr_len, overshoot, reason,
                                    print_up))


def anchor_bite(spec, depth):
    """Nominal self-tap length below the pocket. See measured_bite() for the truth."""
    return depth - spec.insert_depth


# ════════════════════════════════════════════════════════════════════════════
# BOSSES — grow material instead of deviating. Try this FIRST.
# ════════════════════════════════════════════════════════════════════════════
def cut_boss_anchor(spec, w, pt, direction, depth=None, print_up=None):
    """Where the wall is too thin, add a protruding boss and put a standard
    ANCHOR in it. `direction` points INTO the material (the screw's travel);
    the boss protrudes boss_prot backwards from `pt`, so the pocket opens on
    the boss's outer face and the self-tap runs on toward the tip.

    This is the preferred answer to a thin wall — it makes the room rather than
    forfeiting the pocket or the bite. Default depth = boss_prot (>= anchor_min
    _wall for both specs, so the bite always clears min_bite)."""
    bp = spec.boss_prot
    if depth is None:
        depth = bp
    base = _back(pt, direction, bp)
    w = w.union(cq.Workplane(obj=_cyl(spec.boss_od, bp, base, direction)))
    return cut_anchor(spec, w, base, direction, depth, print_up=print_up)


def cut_boss_insert_bore(spec, w, pt, direction, clr_len, reason=None, print_up=None):
    """Thin-wall boss hosting an insert-MANDATORY bore (pocket + clearance to the
    working tip). This is the SET-SCREW shape. Requires reason='…' like any
    insert-mandatory hole."""
    bp = spec.boss_prot
    base = _back(pt, direction, bp)
    w = w.union(cq.Workplane(obj=_cyl(spec.boss_od, bp, base, direction)))
    w = w.cut(pocket_cutter(spec, base, direction, print_up=print_up))
    if not reason:
        raise ValueError(
            "cut_boss_insert_bore(%s): insert-mandatory. Pass reason='…', or use "
            "cut_boss_anchor() for the standard self-tap+pocket boss." % spec.name)
    inner = _fwd(base, direction, spec.insert_depth)
    return w.cut(cq.Workplane(obj=_bore(spec.clr_d(direction, print_up), clr_len, inner, direction,
                                        print_up)))


# ════════════════════════════════════════════════════════════════════════════
# DUMMIES — fit-check only. They go in the assembly, never in a part STEP.
# ════════════════════════════════════════════════════════════════════════════
def insert(spec):
    """Dummy heat-set insert: a TUBE (Ø insert_bore_d bore) × insert_l, axis +Z, top at
    z=0 (extends -Z). Drawn at the SMALLER of the spec's two pocket Ø (round and
    teardropped, see pilot_d), so it fits whichever pocket it is seated in -- a dummy at
    the round 6.1 overlapped every teardropped 6.0 pocket by the same 3.7 mm^3 (2026-10-28).
    The dummy does not know its pocket's print direction, and needs not: it is the
    insert's envelope, which the smaller pocket is sized to."""
    od = min(spec.insert_pilot_d, spec.insert_pilot_td_d or spec.insert_pilot_d)
    if spec.insert_od is not None:          # the real insert, still inside its smallest pocket
        od = min(od, spec.insert_od)
    body = cq.Workplane(obj=_cyl(od, spec.insert_l,
                                 (0, 0, -spec.insert_l), (0, 0, 1)))
    bore = cq.Workplane(obj=_cyl(spec.insert_bore_d, spec.insert_l + 2,
                                 (0, 0, -spec.insert_l - 1), (0, 0, 1)))
    # ITS LOOK (cadkit.mesh_parts): the knurl and the thread inside, over the plain tube
    from .mesh_parts import insert_mesh, with_mesh
    return with_mesh(made_of(body.cut(bore), "brass"),
                     insert_mesh(spec.screw_d, spec.pitch, od, spec.insert_l, knurl_l=spec.insert_knurl_l))


def fitted_insert_cutter(spec, pnt, direction, mode, depth=None, overshoot=0.0, print_up=None,
                         roof=True, material=None, knurl_only=False):
    """THE insert pocket (see FITTED INSERTS): Ø spec.insert_pocket_d(mode, ...) from the mouth
    `pnt` into the part along `direction`, `depth` deep (default: insert_depth heat-set,
    insert_l + NUT_END_SLIP as a nut). roof=True closes a pocket drilled INTO the build with a
    45 degree cone to a point (no flat ceiling): cut the screw's own hole on past it after."""
    if depth is None:
        depth = spec.insert_depth if mode == HEAT_SET else nut_depth(spec, knurl_only)
    d = spec.insert_pocket_d(mode, direction, print_up, material)
    mouth = _back(pnt, direction, overshoot)
    out = _bore(d, depth + overshoot, mouth, direction, print_up)
    if roof:
        cone = _step(d, 0.0, _fwd(pnt, direction, depth - 0.01), direction, print_up)
        if cone is not None:
            out = out.fuse(cone)
    return cq.Workplane(obj=out)


def cut_fitted_insert(spec, w, pnt, direction, mode, depth=None, overshoot=0.0, print_up=None,
                      roof=True, material=None):
    return w.cut(fitted_insert_cutter(spec, pnt, direction, mode, depth, overshoot, print_up, roof,
                                      material))


def nut_depth(spec, knurl_only=False):
    """A NUT pocket's depth: the insert's length and its slip, or with knurl_only just its KNURL
    and the slip (user, 2026-12-01: only the knurl needs plastic round it; the plain pilot stands
    out of the mouth, so the part round a nut can be that much shorter)."""
    k = spec.insert_knurl_l if knurl_only and spec.insert_knurl_l else spec.insert_l
    return k + NUT_END_SLIP


def fitted_insert(spec, pnt, direction, knurl_only=False):
    """THE insert as drawn everywhere (see FITTED INSERTS): its mouth end at `pnt`, running
    `direction` into the part -- the same (pnt, direction) its pocket was cut with. Heat-set or
    nut, it is the same brass part, its PILOT the deep end (what goes into a heat-set pocket
    first). knurl_only: the nut of a knurl_only pocket, turned round -- its knurled end on the
    pocket floor, its pilot standing out of the mouth."""
    if not knurl_only:
        return seated_insert(spec, pnt, direction)
    from .mesh_parts import placed
    u = _unit(direction)
    back = (-u.x, -u.y, -u.z)
    at = (cq.Vector(*pnt) + u * (nut_depth(spec, True) - spec.insert_l)).toTuple()
    return placed(insert(spec), lambda w: _rot_z_onto(w, back).translate(at))


def _rot_z_onto(shape, direction):
    v = _unit(direction)
    z = cq.Vector(0, 0, 1)
    axis = z.cross(v)
    ang = math.degrees(math.acos(max(-1.0, min(1.0, z.dot(v)))))
    if axis.Length > 1e-9:
        return shape.rotate((0, 0, 0), axis.toTuple(), ang)
    if z.dot(v) < 0:
        return shape.rotate((0, 0, 0), (1, 0, 0), 180.0)
    return shape


def seated_insert(spec, pnt, direction):
    """The insert dummy seated in the pocket of a cut_anchor / cut_insert_bore at
    the SAME (pnt, direction): it fills the pocket from the mouth inward."""
    from .mesh_parts import placed
    return placed(insert(spec), lambda w: _rot_z_onto(w.translate((0, 0, spec.insert_l)), direction)
                  .translate(cq.Vector(*pnt).toTuple()))


def boss_insert(spec, pt, direction):
    """The insert dummy seated in a cut_boss_* pocket (SAME pt/direction)."""
    from .mesh_parts import placed
    return placed(insert(spec), lambda w: _rot_z_onto(
        w.translate((0, 0, -spec.boss_prot + spec.insert_l)), direction).translate(cq.Vector(*pt).toTuple()))


def screw(spec, length=None):
    """Dummy headless screw, axis Z, top at z=0 (extends -Z), 2 mm hex socket."""
    length = length or spec.screw_l
    if length is None:
        raise ValueError("screw(%s): no screw_l in the spec; pass length=" % spec.name)
    body = cq.Workplane(obj=_cyl(spec.screw_d, length, (0, 0, -length), (0, 0, 1)))
    hexd = 2.0 / math.cos(math.radians(30))
    socket = cq.Workplane("XY").polygon(6, hexd).extrude(-3.0).translate((0, 0, 0.5))
    return made_of(body.cut(socket), "steel")


def headed_screw(spec, length, head_d, head_h, socket_af=2.0, socket_depth=None):
    """Dummy HEADED cap screw (button/socket head), axis Z, HEAD TOP at z=0,
    shank extends -Z. Unlike headless `screw()`, this one has a head disk
    (Ø head_d × head_h at z in [-head_h, 0]) with the drive HEX SOCKET sunk into
    the head TOP (across-flats socket_af) — so the socket is never buried when
    the head seats in a counterbore. The Ø screw_d × length shank hangs below
    (z in [-head_h-length, -head_h]). Translate so the head top lands where you
    want it (e.g. the counterbore mouth)."""
    if length is None or length <= 0:
        raise ValueError("headed_screw(%s): length must be > 0, got %r"
                         % (spec.name, length))
    if head_d <= spec.screw_d or head_h <= 0:
        raise ValueError("headed_screw(%s): head_d must exceed screw_d and head_h > 0"
                         % spec.name)
    body = _cyl(head_d, head_h, (0, 0, -head_h), (0, 0, 1))
    body = body.fuse(_cyl(spec.screw_d, length, (0, 0, -head_h - length), (0, 0, 1)))
    depth = socket_depth if socket_depth else max(0.6, 0.6 * head_h)
    hexd = socket_af / math.cos(math.radians(30))
    socket = cq.Workplane("XY").polygon(6, hexd).extrude(-depth).translate((0, 0, 0.01))
    # ITS LOOK (cadkit.mesh_parts): the ISO thread on the shank, over the plain cylinder
    from .mesh_parts import screw_mesh, with_mesh
    return with_mesh(made_of(cq.Workplane(obj=body).cut(socket), "steel"),
                     screw_mesh(spec.screw_d, spec.pitch, length, head_d, head_h, socket_af, depth))


# ════════════════════════════════════════════════════════════════════════════
# MEASUREMENT — a nominal depth cannot see a thin wall. The solid can.
# ════════════════════════════════════════════════════════════════════════════
def measured_bite(solid, pnt, direction, spec, has_pocket=True, max_scan=40.0, step=0.02):
    """REAL self-tap length left in a finished solid, below the pocket.

    A nominal `depth` says nothing about a through-bore crossing a thin wall —
    e.g. a full-width Ø2.2 bore through a 4.6 mm wall nominally has 20 mm of
    'bite' but really has 1.1 mm. Only the solid knows.

    Walks the finished solid just past the pocket and counts the contiguous run
    where BOTH hold: inside the bore radius is VOID (the self-tap hole is really
    there) and just outside it is MATERIAL (there is plastic for the thread to
    cut). Either condition failing ends the bite — so a bore that runs out of
    wall, and a wall that runs out of bore, both report honestly.

    `solid` is a cq.Shape/Solid (pass `part.val()`). `pnt`/`direction` are the
    anchor's mouth and bore direction, as handed to cut_anchor().
    """
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.TopAbs import TopAbs_IN, TopAbs_ON
    from OCP.gp import gp_Pnt

    clf = BRepClass3d_SolidClassifier(solid.wrapped)

    def inside(v):
        clf.Perform(gp_Pnt(v.x, v.y, v.z), 1e-7)
        return clf.State() in (TopAbs_IN, TopAbs_ON)

    ax = _unit(direction)
    perp = cq.Vector(0, 0, 1) if abs(ax.z) < 0.9 else cq.Vector(1, 0, 0)
    perp = ax.cross(perp).normalized()
    mouth = cq.Vector(*pnt)
    r_in = 0.40 * spec.selftap_d / 2.0                                  # inside the bore
    r_out = 0.5 * (spec.selftap_d / 2.0 + spec.insert_pilot_d / 2.0)    # bore..pocket annulus
    o_in = mouth + perp.multiply(r_in)
    o_out = mouth + perp.multiply(r_out)

    t = (spec.insert_depth if has_pocket else 0.0) + step / 2.0
    bite = 0.0
    while t <= max_scan:
        if inside(o_in + ax.multiply(t)):          # bore ended — no hole left
            break
        if not inside(o_out + ax.multiply(t)):     # wall ended — no plastic left
            break
        bite += step
        t += step
    return round(bite, 3)


def measured_bite(solid, pnt, direction, spec, has_pocket=True, max_scan=40.0, step=0.02):
    """REAL self-tap length left in a finished solid, below the pocket.

    A nominal `depth` says nothing about a through-bore crossing a thin wall —
    e.g. a full-width Ø2.2 bore through a 4.6 mm wall nominally has 20 mm of
    'bite' but really has 1.1 mm. Only the solid knows.

    Walks the finished solid just past the pocket and counts the contiguous run
    where BOTH hold: inside the bore radius is VOID (the self-tap hole is really
    there) and just outside it is MATERIAL (there is plastic for the thread to
    cut). Either condition failing ends the bite — so a bore that runs out of
    wall, and a wall that runs out of bore, both report honestly.

    `solid` is a cq.Shape/Solid (pass `part.val()`). `pnt`/`direction` are the
    anchor's mouth and bore direction, as handed to cut_anchor().
    """
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.TopAbs import TopAbs_IN, TopAbs_ON
    from OCP.gp import gp_Pnt

    clf = BRepClass3d_SolidClassifier(solid.wrapped)

    def inside(v):
        clf.Perform(gp_Pnt(v.x, v.y, v.z), 1e-7)
        return clf.State() in (TopAbs_IN, TopAbs_ON)

    ax = _unit(direction)
    perp = cq.Vector(0, 0, 1) if abs(ax.z) < 0.9 else cq.Vector(1, 0, 0)
    perp = ax.cross(perp).normalized()
    mouth = cq.Vector(*pnt)
    r_in = 0.40 * spec.selftap_d / 2.0                                  # inside the bore
    r_out = 0.5 * (spec.selftap_d / 2.0 + spec.insert_pilot_d / 2.0)    # bore..pocket annulus
    o_in = mouth + perp.multiply(r_in)
    o_out = mouth + perp.multiply(r_out)

    t = (spec.insert_depth if has_pocket else 0.0) + step / 2.0
    bite = 0.0
    while t <= max_scan:
        if inside(o_in + ax.multiply(t)):          # bore ended — no hole left
            break
        if not inside(o_out + ax.multiply(t)):     # wall ended — no plastic left
            break
        bite += step
        t += step
    return round(bite, 3)


def assert_bite(solid, pnt, direction, spec, short_bite=None, label=""):
    """Raise unless the MEASURED bite clears spec.min_bite. `short_bite='…'`
    acknowledges a known-thin site (the same escape cut_anchor takes)."""
    b = measured_bite(solid, pnt, direction, spec)
    if b < spec.min_bite and not short_bite:
        raise ValueError(
            "assert_bite(%s%s): measured self-tap is %.2f mm, under min_bite "
            "%.2f. Thicken the wall to anchor_min_wall (%.2f), grow a boss, or "
            "pass short_bite='…'." % (spec.name, (" " + label) if label else "",
                                      b, spec.min_bite, spec.anchor_min_wall))
    return b


# ════════════════════════════════════════════════════════════════════════════
# BOUND ALIASES — same geometry, spec pre-bound. Existing call sites use these.
# ════════════════════════════════════════════════════════════════════════════
def m2_anchor_cutter(pnt, direction, depth, pocket=True, overshoot=0.0,
                     reason=None, short_bite=None, print_up=None):
    return anchor_cutter(M2, pnt, direction, depth, pocket, overshoot, reason, short_bite, print_up=print_up)


def cut_m2_anchor(w, pnt, direction, depth, pocket=True, overshoot=0.0,
                  reason=None, short_bite=None, print_up=None):
    return cut_anchor(M2, w, pnt, direction, depth, pocket, overshoot, reason, short_bite, print_up=print_up)


def m2_insert_bore_cutter(pnt, direction, clr_len, overshoot=0.0, reason=None, print_up=None):
    return insert_bore_cutter(M2, pnt, direction, clr_len, overshoot, reason, print_up=print_up)


def cut_m2_insert_bore(w, pnt, direction, clr_len, overshoot=0.0, reason=None, print_up=None):
    return cut_insert_bore(M2, w, pnt, direction, clr_len, overshoot, reason, print_up=print_up)


def m2_clearance_cutter(pnt, direction, length, overshoot=0.0, print_up=None):
    return clearance_cutter(M2, pnt, direction, length, overshoot, print_up=print_up)


def cut_m2_clearance(w, pnt, direction, length, overshoot=0.0, print_up=None):
    return cut_clearance(M2, w, pnt, direction, length, overshoot, print_up=print_up)


def m2_head_bore_cutter(pnt, direction, clr_len, overshoot=0.0, print_up=None):
    return head_bore_cutter(M2, pnt, direction, clr_len, overshoot, print_up=print_up)


def cut_m2_head_bore(w, pnt, direction, clr_len, overshoot=0.0, print_up=None):
    return cut_head_bore(M2, w, pnt, direction, clr_len, overshoot, print_up=print_up)


def cut_m2_boss(w, pt, direction, depth=None, print_up=None):
    return cut_boss_anchor(M2, w, pt, direction, depth, print_up=print_up)


def m2_anchor_bite(depth):
    return anchor_bite(M2, depth)


def m2_insert():
    return insert(M2)


def seated_m2_insert(pnt, direction):
    return seated_insert(M2, pnt, direction)


def m2_boss_insert(pt, direction):
    return boss_insert(M2, pt, direction)


# --- M4 aliases keep the legacy (axis, deg) orientation of their call sites. --
_M4_SET_SCREW_REASON = "set screw: must never self-tap — it holds position under load"


def set_screw():
    """Dummy M4×10 cup-tip set screw, axis Z, top at z=0 (extends -Z)."""
    return screw(M4)


# ISO 7380 M4 BUTTON HEAD -- the one M4 head these projects standardise on, because its
# 2.5 mm hex is shared with the M3 socket cap (see AGENTS.md: one driver per instrument).
# Named here, not left as m4_button_screw's defaults, so geometry that has to clear or
# overlap the head (pcb.pcb_cradle's side hold-down) reads the same number the dummy draws.
M4_BUTTON_HEAD_D = 7.6
M4_BUTTON_HEAD_H = 2.2


def m4_button_screw(length, head_d=M4_BUTTON_HEAD_D, head_h=M4_BUTTON_HEAD_H):
    """Dummy M4 button-head cap screw (ISO 7380-ish: head Ø7.6 × 2.2, 2.5 mm hex
    drive). Head top at z=0, shank extends -Z. Turn/seat from the head end."""
    return headed_screw(M4, length, head_d=head_d, head_h=head_h, socket_af=2.5)


def m4_insert():
    return insert(M4)


def cut_m4_pocket(w, mouth_pt, axis, deg):
    """The STANDARD Ø6×5 melt-fit pocket, mouth at `mouth_pt`, bore +axis."""
    return cut_pocket(M4, w, mouth_pt, _dir_from(axis, deg))


def seated_m4_insert(mouth_pt, axis, deg):
    return seated_insert(M4, mouth_pt, _dir_from(axis, deg))


def cut_m4_boss(w, pt, axis, deg, clr_len=(M4.screw_l - M4.insert_l) + 2.0):
    """Set-screw boss: Ø8 boss, Ø6×5 melt pocket, Ø4.4 clearance to the tip."""
    return cut_boss_insert_bore(M4, w, pt, _dir_from(axis, deg), clr_len,
                                reason=_M4_SET_SCREW_REASON)


def m4_boss_insert(pt, axis, deg):
    return boss_insert(M4, pt, _dir_from(axis, deg))


# ════════════════════════════════════════════════════════════════════════════
# SCREW JOINTS — one screw clamping a stack of parts, cut and drawn from ONE place.
# ════════════════════════════════════════════════════════════════════════════
@dataclass(frozen=True)
class ScrewJoint:
    """A headed screw clamping parts together along one axis into a heat-set insert.

    Define it ONCE and hand it to every part it crosses, so the head recess, the
    clearance, the insert pocket and the screw cannot drift apart between parts. Each
    part cuts `cutter(its own print_up)` -- the whole hole along the axis, of which only
    its own section meets its material, shaped for that part's print -- and the
    assembly draws `dummies(...)`.

    Distances run from `entry` (the face the head goes in at) along `direction`:
      recess     the head's pocket depth (0: the head sits on the face)
      insert_at  the insert pocket's mouth (the face of the part that holds it)
      end_at     where the hole stops: past the pocket and past the screw's tip
      length     the screw's shank from under its head (a stock length)
    It refuses a screw that would bottom before seating or bite under min_bite.
    """
    spec: FastenerSpec
    entry: tuple
    direction: tuple
    length: float
    insert_at: float
    end_at: float
    head_d: float
    head_h: float
    recess: float = 0.0
    head_clr: float = 0.4          # radial air round the head in its recess
    socket_af: float = 2.5

    def __post_init__(self):
        tip = self.recess + self.length
        if self.insert_at + self.spec.insert_depth > self.end_at + 1e-9:
            raise ValueError("ScrewJoint(%s): the insert pocket runs past the hole's end"
                             % self.spec.name)
        if tip > self.end_at + 1e-9:
            raise ValueError("ScrewJoint(%s): a %.1f screw bottoms %.2f past the hole's end"
                             % (self.spec.name, self.length, tip - self.end_at))
        if tip - self.insert_at < self.spec.min_bite - 1e-9:
            raise ValueError("ScrewJoint(%s): the screw engages %.2f of its insert, under "
                             "min_bite %.2f" % (self.spec.name, tip - self.insert_at,
                                                self.spec.min_bite))

    def at(self, d):
        """The point `d` along the axis from the entry."""
        return _fwd(self.entry, self.direction, d)

    @property
    def bite(self):
        return self.recess + self.length - self.insert_at

    def cutter(self, print_up=None, overshoot=1.0) -> cq.Workplane:
        """The whole hole, shaped for a part printing along `print_up`."""
        d, sp = self.direction, self.spec
        start = _back(self.entry, d, overshoot)
        cut = _bore(sp.clr_d(d, print_up), self.end_at + overshoot, start, d, print_up)
        if self.recess > 0:
            big = self.head_d + 2 * self.head_clr
            cut = cut.fuse(_bore(big, self.recess + overshoot, start, d, print_up))
            cut = _with_step(cut, big, sp.clr_d(d, print_up), self.at(self.recess), d, print_up)
        mouth = self.at(self.insert_at)
        pd = sp.pilot_d(d, print_up)
        cut = cut.fuse(_bore(pd, sp.insert_depth, mouth, d, print_up))
        # the pocket's floor steps down to the clearance beyond (a ceiling drilled INTO the
        # build) and its mouth steps up from the clearance before it (a ceiling drilled
        # AGAINST the build): _step cones whichever faces down
        cut = _with_step(cut, pd, sp.clr_d(d, print_up),
                         self.at(self.insert_at + sp.insert_depth), d, print_up)
        cut = _with_step(cut, pd, sp.clr_d(d, print_up), mouth,
                         tuple(-c for c in d), print_up)
        return cq.Workplane(obj=cut)

    def insert_dummy(self) -> cq.Workplane:
        return seated_insert(self.spec, self.at(self.insert_at), self.direction)

    def screw_dummy(self) -> cq.Workplane:
        s = headed_screw(self.spec, self.length, self.head_d, self.head_h,
                         socket_af=self.socket_af)
        top = self.at(self.recess - self.head_h)
        return _rot_z_onto(s, tuple(-c for c in self.direction)).translate(tuple(top))

    def dummies(self, screw_name, insert_name):
        """[(name, workplane)] for the assembly: the screw seated, the insert in its pocket."""
        return [(screw_name, self.screw_dummy()), (insert_name, self.insert_dummy())]
