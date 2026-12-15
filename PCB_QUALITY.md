# PCB quality rules

**The one place PCB lessons go.** Every board, in every project, is held to this list by
the same pass, so a lesson learned ordering one board is checked on every board after it.

```bash
"C:/Program Files/KiCad/10.0/bin/python.exe" cadkit/pcbflow/quality.py elec/out/<board>
```

`pcbflow/finish.py` runs it at the end of every board run (its last line ends
`| quality: N FAIL, M OPEN`), the fab package carries the report as `QUALITY.txt`, and a
project that wants the gate hard passes `require_quality=True` in its `elec/fab.py`. A
board is quality-clean at **`0 FAIL, 0 OPEN`**. The full result is also written to
`elec/out/<board>.quality.json`. `pcbflow/example/blinky.py` is a board that passes.

DRC proves the copper matches the netlist and clears itself. It does not say the board is
any good. That is what this list is for.

* **`A<n>` — automated.** A function in `cadkit/pcbflow/quality.py`. Reports `ok`, `FAIL`
  or `WAIVED`.
* **`M<n>` — manual.** Something only a reader can check. The designer — a person or an
  LLM — does the check and **records what they looked at** in the board's notes. Until
  then the item is `OPEN` on every run. "Checked" is not a sign-off; "LMR16006 datasheet
  SNVSA24 fig. 14: L 22 µH, Cout 22 µF, FB 100k/19.1k → 5.02 V" is.

## For the designer (LLM or human): how to run the pass

1. Route the board (`finish.py`). Read the quality block at the end.
2. For each `FAIL`: fix the **design** (move the part, widen the copper, add the
   capacitor), regenerate, re-route. Waive only when the rule genuinely does not apply,
   and say why — a waiver prints on every run.
3. For each `OPEN`: do the check against the primary source (datasheet, drawing, the
   mating part), then sign it in the generator with the evidence.
4. Do not order at anything but `0 FAIL, 0 OPEN`.

## Hard and soft

Every `FAIL` line is tagged.

* **`[hard]`** — no board has a good reason to keep it. It cannot be waived (the script
  ignores a waiver written for one). Change the design, or correct the declaration.
* **`[soft]`** — a default. **Follow it unless the rule's own "Break it when" list names
  your case**; then waive it (`quality.waive`, or the rule's own key) with evidence a
  reader can check: the part, the datasheet line, the measured number. If your case is
  not on the list, it is a fix — and if you believe the list is missing a real case, that
  is a change to this file (see "Adding a learning"), not a waiver.

Never a reason, for any rule: "the autorouter did it", "there was no room", "it is only
just over", "it worked on the last board", "it is a prototype". The first two are
placement problems to solve in the generator; the rest are how respins happen.

Manual rules have the same two kinds, marked in the list below: **must hold** rules are
signed only by showing the thing is true; **decide** rules may also be signed as a
decision not to do it, with the reason and what is relied on instead.

Everything a board declares lives in its generator, under `BOARD_NOTES["quality"]`:

```python
"quality": {
    # A1 -- every supply net: where it enters, where it goes, how many amps
    "power_paths": [
        {"net": "+24V", "from": "J1.2", "to": ["U5.5", "J7.2"], "amps": 3.0},
        {"net": "+3V3", "from": "U6.5", "to": "U1.19", "amps": 0.25},
    ],
    "temp_rise_c": 10, "copper_oz": 1, "inner_oz": 0.5,          # defaults
    "max_drop_pct": 2,                     # default; or "max_drop_mv", also per path
    "not_power": ["+VREF_SENSE"],          # looks like a rail by name, carries no current
    # A2 -- how close a bypass capacitor must be, and the pins that need none
    "decoupling": {"ic_mm": 5.0, "connector_mm": 25.0,
                   "exempt": {"U3.4": "open-drain output pin named V+, not a supply"}},
    # A3 -- a pair that is deliberately not length-matched
    "unmatched_ok": {"CAN_P": "500 kbit/s over 40 mm: a bit is 2 ns/mm away from mattering"},
    # A4 -- where each multi-pin part's pinout was read; key by ref, value or footprint
    "pinouts": {"CH32V307WCU6": "WCH CH32V307 DS v2.3 table 2-1 (QFN68), top view",
                "J1": "JST XH B4B-XH-A drawing, pin 1 at the polarising tab, top view"},
    # A17 -- a connector whose pinout can only be printed on the other face, and why;
    #        or one whose mate is a moulded standard cable
    "connector_labels": {"J10": {"back_only": "the front is under the bezel to 0.4 mm of "
                                              "the row; the block is behind it on the back"},
                         "J1": {"standard": "Raspberry Pi 40-pin header: the Pi is the mate"}},
    "connectors": ["P3"],                  # a connector whose designator is not J<n>
    # M-rules -- the evidence, per rule id
    "manual": {"M1": "J1 <-> harness XH_PINOUT (elec/harness.py), both crimped 1:1; ..."},
    # a FAIL that does not apply here: "<rule>:<subject>" -> why
    "waive": {"A2:U7.3": "U7 is the LDO; C12 on its output is 6.1 mm away across the tab"},
}
```

---

## Automated checks

### A1 — Supply paths carry their current, with no choke point

**Rule.** Every net that carries supply current declares its path (`power_paths`: entry
pad, load pads, amps). Along the best copper path between them, the narrowest point must
be wide enough for that current (IPC-2221 at the declared temperature rise; inner layers
need about twice the width of outer ones), **and** the track resistance along the path
must not drop more than `max_drop_pct` (2 %) of the rail the net's name states — or
`max_drop_mv`, per board or per path, where that is the wrong measure (50 mV when the name
states no voltage). A net that looks like a
rail by name and declares nothing **fails** — so a new rail cannot be added without
stating its current. A net whose name says it is not connected (`_NC`) is not a rail.

**Why.** A supply is as good as its narrowest millimetre. Autorouters lay every net at
the default width, and a post-route repair can join two halves of a rail with a hairline:
one board's analog rail was "0 unconnected" through 62 mm of 0.127 mm track, 0.6 Ω to its
converters. Another's trunk carried half the fleet's current through 0.25 mm.

**How it is checked.** The **width** is the power gate's (`pcbflow/power_gate.py`, the
same judge finish runs on the finished board): the board's copper is rasterised as fabbed on
every layer, layers join through the plated holes (each barrel as its equivalent width,
parallel vias summed), inner copper is scaled to outer-equivalent, and the widest-bottleneck
path between the two parts' pads on the net is measured (`widepath.judge`). Copper under the
need is PASS-able only as a neck: no longer than 2 × its own width, or inside a **declared
neck** (intent copper `neck`: a floor width and a ceiling length, with the reason) — a neck
past its declaration fails as DECLARED NECK BROKEN. A1 reuses the gate's verdict for the
board file as saved (matched by its hash) and runs the gate itself when there is none.
One judge, because two disagreed (brain_board fold10: an axis cut through one layer's pour
read 0.08 mm where the current ran in an inner band the gate measured at 0.95).
**Connectivity and drop** are A1's own: the net's copper becomes a graph (tracks by width,
vias, pours as zero-ohm links); a `to` pad no copper reaches is a hard fail, and the drop is
the least-resistance path's track resistance (pours counted as zero).
A path may say `"split": true` when its `amps` is what the listed pads draw **together**
(the supply pins of one IC): the drop is then solved on the whole copper network with the
current shared equally between those pads, so a trunk is charged with what is downstream
of it and no more. The width check still uses the full figure.

**Fix.** Size the net in `net_widths`, or lay the path as declared copper (`tracks`), or
pour it. Then check **M3** (the return path).

**How strict.** **Hard:** a rail with no declared path (declare it, or list the net in `not_power` if
it carries no current); a path whose ends are not pads on the net; a path with no copper.
**Soft:** the width and the drop. *Break it when:* (a) the narrow point is a longer neck
a package forces (a pin pitch, a land) — do not waive it: declare it as intent copper `neck`
with its floor width, its ceiling length and the datasheet reason, so the gate and A1 both
hold it to the declaration; (b) the current is shared by parallel tracks the gate does not
see as one (it sums vias, not separate routes): waive with the arithmetic; (c) the current is a brief peak, not continuous: declare the continuous
figure and say what the peak is; (d) the load tolerates the drop: set `max_drop_mv` on
that path with the load's minimum voltage. *Do not break it* for a rail feeding a
regulator's input near its dropout, an analog reference, or anything whose current you
have not actually added up (**M33**).

### A2 — Every supply pin has a capacitor beside it

**Rule.** Each IC pin (`U*`) on a supply net has a capacitor to ground on that net within
`ic_mm` (5 mm). Each connector pin (`J*`, `P*`) on a supply net — every power input and
output of the board — has one within `connector_mm` (25 mm). A rail that only passes
between connectors, with no part on it, is reported and not failed.

**Why.** A load that steps its current pulls the rail down for as long as the inductance
between it and the nearest charge lasts. The capacitor is that charge; a capacitor on the
far side of the board is a capacitor on a different rail. Power entering or leaving the
board arrives down a cable, which is the worst inductance in the system.

**Fix.** Beside the pin, on the pin's own layer, with the capacitor's ground via right
at its pad: the loop through the via is part of the distance.

**How strict.** **Soft**, with the longest list of any rule — because it is the one most often waived wrongly.

**Deciding a failure: fix it, or exempt it?** The default is to FIX: move or add the
capacitor. Work down this list and stop at the first line that matches the pin.

1. *The part's datasheet names a capacitor for this pin* (a value, "as close as
   possible", a layout figure) → **fix**, and use the datasheet's value. No exemption.
2. *The pin is an analog supply, a reference, a PLL/oscillator supply, or a regulator's
   input, output or internal-regulator pin (VCAP, VDDA, VREF, AVDD, DVDD-out)* → **fix**.
   These are the pins where distance matters most.
3. *The part switches fast or draws current in steps: an MCU, FPGA, PHY, hub, codec's
   digital supply, motor or LED driver, radio, anything clocked above about 1 MHz* →
   **fix**. Two supply pins side by side may share one capacitor (the rule measures
   distance, so that already passes).
4. *A connector that brings power in from, or sends it out down, a cable to a load* →
   **fix** (within `connector_mm`), and see **M16** for damping.
5. *The part is slow and small — a single logic gate, an analog switch, a low-speed
   op-amp or comparator, a sensor sampled at kHz — AND its datasheet asks only for "a
   bypass capacitor", AND one is on the same rail within about 10 mm with a short, wide
   connection* → **exempt** that pin, naming the capacitor and the distance.
6. *The pin is named like a supply but is not one* (an open-drain output called `V+`, a
   sense input, an enable tied to the rail) → **exempt**, saying what the pin is.
7. *The board has an unbroken power plane and ground plane as adjacent layers under the
   part, and the pin drops into them with its own via* → the limit may be raised for
   that board (`ic_mm`, to 8) with that sentence as the reason. Not on a two-layer board,
   and not for the pins in lines 1 and 2.

Anything not on lines 5–7 is a fix. "The router put it there", "no room" and "it is only
0.4 mm over" are not reasons: the first two are placement problems to solve in the
generator, and a pin 0.4 mm over is fixed by moving one part 0.4 mm.

An exemption is written per pin, with evidence a reader can check:

```python
"decoupling": {"exempt": {
    "U12.5": "SN74LVC1G3157 analog switch, static select line; datasheet asks only for a "
             "bypass cap; C41 on +3V3 at 7.2 mm over a 0.5 mm track",
}}
```

**How it is checked.** Pad-centre to capacitor-pad distance, capacitors counted only if
their other pad is on a ground net. An IC is judged pin by pin, a connector once per net.
It checks **presence and distance, not value** — values and ratings are **M4**. A big
package with supply pins on all four sides needs a capacitor per side, not one per rail:
that is what a row of failures on one IC is telling you.

### A3 — Pairs are declared, matched, and stay a pair

**Rule.** Any two nets named as a differential pair (`X_DP`/`X_DM`, `X_P`/`X_N`,
`XD+`/`XD-`) are in a `match` group with a skew budget, `same_layer`, and a via budget —
or `unmatched_ok` says why not. Every `match` group must then pass: skew inside budget,
one layer set, vias inside budget.

**Why.** Skew between the two halves of a pair turns signal into common-mode noise; a
pair split across layers no longer has the impedance the stack-up was designed for, and
an autorouter does exactly that when the direct path is congested. A group with an unmet
budget on an unrouted net measures incompleteness, not mismatch — route first.

**How it is checked.** `pcbflow/verify.py` on the declared groups, plus a name scan for
pairs nobody declared. It cannot find a high-speed **bus** by name — that is **M6**.

