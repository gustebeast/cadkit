# `threads.py` — self-supporting 45° screw threads in CadQuery, the reliable way

Cutting a printable helical thread in CadQuery / OpenCASCADE (OCCT) is a known
pain — the kernel fails **silently and weirdly**, returning a smooth cylinder, a
half-filled rod, zero solids, or hanging for minutes, all with *no error*. This
module encodes every workaround we had to find. Import it and move on with your
life; read this if you need to change it.

**Since 2026-12-03 every helix in this module is made by one helper,
`helical_body`, and nothing helical is ever cut from, or fused to, a cylinder.**
See "How it is built" below. The function signatures did not change.

```python
from cadkit.threads import threaded_rod, cut_thread

# short rods / nut cutters / test coupons:
nut_cutter = threaded_rod(minor_d=11, major_d=13, pitch=4, length=20)
piston = body.cut(nut_cutter)               # -> internal thread in the bore

# a long screw: build a SMOOTH blank, subtract the thread LAST, mill any flat AFTER:
blank = crest_cyl.union(shaft).union(head)  # all smooth
screw = cut_thread(blank, minor_d=11, major_d=13, pitch=4, length=146, z=64)
screw = screw.cut(flat_box)                 # flat AFTER the thread
```

## What the thread looks like

A single-start **45° trapezoidal** thread — symmetric flanks at 45°, with small
flats at the crest and root:

- **Self-supporting.** Because no flank exceeds 45°, an internal thread (a nut)
  prints with its **axis vertical** and needs *no support* in the bore. The screw
  side-prints cleanly too. This is the standard FDM "self-supporting thread".
- **Depth ≤ pitch/2.** 45° flanks need `(major-minor)/2 ≤ pitch/2`. E.g. pitch 4 →
  depth ≤ 2; we run Ø13/Ø11 = depth 1.0 with 1.0 mm flats for margin.
- **Built whole, not cut and not grown.** A threaded body is made directly from
  its own cross-section (next section). Do *not* sweep a ridge and union it onto
  a core, or sweep a valley and cut it from a rod, by hand: both are the boolean
  OCCT gets silently wrong.

## How it is built — `helical_body`

```python
from cadkit.threads import helical_body

# one LEAD of the body's meridian section, (r, dz), dz from -lead/2 to +lead/2:
# plain wall and thread form together. Here a sleeve r 5..8 with a round groove.
section = [(8.0, -1.5), (5.0, -1.5), (5.0, -0.8), ("arc", (5.8, 0.0), (5.0, 0.8)),
           (5.0, 1.5), (8.0, 1.5)]
sleeve = helical_body(section, lead=3.0, za=0.0, zb=40.0)
```

1. The section is swept **half a turn** along a helix. (A full turn or more
   touches itself where one turn meets the next and is invalid.)
2. That piece is copied, each copy turned 180° and raised half a lead.
3. The copies are **glued** (`BOPAlgo_GlueFull`). They meet face to face, exactly,
   so no surface is intersected with any other; it takes a fraction of a second.
4. Two planes trim the ends, at a start angle chosen so neither lies on a seam.
5. The result is **checked against its own arithmetic**: a screw-swept section
   holds `2π·r̄·A` per lead (Pappus). A solid that is not that raises.

`threaded_rod`, `cut_thread`, `teardrop_thread_cutter`, `multistart_rod` and
`cut_multistart_thread` all build their thread this way. A project's own helix
(a spring seat, a round groove, a custom profile) calls `helical_body` with its
section. Things to know:

