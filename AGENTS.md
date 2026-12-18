# cadkit — CAD & 3D-printing conventions

`cadkit` is a small, project-agnostic CadQuery / 3D-printing toolkit, **vendored into
each project** at `<project>/cadkit` via `git subtree` (canonical upstream
github.com/gustebeast/cadkit). This file travels with it — **read it before doing
CAD / 3D-printing work in any project that vendors cadkit.** For a NEW project, install
the `parametric-3d-printing` skill and copy a reference project (`retractable-cable-spool/`
is canonical).

Commands below say **`python3.12`**: the project's Python, whatever the system. On Windows,
where only the launcher is installed, read it as `py -3.12`; everything else is identical.
Scripts that start Python themselves use `sys.executable`, and the ones that need KiCad's
(they `import pcbnew`) are run as `python3.12 cadkit/kicad.py <script> [arguments]`, which
finds KiCad on any system (`cadkit/pcbflow/kicad_env.py`; on its own it says what it found).
**One code path for both systems**: no `C:/...` in a script, no second copy of it for Linux.
On Linux, `cadkit/tools/setup_linux.sh` makes the Python environment and the `python3.12` command.

## Skills & shared code
Two layers of reusable capability back a cadkit project:

- **The `parametric-3d-printing` skill** lives in the agent's **skills folder**
  (under the home directory). Skills are self-contained playbooks the agent loads on
  demand; this one is the general CadQuery-for-3D-printing workflow (requirements
  gathering, real-world dimension research, print-friendly rules, tolerances,
  supports). It's the "CAD skill" / "cad-skill" the notes here refer to, and it
  auto-loads when a task looks like designing a printable part. **A cadkit project
  OVERRIDES two of its defaults:** export **STEP, not STL** (no preview PNGs — see STEP
  conventions below), and preview in the **web viewer** (`cadkit.web`), not the
  skill's headless renderer. Use the skill for *method*; use this file + `cadkit`
  for *how we actually build and view*.