**How strict.** **Hard:** a declared group that fails. The budget is yours — if it was wrong, correct the
budget and say why in the group's `why`; do not waive your own declaration.
**Soft:** whether a named pair needs matching at all. *Break it* (`unmatched_ok`) *when*
the skew you could possibly have is a small fraction of a bit time — write the
arithmetic (CAN at 1 Mbit/s over 40 mm; full-speed USB over 20 mm). *Do not break it*
for high-speed USB, any pair over about 10 Mbit/s, or a pair that runs more than a few
centimetres.

### A4 — Pinouts: every pin exists, and every multi-pin part cites its source

**Rule.** Every pin the netlist connects exists as a pad on the footprint. Every part
with three or more pads cites, in `quality.pinouts`, the document its pinout was read
from. One citation covers every instance of the same part.

**Why.** A mirrored or shifted pinout passes ERC, DRC and every other check in this
file: the netlist is self-consistent and wrong. The classic causes are a bottom-view
drawing read as top view, a connector numbered from the mating face, a package variant
with a different pin order, and a footprint whose pad numbers do not follow the
datasheet's. No script can read a datasheet, so the script enforces the next best thing:
that someone did, and wrote down which page.

**How it is checked.** Netlist pins against footprint pads; then the citation. The
reading itself is the designer's — do it pin by pin, against the maker's own document,
and for a connector decide explicitly which face the drawing shows. **M28** is the same
check for the exact part variant.

**How strict.** **Hard**, all of it. A pin with no pad is a broken connection, and a pinout is cited or
it has not been checked. There is no board on which "I did not look it up" is correct.

### A5 — The netlist says what the designer meant

**Rule.** No named net reaches only one pad, and no two nets differ only in case or
punctuation (`CAN_H` / `CANH`).

**Why.** A mistyped label is a wire that looks connected in the source and is not on the
board; ERC-clean and DRC-clean, because both ends are "legally" unconnected.

**How it is checked.** Pad count per named net (auto-named and `_NC` nets excepted;
deliberate ones go in `quality.single_pin_ok`), and net names folded to letters and
digits.

**How strict.** **Hard:** two nets that differ only in case or punctuation — rename one.
**Soft:** a single-pad net. *Break it* (`single_pin_ok`) *when* the pin is deliberately
brought to nothing and the name is its documentation (a spare GPIO, a test signal with no
pad yet). Better still, name it `…_NC`, which the rule already accepts.

### A6 — USB-C: each CC pin has its own resistor

**Rule.** On every USB-C receptacle, CC1 and CC2 are different nets, and each has its own
5.1 kΩ 1 % to ground (a device), or a pull-up or a controller IC (a source / PD port).

**Why.** A shared resistor works with a plain cable and fails with an e-marked one: the
cable's Ra parallels it, the source sees an audio accessory and supplies nothing. A
shipped single-board computer needed a respin for exactly this.

**How it is checked.** The nets on pads A5 and B5 and the resistors on them.

**How strict.** **Hard:** CC1 and CC2 on one net; a resistor to ground that is not 5.1 kΩ; two on one
pin. **Soft:** a CC pin with nothing on it. *Break it when* the port is a pure
pass-through whose CC lines are wired straight to another USB-C receptacle (then the far
end terminates them — say which connector), or the receptacle is used for power only
from a fixed supply that is always on. *Do not break it* for any port a standard USB-C
source or host will be plugged into: without the resistor it supplies nothing.

### A7 — I2C buses have one pair of pull-ups

**Rule.** Every net named `SDA` / `SCL` has a pull-up to a supply on this board, and the
parallel value is at least 1 kΩ (3 mA sink at 3.3 V). A bus pulled up on another board
waives it, saying where.

**Why.** No pull-up is a dead bus; a pull-up on every board and module in parallel is more
than the pins can sink. Both are common, and neither shows until bring-up. The upper
bound (rise time against bus capacitance) is **M20**.

**How it is checked.** Resistors from the net to a supply net, values read from the BOM
value text.

**How strict.** **Soft.** *Break it when* the bus's one pair of pull-ups is on another board — name the
board and the resistors, and confirm no third board adds its own; or the IC's internal
pull-ups are used deliberately on a short, slow bus — say which register enables them.
*Do not break* the 1 kΩ floor unless every device on the bus is rated for the larger sink
current (Fast-mode Plus, 20 mA), with the datasheet lines.

### A8 — Exposed pads are connected and have vias

**Rule.** Every footprint with an exposed pad has that pad on a net, with at least one via
inside it.

**Why.** The pad is usually the part's main ground and its only heat path; unconnected, a
regulator overheats or an RF/USB part has no ground. Paste coverage and the via count the
datasheet asks for are **M25**.

**How it is checked.** The largest SMD pad of any footprint named `…-1EP…`, its net, and
the vias on that net inside it.

**How strict.** **Soft.** *Break it when* the datasheet says the pad may or must be left unconnected
(cite it), or the part dissipates so little that the datasheet's own thermal figures put
it far inside its limit without vias (write the milliwatts) and the pad is still
connected to its net by copper on its own layer. *Do not break it* for a regulator, a
driver, a PHY or any part whose exposed pad is its only ground.

### A9 — Crystals sit beside the pins they drive

**Rule.** Each crystal pad is within `crystal_mm` (10 mm) of the oscillator pin it
connects to.

**Why.** Placement by looks puts the crystal where it is tidy. The trace is then stray
load capacitance (the frequency is off), an antenna, and a pickup for whatever runs beside
it; marginal oscillators fail to start. The load-capacitor arithmetic is **M24**.

**How it is checked.** Pad-to-pin distance on each crystal net that reaches an IC
directly. A via on a crystal net is reported as a note: worth removing, not worth a
re-route on its own at the frequencies these boards use.

**How strict.** **Soft**, narrowly. *Break it when* the part is not a bare crystal but an oscillator
module with a driven output (then it is a clock trace: series resistor at the module,
**M20**), or the maker's own layout guide for this part shows a longer run (cite the
figure). *Do not break it* for a bare crystal because of placement convenience: the load
capacitance and start-up margin were computed for a short trace.

### A10 — A USB device presents no more than 10 µF on VBUS

**Rule.** On a USB-C port wired as a device (a resistor to ground on CC), the capacitors
directly on the connector's VBUS net total no more than 10 µF. Under 1 µF is reported as
a note, not a failure.

**Why.** The USB 2.0 specification (section 7.2.4.1, inrush) limits what a device may
connect at plug-in: more than 10 µF can trip the host's over-current protection or sag
the hub's rail. Bulk capacitance belongs behind a load switch or a soft-started
regulator. The 1 µF lower figure is common guidance; confirm it against the
specification before treating it as a limit.

**How it is checked.** The sum of capacitor values with one pad on the receptacle's VBUS
net and the other on ground.

**How strict.** **Hard:** a capacitor whose value cannot be read (write it parseably).
**Soft:** the 10 µF limit. *Break it when* the port is only ever fed by a dedicated
supply, never a host or hub (say so — and it then should not be called a USB port), or
the excess sits behind a load switch, soft-start or series element that the script has
counted as "directly on VBUS" wrongly (name the element).

### A11 — One value, one spelling

**Rule.** No resistance or capacitance appears on a board under two spellings in the same
package (`100n` and `0.1uF`; `4.7k` and `4k7`).

**Why.** Two spellings are two BOM lines: two feeders at the assembler, two part numbers
to source, and two parts that can be changed independently when they were meant to be
one. It is also the cheapest sign that a value was typed rather than derived.

**How it is checked.** Values parsed to a number and grouped by footprint. A qualifier
after the value (`10k 0.1%`, `10uF/16V`) makes it a different part on purpose; whether it
needs to be one is **M42**.

**How strict.** **Hard.** Spell it one way. (A different tolerance or rating is not a different
spelling: write it as a qualifier after the value.)

### A12 — The board is inside what the fab says it can make

**Rule.** The finished board's own copper, holes and silk text — measured, not read from
its design-rule file — are inside the fab's published minimums: narrowest track, smallest
via hole and its ring, plated-hole annular ring, smallest non-plated hole, hole-to-hole
spacing (via to via, and a pad hole to anything), hole edge to another net's track, SMD
pad-to-pad gap, silk text height and stroke. No via hole sits inside an SMD pad unless the
order is for filled-and-capped vias (`quality.fab` `via_in_pad`).
Excepted: an exposed pad (vias belong in it, **A8**), a pad with no paste (a test pad), and
any land of 4 mm² or more — a 0.3 mm barrel through a 1.6 mm board holds about a quarter of
the paste printed on 4 mm², and half of what a small crystal or 0603 pad gets. A large land
is exempt only for as many barrels as it can feed: the open vias in it, added up, may hold
no more than a quarter of the paste printed on it (area × 0.12 mm). Two 0.4 mm vias in a
1.3 × 4.5 connector land are over half of it — put the vias beside the land instead.

**Why.** The numbers a board is routed to are typed into its rule file by someone, and
DRC then proves the board against *those*. On the first boards this was run on, the rule
file was looser than the fab's page in five places (pad-hole spacing 0.25 against 0.45,
plated hole to track 0.25 against 0.28, silk height 0.8 against 1.0, silk stroke, SMD
pad gap) and every label on every board was under the height the fab calls legible. A
clean DRC said nothing about any of it.

**How it is checked.** The table `FAB` in `quality.py` holds one fab's standard-service
numbers with the date its page was read; `quality.fab` overrides any of them for a board
ordered elsewhere or on a costlier option (say where the number was read). Each check
reports the worst place and how many places fail. Copper-to-edge and track-to-track
spacing are left to DRC, whose loaded values the pipeline sets tighter than the fab's.
A via drilled smaller than the fab's no-surcharge size is a note, so the order form is
filled in to match.
Outline-font (TrueType/OpenType) silk has no stroke width; each glyph is measured by
eroding its outline. Where the face is thinner than the minimum at the board's size,
`kicad_silk` lays an **ink bleed** (a filled rim `INK_BLEED`, 0.015 mm, round each text, in
a group `silk_ink_bleed <mm>`) and A12 credits it — stroke + 2 × bleed — only on a board
that carries the group. A board already ordered sets `silk_ink_bleed: 0` and waives the ink
finding with the reason (it is soft), so re-finishing it reproduces what was sent.

**How strict.** **Hard:** rings, holes, track width, pad gaps — the fab either makes it or
does not, and a board outside the table comes back as an engineering query or a scrap
panel. If the order really is on a finer process, state that process's numbers in
`quality.fab`; that is a declaration, not a waiver. **Soft:** silk height and stroke.

### A15 — A signal's return does not have to go round a cut in the plane

**Rule.** A signal track that runs over a ground pour on another layer does not straddle a
cut in that pour longer than `return_slot` (default 5.0 mm). A cut is ground copper,
then none, then ground copper again, measured along the track. A track that simply runs
off the edge of the pour is not a cut and is not counted.

**Why.** Return current does not take the shortest path; above a few tens of kHz it takes
the path of least inductance, which is the copper directly under the signal. Every track
routed on the plane layer cuts that copper for its whole length, so a plane layer that is
also a routing layer is a plane with slots in it — and on a two-layer board it always is.
Where a signal crosses a slot, its return has to travel to the end of the slot and back,
and the loop that opens up is the area between the two paths. That loop radiates, and it
receives; it is the usual reason a board passes on the bench and fails in a case next to
a motor. None of it shows in DRC, in a netlist, or in a connectivity check: the copper is
all where the schematic says it should be.

The board this came from has one B.Cu ground pour and 455.89 mm of B.Cu signal copper cut
through it. The plane under the power section turned out to be solid — which is the thing
that mattered and had only ever been asserted — and the widest cut any signal straddles is
3.03 mm, two tracks side by side. Both of those are now numbers instead of opinions.

**How it is checked.** Every non-ground track longer than 1 mm is sampled every 0.25 mm
and each sample tested against the filled ground polygons on the NEAREST ground layer in
the stack-up (both, where two are equally near): that is where the return runs. A gap in
a pour further away, with a whole plane between it and the track, is not a cut in that
signal's return.
Only straddled gaps count. `quality.return_slot` sets the limit; `quality.return_slot_ok`
lists nets exempted, and an entry is expected to say what carries that signal's return
instead. An exempted net that straddles nothing is a **WARN** (a stale exemption), not a
FAIL: a nudged reroute moves which lines cross a fixed cut, so one signed list is stale on
one route and used on the next, and that is bookkeeping, not copper. A WARN counts in
neither fails nor opens. The board that ships prunes its own stale entries. A crossing that
no entry covers is still a FAIL. A board with no ground pour gets a note saying so, and no
claim.

**How strict.** **Soft.** A long cut is usually a routing accident and reroutes cheaply,
but there are honest reasons for one — a deliberately split plane between domains, a
signal whose return is carried by its own pair rather than the plane. Those are written
down, not waived silently. **A15 measures for every signal what M6 asks about by hand for
fast buses**; M6 keeps the part A15 cannot measure, which is whether the edge rate makes
the loop matter.
*Break it when:* (a) the fab's own page for the service being ordered gives a smaller
figure (put it in `quality.fab`); (b) the label has no site at the legible size anywhere
in reach and the choice is a small label or none — `kicad_silk` then places it at 0.8 mm
and says so; waive naming those labels, and only if what they say is not needed to
assemble or wire the board correctly (a board name, a test-pad name). *Do not break it*
for a polarity mark, a pin-1 mark, or the only statement of a connector's pin order: if
that does not fit at the legible size, make room.


