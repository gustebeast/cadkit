"""Self-supporting 45° screw threads for CadQuery / OpenCASCADE — the reliable way
to cut a helical thread that OCCT won't silently mangle. Self-contained (only needs
`cadquery`); import it from the vendored package (no path hack needed).

    from cadkit.threads import threaded_rod, cut_thread, teardrop_thread_cutter

    nut_cutter = threaded_rod(minor_d=11, major_d=13, pitch=4, length=20)   # short rods, nut cutters, coupons
    piston     = body.cut(nut_cutter)                                       # -> internal thread

    # FINE PITCHES + NUT CUTTERS. Two defaults are tuned for a male rod and get in the
    # way of an internal thread; both are now parameters:
    #   overshoot   costs 2x itself out of every pitch, so at pitch 1.0 the 0.3 default
    #               makes EVERY depth illegal. Cutting into solid stock there is no
    #               coincident face to avoid, so a small value is safe.
    #   bevel_ends  tapers the rod's ends to the minor Ø. On a nut cutter that leaves
    #               the mating part's entry too small for its screw's crest to enter.
    pilot = threaded_rod(4.2, 4.8, 1.0, 12, overshoot=0.05, bevel_ends=False)

    # A long screw: build a SMOOTH blank (crest-Ø rod + shaft + head), then subtract
    # the thread LAST, then mill any flat AFTER that:
    screw = cut_thread(blank, minor_d=11, major_d=13, pitch=4, length=146, z=64)
    screw = screw.cut(flat_box)

    # A SIDEWAYS female thread (screw hole whose axis prints HORIZONTAL): a plain round
    # bore sags at its top arc. Use this cutter — full round bore + a self-supporting
    # HEXAGON peak on +Y (the print-up side). ALWAYS call this; never re-model it.
    hole = block.cut(teardrop_thread_cutter(minor_d=4.8, major_d=6.4, pitch=3.5,
                     length=14, z=z0, peak_h=3.75, over_lo=0.0), clean=False)

PUBLIC cutters — reuse them, do NOT hand-roll a thread: `threaded_rod` (short
internal/nut threads), `cut_thread` (a screw from a smooth blank),
`teardrop_thread_cutter` (sideways/horizontal female thread), and the MULTI-START
family for quarter-turn caps — `multistart_rod` (nut cutter) and
`cut_multistart_thread` (male), where `spacing` is the caliper ridge-to-ridge
distance and each helix advances lead = spacing·starts per turn. See
THREADS_README.md for the whole story.

EVERY HELIX GOES THROUGH ONE HELPER, `helical_body` (2026-12-03). A threaded body is
built DIRECTLY: one lead of its meridian section, swept HALF a turn, repeated (each
copy turned 180° and raised half a lead) and GLUED, then trimmed by two planes. OCCT
is never asked to intersect a helical surface with a cylinder -- the step that failed
silently (a smooth rod, a dropped ridge, a lost core) by length and phase. Half-turns
meet face to face, exactly, which glue joins in a fraction of a second, and the
result is held to its own arithmetic (Pappus: volume per lead = 2π·r̄·A of the
section) -- a wrong solid raises instead of reaching the printer. Any profile works
(arcs too), any length. A project's own helix (a spring seat, a custom groove) calls
`helical_body` with its section; nobody sweeps a helix by hand.
"""

import contextlib
import math

import cadquery as cq

_OVERSHOOT = 0.3         # radial overshoot of the valley past the crest (avoids a coincident cut face)
_FUZZ = 0.005            # fuzzy-boolean tolerance for every thread cut: a whole-turn cutter's
                         # END PLANE often lands exactly on a blank feature plane (a crest→neck
                         # shoulder, a rod end), and an exact-coincidence cut leaves a
                         # DEGENERATE zero-area face there — rendered by STEP viewers as a
                         # phantom paper-thin plane (user-caught on the axle screw's head,
                         # 2026-07-27). The 5 µm fuzz merges coincident entities during the
                         # boolean instead; ~40× smaller than any thread feature, so the form
                         # is untouched. (Healing the artifact away afterwards is NOT an
                         # option — rule 7: never heal a threaded solid.)
# ...but it is a DEFAULT, not a law, and on fine pitches it is the binding constraint.
# The overshoot appears twice in the valley's width at the crest, so it costs 2x itself
# out of every pitch; at pitch 1.0 that is 0.6 of the 1.0 available and NO depth can
# satisfy the width check. Callers cutting a valley into SOLID stock (an internal
# thread, where the cutter's outer edge is buried in material and there is no
# coincident face to avoid) can and should pass a smaller one.


