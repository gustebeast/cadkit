"""Minimal-contact RUB features between moving printed parts.

A printed mechanism wants its moving parts to rub on the SMALLEST surface
that still prints CRISPLY: two clean perimeters. `contact_rib_size(nozzle)`
is that rule - TWO NOZZLES - and every generator here sizes its contact
face with it, BOTH across (width) and along (proud) the touch direction.
(History: started as nozzle + 0.05 - the buffer guarded classic wall
generators dropping exactly-nozzle lines, retired for Arachne; then a
print A/B showed single-bead features slice mushy, so the rib moved to
the two-nozzle quality tier - user's calls, 2026-07-22.)

`contact_ring(bore_d, axis_point, axis_dir, nozzle, print_up)` is the
annular THRUST RING around a pivot bore on a wall face - a lever's only
side contact. It returns SOLID STOCK (no bore - cut yours through it
afterwards, holes.teardrop_hole for a sideways pivot), with the matching
supports.teardrop_boss_support tail fused on by default (sideways-printed
rings need it; pass the print_up you actually print with, same
conventions as supports.py - never post-rotate the output).

SIDEWAYS rings (axis PERPENDICULAR to print_up - the printed-mechanism
norm) get TEARDROP-PROFILED stock: the outer silhouette is the same
45-degree-peaked section holes.teardrop_hole cuts (that cutter IS the
stock builder - one profile, two callers), scaled to the rib radius. Cut
the bore with teardrop_hole and the surviving ring is contact_rib_size
wide EVERYWHERE - two parallel 45-degree flats over the apex - and the
ring's own ceiling prints at the self-support threshold. (A round-top
ring's ID crown printed as a sagging bridge; user print finding,
2026-08-04.) Flat rings (axis PARALLEL to print_up) stay round discs -
they print fine and a teardrop there would be noise.
"""

import math

import cadquery as cq

try:
    from .supports import teardrop_boss_support
    from .holes import teardrop_hole
except ImportError:                    # run directly as a script (self-test)
    from supports import teardrop_boss_support
    from holes import teardrop_hole

__all__ = ["contact_rib_size", "contact_ring"]

def _unit(v):
    n = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
    if n < 1e-12:
        raise ValueError("zero-length direction")
    return (v[0] / n, v[1] / n, v[2] / n)


def contact_rib_size(nozzle=0.8):
    """The contact-rib dimension: TWO nozzles (the quality tier - two clean
    perimeters slice crisply where a single bead prints mushy; user print
    finding) - use it for BOTH the width and the proud of any deliberate
    rub feature. One nozzle remains the hard floor for space-bound sites,
    but rub features are placed features: give them the room instead."""
    if nozzle <= 0.0:
        raise ValueError("nozzle must be > 0")
    return 2.0 * nozzle


def contact_ring(bore_d, axis_point=(0.0, 0.0, 0.0), axis_dir=(1.0, 0.0, 0.0),
                 nozzle=0.8, print_up=(0.0, 0.0, 1.0), support=True):
    """Thrust-ring stock around a pivot: bore_d + 2 ribs across, exactly
    contact_rib_size(nozzle) PROUD of the wall at `axis_point`, growing
    along `axis_dir`. Cut the pivot bore through it afterwards - the ring
    that survives is one rib wide and one rib proud. SIDEWAYS stock (axis
    perpendicular to print_up) carries the TEARDROP silhouette, so a bore
    cut with holes.teardrop_hole leaves constant rib width all around,
    apex included, and a self-supporting ring ceiling; flat stock (axis
    parallel to print_up) is a round disc. With `support=True` (default)
    the teardrop tail for a sideways-printed ring is fused on (axis must
    then be perpendicular to `print_up`; the tail generator enforces
    that). `support=False` for rings printed flat."""
    if bore_d <= 0.0:
        raise ValueError("bore_d must be > 0")
    t = contact_rib_size(nozzle)
    r_out = bore_d / 2.0 + t
    a = _unit(axis_dir)
    u = _unit(print_up)
    if abs(a[0] * u[0] + a[1] * u[1] + a[2] * u[2]) < 1e-6:
        # SIDEWAYS: the hole cutter doubles as the stock builder - same
        # profile at the rib radius, so ring width survives the bore cut
        disc = teardrop_hole(2.0 * r_out, t, axis_point, axis_dir, print_up,
                             nozzle=nozzle)
    else:
        # axis ∥ (or oblique to) print_up: round disc; any perpendicular
        # xDir works for the plane
        x = (u[1] * a[2] - u[2] * a[1],
             u[2] * a[0] - u[0] * a[2],
             u[0] * a[1] - u[1] * a[0])
        if math.sqrt(x[0] ** 2 + x[1] ** 2 + x[2] ** 2) < 1e-9:
            x = (0.0, -a[2], a[1]) if abs(a[0]) < 0.9 else (-a[2], 0.0, a[0])
        x = _unit(x)
        plane = cq.Plane(origin=cq.Vector(*axis_point), xDir=cq.Vector(*x),
                         normal=cq.Vector(*a))
        disc = cq.Workplane(plane).circle(r_out).extrude(t)
    if not support:
        return disc
    return disc.union(teardrop_boss_support(r_out, t, axis_point, axis_dir,
                                            print_up))