### A14 — No via drinks a solder joint

**Rule.** A via whose centre falls inside a pasted SMD land does not have a barrel that
can hold half or more of the solder paste printed over that land. Measured as volume: the
barrel is pi x (drill/2)^2 x `board_thickness`, the deposit is the land's area times
`stencil_foil`.

**Why.** An open plated barrel under a solder joint is a capillary, and reflow is exactly
the condition it wants. The solder does not vanish -- it ends up on the far side of the
board, which is no help to the joint it left. IPC-7093 says a via in a land is filled and
capped, or is not there.

Two things made this invisible until the exported files were read. First, the board model
says the vias are **tented**: KiCad reports `IsOnLayer(F_Mask)` false for every via inside
a pad, because it adds no mask opening of its *own*. The pad's aperture is already open
over it. On the board this came from, F.Mask exported as 208 dark flashes -- one per pad
on the layer -- and not one clear flash anywhere, so there is no mask island inside any
aperture and every one of those barrels is open under the paste. Second, as an **area**
ratio a 0.3 mm barrel in an 0603 land reads 8 % of the pad and looks like nothing. As a
volume it is 0.113 mm3 against a 0.103 mm3 deposit: **110 %**. Four such vias survived a
quality pass that was looking for them.

**How it is checked.** Every via centre is tested against every SMD pad that opens the
paste; a pad with no paste (a bare test pad) has no joint to starve and is skipped.
A land is a COPPER pad: where a footprint windows the paste of a large pad (a QFN's
exposed pad is one copper pad with no paste of its own under nine paste-only apertures),
the apertures' paste is counted to the copper pad beneath them and an aperture is never a
land by itself -- the joint that forms is the whole pad's.
`quality.stencil_foil` and `quality.board_thickness` set the two constants;
`quality.via_in_land_ok` lists lands exempted, which is where an order placed with the
vias filled and capped is declared. `cadkit/pcbflow/unwick.py` runs after routing and
moves what it can -- it insists on a mask dam between via and land, and refuses a move
longer than `via_land_move_max` (1.5 mm), because a ground return that walks 4 mm to
avoid wicking is the worse board.

**How strict.** **Hard** at half the deposit or more: that is a joint the assembler cannot
make reliably, and no board has a good reason to keep one. Under half it is reported with
its worst case and passes. The honest escape is not a waiver but a declaration -- order
the vias filled and capped and say so in `via_in_land_ok`. **Tenting is not an escape**,
for the reason above.

---

### A13 — Every pin and every channel is accounted for

**Rule.** The board declares which pins it leaves unconnected, and for each repeated
structure how many distinct nets its pins are on. The pass fails on any difference, in
either direction.

**Why.** A netlist that is wrong but internally consistent passes everything else. Two
channels wired to the same four driver outputs are simply fewer nets: it routes clean,
DRC is clean, and every rule above is satisfied, because those all ask whether the board
agrees with the netlist. Only a number the DESIGN means, written beside the board, can
disagree with it. (A loop that read an index left over from the loop above did exactly
this: 24 return nets where 32 were meant, eight driver outputs idle, nothing red.)

**How it is checked.** On the routed board:

* *Unconnected pins.* Every numbered pad of a part with three or more pins that has no
  net (or is alone on its net) must be named in `quality.unconnected`, with a reason; and
  every pin named there must really be unconnected. Keys are `"REF.PIN"` patterns
  (`"J*.MP"`, `"U14.5"`) with the reason as the value, or a part pattern with a pin list:
  `"U6": {"pins": "7 8 9 12", "why": "spare GPIO, left floating as inputs"}`.
* *Groups.* `quality.net_groups` is a list of
  `{"name": ..., "pins": ["PD*.2"], "nets": 20, "each": 1}`: the pins the patterns match
  must sit on exactly `nets` distinct nets, with exactly `each` of them on every net (leave
  `each` out when the nets are meant to differ), and `pins_count` pins must match when it
  is given. A group can instead name its NETS:
  `{"name": ..., "nets_like": "ULPI_D[0-7]", "count": 8, "pads": 2}` asks for exactly
  `count` nets whose whole name matches, each with exactly `pads` pads on it (both ends
  present, nothing extra). Declare one for every structure that is repeated: sensor channels, driver
  outputs, LED zones, the ways of each connector, the lanes of a bus, chip selects.

Write both from the DESIGN (the datasheet's channel count, the number of strings, frets,
motors), not by copying what the board happens to have. A declaration read off the board
proves nothing.

**How strict.** **Hard**, all of it. There is no waiver: if the board is wrong the generator is
fixed, and if the declaration is wrong it is corrected to what the design means. A board
with nothing repeated says so with an empty `net_groups` list; leaving the key out fails.

### A16 — No pin sees more than it is rated for

**Rule.** Every net on the board is declared with the **worst-case voltage it reaches**
(`net_volts`), and every part with a pin on a net above 0 V is declared with **what that pin
is rated for, and where the number was read** (`pin_volts`). A pin whose rating is below its
net's steady-state worst case fails. A pin whose rating is below the net's *transient* worst
case — a clamp, a hot-plug ring, an inductive kick — fails separately, because the two are
different claims. A net with no declared voltage fails, a pin with no declared rating fails,
and a board that declares nothing is told it cannot make a claim rather than being passed.
A net with no entry of its own that is joined to a declared net through a net tie (`NT*`,
walked through chains of ties) inherits that net's voltage: a tie is copper, so a Kelvin rail
reaches what its parent reaches. Its own entry, when it has one, wins; with no declared net on
the far side it fails as undeclared (`test_quality_a16_ties.py`).

**Why.** Every other rule in this file compares the board with itself. This one compares it
with the parts' datasheets, which is where the nominal voltage stops being the number that
matters: a rail called 18 V is 20 V on a fresh pack, is 38.9 V while its TVS conducts, and a
part rated 24 V survives one of those and not the other. **M5** has always asked for this,
and the way M5 is signed is prose — so it is signed by naming the parts the designer thought
of. On the board this came from, M5's sign-off judged five parts against the 38.9 V clamp
(the buck's VIN and EN, the pump FETs, the gate drivers, the module's 3V3) and never
mentioned the two parts on the same rail whose ratings are *under* it: a 30 V PTC and a 32 V
blade-fuse holder. Nothing was wrong with the board — both are current-interrupting devices
whose voltage rating is an interruption rating, which is a real argument — but nobody had
made the argument, because nobody had enumerated the pins. A list of pins is exactly what a
script can enumerate, and prose cannot.

**Steady and transient.** `v` is the worst case the board holds indefinitely; `peak` is the
worst case it reaches for as long as something conducts. They are graded against separate
ratings (`max`, `peak`) because a part's absolute maximum is usually a DC figure and its
transient capability is a different line of the datasheet, if the datasheet has one at all.
A board may declare `"peak": "none"` **on a pin** with a `why` — the transient is then not
graded on that pin, and the `why` has to say what makes it inapplicable (the part IS the
clamp; the rating is an interruption rating, not a withstand rating; the pulse is shorter
than anything the part responds to). That is a declaration, which prints, not a waiver.

**A pin run over its rating on purpose.** The steady-state test is hard and takes no waiver,
and a board must not get under it by writing the rating up or the net down: both make the
declaration false. When a person decides to run a part over its maker's number, the pin's
entry says so itself:

```python
"J21": {"max": 24.0, "src": "Xinyangze YZF0002 spec A.0: 24 V AC(rms)/DC",
        "accepted": {"v": 24.72, "by": "user", "date": "2026-10-06",
                     "why": "a nominal-24 V rating on a nominal-24 V supply at +3 %"}},
```

All four fields are required. The pin then passes only while the net's worst case is at or
under `accepted.v` (so a later change to the rail re-opens it), every run prints the line
with OVER ITS RATING in it, and the rule's summary counts the accepted pins. It answers the
steady case only: the transient is still graded against the pin's own `peak`. `by` is the
person who decided, never the session that typed it.

**How a board declares it.**

```python
"net_volts": {
    "GND": 0,                      # 0 V: nothing to exceed, its pins are not graded
    "+3V3": 3.3,
    "VBAT*": {"v": 20.0, "peak": 38.9,     # a pattern covers a family of nets
              "why": "a fresh Makita LXT pack is 20 V; 38.9 V is D1's own clamp"},
},
"pin_volts": {
    # by ref.pin, ref, value or footprint -- exact key first, then the fnmatch pattern
    # with the most literal characters. `src` is where the number was READ.
    "LMR14020SDDA": {"src": "TI SNVSAA5B 5.1 absolute maximum ratings",
                     "max": 44.0, "pins": {"1": {"max": "none", "why": "BOOT is rated "
                                                 "to SW, not to ground"}}},
    "R_0603*":      {"max": 50.0, "src": "UNI-ROYAL 0603WAF: 50 V working voltage"},
    "TP*":          {"max": "none", "src": "-", "why": "a bare test pad, not a part"},
},
```

A capacitor whose BOM value already carries its rating as a qualifier (`10u/25V`, which
**A11** expects to be spelled exactly once) needs no entry: the value text IS the
declaration, and the rule says so in its report. Nothing else is inferred from a value —
`ZENER-10V` and a `3V` buzzer state an operating point, not a limit.

**How it is checked.** Each net is resolved to its declaration, each pin on it to its
rating, and the two compared. 0 V nets are skipped (a ground pin cannot be over-volted by
its own net, and that is a third of the pads on a typical board). The report names the pin,
the part, the net, both numbers and the source, and ends with the **tightest margin on the
board** — so a run that finds nothing still produces a measurement rather than a silence.
Pin-level `"max": "none"` declarations are counted in that line.

**Why an unrated pin FAILS rather than going OPEN.** `OPEN` is the status for a question a
script cannot ask — it belongs to the `M` rules. Here the script asks the question
precisely, of a named pin, and gets no answer: that is a reading nobody has done, and it is
the state the rule exists to end. Passing it would be worse than not having the rule, since
the report would then say `ok` about a pin nobody has looked up. So it is a FAIL, and the
fix is one line of declaration.

**How strict.** **Hard:** a pin over its rating at steady state; a pin with no rating at
all; a net with no declared worst case; a rating with no `src`; a `"none"` with no `why`; a
board that declares nothing (the finding says it can make no claim). None of those is a
thing to waive — the part changes, or the declaration is written. **Soft:** the transient,
which is the half a reading of the clamp can answer. *Break it when:* (a) the
part IS the clamp that sets the transient (declare `peak` as the clamp voltage, or `"none"`
with that sentence); (b) the rating is about interrupting current rather than withstanding
voltage (a fuse, a PTC, a switch's breaking capacity) and the interruption cannot coincide
with the transient — say why, with the sequence; (c) the datasheet gives a repetitive or
transient figure higher than the DC maximum (cite it, and put it in `peak`); (d) the
transient reaches the pin only through an impedance that the pin's own clamp absorbs — give
the impedance, the current it passes and the voltage the clamp holds. *Do not break it* for
a semiconductor junction, a ceramic's dielectric, or an electrolytic's surge voltage on a
rail whose clamp you have measured: those are what the transient is for.

**The harness.** `pcbflow/test_quality_a16.py` breaks a real board on purpose — a 20 V net
on a 16 V part, one pin's rating deleted, every rating deleted, no net voltages at all, a
transient raised over a rating — and checks that each case produces a *different* correct
answer, alongside the unbroken board. A gate nobody has watched fail is a gate nobody has
tested; run it after changing this rule.

### A17 — Every connector is labelled on the side it is plugged from

**Rule.** Every connector on the board — a footprint whose designator is `J<n>`, or one the
board lists in `quality.connectors` — carries three things **in ink on its own side**, the
side the part is on and the plug comes from:

1. **its designator** (`J3`);
2. **a name for every way**: a word in line with each contact, or a pinout block for that
   connector (`J3`, then a line a way) on that same side;
3. **which contact is way 1**: the word at way 1, a bare `1` against it, or a dot — in
   every case, whatever else is printed.

Any connector family; a one-contact connector needs only its designator. Contacts with no
net and pads that are not numbered (mounting tabs, shields) are not ways.

**Why.** A connector is the one part of a board a person handles with the board installed,
usually with the other hand holding the lead. The schematic is not on the bench and the
back of the board is against a wall. Every board this rule came from had its pinouts
printed — on the back, where the labeller found room — and its XH headers took the same
plug in four places. A pinout block also answers the wrong half of the question: it says
way 1 is ground, and not which end of the row way 1 is. A shrouded header answers that with
its key; a bare pin header, a terminal block or a pad row does not, and the mark costs
0.6 mm of ink.

**How a board declares it.** Nothing, when the labels fit: `cadkit/kicad_silk.py` prints
all three and this rule reads them back off the routed board. Two declarations, both in
`quality.connector_labels`, both printed on every run and counted in the rule's summary:

- `{"J10": {"back_only": "<why>"}}` — the pinout block exists but only on the other face.
  The reason is required and has to be about THIS board (what occupies the connector's own
  side). The way-1 mark is still required on the connector's own side.
- `{"J3": {"back_if_full": "<why>"}}` — the same, for a connector whose own side is full on
  some routes and not on others: the block on the other face passes with the reason
  printed, and on its own side it passes plainly. It is never stale, so use it only where
  routes have been seen to land both ways (pi_cap R2 J3: the front on 1 route of 11), and
  `back_only` everywhere else.
- `{"J1": {"standard": "<which standard, and what mates with it>"}}` — a moulded, keyed,
  standard connector that nobody crimps and nobody can plug wrongly (a USB receptacle, a
  Raspberry Pi header, a barrel jack). Its ways are not graded.

Where the way-1 mark itself has no site, because the part's courtyard covers every spot
beside way 1 (a housing on a board barely wider than it), the board's notes may name the
part in `silk_mark_in_body`: `{"J2": "<why>"}`. `cadkit/kicad_silk.py` then lets THAT part's
own way-1 dot inside its courtyard wherever the housing body is not, measured off the
part's fab outline (the band between pad 1 and the body line, where a pin-1 mark usually
goes), with the normal clearance to pads. Every other label, a neighbour's dot included,
keeps off the whole courtyard. Opt-in per part; an empty reason stops the labeller.