def _cyl(d, h, z=0.0):
    return cq.Workplane("XY").workplane(offset=z).circle(d / 2.0).extrude(h)


def _cone(d_bottom, d_top, h, z):
    return (cq.Workplane("XY").workplane(offset=z).circle(d_bottom / 2.0)
            .workplane(offset=h).circle(d_top / 2.0).loft())


def _valley_profile(minor_d, major_d, spacing, overshoot=_OVERSHOOT):
    """The 4-point 45° trapezoid valley quad, in (radius, axial) coordinates.
    `spacing` is the AXIAL ridge-to-ridge distance — the pitch for a
    single-start thread, lead/starts for a multi-start one. Raises on the two
    geometry errors that would otherwise fail SILENTLY (a no-op cutter)."""
    core_r = minor_d / 2.0
    crest_r = major_d / 2.0
    depth = crest_r - core_r
    if depth > spacing / 2.0 + 1e-6:
        raise ValueError(
            f"thread depth {depth:.2f} > spacing/2 {spacing / 2:.2f}: 45° flanks "
            f"need depth ≤ spacing/2. Raise the spacing or the minor Ø.")
    flat = (spacing - 2.0 * depth) / 2.0         # equal crest + root flats (axial)
    hw_root = flat / 2.0                          # valley half-width at the root floor
    hw_out = flat / 2.0 + (crest_r + overshoot - core_r)    # at the overshoot
    if 2.0 * hw_out >= spacing - 1e-6:
        raise ValueError(
            f"valley {2 * hw_out:.2f} wide at the overshoot ≥ spacing {spacing}: "
            f"adjacent turns/starts would overlap into an invalid cutter "
            f"(silent no-op). Raise the spacing, shrink the depth, or — on a fine "
            f"pitch, where the {overshoot:.2f} overshoot is what is eating it — pass a "
            f"smaller `overshoot` (safe when cutting into solid stock).")
    return [(core_r, -hw_root), (crest_r + overshoot, -hw_out),
            (crest_r + overshoot, hw_out), (core_r, hw_root)]


# ── THE ONE HELIX HELPER ─────────────────────────────────────────────────────
def _arc_pts(p0, pm, p1, n=64):
    (x1, y1), (x2, y2), (x3, y3) = p0, pm, p1
    d = 2 * (x1 * (y2 - y3) + x2 * (y3 - y1) + x3 * (y1 - y2))
    ux = ((x1 ** 2 + y1 ** 2) * (y2 - y3) + (x2 ** 2 + y2 ** 2) * (y3 - y1) + (x3 ** 2 + y3 ** 2) * (y1 - y2)) / d
    uy = ((x1 ** 2 + y1 ** 2) * (x3 - x2) + (x2 ** 2 + y2 ** 2) * (x1 - x3) + (x3 ** 2 + y3 ** 2) * (x2 - x1)) / d
    r = math.hypot(x1 - ux, y1 - uy)
    a0, am, a1 = (math.atan2(y - uy, x - ux) for x, y in (p0, pm, p1))
    ccw = (am - a0) % (2 * math.pi) <= (a1 - a0) % (2 * math.pi)
    span = (a1 - a0) % (2 * math.pi) if ccw else -((a0 - a1) % (2 * math.pi))
    return [(ux + r * math.cos(a0 + span * k / n), uy + r * math.sin(a0 + span * k / n)) for k in range(n + 1)]


def _polygon(section):
    """The section as points only (arcs sampled): for its area, centroid and extents."""
    pts = [tuple(section[0])]
    for seg in section[1:]:
        pts += _arc_pts(pts[-1], seg[1], seg[2])[1:] if seg[0] == "arc" else [tuple(seg)]
    return pts


def _area_rbar(pts):
    a = cr = 0.0
    for (r0, z0), (r1, z1) in zip(pts, pts[1:] + pts[:1]):
        c = r0 * z1 - r1 * z0
        a += c
        cr += (r0 + r1) * c
    return abs(a) / 2.0, cr / (3.0 * a)