- **The section must span one lead** with matching edges at `dz = ±lead/2`, and
  stay off the axis. For a solid rod pass `core=` (a plain cylinder fused down
  the middle, inside the section's plain wall).
- **The sweep's spine lies outside the section, as close as will glue.** With the
  helix through the section, or only just outside it on a steep multi-start lead,
  the half-turns' end faces are not exact copies and the glue joins nothing.
  `helical_body` tries 0.5 outside first and steps further out only if the pieces
  did not become one solid: a far spine always glues, but later booleans on the
  part can fail on its surfaces.
- **`cut_thread` / `cut_multistart_thread` replace the blank's skin.** Over the
  span, everything from 0.05 under the root outward is removed as a plain ring
  and a threaded sleeve is fused in. The span therefore comes out at exactly
  `major_d`, and a head or flange directly above it is harmless. A core or bore
  inside the root is untouched.
- **`thread_segments` and `multistart_valleys` are legacy.** They still return
  valley cutters (made by the same glued half-turns, so the cutter is sound),
  but cutting one from a blank is the old boolean. Prefer the rods.
- **Comparing two threaded solids: sample points**, do not boolean them. A
  symmetric difference of two near-identical threads is unreliable.

## Sideways (horizontal-axis) female threads — `teardrop_thread_cutter`

A female thread whose axis prints **horizontal** (a screw hole in a part that lies flat
on the bed) can't use a plain round bore: the bore's top arc is an unsupported overhang
that **sags into a rough, tight thread**. `teardrop_thread_cutter` is the cutter to
subtract for any horizontally-printed threaded hole. **Print-tested clean** (Ø6 cap
screw, PETG — see the clearance table). Orient the part so **print-up is +Y**.

It returns a threaded rod **unioned** with a self-supporting **hexagon peak** on its +Y
side — subtract it, then `clean=False` / don't heal (same thread rules):

```python
from threads import teardrop_thread_cutter
cutter = teardrop_thread_cutter(minor_d, major_d, pitch, engage_len,
                                z=z0, peak_h=..., over_lo=0.0)   # blind end flush
part = part.cut(cutter.translate((x, y, 0)), clean=False)
```

- **Keep the FULL round bore — never slice its top off.** A round screw needs that top;
  a secant/gable cut that removes it leaves solid material where the screw's upper half
  must go and the screw won't seat. The peak is *added* above the full bore, not carved
  out of it. (Cost a build to learn — the "gable" looked right and blocked the screw.)
- **The peak is a HEXAGON, not a plain teardrop.** The transition from round threads to
  the smooth attic runs on **45° planes** (the lines `y = ±x`, matching the thread's 45°
  flank), so the top-wedge ridges are cut **clean**. A horizontal base (plain
  trapezoid/teardrop) slices each tooth on a flat → thin sub-nozzle **slivers**. The
  hexagon's left/right corners (a +45° meeting a −45° edge) are 90°.
- The round lower ~270° stays threaded; the top ~90° is given up to the peak (same trade
  as the drive screw's milled flat). It grips fine.
- `peak_h` truncates the tip to a short flat **bridge** when the wall above the hole is
  thin (a small sag on a <2 mm bridge is harmless). `over_lo`/`over_hi` set the peak
  overshoot per end: **keep it at the MOUTH** (opens the teardrop cleanly where the
  socket exits into air), **zero it at a BLIND end** — else the hexagon drills a pocket
  deeper than the round bore and you get two visible hole depths.
- The thread **runs out** at each end through `threaded_rod`'s conical lead-in, so the
  last tooth dissolves into a smooth cone instead of a thin feather — don't "fix" it.

## Multi-start (quarter-turn) threads — `multistart_rod` / `cut_multistart_thread`

A cap that seals in a **90° turn** needs a multi-start thread: `starts` parallel
helices, each advancing `lead = spacing·starts` per turn (4-start × 4 mm spacing →
4 mm per quarter turn). The trick that keeps this inside everything already proven:
**the cross-section derives from `spacing`** (the caliper ridge-to-ridge distance),
so a 4-start spacing-4 thread is locally IDENTICAL to the pitch-4 single-start
profile — only the helix steepens (~24° lead angle at Ø12).

```python
from cadkit.threads import multistart_rod, cut_multistart_thread

# male collar on the nozzle (0.6 mm diametral clearance taken off the male):
nozzle = cut_multistart_thread(smooth_nozzle, minor_d=10.4, major_d=12.4,
                               spacing=4, starts=4, length=6, z=collar_z)
# female nut in the cap (cutter at NOMINAL size):
cap = cap_body.cut(multistart_rod(11, 13, spacing=4, starts=4,
                                  length=6.5, z=-0.5), clean=False)
```

Multi-start-specific rules (each verified by crest probes in `superglue-cap`):

- **One lead of section holds all the starts**, so the starts cannot erase each
  other and a short band (a 6 mm collar on a 16 mm lead) is built at exactly its
  own length. Nothing runs out above the band or notches the shoulder below it.
- **Phase is absolute**: a valley's centre sits in the XZ plane at every whole
  multiple of `spacing` in z, so a male and a female placed anywhere mesh.
- **A healthy N-start thread probes IDENTICALLY at θ and θ+360°/N** (and for even
  N, at θ+180°) — that symmetry is a quick sanity signature, not a bug.
- Self-locking is weak at steep leads (24° > friction angle): a quarter-turn cap
  holds shut by seal friction. If it backs off, add a detent, don't flatten the lead.

First deployment: superglue-cap nozzle↔cap (Ø13/Ø11, spacing 4, 4-start, 0.6 mm
diametral clearance off the male, 0.4 nozzle). **Print-fit pending** — record the
verdict in the clearance table below when it's in.

## Clearance (print-tested)

Thread clearance is print-dependent — nozzle width, layer height, orientation, and
material all change how much slop you need, so **record what you measure**. Tip: when
the nut is already printed, put the clearance on the **screw** side (shrink the screw,
keep the nut cutter fixed) so you only reprint the screw.

Tested combinations (append as you find them):

| thread | clearance (diametral) | nut / socket print | screw print | nozzle | layer | result |
|---|---|---|---|---|---|---|
| Ø13/Ø11, pitch 4, 45°, depth 1.0 | **0.8 mm** (0.4/side) | axis vertical (self-supporting bore) | on its side, on the flat | 0.8 mm | 0.24 mm | threads fast & easy, a bit loose — fine when the nut is well supported in X/Y |
| Ø6/Ø4.4, pitch 3.5, 45°, **teardrop socket** | **0.4 mm** (0.2/side) | **horizontal axis, hexagon peak up** | on its side, on the flat | 0.8 mm | — | **PETG**: turns in/out easily, on the **loose** side — a good friction hold for a cap here; go **0.2–0.3** for a snugger fit on other projects |

## The rules

The old method (helical valleys cut from a crest-diameter blank) needed seven
rules, each of which cost a build: 4-point profiles only, sweeps under ~100 mm,
abutting phase-aligned segments, whole-turn heights, nothing wider above the
span. `helical_body` removes the cause of all of those. What is left:

1. **Depth ≤ pitch/2** for the 45° trapezoid (checked, raises).

2. **Thread LAST.** Booleans on a finished, many-face thread are slow. Build the
   smooth blank (crest rod + shaft + head) first, thread it, and mill any flat
   after the thread.

3. **`clean=False` on every boolean that touches a thread, and never
   `heal()`/ShapeFix a threaded part.** CadQuery's default post-boolean unify
   (`ShapeUpgrade_UnifySameDomain`) and OCCT's `ShapeFix` both crash or hang on
   the many-face helix. The un-unified solid exports to STEP and slices fine.
   A part that goes on being built after its thread is in (a collar with a
   threaded post, then holes) wraps that work in `with threads.no_clean():`; the
   unify step hangs there. (Not as a decorator on a `cadkit.kept` builder: kept
   then cannot see what the builder calls.)

4. **Do not sweep a helix yourself.** Give `helical_body` the section.

Still worth a **crest probe** after any change: march up Z at
`r = major/2 - 0.15` and classify point-in-solid; a real thread alternates
`#....#....#`.

## Debugging approach (reuse these)

When a thread change misbehaves, don't stare at the render — **probe**. The scratch
scripts that cracked this (kept in the session scratchpad) were:

- **crest probe** — march up Z at the crest radius, print `#`/`.`; catches
  smooth/filled/partial instantly. **Probe OFF the θ=0 seam plane** (e.g. at
  θ=90°/270°): the helix start/end profile faces lie exactly in y=0, and
  `BRepClass3d_SolidClassifier` reports those boundary faces as not-inside —
  a healthy thread reads broken there (cost a debug session in superglue-cap).
- **height matrix** — sweep single cuts at heights 12…150 and at cylinder-vs-sweep
  height combos; this is how the ~100 mm limit and the whole-turn rule surfaced.
- **min-wall / distance probes** (`BRepClass3d_SolidClassifier`,
  `BRepExtrema_DistShapeShape`) for rims and clearances.

## Prior art

This matches long-standing CadQuery/OCCT reports — the "silent empty result on
helix boolean" and "split the helix into <360° segments" advice:
- <https://github.com/CadQuery/cadquery/issues/1328>
- <https://github.com/CadQuery/cadquery/issues/595>
- <https://github.com/CadQuery/cadquery/issues/407>