**How it is checked.** Every printed text and every small filled circle on each silk layer
is read from the board. Ink belongs to a connector when it is within 6 mm of that
connector's courtyard, on the connector's own face. A text is **a way's word** when the
contact nearest it is that way and the text names that way's net: the net's own name, the
word the board gave it (`silk_labels`, `silk_short`), or a contraction of either — the
word's letters and digits, in order, inside the name's (`G` for GND, `24` for +24V, `H`
for CAN_A_H). A board's name lying beside a contact is therefore not a word for it, and
neither is a test pad's label: ink whose nearest pad on the board is a `TP`'s names that
pad. A **way-1 mark** is the word at way 1, a bare number equal to the lowest way
against that contact, or a dot there — and for the two that name nothing, only if no other
connector's body is nearer. A **pinout block** is a text of several lines whose first line
is the designator and whose other lines carry every way's number. A footprint's own outline
is not counted as a mark: the rule cannot tell a pin-1 chamfer from a body corner, and
neither can someone who has not seen the part before.

**How strict.** **Hard:** no way-1 mark on the connector's own side; a `back_only` with no
reason (or a `back_if_full` with none); a declaration that is stale (the labels are on the connector's side after all, or
the connector is gone). A waiver written for any of them is ignored. **Soft:** the
designator, and the ways. *Break the ways when:* (a) the block is on the other face and
the connector's own side has no room — that is the `back_only` declaration, not a waiver;
(b) the connector has more ways than a block can carry at a legible size AND its mate is
one of our own boards whose connector does carry the block — waive with the mate named
("16-way ribbon to ui_board J2, which prints the pinout; keyed IDC both ends"); (c) the
board is too small for a single word at the legible size on either face — waive with the
board's dimensions and where the way order is written down for the person assembling it.
*Break the designator when* the board has exactly one connector and its name says what
plugs in. *Do not break it* because the pinout is "in the documentation", because the
connector is keyed (a key stops a plug going in backwards, not into the wrong socket), or
because the labeller found no site at the default settings: shorter words, a second line,
or a part moved 1 mm are all cheaper than a mis-plugged 24 V lead.

**The harness.** `pcbflow/test_quality_a17.py` breaks a real board on purpose — a
designator deleted, a pinout block moved to the other face, one way's word deleted, a
way-1 mark deleted, a `back_only` declared with and without a reason — and checks that
each produces its own answer, alongside the unbroken board.

### A19 — The silkscreen spells what the design says

**Rule.** Every character printed in an outline font (`silk_font`) is one somebody has
looked at, drawn in that font file. The face declares them (`"glyphs": "ABC...+_"`); the
labeller stops on any text that needs another and records the family and the list in
`<board>.silk.json`; this rule holds the finished board to that record.

**Why.** A display face puts ornaments on ordinary code points. The one this project
letters in draws `+` as a "TH" ligature, so `+5V`, `+3V3D` and `+24V` plotted as
"TH5V", "TH3V3D" and "TH24V" on five boards about to be ordered. The text object, the
net name and every scripted check still said `+5V`; a reviewer reading the gerber found
it. A character table cannot catch this (the glyph exists); only the drawn shape can.

**Also.** A redrawn glyph keeps the family name, so a machine with the older file still
resolves the face and prints the ornament. The face's `widths` (`{"+/H": 0.97}`: one
character's advance as a fraction of another's, off the checked file) makes the labeller
refuse the wrong file. A face with `"fallback": true` and no font installed letters in
the stroke font, which draws every character as itself, and passes.

**No declaration.** Look at it and list it, redraw it, or reword the label.

### A20 — A pinout list is not laid where it reads as pin labels

**Rule.** Within 3 mm of any connector's pads, a pinout block's lines step AWAY from the
pad row, never along it. Checked against every connector, not only the block's own.

**Why.** motor_ctrl's back silk carried J7's and J3's numbered lists turned along their
tails, 0.5 mm off, at a 2.48 mm line pitch against the connector's 2.50: "1 GND" sat
under the +24 V way and J3's list ran opposite to its pins. can_tee's J2 list lay along
J1's pins. Each was correct as a list and wrong read by position, on 24 V connectors.

**No declaration.** The labeller refuses those sites; a block with nowhere else to go is
not laid, and A17 then reports what the connector is missing.

### A21 — No signal via under a part's exposed slug

**Rule.** No via of another net stands within the LARGEST exposed slug a part may arrive
with. The board states that size per part in `slug_max` (`{"U4": [6.5, "WCH QFN68
outline: 6.2 +0.3 / -1.2"]}`); `layout.py` then fences the band between the land and that
size with a vias-only rule area, which the router is handed as a via keepout. Undeclared,
the land itself is taken, and the pass line says so.

**Why.** A belly land is drawn to the slug's nominal size, and the millimetre between it
and the pin row is where a QFN's inward-facing pins most want to drop a via. Two boards
had six signal vias there, 0.16 mm off the land. The same part's datasheet lets the slug
be half a millimetre larger a side than the land: bare metal at ground, lying on those
annuli with solder mask between. It is the kind of short that depends on which reel the
part came off.

**Declaration.** A waiver names what insulates the via from the slug (vias plugged and
capped by the fab, on an order that says so). "The mask covers it" is not one.

### A22 — No data way beside a power way on a lead

**Rule.** On a wire-to-board connector (JST, Molex and their like), no way carrying a
signal is next to a way carrying a supply rail. Ground, another supply, an unused way or
nothing may be.

**Why.** Two assembly faults make neighbours touch: a strand between two crimps, and a
contact seated one cavity over. With ground between power and data the first is a blown
fuse and the second moves ground, not 24 V, onto a 3.3 V pin. The order that satisfies
this on every width is power, ground, data ... and its mirror (a 6-way: power, ground,
data, data, ground, power), and it is worth holding across every lead of a family so that
the wrong plug in the right header finds power on power and ground on ground.

**Declaration.** A waiver states the signal's own tolerance of that rail (a switch line
that IS the rail when closed), never "the crimps are good".

### A23 — No net is closed the long way round

**Rule.** A track that close_last laid after the route is no longer than `closure_ratio`
(default 1.5) times the straight distance between the two ends it joins, or no more than
`closure_excess` (default 10 mm) longer than that distance.

**Why.** close_last finishes what the router left open, by maze search on the routed board,
and the board it hands back is judged by DRC: connected or not. A closure that has to go
round a connector or a pad field to get there is connected, and passes every other check,
and is a 40 mm signal where the schematic drew a 5 mm one: more coupling, a longer return
loop, a slower edge on a slow line, more drop on a rail. Worse, it makes a board that only
just closed read as clean, and every robustness count taken from finished routes ("7 of 10
nudges route clean") counts it as a success.

**How it is checked.** close_last writes each closure to `<stem>.closures.json` with its
two ends, their straight distance and the track it laid. The check reads that file, skips
any closure whose copper is no longer on the board, and sets the rest against the limit.
A board on which close_last laid nothing gets a note.

**Where the limits come from (2026-11-05).** Every closure on 38 finished boards (pi_cap 11
reroutes, output_panel 11, optical 16 eco moves), length against gap. A net the router left
whole and close_last laid pin to pin runs 1.0-1.35x its gap: UI_RES_N 37.8 mm across 30.1,
the output panel's 10-12 mm supply links. The detours stand apart: ROLE_INT_N 39.9 across
24.7 (1.6x), UI_DC 24.7 across 12.1, FLASH_RX 33.2 across 7.8, +3V3D 38.2 across 2.4. The
10 mm floor keeps a 6 mm hop across a 2 mm gap a pass. Clean counts with the limits on:
optical 13 -> 8 of 16 moves, output_panel 8 -> 7 of 11, pi_cap 8 -> 7 of 11.

**How strict.** **Soft.** A long closure on a slow line is a working board; it is still
not the board the placement should give, and the fix is in the placement (room for the
short way), not in the closure.

**Declaration.** A waiver (`quality.waive["A23:<net>"]`) says why the length does not
matter for that net: a static strap, a line that settles once at power-up. Prefer the
bounded form, `quality.closure_limits = {"<net>": {"ratio": 2.0, "max_mm": 50, "why":
"..."}}`: inside both bounds the closure passes with the reason printed, and past either it
fails like any other net, so a later route cannot hide a real detour behind it. The global
limits are unchanged by it. First use: output_panel R2 ROLE_INT_N, the TUSB320's
open-drain interrupt, a long net the router skips and close_last joins at 1.6-1.8x
(2026-11-05).

### A24 — No short in the final DRC

**Rule.** The board's last DRC (`<stem>.finish.drc.json`, written by finish.py) reports no
`shorting_items`. Each short is a hard FAIL naming the two nets.

**Why.** finish.py scores DRC errors and exits 0; until 2026-11-06 this pass did not read
DRC, so pi_cap seed 53 G2 printed "quality: 0 FAIL" beside +5V_PI shorted to GND on C1.2
(a nudged pad under declared copper -- layout now refuses that case at source). "0 FAIL"
must never sit next to a short, whatever stage made it.

**Declaration.** None. A short is fixed, never waived.

### A18 — The silkscreen that is drawn is the silkscreen that prints

**Rule.** No object on `F.Silkscreen` or `B.Silkscreen` overlaps a solder-mask opening on
its own side. Reference designators, footprint outlines, board text, marks: all of them.

**Why.** A fab prints the silkscreen and then opens the solder mask, and anywhere the two
overlap the ink is removed — KiCad calls it "Silkscreen clipped by solder mask". So a
designator sitting half over a neighbour's pad is drawn **in full** in the editor, in every
render, in every plot and in every review, and arrives on the real board with a letter
gone. The design and the thing in your hand disagree, and the design is the one that looks
right. This rule exists because an owner looked at a board and said the silkscreen should
be accurate to how the board will look once assembled.

**What hid it.** A12 had measured silk for height and stroke from the beginning and said
nothing at all about position. The only position claim anyone made was "the fitter holds
0.20 mm to any mask opening", and that was **true** — of the objects the fitter places. A
footprint's reference designator is not one of them: it arrives with the land, positioned by
whoever drew the land, and went onto the board untouched. One class of silk was fitted,
another was not, and a sign-off read the first and asserted the board. That is the same
shape as A1 reporting "through a pour the whole way" and measuring no cross-section, and
A15 testing one track segment at a time: a gate that measures one kind of object, and a
reader who hears it speak for all of them.

**Mask, not copper.** Silk over a buried track prints perfectly — the mask covers the
copper and the ink sits on the mask. Only an *opening* removes ink, so the obstacle set is
the mask layer. This is also why `silkfit` can run straight after placement: tracks and
pours open no mask, so routing cannot invalidate the result.

**Silk over silk is a different and milder thing** and is not this rule. Two inked objects
that touch both still print; the result is ugly, not absent, so the design remains
accurate. `silkfit` costs it in its search so a free site beats a crowded one, but it will
not exile a designator millimetres from its own part to avoid brushing a courtyard line.

**How it is fixed.** `pcbflow/silkfit.py` runs after placement and owns every silk *field*.
Its contract is binary: a designator is moved to the nearest position where it prints
intact, or it is moved to the `.Fab` assembly drawing, where it is not silk at all. There
is no third outcome in which something is drawn on silk and does not print. A part whose
designator cannot fit anywhere is still named — `.Fab` is the assembly drawing and the fab
places from the CPL, not from silk.

A failure here is therefore something `silkfit` cannot move: a footprint **outline** or a
board drawing over a pad. Put that footprint's prefix in the board's `strip_silk` note,
which relocates its graphics to `.Fab`.

**There is no declaration for this rule, and there should not be.** Every other hard rule
here can be signed for with a measurement and a reason, because every other one is a
judgement about whether something is good enough. This one is not. Ink over a mask opening
is not printed, full stop, so a declaration would be signing that the plot may lie about
what arrives — which is the one thing the rule exists to prevent. The escape hatch is
`.Fab`, not a signature.

**The measurement lives in `silkfit`,** not in `quality.py`, so the pass that moves the
text and the rule that grades it read the same geometry. A rule that re-implements its
fixer's model is a rule that will one day pass a board the fixer broke.

*Break it* never. Move the object to `.Fab` instead.

### A25 — An isolation barrier is not bridged

**Rule.** Opt-in: a board that declares `quality.isolation` (a galvanically isolated domain,
e.g. an audio section behind a DC-DC module and digital isolators) is checked three ways.
1. **Netlist.** Starting from the domain's ground (`isolation.ground`, e.g. `AGND`), the
   domain is every net reached through every part EXCEPT the declared `barrier` parts. If
   that flood reaches any other ground net, a part bridges the barrier: hard FAIL, with the
   path (part and net, step by step). Each barrier part must have pads on both sides.
2. **Copper.** On every copper layer, the domain's copper (tracks, vias, pads, zone fills)
   keeps at least `isolation.moat_mm` from every other net's copper. Inside a barrier part,
   its own side-1 to side-2 pads are the part's rating, not the board's, and are left out.
   Any closer copper is a hard FAIL naming the layer.
3. **Creepage report.** The smallest gap found, per layer (outer layers are creepage over
   the surface, inner ones clearance through the laminate), printed as a note every run,
   against `isolation.creepage_mm` when declared.

**Why.** An isolated audio section exists to break a ground loop (a two-prong charger's
leakage current through the guitar cable); ONE resistor, via or pour that touches both
grounds undoes it silently, and nothing else in this pass would notice: two grounds joined
by a 0 R are a perfectly well-formed board. (2026-11-13, the merged output board: an R60
"star" resistor written for the old PWR_GND split was found tying PWR_GND to AGND.)

**Declaration.** `quality.isolation = {"ground": "AGND", "barrier": [refs], "moat_mm": 1.0,
"creepage_mm": optional, "why": text}`. No declaration, no rows: other boards are untouched.
A bridge is fixed, never waived.

### A26 — Every power-carrying net is declared

**Rule.** Every net that touches an inductor or bead, a power FET's drain or source, a
current shunt (an R valued in milliohms), a fuse or a connector power pin is either in
`quality.power_paths` or in `quality.power_exempt` with a non-empty reason. Anything else
is a FAIL naming the parts it touches.

**Why.** A1 only judges the paths it is told about; a power net nobody declared is a net
nothing sizes, and the router lays it at the signal default. (2026-11-21, brain board: the
switch nodes SW5_1 / SW5_2 / SW were missing from power_paths and ran 0.2 mm on In2.)

**Declaration.** `power_exempt = {net: reason}` -- a gate drive or a sense line that is a
power-part net by topology only. The reason should name the rule that does check it (A29,
A30).

### A27 — A switch node is short and stays on the parts' layer

**Rule.** For every `power_paths` entry marked `switch_node`, each end pad sits within
`quality.switch_node_mm` (default 5) of the `from` pad, edge to edge, and the net has no
via and no copper (track or zone) off F.Cu.

**Why.** A switch node swings the full input voltage at the switching frequency: its area
is an antenna and its vias are inductance in the hot loop. Width alone does not make a long
one right.

**Declaration.** None. Seat the inductor / FET at the pin.

### A28 — The HF cap closes the hot loop at the pins

**Rule.** `quality.hot_loops = [{name, cap, pins: [supply pin, ground pin], max_mm}]`: the
cap is on the IC's layer and each of its lands is within `max_mm` (default 2) of the pin on
its net, edge to edge. Any pad of the pin's part on the same net counts as the pin (a FET's
three source pins are one terminal).