def _glue(shapes):
    from OCP.BOPAlgo import BOPAlgo_GlueFull
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
    from OCP.TopTools import TopTools_ListOfShape
    if len(shapes) == 1:
        return shapes[0]
    a, t = TopTools_ListOfShape(), TopTools_ListOfShape()
    a.Append(shapes[0].wrapped)
    for s in shapes[1:]:
        t.Append(s.wrapped)
    op = BRepAlgoAPI_Fuse()
    op.SetArguments(a)
    op.SetTools(t)
    op.SetGlue(BOPAlgo_GlueFull)
    op.SetRunParallel(True)
    op.Build()
    if not op.IsDone():
        raise RuntimeError("helical_body: gluing the half-turns failed")
    return cq.Shape.cast(op.Shape())


def _half_turns(section, lead, zc, n, lefthand=False):
    """`n` half-turns of `section` screwed about +Z, glued end to end: ONE shape. The first
    starts in the XZ plane (+X side) with the section's dz 0 at z = zc. Everything helical in
    this module is made here and nowhere else."""
    h = lead / 2.0
    rs = [r for r, _ in _polygon(section)]

    def profile():
        wp = cq.Workplane("XZ").moveTo(section[0][0], zc + section[0][1])
        for seg in section[1:]:
            if seg[0] == "arc":
                wp = wp.threePointArc((seg[1][0], zc + seg[1][1]), (seg[2][0], zc + seg[2][1]))
            else:
                wp = wp.lineTo(seg[0], zc + seg[1])
        return wp.close()

    sgn = -1.0 if lefthand else 1.0
    o, zax = cq.Vector(0, 0, 0), cq.Vector(0, 0, 1)
    # THE SPINE IS OUTSIDE THE SECTION, AND AS CLOSE AS WILL GLUE. With the helix running
    # through the section, or (on a steep multi-start lead) only just outside it, the sweep
    # is still valid but its two end faces are not exact copies of each other: the glue
    # then joins nothing and hands back the half-turns as separate solids. So the nearest
    # spine is tried first and the next only if the pieces did not become ONE solid. Nearest
    # first because a far spine, though it always glued (48 sections), gives surfaces that
    # later booleans on the part choke on: public-steel-guitar's collar built in 5 s at
    # +0.5 and threw inside OCCT at +1.2 and beyond (2026-12-03).
    for out_by in (0.5, lead / 2.0, lead, 3.0 * lead):
        hx = cq.Wire.makeHelix(pitch=lead, height=h, radius=max(rs) + out_by,
                               center=cq.Vector(0, 0, zc), lefthand=lefthand)
        half = profile().sweep(cq.Workplane("XY").add(hx), isFrenet=True).val()
        if not half.isValid():
            continue
        body = _glue([half.rotate(o, zax, sgn * 180.0 * k).translate(cq.Vector(0, 0, k * h))
                      for k in range(n)])
        if len(body.Solids()) == 1:
            return body
    raise RuntimeError("helical_body: the half-turns did not glue into one solid (does the section cross itself?)")