# ── Self-test: geometry gates (run `python3.12 contact.py`) ────────────────────
if __name__ == "__main__":
    import sys

    fails = []
    ok = abs(contact_rib_size(0.8) - 1.6) < 1e-12 and \
        abs(contact_rib_size(0.4) - 0.8) < 1e-12
    print(f"rib size      0.8->{contact_rib_size(0.8)} 0.4->{contact_rib_size(0.4)}"
          f"{'' if ok else '  <-- FAIL'}")
    if not ok:
        fails.append("rib size rule")

    def tear_area(r, nz=0.8):
        # teardrop section, less the dull nozzle-wide tip (cadkit.holes)
        return math.pi * r * r + r * r * (1.0 - math.pi / 4.0) - nz * nz / 4.0

    D = 5.3
    T = contact_rib_size(0.8)
    R = D / 2.0 + T
    r_b = D / 2.0
    bare = contact_ring(D, (0, 0, 0), (0, 1, 0), support=False)
    v = bare.val().Volume()
    want = tear_area(R) * T                      # sideways stock = teardrop
    ok = abs(v - want) < 1e-3
    print(f"bare stock    vol {v:.3f} (want {want:.3f}){'' if ok else '  <-- FAIL'}")
    if not ok:
        fails.append(f"stock volume {v} != {want}")
    bb = bare.val().BoundingBox()
    ok = (abs(bb.ymin) < 1e-6 and abs(bb.ymax - T) < 1e-6
          and abs(bb.zmax - (R * math.sqrt(2.0) - 0.4)) < 1e-6   # the stock's own (dull) apex
          and abs(bb.zmin + R) < 1e-6)
    print(f"bare extents  y[{bb.ymin:.3f},{bb.ymax:.3f}] apex {bb.zmax:.3f}"
          f" (want {R * math.sqrt(2.0) - 0.4:.3f}){'' if ok else '  <-- FAIL'}")
    if not ok:
        fails.append("stock extents")

    # bore cut with the SAME teardrop profile -> constant-width ring
    ring = bare.cut(teardrop_hole(D, T + 2.0, (0.0, -1.0, 0.0), (0, 1, 0)))
    vr = sum(s.Volume() for s in ring.solids().vals())
    want_r = (tear_area(R) - tear_area(r_b)) * T
    ok = abs(vr - want_r) < 1e-3
    print(f"bored ring    vol {vr:.3f} (want {want_r:.3f})"
          f"{'' if ok else '  <-- FAIL'}")
    if not ok:
        fails.append(f"ring volume {vr} != {want_r}")

    full = contact_ring(D, (2.0, 5.0, 1.0), (0, 1, 0))
    vf = full.val().Volume()
    bbf = full.val().BoundingBox()
    ok = (vf > v + 1e-3                                  # the tail added material
          and abs(bbf.zmin - (1.0 - R * math.sqrt(2.0))) < 1e-3   # tail tip r*sqrt2 down
          and len(full.val().Solids()) == 1)
    print(f"with tail     vol {vf:.3f} tip z {bbf.zmin:.3f} "
          f"(want {1.0 - R * math.sqrt(2.0):.3f}){'' if ok else '  <-- FAIL'}")
    if not ok:
        fails.append("tail fuse/tip")

    # flat-printed ring: axis ∥ print_up allowed with support=False - and it
    # stays a ROUND disc (no teardrop noise in a flat print)
    flat = contact_ring(D, (0, 0, 0), (0, 0, 1), support=False)
    ok = abs(flat.val().Volume() - math.pi * R * R * T) < 1e-3
    print(f"flat ring     vol {flat.val().Volume():.3f}{'' if ok else '  <-- FAIL'}")
    if not ok:
        fails.append("flat ring")
    # ...but a supported ring with axis ∥ print_up must raise (no sideways tail)
    try:
        contact_ring(D, (0, 0, 0), (0, 0, 1))
        fails.append("parallel supported ring did not raise")
        print("parallel+support did NOT raise  <-- FAIL")
    except ValueError:
        print("parallel+support raises (ok)")
    try:
        contact_ring(0.0)
        fails.append("zero bore did not raise")
        print("zero bore     did NOT raise  <-- FAIL")
    except ValueError:
        print("zero bore     raises (ok)")

    if fails:
        print("FAIL:", *fails, sep="\n  ")
    else:
        print("OK - contact ribs are two nozzles (quality tier) wide AND "
              "proud; sideways stock is teardrop-profiled (constant ring "
              "width after a teardrop_hole bore); ring fuses its sideways "
              "tail; flat rings stay round; validation raises.")
    sys.exit(len(fails))