- **`cadkit` — shared, project-agnostic utilities**, vendored at `<project>/cadkit`
  (git subtree; canonical upstream github.com/gustebeast/cadkit). Imported as
  `cadkit.*` — NO sys.path hack, because every build runs via `-m` from the project
  root, so the vendored package is already importable:
  - `cadkit.step_export` — `export_step()` (names the STEP product after the file stem) · `export_print()` / `print_pose()` (per-part STEPs export print-oriented — see STEP conventions)
  - `cadkit.print_queue` — `export_part()` / `export_plate()` / `done()` / `sweep()`: the ONE step_files/ folder of STEPs to print now, shared by every worktree
  - `cadkit.orientation` — `PrintOrientation` (a part's bed face + why, declared once) · `JointSite` · `facing_for()` (derives the joinery `facing`) · `require_declared()` · `unconfirmed()`
  - `cadkit.overlap_check` — the parallel interpenetration engine (see the overlap gate)
  - `cadkit.threads` — **self-supporting 45° screw threads**; read **`cadkit/THREADS_README.md`**
    before changing any thread (OCCT fails *silently* in ~7 documented ways — a smooth
    or half-filled rod, 0 solids, or a multi-minute hang). Three public cutters, and you
    **CALL them, never re-model a thread**: `threaded_rod` (short internal/nut threads),
    `cut_thread` (long screw from a smooth blank), and `teardrop_thread_cutter` (a
    **SIDEWAYS/horizontal-axis female thread** — full round bore + a self-supporting
    hexagon peak on the +Y print-up side; print-tested clean, Ø6 in PETG)
  - `cadkit.joinery` — **printable mortise-and-tenon slide joints** (dull arrowhead);
    read **`cadkit/JOINERY_README.md`** first. THE recipe for a tenon printed SIDEWAYS
    (+Y build) mating a mortise printed flat (−Z→+Z) is `ramp=True, hook_h=…`
    (print-validated); plain 45°-everywhere profiles cam apart along the up-ramp
    diagonal — don't reinvent this joint, call the library.
  - `cadkit.fitted_joint` — **print-fitted straight slide joints, for NEW work**.
    `halves(tenon, socket, c, …)` with `suggest(tenon, socket, length, tenons, fit, materials)` — clearance is PER JOINT — uses
    clearances measured per print pair (full length: up/up 0.45, N/N 0.55, N/down
    0.30 in PETG-GF with a 0.8 nozzle; `joint()`'s 0.15 default is far too tight). Corners are drawn at what prints and
    clearance is even all round. Provisional until full-length coupons are printed;
    see the JOINERY_README section.
  - `cadkit.board_geom` / `cadkit.board_check` / `cadkit/kicad_geom.py` /
    `cadkit/kicad_silk.py` — **circuit boards shared between KiCad and the CAD**; read
    **`cadkit/PCB_README.md`** before designing or modelling any PCB. The board in the
    assembly is READ BACK from the routed `.kicad_pcb` (`kicad_geom.py` under KiCad's
    Python → a tracked `<board>.geom.json` → `Boards(geom_dir).solid(board)`), never
    typed in by hand, and `board_check.check` gates that the CAD draws the routed board.
    **To MAKE a board, do not write a pipeline and do not hand-route: `cadkit/pcbflow`
    already is one.** Copy `cadkit/pcbflow/example/blinky.py` to `elec/<board>.py`,
    state the circuit (SKiDL) and where each part goes (`BOARD_NOTES`, derived from the
    mechanical model), run it, then run `cadkit/pcbflow/finish.py elec/out/<board>`
    under KiCad's Python: placed, autorouted, DRC-checked, labelled, exported. PCB_README
    §0 is the walkthrough.
    **Every board is held to `cadkit/PCB_QUALITY.md`** — the standard validation pass:
    automated rules (`cadkit/pcbflow/quality.py`, run by `finish.py`) and a manual
    checklist you perform against the datasheets and sign, with evidence, in the
    board's `BOARD_NOTES["quality"]`. Do not order, or call a board done, above
    `0 FAIL, 0 OPEN`. When a board comes back wrong, or a review finds what no rule
    caught, add the rule THERE (in the canonical cadkit repo) — that file's "Adding a
    learning" section is the procedure.
    The same README carries the PCB design guidance (mounting, connector choice,
    layout, pre-order checklist). `cadkit.pcb` is the plastic side: `pcb_cradle` and
    drawing-accurate JST headers.
  - `cadkit.fasteners` — shared M2/M4 hole/insert dims · `cadkit.cq_colors` — baked STEP colours
  - `cadkit.web` — the assembly viewer, a web page (`from cadkit.web import show`): select / hide /
    isolate, section, measure, shadows; real part models on circuit boards; publishable as a site
  - `cadkit.lazy` — `name = lazy(_build)`: a module's solids built on FIRST USE, so a module
    that imports another for a dimension does not wait for its parts
  - `cadkit.scratch` — the fast per-part iteration loop: cache the surroundings,
    rebuild only the part under work, and (`--gate`) run the project's own gates over
    that cache instead of a full rebuild; `cadkit.agents` — who owns which portion
  - `cadkit/tools/agent_sync.py` — the multi-agent worktree/merge CLI (run as a script)

  **Changing a shared util — edit the canonical repo, then PROPAGATE.** cadkit is
  vendored (copied) into each project, so the copies DRIFT the moment canonical
  changes. A cadkit change is not done when you commit it — it is done when every
  consumer has been re-pulled. So: edit the **canonical** repo (the `../cadkit`
  sibling, upstream github.com/gustebeast/cadkit), commit there, then run the one
  command that does the whole fan-out:
  `python3.12 ../cadkit/tools/propagate.py` — it pushes canonical to the upstream and
  re-pulls the subtree into every sibling project that vendors cadkit (dirty repos
  are skipped and reported; exit code = consumers not in sync, so 0 = all current;
  `--dry-run` previews). **Never hand-edit a project's vendored `cadkit/`** and
  never rely on remembering to `subtree pull` each repo by hand — that forgotten
  step IS the drift. (Read `cadkit/README.md` → "Changing cadkit" for the details.)

**After changing a shared cadkit module, run its self-tests:** `python3.12 -m cadkit.tools.selftest`
(all of them, ~20 s; a word after it picks by name, `pcbflow` for the board flow's; `--list` shows
each one's own command). A module that gets a self-test is added to that file's list; a board-flow
test is found by its name (`pcbflow/test_*.py`) and, when it works on a real board, says SKIP without
one through `_testargs.need` instead of crashing.

## The build loop
Build with `python3.12 -m src.build` from the project folder. That builds every part
(print STEPs only for what is queued in step_files/, see STEP conventions) **and** refreshes the model in the web viewer via `show()` — no separate
launch step, no Onshape.

**Write outputs relative to the build script, never to the cwd.** Anchor every
output path (and `show()`'s `root=`) to `OUT = pathlib.Path(__file__).resolve().parent`,
e.g. `export_step(obj, str(OUT / "housing.step"))`, `show(parts, root=OUT)`.
A bare `"housing.step"` writes to wherever the build was *launched* from — which
scatters files into a parent dir when a package is run as `-m pkg.build`, or into
the build counter's folder. `__file__`-anchored paths land in the project folder
no matter the cwd.

## The viewer
`from cadkit.web import show` puts the project's model in a browser tab:

```python
show([(name, solid, colour), ...], root=OUT, title="My Project")
```

It meshes the parts into `<project>/.webview/` (git-ignored by its own ignore file),
starts a small local server if none is running, and opens the page the first time. **An
open page reloads the model by itself** on every later `show()`, keeping the camera and
whatever is hidden — so the loop is: build, look. **A part can carry a description**
(`show(..., descriptions={name: "cut 250 mm"})`), drawn smaller and grey under its name
when selected; every cable drawn with `cadkit.cables` gets its length as drawn there
automatically (a project's own line outranks it — it knows the spare and the lay).
`show()` never raises — viewer trouble
can't break a build. Each project (and each worktree) is served on its own port, counting
up from 8137; the run prints the URL. To reopen the last model without building:
`python3.12 -m cadkit.web.view` from the project folder -- which is all a project's root
`View Assembly.cmd` (Windows) and `View Assembly.sh` (Linux), the double-click targets, do:

```bat
@echo off
REM Double-click to open this project's last-built model in the web viewer.
cd /d "%~dp0"
py -3.12 -m cadkit.web.view
```
```sh
#!/bin/sh
# Double-click to open this project's last-built model in the web viewer.
cd "$(dirname "$0")" && exec python3.12 -m cadkit.web.view
```

**The page:** click selects (shift adds), `x` hide, `i` isolate, `u` show all, `z` zoom,
ctrl+z / ctrl+y undo and redo those; `p` the parts list, `c` a section cut, `m` MEASURE.
Measure reads the CAD kernel's own numbers — distance, angle, radius, between corners,
edges, axes and faces — not triangles, so what it says is the model's figure. `l` steps
the lighting (plain / shadows / shadows + occlusion): drawn every frame, and the page steps
down by itself on a device that cannot hold 60 fps. RAY TRACING IS THE DESKTOP APP'S ALONE:
a browser cannot reach a card's ray-tracing hardware, so the page only says where to get it.

**The same viewer as a desktop window, path traced throughout:**
`python3.12 -m cadkit.web.desktop` (Windows and Linux). It shows the SAME page, see-through, over a
path tracer of its own (`cadkit/desktop`, Rust on wgpu, the card's ray-tracing hardware
through DirectX 12 or Vulkan on Windows, Vulkan on Linux): the page stays the whole of the UI (it picks, measures and
lists on the model as ever, and tells the tracer the camera, what is hidden, selected,
posed and cut) and draws the model itself only in a browser. So a control added to the
page works in both, and only what changes THE PICTURE needs a word to the tracer
(`nativeState()` in the page, the `view` message in `desktop/src/main.rs`). Moving, it is
a few samples a pixel, denoised; at rest it gathers to a finished picture
in well under a second and then stops working the card. The program is built on first use with Rust's cargo and kept outside
the project (`cadkit/web/desktop.py` says where).
What differs between systems is in `desktop/src/platform`; a fix belongs in the shared code unless it is a
system's own. **Test it where the user does not see it**: `--unseen` on Windows; on Linux
`desktop/hidden_desktop.sh` starts a desktop on no screen (and photographs it; `desktop/hidden_input.py` is its mouse and keyboard), with
`CADKIT_DESKTOP_HOME` / `CADKIT_DESKTOP_PORT` set so that the user's own viewer is let be.

**What a project can hand it** (keywords of `show()` / `cadkit.web.export()`):
`boards=` its `cadkit.board_geom.Boards`, and every circuit board gets real part models
in place of the footprint boxes (from KiCad's library: installed, or just the files a
board uses, fetched once and kept in `~/.cadkit`; else parts drawn by `cadkit.web.parts`); `materials=` a name → what-it-is-made-of function: a
printed part's filament, whose colour and surface it is then shown in, or a bought part's FINISH
(`cadkit/web/finishes.py`: steel, polished, brass, gold, rubber, board...), so a bearing
does not look moulded (component models get their metal from the library's own pin
colours); `extras={"title", "subtitle", "build"}`; and a `rig.json` beside the model animates
a mechanism. `export(..., page=True)` writes the page beside the model: that folder is a
web site, which is how a project publishes its model (GitHub Pages serves it as is).

`show()` also takes the path of an assembly STEP, for a model something else wrote.

## STEP file conventions
- **Export STEP, never STL.** This workflow is STEP-only: the slicer consumes STEP,
  and STEP keeps the named, coloured, exact solid that STL discards. Use
  `export_step(obj, "name.step")` for a part (see naming bullet). **Do not write `.stl`** (no `.stl` outputs, no STL previews). ⚠️ The
  `cad-skill` emits STL + preview PNGs by default — override it and produce
  `.step` instead.
- **STEPs go to ONE folder, and only when the user is about to print them** (user,
  2026-12-03): `<main worktree>/step_files/`, through `cadkit.print_queue`. The folder
  sits EMPTY. When the user asks for a print, write it there and it is registered in
  `step_files/queue.json` with the worktree that wrote it; the user tests it; once they
  confirm it, `python3.12 -m cadkit.print_queue done <file>` deletes it, and it stays gone
  until someone asks again. A build writes NO part STEPs by default: it deletes every
  file in step_files/ with no entry (`print_queue.sweep`) and rewrites only the entries
  ITS OWN worktree made, so agents queue test pieces side by side without deleting or
  overwriting each other's. Never write a print STEP anywhere else (no material
  folders, no `src/test/test_*.step`, no worktree-local copy):
  ```python
  from cadkit import print_queue as pq
  pq.export_part("collar_3", part, PRINT_ORIENTATION["collar_3"], "petg-gf",
                 note="bore fit trial", by="branner")      # -> petg-gf-collar-3.step
  pq.export_plate("joint_trial", [("tenon", a, PO_A, "petg-gf"),
                                  ("mortise", b, PO_B, "pctg")])  # -> mixed-joint-trial.step
  ```
  **Names:** `<material>-<name>.step`, `_` written `-`. **Several parts to print at
  once go in ONE plate file** (`export_plate`): each part in its own print pose, laid
  out on the bed (235 x 250 usable), each its own top-level object named after it, so
  the slicer can print by object. Parts in more than one material: prefix `mixed-`.
  `python3.12 -m cadkit.print_queue list` shows what is queued and who asked.
- **EVERY printed part DECLARES its print orientation — required, never
  defaulted** (user, cable-spool #1070). A part's bed face is a fact about the
  part; state it ONCE, as a `PrintOrientation` with the REASON for it, and both
  consumers read that one declaration — STEP export poses with it, and the
  joinery derives each joint's `facing` from it:
  ```python
  from cadkit.orientation import (PrintOrientation as PO, JointSite,
                                  require_declared, unconfirmed)
  from cadkit.step_export import export_print

  PRINT_ORIENTATION = {      # one table beside PARTS — the project's record
      "lid":   PO("flip", "modelled top is the bed — the slots print clean"),
      "frame": PO(None, "models as printed"),
      "lever": PO(((1, 0, 0), -90), "stands on its +y outer face"),
  }
  require_declared({n for n, _p, _f in PARTS}, PRINT_ORIENTATION)   # import time
  export_print(part, PRINT_ORIENTATION[name], fname)
  ```
  `export_print` **refuses** a part whose orientation is not declared, and
  `require_declared` names both a missing part and a stale entry. This is not
  ceremony: export used to read the table with `PRINT_ROT.get(name)`, so a
  MISSING entry and a deliberate "this models as printed" were the same value
  — `None`. A TPU pin shipped standing on its end, a 5.9:1 tower, because
  nobody had ever declared its bed face and nothing could tell. **An omission
  and a claim are different.** Per-part STEPs therefore always land in the
  slicer print-oriented — rotated onto the declared bed face, dropped to z = 0,
  centred on x/y — so nothing needs flipping in Bambu. Posing is **export
  ONLY**: the assembly keeps every part as-modeled (add the untransformed part
  to `cq.Assembly`). When a part's print direction changes, its entry changes in
  the same commit.
- **A joint declares WHERE IT SITS; `facing` is derived, not asserted.** Build a
  `JointSite(install_dir=..., normal=...)` — the direction the mortise host
  travels to go on, and the mating plane's normal, both in the frame the parts
  are MODELLED in — and let each half's spec come from the site plus that
  host's declared orientation:
  ```python
  SITE = JointSite(install_dir=(0, -1, 0), normal=(0, 0, 1))
  tspec = PrintSpec.at(SITE, PRINT_ORIENTATION["frame_bottom"], material="PETG-GF")
  mspec = PrintSpec.at(SITE, PRINT_ORIENTATION["horn_cap"],     material="PETG-GF")
  ```
  Writing `facing="up"` by hand states the same fact a SECOND time, worked out
  in your head by mapping the joint's local axes onto the global ones — a
  mapping that then survives only as a comment beside the call and that nothing
  checks against the orientation the STEP actually exports with. Both
  directions are needed: for an x-family joint, 'up' and 'side' are BOTH
  perpendicular to the install axis, so the install direction alone
  under-determines the answer. `PrintSpec.at` raises when the part's build
  direction lines up with none of the joint's axes — that means one of the
  three directions is wrong, which is a finding, not an inconvenience.
- 🚩 **An UNCONFIRMED orientation is a red flag you must clear first.**
  `PO(..., confirmed=False)` means somebody — usually an agent migrating a
  project — made a best-effort guess about a part they had not studied. The
  build prints these on every run (`unconfirmed(PRINT_ORIENTATION)`). **If you
  are about to work on a part whose orientation is unconfirmed, settle the bed
  face with the user and set `confirmed=True` BEFORE doing anything else to
  it.** Do not model, gate or export changes to that part on top of a guess:
  the bed face decides which faces are overhangs, which slots bridge, and which
  way every joint on it prints — so a wrong guess silently invalidates the
  overhang gate and the joinery for the whole part.
  `cadkit.tools.suggest_orientation` is where a `confirmed=False` entry
  should come from — it measures all six axis-aligned bed faces (unsupported
  area, footprint, aspect) and ranks them, so a migrated project gets a
  MEASUREMENT rather than a coin flip. It still cannot know which faces must
  be cosmetic, which way the part is loaded (layer adhesion is the weak axis),
  or what mates with what — which is precisely why its output is unconfirmed.
- **Migrating a project does not change how anything prints.** A part that never
  declared a bed face was still being exported SOME way — as-modelled — and
  that is the orientation its STEPs have always had and its prints have always
  used. So declare THAT, `confirmed=False`, and put what the measurement
  suggests in the `why` for whoever settles it. Silently re-posing a part
  because a tool scored another face higher changes a print the user did not
  ask to change, and on a load-bearing part it changes which direction the
  layers are pulled apart in. The exception is a part whose orientation the
  project ALREADY documents in prose: encode that (`confirmed=True`), even
  where it re-poses the STEP, because the file then matches the print the
  project says to make instead of needing a flip by hand in the slicer.
- **Name every product to match its filename.** A bare
  `cq.exporters.export(part, "housing.step")` names the STEP product *"Open
  CASCADE STEP translator 7.8 …"*, which is what Bambu then displays. Use
  the shared exporter instead — it exports normally, then rewrites the product
  name to the file stem (a single, correctly named product):
  ```python
  from cadkit.step_export import export_step
  export_step(part, "housing.step")          # imports/slices as "housing"
  ```
- **Dummy / purchased parts get NO standalone STEP** (springs, bearings, screws,
  switch bodies, motors) — they appear ONLY in the assembly, for fit-checks.
- **The assembly is a LIST, not a file** — `[(name, solid, colour)]`, every part placed
  as-built, kept SEPARATE and coloured. It is what `show()` and the gates are given;
  each name is a selectable, coloured part in the viewer. Do not write it out as one
  STEP as a matter of course: on a big model that file is the slowest thing in the
  build and nothing reads it. Write one only when something outside the project asks
  for it.

## Test parts / print-fit coupons
Sometimes you want a small COUPON to test-print a tricky feature (a thread fit, a
snap joint) without printing the whole part. Two rules keep coupons honest and
zero-maintenance:

- **SHARE CODE with the real part — never re-model the feature for the coupon.** Factor
  the feature's geometry into ONE function (e.g. `cut_cap_socket(solid)` in a shared
  module) and have BOTH the real part and the coupon call it. A hand-retyped copy drifts
  silently — you tune the coupon, the real part doesn't change, and the test stops being
  representative. The coupon should be *the real geometry*, just re-oriented for printing
  (match the real part's PRINT ORIENTATION — that's usually the whole point of the test).
- **Keep a coupon's MODULE in `src/test/`** (`src/test/pin_gauge.py`), and export its
  STEP through `cadkit.print_queue` like any other print (`petg-gf-test-pin-gauge.step`,
  the name starting `test-`), never beside the module. The module is the coupon's one
  self-contained home, deleted in one stroke when it has served; its STEP is gone from
  step_files/ as soon as the user confirms the print (2026-12-03: this replaces both
  `src/test/test_*.step` and the older PROJECT ROOT rule).
- **RENDER coupons IN the assembly too, off to the side** (`.add(coupon.translate((90,0,0)),
  name="…_coupon", …)`) so they're rebuilt with every `src.build`, visible in the
  viewer, and can't silently diverge from the model. Give them a non-TPU colour and
  a `_coupon` name so they read as test pieces, not product parts. Prefer building the
  coupon from `src.build` alongside the real parts (a `tools/*.py` that only
  writes its STEP when hand-run can go stale between regenerations — if such a tool
  exists for gating reasons, keep its geometry shared-code so staleness can't lie about
  the design, and rerun it after dimension changes). Once a coupon's fit is print-validated
  and the design has settled, it's fine to remove it from the build to de-clutter.

## ALWAYS announce the build number
The assembly floats a 3-D build number, bumped every full build; the build prints
`[build #N]`. **Tell the user that number every time it changes** (e.g. "Pushed
build #42.") — it's their proof a fresh model reached the viewer.

## Overlap gate (catch part collisions)
After a build, run an overlap check to confirm no parts unintentionally
interpenetrate — it catches real regressions (e.g. a wall-thickness bump driving
the I/O jacks into an endplate). The shared engine is **`cadkit.overlap_check`**
(parallel: build once, serialize shapes, hand bbox-surviving *pairs* to a worker
pool). Each project adds a thin `tools/check_overlaps.py` that supplies its parts
(`collect_components()` → `[(name, cq.Shape)]`) and an `intended(a, b)` whitelist of
designed contacts, then calls `overlap_check.run(components, intended)`:

```
python3.12 -m tools.check_overlaps        # exit code = unintended pairs; 0 = clean
python3.12 -m tools.check_overlaps --all  # also list the intended contacts
```

**Know what a standalone gate run actually costs.** The time the gate prints is
only the *pairwise scan*. Everything before it is `collect_components()` — a
COMPLETE model build, the same one `src.build` does. So gate-then-build pays for
**two** full model builds, and the scan is the cheap end of it: with the
incremental pair cache a warm scan is a few SECONDS (only pairs whose geometry
changed are re-measured), against minutes to rebuild the model.

The fix is to fold the scan into the build, which already has the components in
memory: `src/build.py` runs it at the end of `_export_assembly()` (see
`_report_overlaps`), making a whole-tree gate cost ~+15 s instead of ~+6 min, and
the build's exit code non-zero on a NEW overlap (`OVERLAP_BASELINE` holds the
accepted, separately-tracked ones). `--no-gate` / `--gate-full` override it.

**Which checkers run by themselves.** A build runs the overlap gate and the sweep
gate, and PRINTS the dead-code report (`tools/check_dead.py`, report-only — it
never fails a merge). Everything else — ceilings, walls, beads, thin, part specs,
cable pairs — is opt-in, so run the one that covers what you just touched: a new
overhang means `check_ceilings`, a new wall means `check_walls`.
`tools/check_overlaps.gate(comps, ...)` is the shared entry point both use — a
project's `main()` builds then calls it; the build calls it with what it has.
This is only safe because `overlap_check._detached_main()` stops the spawned
workers from re-importing the caller's `__main__` (which, called from the build
script, would re-run its module-level geometry in EVERY worker).

Caveats: it only finds *interpenetration* — NOT too-thin walls, too-tight
clearances, or missing/should-touch contact (use point-probes / cross-sections for
those), and a wrong whitelist entry can mask a real clash. OCCT booleans are
memory-bandwidth-bound, so it's ~2-3x with cores, not linear — treat it as a
pre-commit gate, not an inner-loop check.

## M2 / M4 holes — self-tap now, insert later
Default M2 screw holes to **Ø2.2 mm**. At that size an M2 screw self-taps and
holds directly, so the first build needs no heat-set inserts — simpler part,
simpler assembly.

Self-tapped plastic threads strip after enough insert/remove cycles, though. So
**wherever the surrounding wall has room, also sink a Ø3.3 mm × 3.5 mm heat-set-
insert pocket, concentric with the Ø2.2 hole and opening at the hole mouth**
(Ø2.2 / Ø3.3 / 3.5 = `M2_SELFTAP_D` / `M2_INSERT_PILOT_D` / `M2_INSERT_DEPTH`,
shared in `cadkit.fasteners` — never redefine per project). The part still ships
and runs on the bare Ø2.2 self-tap; the Ø2.2 continues below the pocket so the
screw bites on the first build. If those threads later strip, melt a heat-set
insert into the waiting Ø3.3 × 3.5 pocket and switch to it — no reprint, no redesign.

Rule of thumb: **Ø2.2 always; Ø3.3 × 3.5 insert pocket as a built-in fallback
wherever wall thickness allows.**

**Don't hand-roll the hole — `cadkit.fasteners` draws it.** Both the numbers
AND the geometry are shared; a project should never `makeCylinder` its own M2
bore. Cutters come in two flavours, and picking the wrong one is the easy
mistake:

- **`cut_m2_anchor(w, pnt, dir, depth)`** — the DEFAULT, and the convention
  above: Ø2.2 self-tap running `depth`, with the Ø3.3 × 3.5 pocket waiting
  concentric at its mouth. Use wherever **the screw threads into this part**. It
  raises if `depth <= M2_INSERT_DEPTH` (the pocket would swallow the whole bore,
  leaving nothing to self-tap); pass `pocket=False` where the wall is too thin.
  Keep `m2_anchor_bite(depth)` ≥ 2 mm.
- **`cut_m2_insert_bore(w, pnt, dir, clr_len)`** — insert-MANDATORY: Ø3.3 × 3.5
  pocket, then Ø2.4 *clearance* (which no screw can bite). **No self-tap
  fallback.** Correct ONLY where the screw must pull two lugs together (a pinch
  clamp) or pass through into a far part.

**One API, all sizes.** `M2` and `M4` are `FastenerSpec`s; the geometry functions
take a spec, so both sizes are the same code with different constants
(`cut_anchor(M2, …)` / `cut_anchor(M4, …)`, or the pre-bound `cut_m2_anchor(…)`).
Nothing about a size is special-cased — `selftap_d = screw_d + 0.2` (FDM holes
print undersize), `shaft_clr_d = screw_d + 0.4`, and **`min_bite = 5 × pitch`**
(five engaged threads: M2 → 2.0, M4 → 3.5). Adding M3 means adding one spec.

**The overlap gate has an INCREMENTAL CACHE.** `overlap_check.run(..., cache=<path>)`
keys each pair's common volume by the two shapes' BRep fingerprints, so a rebuild
re-booleans only the pairs whose parts actually changed. Measured on a 664-part
instrument: a full build went 489 s -> 156 s, the gate itself 335 s -> 3.3 s. It is
lossless -- a changed part misses and recomputes -- and it is NOT an exclusion list:
the bbox reject already drops ~98.6% of pairs, and the survivors are exactly the ones
nobody should assume are safe.

**Every cutter takes `print_up`** (the part's build direction). A hole along it
stays round; sideways or oblique it gets `holes.teardrop_hole`'s peak — pocket,
self-tap and clearance alike. Pass it wherever the part's orientation is known,
so the hole follows the part if that orientation changes (None = plain cylinder).

**Every round hole in a printed part comes from a cadkit cutter, never a bare cylinder**
(`supports.printable_bore`; `holes.shaft_hole` for a shaft's or a bearing's seat; the
fastener cutters for screws). A cylinder cut by hand gets no teardrop and no measured
fit size. A hole that must stay round says so at the cutter with its reason:
`round_because="..."`. A project's `tools/check_holes.py`, where it has one, fails on a
new bare cylinder inside a `.cut(...)`; run it before you hand work over.

**A screw clamping several parts: `ScrewJoint`.** Define the joint ONCE (entry point,
direction, stock screw length, head recess, where the insert's pocket opens, where the
hole stops) and hand it to every part: each cuts `joint.cutter(its own print_up)`, and
the assembly draws `joint.dummies(screw_name, insert_name)`. It refuses a screw that
would bottom before seating or bite under `min_bite`.

**Size the wall to `spec.anchor_min_wall`** (= `insert_depth + min_bite`; 5.5 mm
for M2, 8.5 for M4). Thinner and you must give up one end — so when you place a
screw that threads into plastic, budget that much wall from the start.

**Deviations are allowed but must say why, in code.** Each escape takes a reason
string, so no compromise ships silently and every one is greppable:
`cut_anchor(…, pocket=False, reason=…)` forfeits the insert path;
`cut_insert_bore(…, reason=…)` forfeits the self-tap (this is what a **set
screw** must use — it may never self-tap); `cut_anchor(…, short_bite=…)`
acknowledges a bite under `min_bite`. **Before deviating, try
`cut_boss_anchor()`** — grow a boss and *make* the room. That isn't a deviation,
and it's usually available.

**A nominal `depth` cannot see a thin wall.** A through-bore across 4.6 mm of
material nominally has 20 mm of bite and really has 1.1 mm. Use
`measured_bite(solid, …)` / `assert_bite(…)` on the *finished* part, and gate it
in `tools/check_m2_anchors.py` (see the retractable-cable-spool project).

**The anchor's mouth is the face the INSERT enters, not necessarily the face the
screw enters.** Usually they're the same (a blind hole in a wall). In a pinch
clamp they're opposite: the screw must spin free in the near lug to pull the
joint closed, so the anchor lives in the far lug — and its pocket opens on that
lug's OUTER face, where a soldering iron can reach, with the Ø2.2 self-tap
running from there back toward the slit. Same `cut_m2_anchor` call, just mouthed
from the outside and pointing inward. Don't invent a special cutter for clamps.

Plus `cut_m2_head_bore` (Ø4.1 counterbore + Ø2.4 shaft), `cut_m2_clearance`, and
the `m2_insert()` / `seated_m2_insert()` fit-check dummies. `cut_m2_insert_bore`
(pocket + Ø2.4 clearance, insert MANDATORY, no self-tap fallback) exists for the
rare hole with under 5.5 mm of wall that must still take a real thread — reach
for it last, not first. Each cutter is also exposed as a `*_cutter(...)` returning
the bare solid, for fusing into a larger cut. They take a direction **vector**
(`(0,-1,0)`), not the M4 helpers' `(axis, deg)`. Lengths measure from the nominal
mouth face; `overshoot=` extends the cutter backwards out of the material to dodge
coincident-face booleans without moving any real feature.

**Never hand-chain a hole's diameters.** Every cutter above cones its own steps: drilled
into the build, a step DOWN in diameter is a flat ring ceiling over air, and `_step` turns
it into a 45° cone the head or insert still seats on. A hole none of them covers (a head
recess over an insert pocket over a clearance, say) goes through
`stepped_bore_cutter([(d, length), ...], mouth, direction, print_up=...)` — never a run
of `.circle().extrude()` bores, which skip the cones (2026-11-05: an endplate's set-screw
recesses and pockets printed both rings as ceilings that way). Always pass `print_up`.

## Minimum material — count it in whole beads
Design printed material as an **integer number of nozzle beads.** The projects
slice with a variable-width wall generator (**Arachne**), which fills exact nozzle
multiples cleanly — so there is **NO buffer.** (An earlier `nozzle + 0.05` pad
guarded against classic generators dropping exactly-one-nozzle lines; retired once
everything moved to Arachne — user's call 2026-07-22. If you see `0.85`/`+0.05`
anywhere, it's a leftover to clear.)

**One bead is the hard floor; two beads (`2 × nozzle`) is the QUALITY TARGET** — a
lone bead slices a bit mushy, two clean perimeters print crisp. **Prefer two beads**
on anything load- or seal-bearing; drop to one only in a genuinely tight room.

`cadkit.printing` owns the rule — never hard-code `0.8`/`1.6`:
```python
from cadkit.printing import min_wall
NOZZLE_D    = 0.8                        # set ONCE per project (this repo runs 0.8)
MIN_WALL    = min_wall(NOZZLE_D)         # 0.8 — one-bead HARD floor
MIN_WALL_2P = min_wall(NOZZLE_D, beads=2)   # 1.6 — two-bead quality target (prefer this)
```
### The bead GRID — every length, not just the thin ones

`min_wall` answers *"how thin may this get?"*. That leaves the middle of the
range unmanaged, and that is where the slicer starts improvising. The rule is
bigger than the floor:

> **Every printed length is either `N × BEAD`, or another feature `± N × BEAD`.**

A 1.75 mm wall clears a 1.6 floor and is **2.19 beads.** Arachne cannot lay 2.19
beads — it stretches two to 0.875 each, or squeezes in a starved third. Harmless
on a cosmetic face; on a load-bearing ledge that improvised bead is exactly where
the part delaminates, and *you* did not choose it. On the grid, the extruded part
is the part you drew.

The `± N beads` half carries as much weight as the multiples: derived constants
then land on the grid **for free**, so an off-grid *derived* value means one of
its parents is off-grid — which is the bug worth chasing.

```python
from cadkit.printing import beads, on_grid, snap
beads(3, 0.8)              # 2.4  — the ruler (no floor; 0 beads is legal)
on_grid(1.75, 0.8)         # False — 2.19 beads
snap(1.75, 0.8, "up")      # 2.4  — load-bearing rounds UP; 'down' for clearance pockets
```

**Three kinds of length are legitimately off-grid** — each for a reason about the
world, and each needing that reason written down, because a bare off-grid number
is indistinguishable from an oversight:

- **hardware** — a dummy modelling a REAL object. A NEMA17 is 42.3 mm whether or
  not that suits your nozzle. Rounding it doesn't print better, it makes the
  model **lie about what has to fit**. Model it true; put the *printed material
  around it* on the grid. (A soft spec — a coil's free length, a cut rod — may be
  rounded to a bead for convenience; that's a choice, so say so.)
- **clearance** — a slip fit is 0.25 mm by necessity and is always sub-bead.
  Clearances are **gaps, not material**: no bead is laid across one, so the grid
  has nothing to say. The only exemption needing no per-case justification.
- **domain** — scale length, string pitch, a mounting standard. The printer
  doesn't get a vote.

Anything else off-grid is an oversight. Enforce it with **`cadkit.bead_check`**,
the shared audit engine (bare literals checked by VALUE, derived constants by
the OFFSETS they add — the result may sit anywhere, it inherits its datum).
Each project ships a thin `tools/check_beads.py` driver supplying its constants
package and an exemption table keyed by name, every entry carrying its reason;
non-zero exit for off-grid values that have none (the overlap-gate pattern; the
pedal-steel's is the reference driver). Counts (`N_*`), angles (`*_DEG`,
`THROW*`) and `n × BEAD` coefficients are skipped automatically.

**The grid governs DIFFERENCES, not positions.** The printer quantises one
thing only: the distance between opposing surfaces that bound material.
Positions are continuous — no lattice, and the slicer prints a perfect circle;
the grid is a worst-case guarantee about thin-wall fill, not a voxel model. So:
**snap where free, chain where coupled** — an isolated feature goes on the
absolute grid (`70 × BEAD`, and always written as a count, never `56.0`); a
feature sharing material with an off-grid datum (hardware, scale length) is
sized `datum ± N × BEAD` so the *web between them* is what lands on-grid.
Snapping it absolutely instead moves the remainder onto the load-bearing web.
**Joinery: fit beats grid** — a tenon is `mortise − clearance`, sub-bead by
necessity, so one side is off-grid *by construction*; put the nominal profile
on the grid and the whole clearance on ONE side (cadkit.joinery: the tenon).
Parts print separately — their frames share no grid at print time.

What a full audit actually finds (pedal-steel, 264 findings → 0): mostly not
walls but **stale spelled datums** — literal copies of a chain whose parents
had since snapped, each silently wrong by a fraction of a bead. Fix by
referencing the live datum (or, where import direction forbids, spelling it
via the same shared constants and saying so). And expect a few constants that
**cannot** snap because a model assert pins them at a limit — those are tuned
knobs: exempt them citing the assert, don't fight it.

**The grid is a property of the PART, not the project.** A project sets a default
nozzle because most of it is structure, but a part whose detail is finer than a
bead can resolve gets a finer nozzle *and a finer grid*. The pedal-steel's belt
splice clamp is the case: GT2 ridges at a 2.0 mm tooth pitch, 0.75 mm tall — a
0.8 bead cannot resolve that (one bead per tooth *is* the tooth, so the ridges
smear and the mesh that stops the splice slipping stops existing). It declares
its own `NOZZLE_D = 0.2` and is graded against 0.2.

Mating across two grids is safe in **one direction**: a coarse length is always a
whole number of fine beads (0.8 = two 0.4s), but not the reverse. So a face
**shared** between a 0.8 part and a 0.4 part must sit on the **coarser** grid —
size shared features from the coarse part and let the fine part inherit them.

**Round the way the feature fails.** Load-bearing or sealing → snap **up** (cost:
a little material; risk avoided: a crack). Clearance-side pocket or cosmetic
relief → down or nearest. And when a snap would move a **mating** face, move the
mate with it — otherwise you've traded a slicer problem for a fit problem. That
is exactly why the rule reads *"another feature ± N beads"* and not *"round every
number independently"*.

Size features from these (e.g. a boss ceiling over a cross-bore = `axis_z + bore_r
+ MIN_WALL_2P`). Same rule lives in `joinery._bead`/`_bead_pref` and
`contact.contact_rib_size`. It bites hardest at **hidden** thin spots — a boss
ceiling over a horizontal set-screw bore, a web between two pockets — where the
nominal numbers look fine but the finished solid is a razor. The overlap gate
does NOT catch thin material (see its caveats), so **verify these on the real
solid** with a point-probe / cross-section, not on paper.

## Printed corners and thin features — the model shows what prints

Judge a bend by its axis. A bend IN A LAYER (an edge along the build direction) is limited by how
tightly the nozzle turns, and comes out round. Along the BUILD AXIS there is no turning limit: a
flat top meeting a wall is a clean corner and needs no round. What limits that axis is stacking:
every layer needs a bead's width, and a feature needs a whole layer's height.

**Draw printed solids with `Printed`, don't hand-round.** It rounds in-layer corners in the profile,
before the extrude, and leaves corners in the layer plane sharp. It costs a few wire calls and never
a fillet on a finished solid; don't fillet finished solids or search a big part's edges for this.

```python
from cadkit.print_corners import Printed
P = Printed(up=PART_UP, nozzle_d=0.8)
body = P.box(40, 20, 10, z=5)
body = body.union(P.prism(pts, along=(1, 0, 0), h=12, at=(0, 0, 3), sharp={2}))
body = body.cut(P.cutter(pts, along=(0, 0, 1), h=8, at=(0, 0, 2)))
```

- `sharp={i}` leaves a corner as drawn, `r={i: radius}` overrides one. A corner with too little room
  gets the largest radius that fits.
- **A pocket that seats a square part:** a concave corner drawn r 2.0 fouls the mate. Pass
  `seat_r=` (the mate's corner radius) and `c=` (the clearance). A sharp pocket corner still prints
  about 1.05, so if that is more than the mate allows, round or chamfer the mate
  (`seat_radius()` says by how much).
- Adopt it per call as you touch a part. There is no big-bang rewrite.

**The width check reads the finished solid**, because cuts and unions leave thin material no
drawing call can see. `thin_sites()` slices the part every layer, on the mesh a tool already has:

- **POINT:** narrower than a bead. The model claims material no bead can lay. Draw what prints: a
  bead-wide strip on whole layers. An acute tip gets blunted, not rounded.
- **SINGLE:** a bead up to 1.6. It prints as one line. That is not an error; it is reported so you
  can see it and accept it.
- **STEP:** a wedge or sheet under one layer tall. A slice can't see this, so it has its own test.
- **TIP** (`corner_sites()`): a convex edge crossing the layers whose rounded end stands well back
  of the drawn one.

A round cut that just breaks a wall leaves a thin tip either side of the opening: open it as a
square slot through the wall.

Only PETG-GF on a 0.8 nozzle was measured. Other nozzles scale by nozzle size and other materials
reuse the numbers; none of those was printed.

## The slicer is the oracle for what prints

`python3.12 -m cadkit.slicer_check part.step --up 0,0,1` slices a part in its print pose with the real
slicer, headless, on the user's own presets, and reports where the beads differ from the model, layer
by layer, ranked by error volume. Fix print accuracy only where this shows error, and re-slice to
prove the error dropped. `thin_sites` and `Printed` are hints: on the sample parts (`--test`) a 0.5
fin called POINT printed whole, and only a 0.25 one was dropped. A single-layer EXCESS or MISSING
sitting on a ZSTEP is the same flat face between layers, not an outline error.

**SEAM: a lone bead that is its own short stroke prints as a slit at each end** (a user's part, 2026-12-17:
five slits in 0.9 walls that were two beads thick further along). A wall is two beads all round, or one bead
as a whole closed loop, never two beads to one and back. Where there is no room for two, open the thin spot
with a slot. Slice a new or changed part that has SINGLE sites in print_check. This runs on demand (10-20 s
a part, nearly all of it the slicer): it is not part of a build or a gate.

It runs Bambu Studio's command line with its own --datadir and raises if the set of open windows
changes. It never opens one.

## Materials — say what a part is made of where it is made

The viewer shows every part as its material: the filament's colour and surface for a
printed part, brass / steel / gold / rubber for a bought one. The names are the ones in
`cadkit/web/finishes.py` (`FILAMENTS`, `FINISHES`); an unknown name is an error.

- **cadkit's own bought parts say it themselves.** Every screw and heat-set insert from
  `cadkit.fasteners` is steel or brass in the viewer whatever the project calls it and
  wherever it is placed. Do not restate it, and do not colour them by hand.
- **A project states the rest on the part**: `made_of(part, "pctg")`
  (`from cadkit.web.finishes import made_of`), or a fourth item in the
  `(name, solid, colour, material)` it hands `show()`, or
  `assembly.add(part, name=..., metadata={"material": "pctg"})`.
- The export lists every part that ends up with no material. That list should be empty.

## Slow geometry — computed once per change, shared by every worktree (`cadkit.kept`)

`kept(make, *args)` (or `@keep` on the function) is `make(*args)`, read from a store
shared by EVERY build, view and gate on the machine (`~/.cadkit/kept`, `CADKIT_KEPT_DIR`)
when it has been computed from the same inputs before. Nobody publishes a cache: the
lead's build, your scratch view and another agent's gate all fill and read the same store
as they work, so a part nobody changed is never computed twice and a change costs once,
whoever meets it first.

The name is made from what the function actually READS, by value: its code, the globals
and `module.attr` values it uses, the functions it calls (followed the same way), env
vars it names in a string, its arguments, and the project files it opened while it ran.
Geometry passed in is named by the kept call it came from (free) or by its BREP. So a
changed dimension invalidates exactly the results that read it, and nothing else.

- **Every `cadkit.lazy` solid goes through it automatically.** For a module-level solid
  write `part = kept(_build)` (or `lazy(_build)`), never `part = _build()`.
- **A slow stage of a pipeline**: put it in a function that takes the geometry and returns
  the result (`segs = kept(_cut_ports, segs)`), its asserts INSIDE: they ran when the
  result was computed from these inputs, so a read result needs no re-check.
- Results: Workplanes, Shapes, plain data, and tuples/lists/dicts of them.
- Not for functions that read the clock, randomness, or a global some OTHER call changes
  in place. `tally()` says what was read, computed and not kept. `CADKIT_KEPT=0` computes
  everything.

## Don't
- Don't re-add Onshape (push scripts, credentials, `_push_onshape`) — removed on
  purpose.
- Don't colour parts anywhere but the build (`cadkit.cq_colors`): the build's colour
  table is what the viewer and the part STEPs both carry.
- Don't colour any non-TPU part black (or near-black): **black is reserved for
  TPU parts**, so material reads at a glance in the viewer. Wires follow their
  own scheme (coloured by gauge bucket in the project's build colour table).

## Token efficiency
Delegate heavy, read-only exploration to **subagents**; run **`/compact`** at
natural breakpoints (after a part is finalised) rather than near the limit.
The agent harness has no fixed-percentage auto-compact threshold, so this is a habit,
not a setting.

## Multi-agent collaboration (git worktrees + merge requests)
**Default: work solo — ignore this section.** One agent, one working dir, build
and commit normally; zero overhead. This stays DORMANT until the human turns it on
— by telling the original chat *"let's go multi-agent"*, or by telling a second
chat *"you're a sub-agent on this project."* It exists because two chats editing
the **same** working dir clobber each other's files and race the one build.

Shared CLI: **`cadkit/tools/agent_sync.py`** (run with `-h` for the full reference;
run it from the project dir; coordination state lives in `.git/agent-sync/`,
shared across worktrees, never committed). **Work out your role from what the human
told you, then follow that block:**

**► You were told you're a SUB-AGENT / contributor.** You are NOT the lead. Before
editing anything:
1. `python3.12 cadkit/tools/agent_sync.py join <name>` (name = your task, e.g. `pedal`),
   then `cd` into the worktree it prints. Do ALL your work there — a separate
   directory, so you never collide with the lead. (If you already had uncommitted
   work in the lead's main dir, `git stash` it BEFORE `join`, then `git stash pop`
   once you're in your worktree — that carries it over without losing anything.)
2. **You own a PORTION, and you render it to YOUR OWN page.** Claim it once:
   `python3.12 cadkit/tools/agent_sync.py scope --set src.<your_module> [--attr assembly]
   [--replaced <prefix>,] [--note "one line"]`, and see everyone's with `scope`.
   Then iterate with `python3.12 cadkit/tools/agent_sync.py view` — it rebuilds YOUR
   portion and takes everything else AS THE LEAD LAST BUILT IT, into your worktree's
   own viewer page (its own port; the run prints the URL, and an open page reloads
   itself); add `--gate` to check it in ~30 s. Seconds, not minutes, and no build of
   your own to begin with: the lead's build leaves every component in a cache all
   worktrees share (`cadkit.scratch`). The lead's page keeps showing the WHOLE
   instrument as last built; yours shows your part fresh in it. Two agents rendering
   at the same moment write two different folders and cannot race.
   - **Moving on to a second part in the same round?** Re-`scope` to it. The first
     stays AS YOU BUILT IT (your own cache wins over the lead's copy, by name) while
     you iterate on the second. To rebuild several every run, claim them together:
     `scope --set src.a,part:b`.
   - **Iterating on ONE part's own geometry? `view --solo`, and a LIGHT scope.** A view
     costs (scope import + build) + (the page's hooks) + (the export), and on a big
     model the first two dwarf the part. Measured on the steel guitar, one knee housing:
     15 s to build; `src.build` 160 s just to IMPORT (it builds at import time); the
     project's `shown` hook 116 s (it imports the whole build to pose the belts) and the
     rig 14 s on EVERY view; meshing + glb 0.1 s. So:
     1. **Scope a small module of your own** (`src/<part>_scratch.py`) whose
        `components()` imports only the part's module and places it -- never the
        project's build module. Copy any placement it needs (a station's x/y) in as a
        constant and say where it came from; it is a scratch aid, never used by the build.
     2. **`view --solo`** draws the live set and nothing else, and skips the `shown` and
        rig hooks: ~15 s a turn instead of minutes. Drop `--solo` (a normal `view`) to
        see the part in place before you call it done, and for the end-of-turn render.
     The run's first line already prices the scope (`live set: N part(s) imported and
     built in T s`) -- if T is far above the part's own build, the scope imports too much.
   - **Your change moves what OTHER parts read** (a shared dimension, a datum)?
     `view --own` builds everything here once (minutes) into your own cache.
   - **`view --lead`** forgets your own cache — after your work is merged and built,
     or to drop an experiment. Every run says what is fresh, what is kept and yours,
     and which build the rest is from and how old.
   **END every turn that changed geometry by running `view`** — the human reads the
   page, not the commit. `view --cache-only` refreshes the page in seconds when the
   part itself did not change.
   **Still never run `src.build`** — the full build is the lead's, and it is what
   the lead does when it takes your merge request.
   **Validating your DESIGN is YOUR job; the full gate is the LEAD's.** The lead
   merges and builds, and does not re-derive whether your geometry is right — but
   its `build` runs the FULL overlap + sweep gates on the merged tree every time.
   - **Do NOT run the full gate before `submit`** (`tools.check_overlaps --full`, or
     the check scripts' own full rebuilds). It is exactly the gate the lead's build
     runs minutes later, on the merged tree, which is the tree that matters. Running
     it on your branch first costs ~6 min per checkpoint and proves nothing extra
     (user, 2026-09-11). Don't claim a full-gate result in the submit summary.
   - **DO gate your portion with `view --gate`** (`scratch_view --gate`) while you
     iterate and before you submit. It runs the SAME gate functions over your cached
     context plus your fresh part, in ~30 s. `--only <bases>` would scope what gets
     CHECKED, but the model BUILD is ~95% of a gate's cost, so name-scoping barely
     helps — `--gate` scopes what gets BUILT, exactly as the view does.
     Know its reach: everything but your part is as it was LAST BUILT, so it finds
     only faults against that. If your change MOVES parts outside your scope (a datum
     that drags the chassis, the belts, another agent's part), WIDEN the live set, or
     `view --own`, so the scoped gate sees them where they now are. It also SKIPS belts and belt clamps
     (their booleans dominate runtime) — belt collisions are real, and the lead's
     build gates them, so belt work is covered there. Say in the summary what the
     scoped gate covered ("scoped gate: keyhead + strings, clean").
   - **If the lead's build goes RED on your merge,** the lead backs the merge out
     (it is never pushed), messages you the failing pairs, and you fix and resubmit.
     A red there is the system working, not a mistake to avoid at 6 min a round.
   - the project's other checks (bead/grid, min-wall, thread rules) — still yours;
     the lead's build does not run them.
   - **anything that MOVES: probe it swept, by hand.** The gate only ever sees the
     rest pose, and allowlisted pairs are invisible to it forever. A mechanism that
     collides at 20° of throw passes a green gate.
   If you genuinely can't verify something without a build, say so in the submit
   summary rather than shipping it silently — the lead's build is a real failure
   check, but only for import/geometry errors, not for your design intent.
3. **`sync` BEFORE you start each task — not only between rounds.** Run
   `python3.12 cadkit/tools/agent_sync.py sync` to pull the lead's latest `main` into
   your branch *before you edit anything*, every round. The lead is landing commits
   the whole time (its own work AND other contributors'); if you branch or keep
   working from a **stale `main`**, your next `submit` is built on old code — it
   silently REVERTS whatever the lead merged in the meantime, and forces the lead
   into a painful conflict resolution (or, worse, a clean-looking auto-merge that
   quietly rolls their tuning back). A stale base is the #1 cause of merge pain
   here. So: **`sync` → edit → verify → `submit`**, and `sync` again next round.
4. Hand off: `python3.12 cadkit/tools/agent_sync.py submit "<summary>"` — commits your
   branch and files a merge request. That request itself wakes the lead, so you
   don't ping anyone. Then loop back to step 3 (`sync` first!) for the next round.
5. **Ask questions DIRECTLY — the lead is not a relay.** A merge request carries
   WORK, not correspondence.
   - **For the human: ask in YOUR OWN chat.** You have your own human-facing
     session; that is where a question belongs, and you can wait there for the
     answer. Never bury a question for the human in a submit summary hoping the
     lead forwards it — the lead can't answer for them, and it adds a whole round
     trip (you → lead → human → lead → you) to something you could have asked
     directly.
   - **For another agent: `msg <who> "<text>"`** (`<who>` = their name, or `lead`).
     It lands in their context on their next prompt — the hook delivers it in
     every session, so nobody polls and the lead isn't in the middle. Read yours
     with `mail` (the hook shows them automatically; `mail` is for checking early).
   Keep the submit summary about the change itself: what moved, why, how verified.

**► You're the LEAD** (original/only chat; the human said "multi-agent" or named
another agent alongside you). Keep working in the main worktree on `main`. You OWN
the build and the whole-model page — the ONLY chat that runs `src.build`. To
take contributors' work **hands-free**:
1. Arm the notifier, in the **BACKGROUND**:
   `python3.12 cadkit/tools/agent_sync.py watch`  (run_in_background). It blocks until
   a request lands, prints it and exits — and the harness noticing that TRACKED task
   exit is what re-invokes you. **Re-arm after each wake.** That is inherent, not a
   rough edge: a listener must exit to wake anyone, and only a task the harness
   tracks can wake anything. (Do not "fix" it by spawning a detached successor. That
   was tried: an untracked process woke nobody when it fired, and it still marked the
   request announced, so the next tracked watcher stayed silent on it — strictly
   worse than no listener. Coverage was never the problem; a merge request is a file
   and waits indefinitely.)
2. When it wakes you: `take <name>` (resolve any conflicts) → `build` (announce the
   build #) → **re-arm** `watch`. `build` runs the FULL overlap + sweep gates, and
   contributors no longer run them before submitting — so READ the gate output
   before you push. GREEN → push. RED → do NOT push: back the unpushed merge out
   (`git reset --hard HEAD~1`, only while it is unpushed), `msg` the contributor the
   failing pairs with volumes, and let them fix and resubmit. The hook reports whether a listener is actually
   armed, so a missed re-arm surfaces on your next prompt rather than silently.

Rules that keep it from clobbering:
- **Only the lead runs the FULL BUILD.** Every agent renders its own portion to its
  own page (`view`); the whole instrument is built once, by the lead, on merge.
  `agent_sync.py build` refuses
  outside the main worktree and holds a single-build lock — never
  a concurrent build. Contributors verify with the SCOPED gate (`view --gate`); the
  full gate runs once, in the lead's build.
- **Contributors edit ONLY in their own worktree**, never in the lead's directory.
- **Contributors `sync` before each task, never work from a stale base.** Branching
  or editing off an old `main` makes `submit` roll back whatever the lead landed
  meanwhile — a clean auto-merge can silently undo the lead's tuning. If a request
  arrives on a stale base, the lead should **inspect the diff before `take`**
  (`git diff --stat main..agent/<name>`); if it reverts current work, `drop` it and
  have the contributor `sync` and resubmit rather than resolving by hand.
- **ONE PORTION PER AGENT, ONE PAGE PER AGENT.** The working model is that each
  contributor owns a piece of the model and iterates on it in its own viewer page,
  sending the lead a merge request at each good checkpoint. Three commands carry it:
  `scope` (claim/see who owns what), `view` (render YOUR piece into YOUR page, in
  seconds), `submit` (checkpoint). The lead does `take` → `build`, and the lead's
  page is the one showing the whole instrument freshly built.
  Why the scope registry is not a config block in the project's scratch-view script:
  that file is TRACKED, so every agent's "which part am I on" edit would land on the
  same three lines and conflict on every merge request — between two agents who are
  both right. It lives in `.git/agent-sync/scopes.json` instead (`cadkit.agents`),
  shared by every worktree, never committed, keyed by branch so nobody edits anyone
  else's entry.
  **Pages cannot collide**: a render goes to the `.webview/` folder of the worktree
  it ran in, served on that worktree's own port, so two agents rendering at the same
  moment write two different folders. The build lock guards the FULL build only.
  **The scratch caches are for the VIEW and the scoped gate only** — `src.build` and
  its gates never read them, so a drift costs a surprise at merge instead of a wrong part. Don't wire it
  into anything that gates.
- **The merge request IS the notification.** `submit` writing the request file is
  exactly what ends the lead's background `wait` and re-invokes it — fully
  hands-free, no human in the loop.
- **INTEGRATION HAS ONE OWNER.** `take`/`drop` refuse outside main; an agent gets
  another agent's work by `sync`ing main, never by merging their branch. Two agents
  integrating independently produce two different `main`s, and neither is the one
  that gets built and pushed. Agents message the LEAD, not each other, for the same
  reason: side agreements the lead never sees cannot be reconciled at merge.
- **The lead is not a message relay.** If a contributor needs something from YOU,
  they `msg` you and it arrives on your next prompt; if they need something from
  the human, they ask in their own chat. When YOU need something from a
  contributor — a re-measure, a rationale, a heads-up that their datum moved —
  `msg <name> "<text>"` them directly rather than saving it up for the next merge.
  A question routed through a third party costs an extra round trip each way and
  arrives without the asker's context.
- **Shared `cadkit/` edits are normal tracked diffs** (cadkit is a git subtree). A
  contributor who changes a shared util just commits `cadkit/*` and `submit`s like any
  other change — the lead `take`s it normally. Once merged, that util change
  lives only in this project's vendored copy until the lead PROPAGATES it to the other
  projects — the lead runs `python3.12 ../cadkit/tools/propagate.py` (pushes canonical,
  re-pulls every consumer; see the "Changing a shared util" bullet up top). Do this
  before considering a shared-code change finished — an un-propagated util is drift
  waiting to bite.
- `done` prints how to retire a worktree once everything is merged.