def helical_body(section, lead, za, zb, z0=0.0, lefthand=False, core=None, tol=5e-4):
    """THE helix helper: the solid `section` x helix, EXACTLY za..zb, about +Z.

    section   ONE LEAD of the body's meridian section in (r, dz), dz running -lead/2..+lead/2:
              [(r, dz), (r, dz) | ("arc", (r, dz) mid, (r, dz) end), ...], closed back to its
              start. Its edges at dz = -lead/2 and +lead/2 span the SAME radii, so each turn
              joins the next. Plain wall and thread form together: a rod's section runs from an
              inner radius out to the thread's profile; a nut's from the profile out to an
              outer radius. Any profile (trapezoid, arc, several starts in one lead).
    lead      the helix's advance per turn (the pitch, for one start).
    z0        the phase: in the XZ plane (+X side) the section's dz 0 sits at z0 + k lead.
    core      a radius: fuse a plain cylinder of it down the middle, for a SOLID rod. It must
              lie inside the section's plain wall (above its inner radius, below every root).
              A section cannot reach r = 0 itself.

    Returns ONE solid as a Workplane. It is checked against its own arithmetic -- a screw-swept
    section holds 2 pi r_bar A per lead (Pappus), plus the core -- and RAISES when the solid is
    not that (relative `tol`: a swept arc is ~2e-4 off, a lost ridge is percents), instead of
    handing back a wrong thread.

    HOW. The section is swept HALF a turn; that piece is copied, each copy turned 180 deg and
    raised half a lead, and the copies are GLUED (they meet face to face, exactly). Two planes
    trim the ends, the start angle chosen so neither lies on a seam. OCCT never intersects a
    helical surface with a cylinder, which is the step that failed silently in the cut-a-valley
    method."""
    za, zb = min(za, zb), max(za, zb)
    h = lead / 2.0
    pts = _polygon(section)
    zs = [z for _, z in pts]
    rs = [r for r, _ in pts]
    if abs(min(zs) + h) > 1e-9 or abs(max(zs) - h) > 1e-9:
        raise ValueError("helical_body: the section must span one lead, dz -lead/2..+lead/2")
    if min(rs) <= 0.0:
        raise ValueError("helical_body: the section must stay off the axis (r > 0); pass `core` for a solid rod")
    sgn = -1.0 if lefthand else 1.0
    # seams sit every half lead from the start: keep both trim planes off them
    phi = 0.0
    for f in (0.0, 0.25, 0.5, 0.125, 0.375):
        if all(0.15 < ((zt - z0 - f * h - h) / h) % 1.0 < 0.85 for zt in (za, zb)):
            phi = f
            break
    off = phi * h
    zc = z0 + off + (math.floor((za - z0 - off) / lead) - 1) * lead
    n = math.ceil((zb + lead - zc) / h) + 1
    body = _half_turns(section, lead, zc, n, lefthand)
    body = body.rotate(cq.Vector(0, 0, 0), cq.Vector(0, 0, 1), sgn * 180.0 * phi)
    r_lo, r_hi = max(0.0, min(rs) - 1.0), max(rs) + 1.0
    trim = cq.Solid.makeCylinder(r_hi, zb - za, cq.Vector(0, 0, za))
    if r_lo > 0:
        trim = trim.cut(cq.Solid.makeCylinder(r_lo, zb - za, cq.Vector(0, 0, za)))
    out = body.intersect(trim)
    A, rbar = _area_rbar(pts)
    want = 2 * math.pi * rbar * A * (zb - za) / lead
    if core is not None:
        if not min(rs) < core:
            raise ValueError("helical_body: the core (%.3f) must overlap the section's inner radius (%.3f)" % (core, min(rs)))
        out = out.fuse(cq.Solid.makeCylinder(core, zb - za, cq.Vector(0, 0, za)))
        want += math.pi * min(rs) ** 2 * (zb - za)
    sols = out.Solids()
    got = sum(s.Volume() for s in sols)
    if not (len(sols) == 1 and out.isValid() and abs(got - want) <= tol * want):
        raise RuntimeError("helical_body: %.4f mm3 in %d solid(s), its section says %.4f (valid %s)" % (
            got, len(sols), want, out.isValid()))
    return cq.Workplane("XY").add(sols[0])


@contextlib.contextmanager
def no_clean():
    """Inside this block CadQuery's booleans do not unify faces afterwards (as if every
    union / cut / intersect were given clean=False). USE IT ROUND EVERYTHING DONE TO A PART
    ONCE A THREAD IS IN IT:

        def collar():
            with no_clean():
                return _collar_body()

    NOT as a decorator on a builder that goes through cadkit.kept: behind `@no_clean()`
    kept no longer sees what the builder calls, and can hand back a stale shape kept under
    the same name (public-steel-guitar's overlap gate caught exactly that, 2026-12-03).

    The unify step (ShapeUpgrade_UnifySameDomain) HANGS on a body holding helical faces:
    public-steel-guitar's plug sat for minutes in the first union after its threaded post
    went in, and built valid in 1.5 s with the step skipped (2026-12-03). The un-unified
    solid is valid, exports to STEP and slices the same. Nests; restores on the way out."""
    real = cq.Shape.clean
    cq.Shape.clean = lambda self: self
    try:
        yield
    finally:
        cq.Shape.clean = real


