# cadkit

Small, project-agnostic helpers for **parametric 3D-printing with CadQuery** — the
shared code behind a set of printable-hardware projects. Vendored into each project via
`git subtree`, so every project repo stays self-contained.

## Layout

```
cadkit/
  bearings.py        ball_bearing() / linear_bushing(): bought bearings drawn as the part (608,
                     688, LM8UU ... or any od x bore x width), placed by point + direction;
                     bearing_axle(): the printed axle a bearing runs on (shoulder on the inner race, pin at
                     the measured fit, optional clamp-screw hole); printed_pin_d(): that pin's diameter
  fasteners.py       M2/M4 hole + heat-set-insert geometry (self-tap now, insert later);
                     one FastenerSpec API, print-undersize aware
  threads.py         self-supporting 45° FDM screw threads (read THREADS_README.md first)
  joinery.py         printable mortise-and-tenon slide joints (read JOINERY_README.md)
  supports.py        teardrop + 45° wall-ramp support for short SIDEWAYS bosses
                     (horizontal cylinder off a wall, printed -Z→+Z)
  holes.py           teardrop_hole() — cutter for SIDEWAYS round holes: 45°
                     teardrop ceiling replaces the sagging round top; round
                     lower half untouched (pins/rods bear as in a round bore);
                     shaft_hole() / shaft_hole_d(): a ground shaft's seat at the
                     measured fit, teardrop or round by how it lies in the print
  printing.py        FDM minimum-material rule, counted in WHOLE BEADS (no
                     buffer — Arachne fills exact nozzle multiples cleanly).
                     min_wall(nozzle) = one bead = the hard floor;
                     min_wall(nozzle, beads=2) = 1.6 at 0.8 = the QUALITY
                     target. Aim at two; drop to one only in a tight room.
  contact.py         minimal-contact rub features: contact_rib_size(nozzle)
                     = exactly one nozzle (width AND proud; Arachne keeps
                     exact-nozzle lines); contact_ring() = ring + teardrop tail
  pcb.py             PCB mounting (one-screw cradle) + drawing-accurate JST headers
  board_geom.py      a ROUTED KiCad board as CAD solids: laminate, part bodies,
                     through-hole tails, mated plugs, connector mouths, silk
                     (read PCB_README.md first)
  board_check.py     gate: is the board the CAD draws the board that was routed?
  kicad_geom.py      KiCad-side exporter (run under KiCad's Python): routed
                     .kicad_pcb -> <board>.geom.json, the file board_geom reads
  kicad_silk.py      KiCad-side labeller: board name + revision, test-pad nets,
                     connector pinouts, each only where it fits
  pcbflow/           MAKE a board from code: one `elec/<board>.py` (SKiDL circuit +
                     placements) -> placed, autorouted, DRC-clean, labelled board,
                     its geom file and its fab package. gen.py (generator helpers),
                     layout/route/finish/verify/close_last, fab_package.py, example/
  PCB_QUALITY.md     THE standard PCB validation pass and the one place PCB lessons
                     go: automated rules (pcbflow/quality.py -- supply choke points
                     and drop, bypass capacitors, matched pairs, pinout citations)
                     plus a manual checklist each board signs with evidence
  step_export.py     export_step(obj, path) — names the STEP product after the file
  print_queue.py     step_files/: the one folder of STEPs to print now (queue, plates, done, sweep)
  overlap_check.py   parallel interpenetration gate (wrap in tools/check_overlaps.py)
  cq_colors.py       hex / 0..255 / name -> cq.Color, for baking colours into a STEP
  scratch.py         the fast per-part loop: cache the surroundings, rebuild one part
  lazy.py            lazy(builder): a module's solids built on first use, not on import
  desktop/           the desktop window's path tracer (Rust), built on first use
  web/               the assembly viewer, a web page: `from cadkit.web import show`
    export.py          parts -> assembly.glb + the kernel's own geometry, for measuring
    view.py            the local server, show(), and the scratch loop's export
    desktop.py         `py -3.12 -m cadkit.web.desktop`: the same page as a path traced window
    boards.py parts.py real part models on circuit boards
    finishes.py        what bought parts are made of: steel, brass, rubber...
    trace.py           the ray traced lighting level: pictures from a background Blender
    trace_blender.py   ... and the half of it that runs inside Blender
    viewer/index.html  the page (three.js); export(page=True) publishes it with a model
  tools/
    agent_sync.py    dev-only multi-agent git-worktree coordination CLI (run as a script)
```

Everything depends only on CadQuery/OCP and the standard library. The viewer needs a
browser and nothing installed; `show()` never raises, so viewer trouble can't break a
build. Its ray traced lighting level alone wants Blender on the machine, and is simply
not offered without one.

## Use

```python
from cadkit.fasteners import cut_anchor, M2, M4
from cadkit.threads import cut_thread, threaded_rod
from cadkit.joinery import PrintSpec, joint
from cadkit.step_export import export_step
from cadkit.overlap_check import run
from cadkit import cq_colors
from cadkit.web import show              # the model in a browser tab, kept current
```

A project vendors cadkit at its repo root and runs its build via `python -m` from there,
so `cadkit` is importable with no path hack.

## Vendoring into a project

```
git remote add cadkit https://github.com/gustebeast/cadkit
git subtree add  --prefix=cadkit cadkit main --squash    # first time
git subtree pull --prefix=cadkit cadkit main --squash    # to update later
```

## Changing cadkit — you MUST propagate to every consumer

cadkit is **vendored** (copied) into each project, so the copies **drift** the
moment the canonical repo changes — nothing forces them identical. Therefore a
cadkit change is not *done* when you commit it; it is done when every consumer
project has been re-pulled. **Never edit a project's vendored `cadkit/` in place** —
edit the canonical repo, then propagate.

The whole process is one command — **run it from the standalone canonical cadkit
checkout, after committing your change there** (it refuses to run from a project's
vendored copy):

```
py -3.12 tools/propagate.py        # pushes canonical, then re-pulls into every consumer
```

It pushes the canonical to its upstream (one source of truth), auto-discovers
every sibling project that vendors cadkit, and re-pulls the subtree into each.
A project with a **dirty** working tree is **skipped** (never auto-stashed) and
reported — commit or stash there, then re-run. The exit code is the number of
consumers *not* in sync, so `propagate.py` doubles as a gate: **0 means every
project is current.** Use `--dry-run` to preview, `--no-push` to pull only.

(The manual equivalent, per project, is `git fetch cadkit main &&
git subtree pull --prefix=cadkit cadkit main --squash` — but do not hand-run it
across N repos; that is exactly the step people forget, which is what drift is.)

See `THREADS_README.md` and `JOINERY_README.md` before changing threads or joinery —
both encode FDM-specific rules that fail silently if broken. See `PCB_README.md` before
putting a circuit board in a project: it holds the KiCad ⇄ CAD loop and the board-design
guidance (mounting, connectors, layout, pre-order checks) that no tool can enforce.