**Why.** The input (buck) or output (boost) HF cap and the switch form the loop that
carries the edge current; its area sets the ringing and the radiated noise (TI SLVSGT7
8.4.1). A cap 4 mm away is a cap in the schematic only.

**Declaration.** None beyond the hot_loops list.

### A29 — A gate drive is short and over unbroken ground

**Rule.** `quality.gate_drives = [{net, driver, gate, max_mm, return, plane_layer}]`: the
drive's copper (or the pad gap, whichever is longer) is at most `max_mm` (default 10), and
every point of it, sampled each 0.25 mm, plus every via, lies inside the `return` net's fill
(default GND) on `plane_layer` (default In1.Cu). An unrouted drive FAILs.
A drive that changes layer cuts its own antipads in the plane: points within the via radius
plus `antipad_mm` (0.6) of the drive's own vias are not judged, and each such via instead needs
a `return`-net via within `return_via_mm` (1.5), the return current's way back to the plane
(`test_quality_a29_vias.py`).

**Why.** A gate drive is an exempt power net (A26): it carries amps for nanoseconds, so its
width does not matter but its loop does. Short and over solid ground is the condition the
exemption rests on.

### A30 — Kelvin sense pairs run together and tie at the shunt

**Rule.** `quality.sense_pairs = [{nets: [a, b], max_sep_mm, end_mm}]`: every point of each
rail, beyond `end_mm` of any pad or via, has the other rail within `max_sep_mm` centre to
centre (sampled each 0.1 mm), and each rail's net tie sits on the shunt -- its other pad
overlaps a shunt land of that pad's net.

**Why.** A current-sense pair measures millivolts across milliohms; any loop area between
the rails picks up the switcher's field, and a tie off the land reads the copper's drop as
current. (2026-11-20: the VBUS-side sense pins were routed to the pour, not the pad.)

**Note.** At a 45° bend the outer corner sits at offset / cos 22.5°: 0.5 mm centres read
0.54 there. Draw declared pairs at 0.45.

### A31 — Every IC's supply pins are declared

**Rule.** Every IC (`U`) with a pin on a power net has a `notes.supply_pins` entry naming
its datasheet supply pins, or `quality.supply_exempt = {ref: reason}`.

**Why.** A2 judges each supply pin's decoupling; without the list it reads any cap within
5 mm as the pin's bypass. (2026-11-21: U5, the board's 4 A logic buck, had none, and C3, its
HF bypass, sat 20 mm away unseen.)

### A32 — A series part passes on no more current than it receives

**Rule.** Where one declared power path ends on a part and one other path starts on it (a
fuse, a shunt, a bead, a 0R, a load switch), the net after it is sized at no more amps than
the net before it; and a net running between two such parts, the second with two pins,
is sized at exactly the amps of the net after that 2-pin part.

**Why.** The paths are sized one net at a time, and a chain can disagree with itself. (2026-11-22,
brain_board: `+5V_SW`, the leg between load switch U221 and fuse F202, read 2 A — "half on each
VOUT pin" — while `+5V_RAW` before it and `+5V_CM5` after it read 4 A; the gate passed a
0.51 mm leg carrying the whole CM5 rail.)

### A33 — A test pad keeps room for a probe

**Rule.** Every test pad (TP*) has no other part's courtyard within 0.75 mm (`PROBE_CLEAR_MM`,
about 1.0 mm to the part's body) of the pad on its own face; a through-hole part counts on
either face. Another test pad is flat copper and does not count.

**Why.** A test pad is reached after assembly by a probe tip or a pogo pin, and a part seated
against it takes the reach away without breaking any placement rule. (2026-11-22, brain_board:
a pair corridor released ten held parts in the column round TP2, SWCLK's pad, and whether it
stayed reachable was checked by eye.) Soft: a pad that is only ever probed before the
neighbour is fitted may be waived, with that reason.

### A34 — Neighbouring parts keep the assembler's spacing

**Rule.** Every two SMD parts on one face, measured extent to extent (pads and body, as polygons
-- JLC's own drawing measures from the outermost edge of each part):
- **HARD, no exception:** at least the sum of their IPC-7351B **Level B** (medium density)
  courtyard excesses -- 0.15 mm for a chip under 0603, 0.25 mm for anything else (KiCad KLC
  F5.3, which the library's courtyards follow). JLC's assembly terms: "the placement and gap of
  the components must comply with 'medium density' or 'low density' standards listed in
  IPC-7351B"; high density is not assembled.
- **SOFT:** JLC's **recommended** minimum for the package pair (jlcpcb.com/help/article/
  minimum-spacing-for-smd-components, 2026-09-09): 0402-0402 0.15, 0402/0603-QFN 1.0, chip-QFP
  0.5, chip-SOP 0.4, chip-SOT 0.2, QFN-QFN / QFP / SOP / SOT 1.0, QFN-BGA 1.5. A no-lead SON / DFN
  power package counts as QFN.

**Why.** The recommendation is room for AOI and hand rework; the medium-density floor is what JLC
assembles at all. A datasheet that places a cap at the pin (an HF loop, a bootstrap cap) outranks
the recommendation: waive the pair (`waive["A34:C230/U205"]`) citing the IC's layout section, and
JLC's DFM review is the check -- a part it flags moves (lead 2026-11-25, brain_board: 14 decaps /
FETs in their datasheet places at 0.56-0.84 from a QFN). The floor is never waived.

### A35 — The board is held solidly in its intended place

**Rule.** `notes["mounting"]` says how the board is held, and the least hardware does it:

    "mounting": {
        "into": "the comb seat on the pickup plinth",
        "locate": {"x": {"by": "the seat's end walls", "play": 0.10},
                   "y": {"by": "the seat's side walls", "play": 0.10},
                   "z": {"by": "four seat pads under the board, the lid over it"}},
        "retain": [{"by": "part", "what": "the comb lid, held by its own two screws"}],
        "critical_mm": 0.15,
    }

- **`locate`**: for each of x, y and z, the feature that stops the board both ways along that
  axis, and its `play` where the fit is a clearance.
- **`retain`**: what stops the board leaving the way it went in. In order of preference:
  1. `plastic` -- printed features alone (a slide-in cradle, lips, a snap, a trapped pocket);
  2. `part` -- a neighbouring part that is held by its own screws and traps the board once the
     assembly is closed (an endplate, a lid, a panel);
  3. `screw` -- one screw through the board (`xy` on a declared `cutouts` / `mounting_holes`
     entry, or the `ref` of the footprint it passes through), with `why` plastic or a
     neighbouring part cannot do the job here.
- **More than one screw** needs `screws_why`.
- **`critical_mm`**: where the board's position is itself a function (an optical or magnetic
  sensor, a connector that must meet a panel opening), the tolerance it has to hold in x and y.
  Each axis is then held to it by the plastic's declared `play`, or by two screws.

- **A board no current assembly carries** declares `"mounting": {"retired": "<what replaced it,
  or why nothing carries it>"}` and nothing else: a mount is not invented for it.

HARD: no declaration; an axis with no locator; nothing retaining it; a retainer that is not one
of the three kinds or does not say what it is; a screw with no hole. SOFT: a screw with no
`why`; a second screw with no `screws_why`; a critical position the declared play does not hold.