def _thread_section(minor_d, major_d, spacing, starts=1, r_in=None, r_out=None):
    """One lead of a 45 deg trapezoid thread's section: a ROD's (r_in up to the profile) or, with
    r_out, a NUT's (the profile out to r_out). Valleys (of the rod) centred at
    dz = -lead/2 + spacing/2 + j spacing."""
    core_r, crest_r = minor_d / 2.0, major_d / 2.0
    depth = crest_r - core_r
    if depth > spacing / 2.0 + 1e-6:
        raise ValueError(
            f"thread depth {depth:.2f} > spacing/2 {spacing / 2:.2f}: 45° flanks "
            f"need depth ≤ spacing/2. Raise the spacing or the minor Ø.")
    lead = spacing * starts
    hw_root = max(0.0, (spacing - 2.0 * depth) / 4.0)
    hw_c = hw_root + depth
    prof = [(crest_r, -lead / 2.0)]
    for j in range(starts):
        c = -lead / 2.0 + spacing / 2.0 + j * spacing
        prof += [(crest_r, c - hw_c), (core_r, c - hw_root), (core_r, c + hw_root), (crest_r, c + hw_c)]
    prof.append((crest_r, lead / 2.0))
    if r_out is None:
        pts = [(r_in, -lead / 2.0)] + prof + [(r_in, lead / 2.0)]
    else:
        pts = [(r_out, -lead / 2.0)] + prof + [(r_out, lead / 2.0)]
    out = []
    for p in pts:
        if not out or math.hypot(p[0] - out[-1][0], p[1] - out[-1][1]) > 1e-9:
            out.append(p)
    return out


def _rod(minor_d, major_d, spacing, starts, za, zb, zphase):
    """A SOLID threaded rod over exactly za..zb, a valley centre in the XZ plane at zphase
    (+ k spacing)."""
    core_r = minor_d / 2.0
    r_in = min(1.0, core_r / 2.0)
    lead = spacing * starts
    return helical_body(_thread_section(minor_d, major_d, spacing, starts, r_in=r_in), lead, za, zb,
                        z0=zphase + lead / 2.0 - spacing / 2.0, core=r_in + min(0.5, (core_r - r_in) / 2.0))


_SKIN = 0.1              # _rethread: the new thread reaches this far under the root into the blank


def _rethread(blank, minor_d, major_d, spacing, starts, za, zb, zphase):
    """The blank with its skin over za..zb REPLACED by thread: everything from just under the
    root outward is cut away as a plain ring (planes and cylinders only), and a threaded
    sleeve made by helical_body is fused in its place. What is inside the root -- a core, a
    bore -- is not touched. Checked by volume."""
    core_r, crest_r = minor_d / 2.0, major_d / 2.0
    if core_r <= 2.0 * _SKIN:
        raise ValueError("thread root too small to cut into a blank; build it with threaded_rod")
    r_cut, r_in = core_r - _SKIN / 2.0, core_r - _SKIN
    lead = spacing * starts

    def ring(r0, r1):
        return (cq.Workplane("XY").workplane(offset=za).circle(r1).circle(r0).extrude(zb - za))
    bare = blank.cut(ring(r_cut, crest_r + 1.0), clean=False)
    sleeve = helical_body(_thread_section(minor_d, major_d, spacing, starts, r_in=r_in), lead, za, zb,
                          z0=zphase + lead / 2.0 - spacing / 2.0)
    # fuzzy: the sleeve's end planes lie on the ring cut's. An exact union there came out
    # 1.25 mm3 too big under a flange (caught by the volume check below, 2026-12-03)
    out = bare.union(sleeve, clean=False, tol=_FUZZ)
    shared = bare.intersect(ring(r_in, r_cut), clean=False)
    want = bare.val().Volume() + sleeve.val().Volume() - sum(s.Volume() for s in shared.solids().vals())
    got = out.val().Volume()
    if not (out.val().isValid() and len(out.solids().vals()) == len(bare.solids().vals())
            and abs(got - want) <= 1e-4 * want):
        raise RuntimeError("thread: the threaded sleeve did not fuse to the blank (%.3f mm3, expected %.3f)" % (got, want))
    return out


def thread_segments(minor_d, major_d, pitch, length, overshoot=_OVERSHOOT):
    """LEGACY (prefer `threaded_rod` / `cut_thread`, which never cut a helix from anything).
    A LIST holding the helical VALLEY cutter, base at z=0, covering `length` rounded UP to
    whole turns: `solid = solid.cut(seg, clean=False)` for each. The valley is the 4-point 45°
    trapezoid, inner edge at minor_r, reaching `overshoot` past the crest. Made by the same
    glued half-turns as everything else, so the cutter itself is always sound; cutting it
    from a blank is still a helix-against-cylinder boolean, the step that can fail silently."""
    gpts = _valley_profile(minor_d, major_d, pitch, overshoot)
    turns = math.ceil(length / pitch - 1e-6)
    return [cq.Workplane("XY").add(_half_turns(gpts, pitch, 0.0, 2 * turns))]


def threaded_rod(minor_d, major_d, pitch, length, z=0.0, overshoot=_OVERSHOOT,
                 bevel_ends=True):
    """A self-supporting 45° threaded ROD plus lead-in chamfers at both ends: a male
    thread, or (bevel_ends=False) a nut cutter. Built directly by `helical_body`, any
    length. The rod height is rounded UP to a whole turn (kept from the old method, so
    parts do not change: the ~pitch of extra is a harmless lead-in / cuts air above the
    mating part). A valley's centre sits in the XZ plane (+X side) at z + k·pitch.
    `overshoot` is no longer used (nothing is cut); it is accepted so old calls still run."""
    core_r = minor_d / 2.0
    crest_r = major_d / 2.0
    H = math.ceil(length / pitch - 1e-6) * pitch
    rod = _rod(minor_d, major_d, pitch, 1, 0.0, H, 0.0)
    if not bevel_ends:
        # A NUT CUTTER wants full crest right to its ends: the bevels below taper the
        # rod down to the minor Ø, and cutting that from a blank leaves the mating
        # part's entry as a plain minor-Ø hole its screw's crest cannot even enter.
        return rod.translate((0, 0, z))
    run = min(3.0, H / 4.0)
    bevel = crest_r + 1.0
    bot = _cyl(2 * bevel, run, z=0.0).cut(_cone(2 * core_r, 2 * bevel, run, 0.0))
    top = _cyl(2 * bevel, run, z=H - run).cut(_cone(2 * bevel, 2 * core_r, run, H - run))
    return (rod.cut(bot, clean=False, tol=_FUZZ)
            .cut(top, clean=False, tol=_FUZZ).translate((0, 0, z)))


_PK_OVER = 0.5          # peak overshoot past the rod ends (opens the teardrop at the socket mouth)


def teardrop_thread_cutter(minor_d, major_d, pitch, length, z=0.0, peak_h=None,
                           over_lo=_PK_OVER, over_hi=_PK_OVER):
    """Cutter for a self-supporting SIDEWAYS female thread — a threaded rod PLUS a HEXAGON
    peak UNIONED onto its +Y side. Cut it from a block whose PRINT-UP direction is +Y.

    This keeps the FULL round threaded bore (a round screw slides all the way in) and ADDS
    a self-supporting attic above it. Do NOT instead slice the top off the bore — a full
    round screw needs that top, and a secant/gable cut leaves solid material where the
    screw's upper half must go.

    The peak is a HEXAGON (not a plain teardrop), because the transition from round threads
    to the smooth attic must happen on 45° PLANES to cut the thread ridges CLEANLY. A plain
    teardrop / trapezoid meets the bore on a HORIZONTAL edge (y = tan): that flat plane
    slices each 45°-flanked thread tooth into a thin sub-nozzle sliver. The hexagon replaces
    that horizontal edge with two 45° edges on the lines y = ±x — the same 45° as the thread
    flanks — so the top-wedge ridges end clean. Its left/right corners (where a +45° meets a
    −45° edge, at the crest-circle tangent points (±tan, tan)) are 90°.

    Profile (crest frame, +Y up), widest at the 90° corners (±tan, tan):
        top flat (±half, peak_h) ─ upper 45° edges ─ CORNERS (±tan, tan)
                                 ─ lower 45° edges (on y=±x) ─ bottom flat (±half, 2·tan−peak_h)
    The whole hexagon is unioned, so its lower half (inside the round bore) only trims the
    top ~90° of ridges along y=±x and never narrows the bore.

    peak_h = corner-to-tip height above the axis; default (major/2)·√2 is the FULL point.
    A smaller peak_h truncates the tip to a short self-supporting flat bridge (and, by the
    mirror, gives the bottom flat) — use it when a full point won't fit the wall above.

    over_lo / over_hi = how far the hexagon peak overshoots the rod past the z / z+H ends.
    The overshoot opens the teardrop cleanly where the socket exits into air (the MOUTH), so
    keep it there. But at a BLIND end the peak would poke past the round bore and drill a
    hexagon pocket deeper than the circular thread bore (two visible depths) — pass 0 for
    that end. Rod ends stay at exactly [z, z+H] regardless.

    Returns ONE solid (rod ∪ hexagon); translate/rotate it into place, then `solid.cut(it,
    clean=False)`. Keep clean=False and don't heal (thread rules)."""
    R = major_d / 2.0
    full = R * math.sqrt(2.0)
    peak_h = full if peak_h is None else min(peak_h, full)
    tan = R / math.sqrt(2.0)                 # 45° tangent points / 90° corners at (±tan, tan)
    half = full - peak_h                     # flat half width (0 → a full point → a diamond)
    bot = 2.0 * tan - peak_h                  # bottom flat height = mirror of peak_h over y=tan
    if half < 0.05:
        prof = [(tan, tan), (0.0, full), (-tan, tan), (0.0, 2.0 * tan - full)]
    else:
        prof = [(tan, tan), (half, peak_h), (-half, peak_h),
                (-tan, tan), (-half, bot), (half, bot)]
    H = math.ceil(length / pitch - 1e-6) * pitch          # match threaded_rod's whole-turn height
    peak = (cq.Workplane("XY").polyline(prof).close().extrude(H + over_lo + over_hi)
            .translate((0, 0, z - over_lo)))
    return threaded_rod(minor_d, major_d, pitch, length, z=z).union(peak, clean=False)