**Why.** (owner's rule, 2026-12-03.) A board that is free to move works its connectors and its
solder joints, and a sensor board that moves has moved the measurement. Plastic is preferred
because it adds no parts and no assembly step; a neighbouring part's own screws are next because
they are already there; a screw of the board's own is the last resort and one is the aim. Where
well-defined plastic retention cannot hold a critical position, two screws are the honest answer
(the optical pickup board, whose photodiodes must stay under their strings). The rule checks the
DECLARATION against the board; that the plastic features exist and the board goes in is M11's
fit check, in the CAD.


### A36 — Switching copper keeps out of a sensitive node's band

**Rule.** A board with a node whose noise matters names it, names what can disturb it, and the
copper is measured:

    "quality": {"coupling": [
        {"victims": "^TIA_IN", "why": "photodiode summing nodes; 48 kHz LED drive lands in band",
         "band": 0.6, "max_len": 0.0, "min_gap": 0.3,
         "aggressors": {"LED drive": "LED_ROW$",
                        "I2C": {"nets": "I2C2_", "max_len": 5.0, "why": "idle while sampling"}}}]}

- For each aggressor class, the length of its tracks within `band` mm (edge to edge, **same
  layer**) of any victim track, pad or via barrel must not exceed `max_len`, and nothing may come
  inside `min_gap`. Defaults: band 0.6, max_len 0, min_gap 0. A class may carry its own limits.
- A `max_len` over zero needs a `why`. Victims or aggressors that match no net are a stale
  declaration (hard), as is an entry with no `why`.
- Not judged: copper on the layer above or below. Put a plane between and say so in `why`.
- A board with no sensitive node says `"coupling": {"none": "<why>"}`; with no declaration the
  rule reads n/a, so declaring is the reviewer's job at the manual pass.

**Why.** Some noise is guaranteed; noise that layout can avoid is a design defect, and "looked
fine" does not survive a re-route. Test: `pcbflow/test_quality_coupling.py`.

## Manual checks

Sign each in `quality["manual"]` with what you checked against. If a rule does not apply
to the board, sign it with the reason ("no external connectors"). M1–M12 apply to
nearly every board; M13 onward are each about one kind of circuit. **The script marks a
rule `n/a` itself when the board has none of the parts that circuit needs** (no inductor:
no switching-regulator rules; no IC: no strap pins, op-amps or errata; no crystal, no
USB, no transistor, no switch, likewise) — the table is `NOT_APPLICABLE` in
`quality.py`. Anything it cannot tell from the parts list stays `OPEN` for you. Thresholds quoted here are starting points
from published guidance: where a part's own datasheet says otherwise, the datasheet wins.

**Which manual rules must hold, and which are decisions.**

| kind | rules | how to sign |
|---|---|---|
| **must hold** | M1 mating connectors, M2 polarity, M4 capacitor ratings, M5 absolute ratings, M7 application circuit, M8 config pins defined, M14 inductor saturation, M15 regulator stability, M18 back-powering, M19 gate drive, M24 crystal load, M26 signal direction, M27 strap pins, M28 exact-part pinout, M32 connector series, M33 power budget, M34 levels and polarities, M37 files match the board, M39 unused pins | Only by showing it is true: the two things compared and the document read. If it is not true, the board changes. |
| **decide** | M3 return path, M6 bus matching, M9 programming and probing, M43 firmware over USB alone, M10 protection, M11 fit, M12 order, M13 regulator layout, M16 hot-plug, M17 ferrites, M20 termination, M21 converter ground, M22 op-amp limits, M23 USB details, M25 thermal pads, M29 fab capability, M30 assembly tier, M31 markings, M35 errata, M36 output limiting, M38 stress and access, M40 design record, M41 debounce, M42 lifecycle | By showing it is done — or by recording the decision not to: what was left out, why this board does not need it, and what is relied on instead ("no TVS: the connector is inside the enclosure and mates only to our own harness; the trunk's TVS is on the supply board"). A decision is not "skipped". |

A **decide** rule is still broken only for a reason about THIS board's use: where it
lives, what it plugs into, how fast it runs, how much it dissipates. Cost, time and board
area are reasons to choose a different part or placement, not to drop protection or
access the bring-up will need.

- **M1 — Mating connectors agree pin for pin.** For every cable and board-to-board joint,
  write out pin N at one end and what it reaches at the other, viewed from each
  connector's own mating face. Check the cable type (straight vs crossed, ribbon pin 1
  stripe), that an unshrouded or unkeyed connector cannot be plugged reversed or offset
  without marking, and that the pin order is held in ONE shared constant, not typed twice.
  **Nets follow the footprint's own maker's drawing, and a mating part's numbering is
  translated explicitly.** Where the other half is somebody else's product (a power
  supply's plug, a module's header, a computer's port, a cable with its own contact
  order), its pin numbers are NOT the numbers on our pads: two makers of the same
  interface number the same contacts differently. Read both drawings, write the table
  physical position -> our pad -> net at the connector, and say which document each
  column came from. "Pin 1 +V" copied from the mating part's sheet onto our pad 1 is
  the fault this line exists for.
- **M2 — Polarised two-pad parts face the right way.** Diodes, LEDs, TVS, electrolytic and
  tantalum capacitors: the cathode/negative pin in the generator is the pad the footprint
  numbers as that pin (KiCad diodes: pad 1 = K), and the part's reel orientation is in the
  rotation check for the fab.
  A placement frame fitted by pad NUMBER is not evidence of orientation: the fab's library
  may number the same lands the other way (or split a terminal into two lands), and the
  fit then turns the part to suit the numbers. For every polarised part record which
  terminal the fab's footprint calls pin 1, from its library or from the mark its
  previewer draws, against the terminal our pad 1 is.
  **Checked by the pass (2026-12-15).** A two-ended polarised part (diode, LED, photodiode,
  polarised capacitor) whose lands are the same set turned 180 degrees is one the fit can
  orient either way, so the pass FAILS it until a reading is recorded, one per part number,
  in the project's `polarity_reads.json` (beside the boards' `out/`, or the path in
  `quality.polarity_reads`): the fab's mark (`mark`: "+", chamfer, pin-1 dot), the pad of
  ours it stands on (`on_pad`), which terminal that is (`means`: anode / cathode), every
  angle the package sends it at (`sent`: "bottom 90"), the order it was read on and the
  date. A reading stops counting when the package sends an angle it does not list, and a
  `means` that contradicts the pad's net name (an `_K` net called the anode) fails. A
  bidirectional part is recorded `"unpolarised": "<why>"` with the datasheet in `src`.
  The reading is of what the FAB draws -- the order-page preview or the engineer's picture
  -- never of our own render.
- **M3 — The return path matches the supply path.** For each `power_paths` entry, the
  ground return from the load back to the entry is a pour or copper at least as wide, and
  does not neck through a single via or a slot in the plane. High-current returns do not
  share a narrow path with a sensitive reference.
- **M4 — Capacitor values and ratings suit the load.** Each regulator has the input and
  output capacitance its datasheet requires (and the ESR it requires). Each load that
  steps current (motor driver, LED string, radio, relay) has bulk capacitance sized for
  the step. Voltage ratings carry margin for DC bias: a ceramic at its rated voltage has
  lost most of its capacitance — use ≥ 2× the rail.
- **M5 — Nothing is run past its ratings.** Every part on a rail survives that rail's
  WORST case — a fresh battery, a supply's tolerance, an inductive spike, a hot-plug —
  with margin. **A16 now measures the voltage half of this pin by pin**, against the
  worst case each net declares, so what is left here is the judgement it cannot make:
  whether the declared worst case is really the worst case, whether the transient a pin
  is excused from can genuinely not reach it, and the ratings that are not voltages at all
  — current per pin and per contact, GPIO levels between domains, dV/dt. (Heat is **M25**.)
- **M6 — High-speed buses are matched and have an unbroken reference.** Clocked parallel
  buses and anything above ~50 MHz or with fast edges (ULPI, SDIO, RGMII, SPI at tens of
  MHz) are in `match` groups with a budget derived from the bit time. Each runs over a
  continuous plane: **A15** measures every signal's return for cuts in the pour, so what
  is left here is the judgement it cannot make -- whether this bus's edge rate makes the
  loop matter, and whether a layer change has a ground via beside it.
- **M7 — Each IC's circuit matches its datasheet application.** Feedback dividers give the
  intended voltage, inductor and compensation values are in the recommended range, enable
  and mode pins are tied (not floating), crystals have the load capacitors their CL
  requires, exposed pads are connected as the datasheet says.
- **M8 — Every configuration pin has a defined state.** Reset, boot-mode, address and
  strap pins have pull-ups or pull-downs and come up in the state you want before
  firmware runs; unused inputs are not floating; open-drain lines have a pull-up.
- **M9 — The board can be programmed and probed.** Debug/programming pads, reset and boot
  access on every MCU; a labelled test pad on each rail and on each signal the bring-up
  guide tells someone to probe; ground somewhere a clip can reach.
- **M10 — External connections are protected.** ESD/TVS on every pin a hand or a long
  cable reaches, placed at the connector — nearer its pins than any capacitor or ferrite
  on the same line; reverse-polarity and over-current protection on the power input; nothing
  outside the enclosure can back-feed a rail.
- **M11 — It fits and can be assembled.** The CAD check passes on the mated envelope
  (`solid(mated=True)`); every connector can be plugged with the board installed; tails
  clear along the install stroke; mounting holes have laminate round them and no copper
  or part under the screw head, washer or standoff — measured hardware, both faces, which
  differ; parts the fab cannot place are zero.
- **M12 — The order is right.** Every part number read off its listing and in stock
  today, with what it mates to (lifecycle and alternates are **M42**); rotations checked in the fab's previewer for every
  polarised and multi-pin part; board name and revision in silk; order-form settings
  (mask colour, mark removal, rail edges) written down.
  *The pass answers* (`order_check.py` on order day, then `quality.py`): every code is the
  part it names (tokens of the part number in the catalogue's model) and in stock for the
  builds ordered; every rotation was measured by `fab_frames`; ORDER.txt carries the
  order-form settings. A wrong code or short stock is a FAIL -- except a code named in
  `quality.sourced` ({code: how it is bought}: bought ahead through the fab into the buyer's own
  stock, which the shelf count cannot show), which becomes a line for a person: that many are
  in the buyer's stock before the order is placed. *Left for a person:* the
  parts in ROTATION-CHECK.txt's "not corrected" list, looked at in the fab's preview --
  with that list empty the rule signs itself.
- **M13 — Switching regulators are laid out as the datasheet draws them.** The input
  capacitor sits at VIN/PGND on the part's own layer with no via in that loop (the "hot
  loop"); the switch node is short and no bigger than it must be, never a heatsink; the
  feedback divider is AT the FB pin and its trace runs nowhere near the switch node or
  under the inductor; the bootstrap and VCC capacitors are at their pins. Compare the
  placed board against the datasheet's layout figure, side by side.
- **M14 — Inductors do not saturate.** Peak current = load + half the ripple (ripple is
  usually 20–40 % of load); the inductor's saturation current exceeds that with margin,
  ideally exceeds the regulator's current limit. Read how the maker defines Isat (20 %,
  30 % inductance drop): the numbers are not comparable across makers.
- **M15 — Regulators are stable with the capacitors actually fitted, and have headroom.**
  The output capacitor's ESR is inside the range the datasheet's stability section gives
  (1117-family parts need ESR and can oscillate on ceramics alone; "ceramic-stable" parts
  have a maximum ESR and a minimum EFFECTIVE capacitance). Effective capacitance is read
  off the maker's DC-bias curve at the rail voltage — a small-package ceramic near its
  rated voltage can be a fraction of its marking. Input minimum minus output exceeds the
  dropout at full load.
- **M16 — A hot-plugged supply input survives the plug.** A live cable plugged into
  low-ESR ceramics rings toward twice the supply voltage. Every cable-fed input has
  damping (an electrolytic or polymer in parallel, or a series-R ceramic) and/or a TVS,
  and 2 × the supply is under the lowest absolute maximum on that net. Inrush through any
  switch or fuse is inside its rating.
- **M17 — Ferrite-bead filters are damped and not saturated.** A bead and a ceramic make a
  resonant peak that AMPLIFIES noise below the bead's crossover: compute it, and add
  damping (a larger capacitor with series resistance) if it lands in a band that matters.
  The bead's rated current is well above the load: its impedance falls with DC bias.
- **M18 — No pin is driven while its IC is unpowered.** For every signal between two
  power domains or two separately powered boards: if one side can be up while the other
  is down, a series resistor, a powered-off-tolerant buffer or guaranteed sequencing stops
  the signal back-powering the dead rail through the pin's protection diode.
- **M19 — Each MOSFET is fully on at the voltage that drives it, and off in reset.** The
  datasheet gives Rds(on) AT or BELOW the gate drive actually available (Vgs(th) is the
  250 µA point, not "on"). Every gate driven by a pin that floats in reset has a
  pull-down (or pull-up, for a P-channel) so the load is off until firmware says so —
  also when the driving cable is unplugged. The gate never sees more than its rated Vgs
  (a 24 V signal on a ±20 V gate needs a clamp or divider), and has a series resistor
  where the driver or the layout could ring it.
- **M20 — Buses are terminated and pulled once, at the right places.** I2C pull-up value
  is inside both bounds: at least (VDD − 0.4 V) / 3 mA, at most rise time / (0.8473 × bus
  capacitance). CAN has exactly two 120 Ω terminations, at the two ends of the bus, and
  stubs are short. Fast clocks (MCLK, BCLK, SCK at MHz and up) have a series resistor at
  the DRIVER pin if the trace is long enough to ring.
- **M21 — Converters and their analog inputs have a quiet ground.** An ADC/DAC/codec's
  analog and digital ground pins join at the part on one unbroken plane (no split under
  it, unless its datasheet says otherwise). Analog and reference traces run over solid
  ground, away from inductors, switch nodes and clocks, crossing them at right angles if
  at all. The reference pin's capacitor is at the pin.
- **M22 — Every op-amp section is inside its limits.** Unused sections are wired as a
  follower with the input at mid-supply, never left floating and never with the inputs
  shorted together. The signal stays inside the input common-mode range and the output
  swing AT the load (rail-to-rail parts still distort near the rails). An output that
  drives a cable, a filter capacitor or an ADC's sampling capacitor has a series
  isolation resistor.