def cut_thread(blank, minor_d, major_d, pitch, length, z=0.0, allow_wider_above=False):
    """Give an existing SMOOTH `blank` a self-supporting male thread over a whole number of
    turns starting at height z (the span is rounded DOWN to a whole turn, as it always was).
    Build the blank fully smooth first (crest-Ø rod + shaft + head), call this, THEN mill
    any flat afterwards.

    Nothing helical is cut from the blank. Its skin over the span -- from just under the
    root outward -- is removed as a plain ring and a threaded sleeve from `helical_body`
    is fused in its place, so the span comes out as exactly the thread form at major_d
    whatever the blank was there, and a core or a bore inside the root is left alone. The
    result is checked by volume and raises if the sleeve did not fuse.

    Material wider than the crest directly above the span (a screw head, a flange) is no
    longer a hazard: the old helix cutter collided with it and the cut silently did
    nothing, which is what `allow_wider_above` was for. The argument is still accepted and
    does nothing. Returns the threaded solid (un-healed; keep clean=False)."""
    turns_len = math.floor(length / pitch + 1e-6) * pitch
    return _rethread(blank, minor_d, major_d, pitch, 1, z, z + turns_len, z)


def cut_step_lead(solid, minor_d, bore_d, z_step, sub=0.2, clean=True):
    """Print-adapt a FEMALE-thread → larger smooth counterbore transition: the naive
    step is a flat annulus facing down-print (an overhang ring where the top thread
    ridge gets chopped — user-caught twice, 2026-07-27). This cuts a 45° LEAD CONE
    from Ø(minor_d - sub) up to Ø bore_d at z_step, tapering the top female ridge at
    the self-supporting limit. It only REMOVES female material, so the mating screw
    strictly gains clearance; budget ~((bore_d - minor_d)/2 + sub/2) of engagement
    loss. The cone's bottom rim starts `sub` UNDER the minor Ø (its rim ends in the
    bore air, not tangent on it) and the cut runs with the fuzzy tolerance — both
    guard against coincident-seam degenerate faces (see cadkit.geometry_lint).
    Call on the SMOOTH blank, before the thread cut."""
    ch = (bore_d - minor_d) / 2.0 + sub / 2.0
    cone = (cq.Workplane("XY").workplane(offset=z_step - ch)
            .circle((minor_d - sub) / 2.0)
            .workplane(offset=ch).circle(bore_d / 2.0).loft())
    return solid.cut(cone, clean=clean, tol=_FUZZ)


# ── Multi-start (quarter-turn) threads ───────────────────────────────────────
# A multi-start thread is the SAME cross-section as a single-start thread of
# pitch = `spacing` (the caliper ridge-to-ridge distance), swept along `starts`
# steeper helices: lead = spacing·starts per turn. A 4-start spacing-4 thread
# advances 4 mm per quarter turn — that's how quarter-turn caps close — while
# looking locally identical to the print-proven pitch-4 profile.


def multistart_valleys(minor_d, major_d, spacing, starts, length, z=0.0):
    """LEGACY (prefer `multistart_rod` / `cut_multistart_thread`). Valley cutters for a
    STARTS-start thread COVERING [z, z+length], one per start, each a whole number of
    leads tall, so they RUN OUT upward past z+length — the region above must be air or a
    sub-minor-Ø section. Below z they extend only ~one groove half-width. CUT
    SEQUENTIALLY with clean=False; never union the cutters. Phase is 360°·z/lead +
    360°·i/starts, so geometry is position-independent."""
    lead = spacing * starts
    gpts = _valley_profile(minor_d, major_d, spacing)
    turns = math.ceil(length / lead - 1e-6)
    sweep = cq.Workplane("XY").add(_half_turns(gpts, lead, 0.0, 2 * turns))
    return [sweep.rotate((0, 0, 0), (0, 0, 1), 360.0 * z / lead + 360.0 * i / starts)
            .translate((0, 0, z)) for i in range(starts)]


def multistart_rod(minor_d, major_d, spacing, starts, length, z=0.0, bevel=2.0):
    """A STARTS-start threaded ROD over EXACTLY [z, z+length] — no whole-turn
    height rounding, because a quarter-turn nut band is much shorter than one
    lead. Built directly by `helical_body` (one lead of section holding all the
    starts). A valley's centre sits in the XZ plane at every whole multiple of
    `spacing` in z, wherever the rod is. Use as a NUT CUTTER
    (`body.cut(rod, clean=False)`); `bevel` (mm, 0 to skip) cuts a conical
    lead-in at the BOTTOM end — the mouth."""
    rod = _rod(minor_d, major_d, spacing, starts, z, z + length, 0.0)
    if bevel:
        core_r, brim = minor_d / 2.0, major_d / 2.0 + 1.0
        bot = _cyl(2 * brim, bevel, z=z).cut(_cone(2 * core_r, 2 * brim, bevel, z))
        rod = rod.cut(bot, clean=False, tol=_FUZZ)
    return rod


def cut_multistart_thread(blank, minor_d, major_d, spacing, starts, length, z=0.0):
    """Give a SMOOTH `blank` a STARTS-start MALE thread over EXACTLY [z, z+length]:
    its skin there is replaced by a threaded sleeve from `helical_body` (see
    cut_thread). Build the blank smooth first, thread it LAST, mill any flat after.
    Nothing runs out above or below the span any more. Returns the threaded solid
    (un-healed)."""
    return _rethread(blank, minor_d, major_d, spacing, starts, z, z + length, 0.0)


def _self_test() -> int:
    """python3.12 -m cadkit.threads: a rod is one valid solid between its core and its crests, exactly its
    length; and helical_body refuses a body that is not its section swept (its own Pappus check)."""
    bad = 0

    def check(what, ok, detail=""):
        nonlocal bad
        bad += not ok
        print("%-4s %s%s" % ("ok" if ok else "FAIL", what, ("  " + detail) if detail and not ok else ""))

    minor, major, pitch, length = 6.0, 8.0, 2.0, 10.0
    rod = threaded_rod(minor, major, pitch, length)
    bb, v = rod.val().BoundingBox(), rod.val().Volume()
    lo, hi = math.pi * minor ** 2 / 4 * length, math.pi * major ** 2 / 4 * length
    check("threaded_rod: one valid solid", rod.val().isValid() and rod.solids().size() == 1)
    check("threaded_rod: its crests at the major diameter, its ends at 0 and the length",
          abs(bb.xlen - major) < 0.02 and abs(bb.zmin) < 0.01 and abs(bb.zmax - length) < 0.01,
          "%.3f across, z %.3f..%.3f" % (bb.xlen, bb.zmin, bb.zmax))
    check("threaded_rod: more than its core, less than its envelope", lo < v < hi, "%.1f in %.1f..%.1f" % (v, lo, hi))
    sq = [(3.0, -1.0), (4.0, -1.0), (4.0, 0.0), (3.5, 0.0), (3.5, 1.0), (3.0, 1.0)]     # wall 3..3.5, a square ridge to 4
    body = helical_body(sq, 2.0, 0.0, 6.0)
    want = (math.pi * (3.5 ** 2 - 3.0 ** 2) + math.pi * (4.0 ** 2 - 3.5 ** 2) / 2) * 6.0
    check("helical_body: a square ridge on a tube holds what its section sweeps",
          body.solids().size() == 1 and abs(body.val().Volume() - want) / want < 2e-3,
          "%.2f, want %.2f" % (body.val().Volume(), want))
    print("cadkit.threads self-test: %s" % ("%d FAILED" % bad if bad else "OK"))
    return bad


if __name__ == "__main__":
    raise SystemExit(_self_test())