- **M23 — USB is complete.** The ESD clamp is at the connector, before anything else. The
  pair has few vias (at most four per line for USB 2.0, the same number on each half,
  a ground via beside each layer change) and no stubs (a through-hole receptacle entered
  so its pin is not one). The D+ pull-up and any series resistors are fitted or internal, as the PHY's
  datasheet says, and any series resistors sit at the IC. The clock meets USB's accuracy (±0.25 % full speed; far tighter for high
  speed). VBUS is not fed backwards from a self-powered board.
- **M24 — Crystals have the load capacitors their CL requires.** C1 = C2 = 2 × (CL −
  Cstray), Cstray 2–5 pF; the oscillator's drive/gain margin covers the crystal's ESR (the
  MCU maker's oscillator note has the test). Traces are short and symmetric, with nothing
  routed under or beside them — on ANY layer — and ground around. The crystal sits
  between the IC and its load capacitors, not beyond them; the load capacitors are
  C0G/NP0; a powered oscillator has its own bypass capacitor.
- **M25 — Thermal pads carry the heat they must.** Each exposed pad is on the net the
  datasheet names (not always ground) and has the via count and
  size the datasheet asks for, solid (not thermal-relief) connection, and paste in a
  windowpane (roughly 50–80 % coverage) rather than one full opening. Each regulator's and
  driver's junction temperature at full load is computed and under its limit. A tab or
  heatsink is on the net the datasheet says the tab is (often NOT ground), and is not
  left floating by accident.
- **M26 — Signals named by direction land on the opposite direction.** For every UART,
  SPI and similar link: a net named TX reaches exactly one transmitter and the far end's
  RECEIVER. Name nets by function and direction (`MCU_TX_TO_PI`), then read both ends'
  pin functions in their datasheets.
- **M27 — Nothing else loads a strap, boot or debug pin.** List every part on each
  boot-strap, reset and debug net. An LED, a pull-up to the wrong rail or a peripheral's
  output on a strap pin forces the wrong mode at reset; a debug pin reused as GPIO can
  lock the programmer out. The debug header has those pins to itself.
- **M28 — The pinout is that of the EXACT part being placed.** Same package, different
  maker, different pin order: SOT-23 transistors and SOT-223 / SOT-89 regulators vary
  (some regulators' tab is the OUTPUT, not ground — check what copper it sits on). Read
  the datasheet of the specific part number in the BOM, and re-read it for any
  substitution the fab proposes.
- **M29 — The board is buildable by THIS fab.** **A12** measures the tracks, holes, rings,
  pad gaps and silk against the fab's table; this rule is the rest. The table's numbers
  are current (re-read the fab's capability page if its date is more than a few months
  old, and for the service actually being ordered: layer count, copper weight, finish).
  Small two-pad
  parts have matching copper on both pads (thermal spokes on a pad that sits in a pour),
  or they tombstone.
- **M30 — The assembly order has no surprises.** Every placed part is one the service can
  place in the chosen tier (some parts force a costlier tier or a minimum board size);
  the count of extra-fee part lines is known; the board is inside the service's size
  limits or panelised with rails, and its size has been checked against the fab's price
  breaks (a millimetre over one costs a tier); the option to review the production files before build
  is ticked. Every row of the assembly BOM names the fab's own part number -- none is left
  for the order page to match (`pcbflow/fab_package.py` refuses to write a package with an
  uncoded row) -- each code was READ on the fab's catalogue for its package, value, voltage,
  dielectric and tolerance on the rail it sits on, and on the order page every row shows a
  selected part and none shows quantity 0. The placement file is in the FAB's footprint
  frames (`pcbflow/fab_frames.py` measures each part's angle and origin from the fab's
  library pads): every part in the package's ROTATION-CHECK.txt "not corrected" list has
  been looked at in the fab's preview, a through-hole or right-angle part sits on its
  holes with its body on our outline, and the price shown has no option carried over
  from the previous board ordered (via size, material, electrical test, build time).
  The assembly tier quoted is the one the design was costed at: at JLCPCB, parts on the
  back, a solder mask that is not green, or a single part marked "Standard only" each
  move the whole board from the economic tier to the standard one (a larger setup fee,
  a stencil charge, a fee per part type), and the page says so only when the BOM is in.
  *The pass answers* (`order_check.py`, the board): every row coded, the tier the board
  needs (parts on the back or a mask that is not green force standard), the count of
  extended lines; a tier other than `quality.assembly_tier` is a FAIL. *Left for a
  person:* the order page itself -- every row selected, none at quantity 0, no option
  carried over, the tier quoted.
- **M31 — Markings survive assembly.** Pin-1 and polarity marks are visible with the part
  fitted (outside the body, not under it); text is at least the fab's minimum height and
  stroke and not over pads, holes or the board edge; the board's name and revision are
  on it (`kicad_silk.py` prints both). Every LED, button, switch and connector a person uses says what it is for,
  and connector pins that will be wired or probed carry their signal names (with
  direction where it is not obvious: `RX <`, `TX >`).
- **M32 — Connectors are the series the harness uses, and rated for it.** Pitch measured
  on the footprint equals the series' pitch (2.50 is not 2.54, XH is not PH); contact
  current and wire gauge suit the circuit; the housing's pin 1 is where the footprint's
  pad 1 is, checked against the maker's drawing from the correct face. Print the board
  1:1 and offer the real connector to it before ordering. A standard connector (USB,
  audio jack) is numbered as its standard numbers it, and every connector that carries a
  single-ended signal also carries a ground.
  *The pass answers:* pad pitch measured against the series named by the footprint (JST
  XH / PH / ZH / GH / SH, PicoBlade, `_P<pitch>mm`); a ground on every connector with a
  single-ended signal; each `power_paths` current, shared by the contacts it names, inside
  the series' contact rating. Any of those broken is a FAIL. *Left for a person:* pad 1
  against the maker's drawing from the mating face, and the 1:1 print offered to the part.
- **M33 — Every rail has a power budget.** Worst-case current of every load on each
  rail, added up, is inside the regulator's rating with margin (50 % on a first board),
  and those are the amps declared in `power_paths`. Connectors and cables on the rail are
  inside their contact rating at that current.
- **M34 — Levels and polarities are right at both ends.** Each signal's high and low are
  valid for the pin that receives it. Every enable, reset, chip-select and interrupt is
  the polarity the receiving part wants (active-high vs active-low read in BOTH
  datasheets). Each differential pair's P goes to P. Every open-drain output has a
  pull-up. Each op-amp's feedback returns to the inverting input. An auto-direction level
  shifter does not face a pull-up or pull-down it cannot overdrive.
- **M35 — The errata have been read.** Each MCU, PHY, codec and regulator with a published
  errata sheet has had it read against the pins and peripherals this board uses.
- **M36 — Power leaving the board is limited.** Any supply the board offers to a cable or
  a socket (a USB port, a sensor feed, a rail to another board) has a current limit or
  fuse, so a short at the far end does not take the board's own rail down or burn the
  cable.
- **M37 — The files sent are the board that was checked.** Zones were refilled and DRC
  re-run immediately before export; gerbers and drill were exported together, from that
  state (`fab_package.py` does both and checks the drill file against the board); the package was opened in an independent gerber viewer and looked at, layer by
  layer, with the drills over the copper. Stack-up, finish and any controlled impedance
  are stated on the order.
  *The pass answers all of it* from the package's manifest (`fab_package` writes
  fab/<board>.fab.json): the files were exported from a copy refilled and DRC-checked by
  kicad-cli the moment before, drill and gerbers from that one copy, drill hits = holes,
  an independent reader (gerbonara, `gerber_read.py`) finds every copper layer's pads +
  vias and the outline where the board has them, ORDER.txt states the stack-up -- and the
  manifest's hash is this board file's. Signs itself; a failed check is a FAIL.
- **M38 — Nothing is stressed, and everything can be reached.** Ceramic capacitors are
  clear of break-off tabs, V-scores and screw heads, and lie parallel to the nearest edge
  that will flex. Every pluggable connector has room for its plug AND the fingers or tool
  that mate it; test points have room for a probe. Each mounting hole is deliberately
  grounded or deliberately isolated. Indicators and controls face the side a person sees.
- **M39 — Unused pins are treated as the datasheet says.** Every unused INPUT is
  terminated: logic inputs tied high or low (through a resistor where the pin could ever
  become an output, as on an MCU or a transceiver), comparator inputs held apart so the
  output is steady, MCU pins configured in firmware as outputs or as inputs with a pull.
  Unused outputs that need a load (current outputs, amplifier and reference outputs) have
  one. Spare MCU pins worth having later are brought to a pad.
- **M40 — The design record says what must not change.** Every value is one that can be
  bought (preferred-number series; 5.1 k exists, 5 k does not). A part chosen for a
  critical parameter says so in the generator, with the parameter and "do not
  substitute"; a part needing a heatsink, or a tab that is electrically live, says so
  where the part is defined.
- **M41 — Switches and buttons are debounced on purpose.** Each mechanical contact is
  debounced in hardware (RC and a Schmitt input) or in firmware, and the generator says
  which. A contact that wakes, resets or interrupts is debounced in hardware.
- **M42 — Every part can be bought, and bought again.** Each part's lifecycle status is
  active (not "not for new designs", not obsolete) and its lead time is acceptable; this
  was checked when the part was chosen, before layout, and is checked again at order
  time. A part with a single maker has a named alternate that fits the same footprint and
  pinout, or the generator says there is none. The count of distinct part numbers has
  been looked at: same value and package at different ratings or tolerances collapse to
  the stricter one, and an odd value next to a common one (120 nF beside 100 nF) is
  questioned.
  *The pass answers* (`order_check.py`): every code is still sold by the fab (a part the
  fab marks no longer manufactured is a FAIL -- waive it with the reason it is kept);
  the count of distinct codes. *Left for a person:* the maker's lifecycle status, and a
  named alternate (or "none") in `quality.alternates` for each part chosen by number; with
  every such part named there, the rule signs itself.
- **M43 — A host computer and a USB cable are all it takes.** (owner's rule, 2026-10-12;
  sharpened 2026-10-15, restated 2026-11-17) Every board either needs no firmware and works
  as it arrives, or can be flashed from an ordinary host computer over ONE of:
  - **its own USB receptacle**, or
  - **a permanent link to another board that is itself flashable by this rule** -- the
    wiring the assembled product uses in service (a bus, a board-to-board lead), so the
    chain ends at a USB receptacle. A lever sensor with no USB, loaded over its harness from
    the board that has USB, is this case. A temporary debug connection (a probe, a clip, a
    jig, a bench lead, the debugging adapters bought for revision 1) is not a link.

  Over that path it can:
  1. take its FIRST firmware with the part blank,
  2. take routine updates, and
  3. be RECOVERED from bad firmware -- one that crashes, ignores USB, or was cut off
     mid-write --
  none of the three relying on the firmware already on the part being good.
  **Power and enables are part of the path.** Every board and part the path runs through
  (the host board, a switch, the link's transceiver) and the target itself must be powered
  and enabled with ALL the product's programmable parts blank, from the supply the
  first flash will really have. A path whose host is switched on by the firmware of the part
  it is meant to load is a cycle, and it fails this rule. (brain_board, 2026-11-17: the CM5
  was to load the STM32, and the CM5's 5 V switched on only when that STM32's firmware
  raised BRAIN_EN -- so a factory board had no path at all, only the SWD pads.)
  **No firmware can close the path -- on any part, whatever is written to it.** (owner,
  2026-11-17) Every programmable part on the board -- an application processor or compute
  module as much as a microcontroller -- must stay flashable whatever image was last
  written to ANY of them: blank, crashing, wrong board's, or written to hold its pins
  against the flash. So nothing on the path into a loader may be a pin some firmware
  drives: not the power switch or its enable, not a data mux's select, not a USB hub or
  switch's enable, not the loader-entry strap. Where a part's firmware does drive such a
  pin in service, hardware must override it on the flashing path (a default the firmware
  cannot outvote, or the host's own connection asserting it). Where one part loads another
  on the same board, the order is written down -- the loader part recovers first over the
  board's USB, then reloads the other -- and the loader part's own recovery may not depend
  on the other's firmware. A linked board's host is recovered first over its own path;
  nothing written to the linked board may stop the host taking it into its loader. For each
  programmable part, name in the generator (a) the USB connector and the path from it to
  the part, (b) the loader that answers on that path with the part blank -- the maker's ROM
  loader, with the manual page that names its pins -- and (c) how the HOST enters that
  loader without the firmware's help and with no hand on the board (for example a
  USB-serial bridge's DTR/RTS driving BOOT and RESET). Not tweezers, not a bare pad.
  **Two grades of pass** (owner, 2026-11-17):
  - **Ideal:** first flash, updates and recovery all happen from OUTSIDE the finished
    product -- a cable into a port the closed enclosure already offers, nothing opened,
    nothing pressed or bridged inside. Design for this.
  - **Suboptimal:** some case needs a hand on a hardware item on the board (a button, a
    jumper, a switch) reached by opening the product. It passes, but the generator says
    which case and why the host could not reach it, and it is listed as a known gap.
  Anything worse -- a probe, a clip, a pad held by hand, a soldered lead -- fails. A part whose
  ROM loader cannot be reached over USB (a high-speed-only port the loader does not serve,
  a part with no USB at all) gets a USB bridge on the board that can load it, or is
  changed for one that can.
  - **A real USB receptacle on the board and a stock cable.** No hand-made USB leads: a
    USB pigtail crimped into a generic housing does not count.
  - **A cut-off write must fall back to the ROM loader.** Where the board carries its own
    loader or updater, write the application's first page LAST, so an interrupted update
    leaves something that still answers.
  - **Debug pads (M9) stay**, laid out for a plug-on spring-pin clip: for debugging and the
    last-resort case (dead hardware), never the way firmware normally gets in.
  - **A linked board names its link in the generator**: the board at the far end, the
    loader that answers over the link with the part blank, and how the host board takes
    it into that loader hands-free. A board many copies of which sit inside an assembly is
    the worst case, not the exception: count the disassemblies an update costs.

---

## Adding a learning

When a board comes back and something was wrong — or a review finds something no rule
caught — **the fix is not finished until it is a rule here.** In the canonical cadkit
repo:

1. **Write it in the log below**: the date, the board, what happened, what it cost.
2. **Decide whether a script can see it.**
   * It can → add a function to `pcbflow/quality.py` under `@rule("A<n>")` returning
     `(subject, ok, text)` rows, and an `### A<n> — title` section above with Rule / Why /
     How it is checked. The script refuses to run if the code and this file disagree.
   * It cannot → add one `- **M<n> — Title.** what to check, against what.` line to the
     manual list. Make it a check someone can actually perform and sign with evidence.
   * Often both: automate the part that can be (presence, distance, width) and leave the
     judgement (value, rating) as a manual rule that names the automated one.
3. **Run it over the existing boards.** A new rule that fails old boards is the rule
   working; fix them or waive them with reasons.
4. Commit, then `py -3.12 tools/propagate.py` so every project has it.

Never renumber a rule: boards sign and waive by id.

## Learnings log

| date | board | what happened | rule |
|---|---|---|---|
| 2026-09-30 | a bus tee | the router laid a trunk rail as 28 mm of 0.25 mm default track: ~55 mΩ per board, ten in series | A1 |
| 2026-10-01 | an optical sensor board | an analog rail read "0 unconnected" with its regulator on one island and every load on another, joined by 62 mm of 0.127 mm repair track | A1 |
| 2026-10-02 | a ribbon between two of our own boards | the two ends were designed with different connectors and different pin orders | M1 |
| 2026-10-04 | (survey of published design-review checklists and first-board post-mortems) | the faults reviewers report most: regulator layout and stability, converter grounding, USB-C CC resistors, I2C pull-ups, crystal load capacitors, loaded strap pins, mistyped net labels, same-package pin-order variants, swapped TX/RX, fab-capability and assembly-tier surprises | A5, A6, A7, A8, M13–M32 |
| 2026-10-04 | (second survey: a widely used open review checklist, a first-board mistakes guide, vendor notes read in full) | power budget per rail, level and polarity of every control signal, errata, current-limited outputs, exporting stale files, board-edge stress on ceramics, crystals placed far from the MCU. Numbers confirmed at source: I2C rise-time bound and 3 mA / 0.4 V sink; USB 2.0 four vias per line and equal count per half; regulator feedback routed away from the inductor | A9, M33–M38 |
| 2026-10-04 | (third survey: a community review FAQ for schematics, read by the owner and summarised here in our own words) | USB device inrush capacitance, unused inputs and outputs, gate over-voltage and series resistance, live tabs and heatsinks, connectors without a ground, values that cannot be bought, undebounced contacts | A10, M39–M41; M19, M25, M32 extended |
| 2026-10-04 | (same community FAQ: its layout and bill-of-materials pages, summarised in our own words) | crystal traces changing layer and load capacitors on the wrong side of the crystal, protection parts placed after the capacitor instead of at the connector, hardware keep-out differing per face, unlabelled controls and connector pins, one value typed two ways, parts that are obsolete or single-sourced at order time | A11, M42; A9, M10, M11, M23, M24, M31 extended |
| 2026-10-04 | (design review, before first order) | four classes of fault named as the ones to stop before a board is ordered: supply choke points, missing surge capacitance, unmatched high-speed traces, mirrored pinouts | A1, A2, A3, A4, M3, M4, M6 |
| 2026-10-04 | the same gerber read, carried on into the mask and paste layers | the board model called every via tented, and the exported F.Mask had 208 apertures and no islands at all, so ten barrels sat open under solder paste; measured as pad AREA the worst read 8 %, measured as paste VOLUME it read 110 % | **A14** (new, measured); `unwick.py` added to the post-route steps; M29 keeps the parts A14 does not measure |
| 2026-10-04 | the exported gerbers of a two-layer board, rendered layer by layer by a reader that is not KiCad | the ground pour was the return for every signal on the board and was also a routing layer, carrying 455.89 mm of signal copper cut through it; nothing measured whether a return had to go round a cut, and M6 only asks it of fast buses | **A15** (new, measured); M6 narrowed to the edge-rate judgement A15 cannot make |
| 2026-10-04 | the fab's own capability page, read against the rule files of seven routed boards | the rule file is typed by a person and DRC only proves the board against it; five of its values were looser than the fab's, and all silk was under the fab's legible height | **A12** (new, measured); M29 narrowed to what A12 cannot measure; `kicad_silk` and the layout's reference text raised to 1.0 mm |
| 2026-10-06 | a control board, in a dry run of the fab's order page | generic passives were sent with no part number, "chosen at order time"; the fab's matcher read KiCad's `C_0402_1005Metric` as 01005 and picked parts its cheaper assembly service does not place, so they came up unselected at quantity 0 and the order would have built the board without them | M30 extended; `fab_package` refuses an uncoded row, keys passives on (value, footprint) and writes the plain package name |
| 2026-10-06 | five boards walked through the fab's order page | the placement file carried our footprints' origins and angles and the fab places its own: a 1x20 header previewed 24 mm off its holes (our origin is pin 1, theirs the middle), and a right-angle two-row header previewed with its pins pointing into the board (the two libraries number its rows opposite ways, which no pad fit can see). The form also kept the previous board's paid options | M30 extended; `pcbflow/fab_frames.py` (new) writes the placement file in the fab's frames and the package lists what it could not measure |
| 2026-10-06 | ten more boards walked through the fab's order page to the quote | (1) every part on an all-back-side board previewed a half turn out: the fab turns a back-side part over left to right, KiCad top to bottom. (2) two BOM rows naming one part number left one row at quantity 0. (3) a row whose designators mix prefixes arrives unticked. (4) the assembly TIER is decided by things that are not in the BOM: back-side assembly, a black solder mask and one "Standard only" part each force the dearer tier | `fab_frames.apply` turns back-side parts half round; the package writes one BOM row per part number and lists the rows that have to be ticked; M30 names the tier |
| 2026-11-30 | a six-layer controller board walked through the fab's order page | the board was costed at the cheaper assembly tier (all parts on the front, green mask) and the page refused it: that tier takes at most 80 extended part TYPES and the board has 111. The dearer tier adds a setup fee, a stencil and a loading fee per part type | M30 counts the extended types against `ECONOMIC_MAX_EXTENDED` and names the tier from that too (`pcbflow/test_quality_tier.py`) |
| 2026-10-06 | a 24 V inlet and twenty photodiodes, both found in the fab's previewer | (1) the inlet's nets were assigned from the SUPPLY's pin table onto the JACK's pad numbers; the two makers number the four contacts differently and the board shorted the supply. (2) the photodiode's footprint numbered anode 1, the maker and the fab number the cathode lands 1 and 4, and the placement frame had been matched by number: all twenty a half turn out | M1 names the translation and asks for the position -> pad -> net table; M2 says a number fit is not orientation evidence |
| 2026-10-06 | the 18 V watering-backpack board, its own M5 sign-off read back against its parts list | M5 had been signed in prose, and prose signs the parts the writer thought of: five parts were judged against the TVS's 38.9 V clamp and the two on the same rail rated UNDER it — a 30 V PTC and a 32 V blade-fuse holder — were not mentioned. The board was fine; the check was not made | **A16** (new, measured): every net declares its worst case, every pin its rating, and the pass names the tightest margin on the board |
| 2026-10-06 | a fret-light board: two pairs of frets wired to the same four driver outputs | a loop in the generator read an index left over from the loop above. 24 nets where 32 were meant and eight outputs idle; routed, DRC-clean, quality-clean, because every check compared the board with its own netlist | A13: the board declares its unconnected pins and its nets per group, and the pass fails on any difference |
| 2026-10-06 | a QFN-32 with one thermal via under the centre of its exposed pad | A14 read each paste-only window of the pad as a land of its own, so one 0.3 mm via under the centre window was "109 % of the joint" of a pad whose paste it is 12 % of. A hard failure on a correct board teaches people to distrust the rule | A14 counts paste to the copper pad under it; a paste-only aperture is not a land |
| 2026-10-06 | a four-layer sensor board: tracks on In2, an unbroken ground plane on In1 beside them | A15 tested each track against EVERY other ground layer, so the component-side pour -- cut by every part on it -- read as a 10 mm slot under tracks whose return was in the whole plane next to them. The first exemption written for it was for a DC reference; the second finding was a 200 mA switched line, which is how the rule was caught rather than waived again | A15 references the nearest ground layer in the stack-up |
| 2026-10-07 | ten boards of one instrument, on the bench order the night before it went out | every pinout was printed and every one was on the BACK, where the labeller had found room; five XH headers on one board took the same 4-way plug, and nothing on the side the plugs come from said which was which or which end was way 1. The mechanism to print the labels existed; no rule said a board without them was unfinished | **A17** (new, measured): designator, a name for every way, and a way-1 mark on the connector's own side; a back-only pinout is declared with its reason |
| 2026-10-12 | four boards of one instrument with a microcontroller each, at first order | none could take its first firmware from a computer and a cable: eleven sensor boards had no USB at all and needed a printed pogo jig and a probe, two needed a probe or a strap bridged by hand to reach the ROM loader, and one wired only the high-speed port its ROM loader does not serve. Two probes, seventeen soldered tails and a jig were bought to install firmware once | M43 |
| 2026-11-17 | a merged board: a compute module meant to load the board's microcontroller over UART, with BOOT0 and reset driven | the compute module's 5 V was switched on by that microcontroller's firmware, so a factory-blank board had no path in except the SWD pads -- found at review, before order | M43 (power and enables are part of the path; no firmware on any part, the compute module's included, may close the path -- the same board's data mux select and power enable were firmware-driven) |
| 2026-12-03 | an eight-layer sensor board with parts on both faces, in the fab's placement preview | back-side parts sent at 90 or 270 previewed a half turn out (ten LEDs with the fab's "+" on the cathode land, a QFN with its dot across from pad 1) while back-side parts at 180 were right: the fab counts a back-side angle the other way round, and the rule in use had only ever been seen where the two agree | `fab_frames.placed_angle` (frame - KiCad + 180 on the back) and `pcbflow/test_fab_back_angle.py`; M30: on a board with back-side parts read one at 90 / 270 AND one at 0 / 180 in the preview |
| 2026-12-15 | the same sensor board, after it was paid for: the fab's engineer sent a 2D picture asking us to confirm ten emitters | all ten had the cathode on the wrong end. The 12-03 preview reading that had "proved" the angle was itself misread, and the frame fit -- two identical end lands -- could not tell; nothing else stood between the fit and the build | M2 is checked by the pass: a polarised part whose lands look the same turned round FAILS until a reading of the fab's own mark is recorded against the angle sent (`quality._ev_m2`, `pcbflow/test_quality_polarity.py`) |
| 2026-12-03 | the owner, reviewing how each board of an instrument is held | boards had grown screws, ears and spring contacts one at a time, and nothing asked whether a board was held at all or by the least hardware | A35 (new): the board declares its locators in x, y and z and what retains it -- plastic, then a neighbouring part with its own screws, then one screw; a second only with a reason, or where a critical position needs it |
| 2026-12-04 | an optical pickup board, re-read before order | switching LED and enable nets ran millimetres of track within 0.6 mm of the photodiode summing nodes; it was found by a one-off script, and nothing would have said so after the next re-route | A36 (new): a board names its sensitive nodes and their aggressors, and the coupled length and closest approach are measured against declared limits |
