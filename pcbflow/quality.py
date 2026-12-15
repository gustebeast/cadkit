"""The standard quality pass for a ROUTED board. The rules live in cadkit/PCB_QUALITY.md.

    "C:/Program Files/KiCad/10.0/bin/python.exe" cadkit/pcbflow/quality.py elec/out/<board>

DRC proves the copper matches the netlist and clears itself. It cannot say whether the
board is any GOOD: whether a supply path necks down, whether an IC has a capacitor at its
pins, whether a pair is matched, whether a pinout was read off the right page. This is the
pass for those, and it is the SAME pass for every board in every project -- so a lesson
learned ordering one board is checked on all the boards after it.

Two kinds of rule, both listed in PCB_QUALITY.md:

  A<n>  AUTOMATED -- a function in this file. Reports ok / FAIL / WAIVED.
  M<n>  MANUAL    -- a check only a reader can do. Reports signed / OPEN. The designer
                     (a person or an LLM) does the check and records WHAT THEY LOOKED AT
                     in the board's notes; an unsigned item stays OPEN on every run.

What the board declares, in BOARD_NOTES["quality"] (all documented in
PCB_QUALITY.md): power_paths, decoupling, pinouts, net_volts, pin_volts, manual, waive,
power_nets, not_power, unmatched_ok, copper_oz, inner_oz, temp_rise_c, connectors,
connector_labels.

A16's own fail harness is pcbflow/test_quality_a16.py: it breaks a real board six ways
and insists on six different answers. A gate nobody has seen fail is a gate nobody has
tested. A17's is pcbflow/test_quality_a17.py.

Returns (and exits with) the number of FAILs; OPEN manual items are counted separately and
printed. Writes <stem>.quality.json with every result. A board is quality-clean at
`0 FAIL, 0 OPEN`.

ADDING A RULE: see "Adding a learning" in PCB_QUALITY.md. An automated rule is a function
here decorated with @rule("A<n>"); a manual rule is one line in the markdown. This file
refuses to run if the two disagree about which automated rules exist.
"""
from __future__ import annotations

import collections
import fnmatch
import heapq
import io
import json
import math
import os
import re
import sys

import pcbnew
import wx                                       # noqa: E402  (KiCad's python ships it)
wx.DisableAsserts()                             # NO MODAL DIALOGS IN A BUILD STEP -- see route.py

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from nettie import is_net_tie  # noqa: E402  (one answer for quality and elec/voltage_check.py)
DOC = os.path.join(os.path.dirname(HERE), "PCB_QUALITY.md")
MM = pcbnew.ToMM

GROUND = re.compile(r"^(GND|VSS|[A-Z0-9]+_GND|[AD]GND|GND[A-Z0-9_]*)$")
# A net that LOOKS like a supply rail by name. Override with quality.power_nets (an exact
# list) or remove false positives with quality.not_power.
POWER = re.compile(r"^(\+.+|\d+V\d*[A-Z0-9_]*|V(CC|DD|IN|BUS|BAT|SYS|MOT|PP)[A-Z0-9_]*|VM|"
                   r"[A-Z0-9]+_PWR|PWR_(?!GND)[A-Z0-9_]+)$")
# ...and a net NAMED as not connected is not a rail, whatever else its name says
NOT_CONNECTED = re.compile(r"(^|_)(NC|SPARE|NOT_CONNECTED)(_|$)", re.I)
# The two halves of a differential pair, by suffix.
PAIR = ((r"(.*)_DP$", r"\1_DM"), (r"(.*)_P$", r"\1_N"), (r"(.*)D\+$", r"\1D-"),
        (r"(.*)\+$", r"\1-"))

RULES = {}          # id -> function(ctx) -> [(subject, ok, text)]
# What to DO about a failing rule, printed once under its findings.
HINT = {
    "A1": "declare quality.power_paths; widen with net_widths / declared tracks / a pour",
    "A2": "move or add a bypass capacitor beside the pin. PCB_QUALITY.md A2, 'Deciding a "
          "failure', lists the only cases where a pin may be exempted instead",
    "A3": "add a `match` group, or quality.unmatched_ok with the bit-time arithmetic",
    "A5": "fix the label, or list a deliberate one in quality.single_pin_ok",
    "A6": "one 5.1 k 1% from EACH CC pin to ground on a device port",
    "A7": "one pull-up pair per bus: say where it is, and that it is the only one",
    "A8": "connect the pad as the datasheet says and put vias in it",
    "A10": "keep 1-10 uF directly on VBUS; bulk goes behind a load switch or soft-start",
    "A11": "write each value one way throughout the generator",
    "A12": "move the hole, widen the ring or the track, enlarge the text -- or, if the "
           "order really uses another fab or a costlier option, state its numbers in "
           "quality.fab with where they were read",
    "A15": "reroute the track that cuts the plane, or move the signal that crosses the cut; "
           "a stitching via beside the crossing only helps if the plane is whole on the "
           "other side. If the gap is deliberate, say in quality.return_slot_ok which "
           "signal crosses what and what carries its return instead",
    "A14": "cadkit/pcbflow/unwick.py moves what it can; past that, move the PART to open "
           "room beside it, or order the board with the vias filled and capped and say so "
           "in quality.via_in_land_ok -- tenting the via does not help, because the pad's "
           "own mask aperture is already open over it",
    "A23": "the router left this net open and close_last could only join it the long way: "
           "move what walls in the short way (usually a part beside the pin), or give the "
           "net room in the placement, then route again",
    "A9": "move the crystal and its load capacitors up against the oscillator pins",
    "A13": "if the board is wrong, fix the generator (look for an index left over from "
           "another loop); if the declaration is, correct quality.unconnected / "
           "quality.net_groups to what the design MEANS, never to what was built",
    "A16": "a pin rated under what its net reaches is a part change, not a waiver -- and "
           "an UNRATED pin is a reading nobody has done: put the number and the document "
           "it came from in quality.pin_volts. A clamped transient over a rating is judged "
           "on the clamp's own pulse -- PCB_QUALITY.md A16, 'Steady and transient'",
    "A18": "cadkit/pcbflow/silkfit.py moves every silk FIELD clear automatically, so a "
           "failure here is something it cannot move: a footprint OUTLINE or a board "
           "drawing over a pad. Put that footprint's prefix in the board's `strip_silk` "
           "note, which relocates its graphics to .Fab. There is no declaration for this "
           "rule and there should not be -- ink over a mask opening is not printed, so "
           "signing for it would be signing that the plot may lie",
    "A19": "look at the character DRAWN in the face (render the font file, not the "
           "board). If it is the character, add it to the face's `glyphs` and re-run the "
           "labeller; if it is an ornament, redraw it in the font file or reword the "
           "label (silk_labels). A missing record means the labeller has not run since "
           "the font was applied: run finish again",
    "A20": "re-run the labeller (finish --keep-route): kicad_silk no longer lays a block "
           "there. If the board was lettered by hand, turn the block so its lines step "
           "away from the pad row, or move it more than 3 mm off",
    "A17": "cadkit/kicad_silk.py prints all three (a word a way, else a pinout block and "
           "a way-1 mark): give it room -- `silk_short` words, a wider board edge, a part "
           "moved off the connector's own side. A pinout that can only go on the other "
           "face is DECLARED in quality.connector_labels with the reason; the way-1 mark "
           "is never waived",
    "A4": "read every pin against the maker's datasheet AND the footprint's pad numbering "
          "(top vs bottom view; a connector from its MATING face), then cite document and "
          "page in quality.pinouts -- by ref, value or footprint",
    "A21": "move the via out from under the part: re-home the signal to a pin on an open "
           "side, or take it out on the top layer. Declare the part's largest slug in "
           "notes['slug_max'] and layout fences the band for the router",
    "A31": "add the IC's datasheet supply pins to notes supply_pins (or supply_exempt, with why)",
    "A26": "declare the net in quality.power_paths (amps at the limit, cited), or in "
           "quality.power_exempt with a reason a rule actually checks",
    "A27": "seat the inductor / FET at the switch pins; a switch node stays on F.Cu, no via",
    "A28": "put the HF cap on the IC's layer against its supply and ground pins",
    "A29": "shorten the gate drive and keep it over unbroken ground",
    "A30": "route the sense pair side by side; seat each net tie on its shunt land",
    "A32": "size the chain from its lowest ceiling: the net after a series part carries what the "
           "net before it does (a 2-pin part has nowhere else to send it)",
    "A33": "move the neighbour off the test pad, or the pad out into open board: a probe tip "
           "wants PROBE_CLEAR_MM clear of every other part on the pad's face",
    "A34": "move the part apart: to the medium-density spacing always (JLC will not assemble "
           "high density); to JLC's recommended figure unless a datasheet places it at the pin, "
           "then waive that pair citing the IC's layout section",
    "A35": "declare notes['mounting']: what stops the board each way in x, y and z, and what keeps "
           "it there -- printed plastic first, a neighbouring part that has its own screws next, "
           "one screw through the board last; a second screw only with a reason (a position the "
           "plastic cannot hold to its tolerance)",
    "A36": "move the switching copper out of the band round the sensitive node (another layer "
           "with a plane between, or a ground track between them), or shorten the run beside it; "
           "raise max_len only with the coupled figure worked out in `why`",
    "A22": "put a ground way between them: order the connector power, ground, data (and "
           "its mirror on a wider housing), the same on every lead of the family",
}


# HARD findings: ones no board has a good reason to keep. A waiver written for one is
# IGNORED (and said so); the design or the declaration changes instead. Everything else is
# SOFT: the default is to fix, and PCB_QUALITY.md says, rule by rule, the only cases in
# which a waiver is honest. Matched against the finding's text; "" = every finding.
HARD = {
    "A14": ("can take the whole",),
    "A1": ("is not a pad on", "no copper joins", "declares no power_paths"),
    "A3": ("",),
    "A4": ("",),
    "A5": ("differ only in case",),
    "A6": ("are ONE net", "not 5.1 k", "resistors to ground on one CC"),
    "A10": ("cannot read the value",),
    "A11": ("",),
    # " ring", not "ring": the bare word matched "letteRING" in the outline-font ink
    # finding and made it hard -- unwaivable even on a board already ordered.
    "A12": (" ring", "hole", "track width", "pad gap"),
    "A13": ("",),
    "A17": ("nothing on its own side says which contact is way",
            "but gives no reason", "stale declaration"),
    "A18": ("will be clipped",),
    "A19": ("",),
    "A20": ("",),
    "A21": ("",),
    "A24": ("",),
    "A25": ("",),
    "A34": ("medium density",),
    "A35": ("declares no mounting", "is not located", "nothing keeps it", "no hole at",
            "does not say what", "is not one of"),
    "A36": ("gives no `why`", "matches no net", "names no aggressor", "is not a regular expression"),
    "A16": ("steady-state worst case", "can make NO CLAIM",
            "no worst-case voltage is declared", "NO voltage rating is declared",
            "states no `max`", "with no `src`", "gives no `why`"),
}


def is_hard(rid, text):
    return any(p in text for p in HARD.get(rid, ()))


def rule(rid):
    def deco(fn):
        RULES[rid] = fn
        return fn
    return deco


# ── the board, read once ─────────────────────────────────────────────────────────────
class Ctx:
    def __init__(self, stem):
        self.stem = stem
        self.name = os.path.basename(stem)
        self.board = pcbnew.LoadBoard(stem + ".kicad_pcb")
        try:
            with open(stem + ".board.json", encoding="utf-8") as fh:
                self.notes = json.load(fh)
        except OSError:
            self.notes = {}
        self.q = self.notes.get("quality", {}) or {}
        self.pads = {}                      # "U1.3" -> pad (first pad of that number)
        self.by_net = collections.defaultdict(list)     # net -> [(ref, num, pad)]
        self.fps = {}
        for fp in self.board.GetFootprints():
            ref = fp.GetReference()
            self.fps[ref] = fp
            for p in fp.Pads():
                key = "%s.%s" % (ref, p.GetNumber())
                self.pads.setdefault(key, p)
                if p.GetNetname():
                    self.by_net[p.GetNetname()].append((ref, p.GetNumber(), p))
        nets = set(self.by_net)
        self.grounds = {n for n in nets if GROUND.match(n)} | set(self.q.get("ground_nets", ()))
        if self.q.get("power_nets") is not None:
            self.power = set(self.q["power_nets"])
        else:
            self.power = {n for n in nets if POWER.match(n) and n not in self.grounds
                          and not NOT_CONNECTED.search(n)}
        # ⚠ A DECLARED POWER PATH IS A POWER NET, WHATEVER ITS NAME (brain_board, 2026-11-21):
        # VSTBY, U5's 5-20 V input, did not match POWER, so A2 never judged U5's VIN and C3, its
        # HF bypass, sat 20 mm away unseen. A switch node carries power but feeds no supply pin.
        self.power |= {p["net"] for p in self.q.get("power_paths", ()) or ()
                       if not p.get("switch_node") and p["net"] in nets} - self.grounds
        self.power -= set(self.q.get("not_power", ()))

    def waived(self, rid, subject):
        return (self.q.get("waive", {}) or {}).get("%s:%s" % (rid, subject))


def _xy(pad):
    p = pad.GetPosition()
    return MM(p.x), MM(p.y)


def _where(ctx, at):
    """A board position in words a reader can find: the nearest pad and how far."""
    best = None
    for fp in ctx.board.GetFootprints():
        for pad in fp.Pads():
            x, y = _xy(pad)
            d = math.hypot(x - at[0], y - at[1])
            if best is None or d < best[0]:
                best = (d, "%s.%s" % (fp.GetReference(), pad.GetNumber()))
    return "%.1f mm from %s" % best if best else "at (%.1f, %.1f)" % tuple(at[:2])


def _prefix(ref):
    """The reference's CLASS letters: "U14" -> "U", "TP3" -> "TP", and "Cs13" -> "C" (a
    lower-case tail is the project's own sub-naming, not a different kind of part)."""
    m = re.match(r"[A-Z]+", ref)
    return m.group(0) if m else ref.rstrip("0123456789")


# ── A1: supply paths carry their current, with no choke point ────────────────────────
# the width model lives in copper.py (no pcbnew): one copy for quality, the planner and the gate
from copper import INNER_FOIL_MM, OUTER_FOIL_MM, foil_mm, required_width_mm, via_barrel_mm  # noqa: E402,F401


def _layout():
    """pcbflow's layout module, for the geometry it already owns (imported late: it is
    heavy, and most rules never need it)."""
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    import layout
    return layout


class _Net:
    """One net's copper as a graph: nodes are (layer, x, y) points and pads; an edge
    carries the WIDTH of what joins its ends. A pour joins everything it touches on its
    layer with an effectively unlimited width."""

    POUR = 1e3
    VIA_OHM = 0.001          # a plated barrel through 1.6 mm: about a milliohm

    def __init__(self, ctx, net):
        b = ctx.board
        self.g = collections.defaultdict(list)
        self.r = collections.defaultdict(list)       # the same graph, edges in ohms
        self.q = ctx.q
        layers = [b.GetLayerName(l) for l in b.GetEnabledLayers().CuStack()]
        R = lambda v: (round(MM(v.x), 3), round(MM(v.y), 3))        # noqa: E731
        segs, vias_at = [], {}
        for t in b.GetTracks():
            if t.GetNetname() != net:
                continue
            if t.GetClass() == "PCB_VIA":
                p = R(t.GetPosition())
                vias_at[p] = t
                # a via's barrel as an equivalent track width: its circumference, derated
                # for plating (~25 um) against 35 um foil. Parallel vias are NOT summed.
                w = via_barrel_mm(MM(t.GetDrillValue()))
                for a, c in zip(layers, layers[1:]):
                    self._edge((a,) + p, (c,) + p, w, "via", "all", p, self.VIA_OHM)
            else:
                L = t.GetLayerName()
                a, c = (L,) + R(t.GetStart()), (L,) + R(t.GetEnd())
                w = MM(t.GetWidth())
                mid = ((a[1] + c[1]) / 2.0, (a[2] + c[2]) / 2.0)
                self._edge(a, c, w, "track", L, mid, self._ohm(a, c, w, L))
                segs.append((t, L, a, c, w))
        nodes = list(self.g)
        # ⚠ A JOINT IS COPPER TOUCHING COPPER, NOT A POINT ON A CENTRE LINE (connector_board
        # d10, 2026-11-15): a node joined a segment only if it lay within 0.02 mm of that
        # segment's copper, so two 2 mm tracks whose ends overlap by a millimetre -- one
        # joint to KiCad and to DRC (0 unconnected) -- were two pieces here, and A1 read a
        # 4 A trunk as seven islands: HARD "no copper joins" on all ten motor terminals.
        # A track's end is a round cap of its own width, so a node joins a segment when its
        # cap reaches the segment's copper: the accuracy is the widest track ending there.
        cap = collections.defaultdict(float)
        for t, L, a, c, w in segs:
            cap[a] = max(cap[a], w / 2.0)
            cap[c] = max(cap[c], w / 2.0)
        for t, L, a, c, w in segs:          # T-junctions: a node landing mid-segment
            for n in nodes:
                if n[0] == L and n != a and n != c and t.HitTest(
                        pcbnew.VECTOR2I(pcbnew.FromMM(n[1]), pcbnew.FromMM(n[2])),
                        pcbnew.FromMM(max(0.02, cap.get(n, 0.0) - 0.001))):
                    self._edge(n, a, w, "track", L, (n[1], n[2]), self._ohm(n, a, w, L))
                    self._edge(n, c, w, "track", L, (n[1], n[2]), self._ohm(n, c, w, L))
        nodes = list(self.g)
        self.pad_keys = {}
        # (node, layer) -> via positions inside it: a pad's land or a pour (see PARALLEL VIAS)
        in_pour = collections.defaultdict(set)
        for ref, num, p in ctx.by_net.get(net, ()):
            k = ("PAD", "%s.%s" % (ref, num))
            self.pad_keys[k[1]] = k
            bb = p.GetBoundingBox()
            x, y = _xy(p)
            for L in layers:
                if p.IsOnLayer(b.GetLayerID(L)):
                    self._edge(k, (L, round(x, 3), round(y, 3)), self.POUR, "pad", L, (x, y))
            for n in nodes:
                if n[0] != "PAD" and p.IsOnLayer(b.GetLayerID(n[0])) and bb.Contains(
                        pcbnew.VECTOR2I(pcbnew.FromMM(n[1]), pcbnew.FromMM(n[2]))):
                    self._edge(k, n, self.POUR, "pad", n[0], (n[1], n[2]))
                    if (n[1], n[2]) in vias_at:
                        in_pour[(k, n[0])].add((n[1], n[2]))
        self.pours = []
        for z in b.Zones():
            if z.GetNetname() != net or z.GetIsRuleArea():
                continue
            for lid in z.GetLayerSet().CuStack():
                L = b.GetLayerName(lid)
                try:
                    poly = z.GetFilledPolysList(lid)
                except Exception:
                    continue
                zk = ("POUR", L, len(self.pours))
                self.pours.append(zk)
                for n in list(self.g):
                    if n[0] != L:
                        continue
                    if poly.Contains(pcbnew.VECTOR2I(
                            pcbnew.FromMM(n[1]), pcbnew.FromMM(n[2]))):
                        self._edge(zk, n, self.POUR, "pour", L, (n[1], n[2]))
                        if (n[1], n[2]) in vias_at:
                            in_pour[(zk, L)].add((n[1], n[2]))
                    elif (n[1], n[2]) in vias_at:
                        # a via whose CENTRE a neighbour's antipad has voided can still
                        # have its ring in the pour: joined, by the arc that touches
                        v = vias_at[(n[1], n[2])]
                        f = _layout().via_plane_contact(v, poly)
                        if f > 0:
                            ring = math.pi * (MM(v.GetDrillValue()) + MM(v.GetWidth(pcbnew.F_Cu))) / 2.0
                            self._edge(zk, n, f * ring, "pour contact", L, (n[1], n[2]))
                # ⚠ AND THE PADS, BY SHAPE RATHER THAN BY THEIR CENTRE POINT.
                # The loop above reaches a pad only through the position node
                # at its CENTRE, and a pour that connects a pad perfectly well
                # often does not contain that one point: the fill abuts the pad
                # from one side, or wraps three of its four edges, or the pad is
                # a through-hole whose middle is the drill. Measured on
                # watering-backpack's main board, where the three high-current
                # nets are regional pours: of the 26 pads on them, 8 collided
                # with their own pour while failing the centre test -- J2.1,
                # J2.2 and J3.2 (the screw terminals the pack and both pumps
                # land on), the D3 cathode tab, and every DPAK drain lead.
                #
                # What that cost was not a warning. A1 grades the WIDEST
                # bottleneck path it can find, so dropping the pour edge did not
                # make the check fail honestly -- it made it fall through to the
                # 1.2 mm track beside the pour and report that as the board's
                # narrowest point, "CHOKE POINT", on a net whose copper is 13 mm
                # wide. Three of the five were worse still: with no pour edge
                # and no track, A1 reported the HARD "no copper joins", which
                # reads as an open circuit on a net that is solidly poured.
                #
                # A pad is connected to a pour when their copper touches, which
                # is what Collide asks. Collide is the same predicate DRC uses
                # for clearance, so this agrees with the board's own rules
                # rather than approximating them.
                lsid = b.GetLayerID(L)
                for ref, num, pad in ctx.by_net.get(net, ()):
                    k = self.pad_keys.get("%s.%s" % (ref, num))
                    if k is None or not pad.IsOnLayer(lsid):
                        continue
                    try:
                        touches = poly.Collide(pad.GetEffectiveShape(lsid), 0)
                    except Exception:
                        # No shape for this pad on this layer: fall back to the
                        # centre test rather than claiming a connection.
                        x, y = _xy(pad)
                        touches = poly.Contains(pcbnew.VECTOR2I(
                            pcbnew.FromMM(x), pcbnew.FromMM(y)))
                    if touches:
                        self._edge(zk, k, self.POUR, "pour", L, _xy(pad))
        # ⚠ PARALLEL VIAS BETWEEN TWO POURS CARRY TOGETHER. Each via above is its own edge,
        # and A1 grades the widest SINGLE path -- so a pour-to-pour transition read as one
        # barrel (0.67 mm equivalent for a 0.3 mm drill) however many vias the board put
        # there, and every 2.5 A path that changed layer failed (output_power, 2026-11-13:
        # VIN_BUS / VIN_BRAIN pours on In2 fed from F.Cu). Where two or more of a net's
        # through vias stand inside the same two pieces of copper on different layers -- two
        # pours, or a pad's land and a pour (a via array in a power pad) -- the two are joined
        # directly by one edge of their summed barrels. A single via is unchanged, and so is a
        # via reaching a pour only by its ring ("pour contact").
        keys = sorted(in_pour, key=repr)
        for i, (na, la) in enumerate(keys):
            for nb, lb in keys[i + 1:]:
                if la == lb or na == nb:
                    continue
                common = sorted(p for p in in_pour[(na, la)] & in_pour[(nb, lb)]
                                if vias_at[p].IsOnLayer(b.GetLayerID(la))
                                and vias_at[p].IsOnLayer(b.GetLayerID(lb)))
                if len(common) >= 2:
                    w = sum(via_barrel_mm(MM(vias_at[p].GetDrillValue())) for p in common)
                    self._edge(na, nb, w, "via", "all", common[0], self.VIA_OHM / len(common))
        # ⚠ ...AND SO DO PARALLEL VIAS BETWEEN TWO TRACKS (power_vias.py, 2026-11-15). A wide
        # net's layer change laid as a via array -- each via standing in the SAME track copper
        # on both layers -- graded as one barrel, because each via is its own edge and A1
        # takes the widest single path. Vias are one group when, on every layer both reach,
        # their centres lie in a common track's copper; each group of two or more gets one
        # edge of its summed barrels between its first via's nodes, layer to adjacent layer.
        def pt_seg(px, py, ax, ay, bx, by):
            dx, dy = bx - ax, by - ay
            L2 = dx * dx + dy * dy
            u = 0.0 if L2 == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / L2))
            return math.hypot(px - (ax + u * dx), py - (ay + u * dy))
        # a piece on a layer is a track's copper, or a pour or a pad land the via stands in
        # (in_pour): a via from a B.Cu track up into an F.Cu pour groups with its neighbours
        # exactly as one between two tracks (connector_board d14, the +24V spine)
        held = collections.defaultdict(dict)
        for (key, L), ps_ in in_pour.items():
            for p in ps_:
                held[p].setdefault(L, set()).add(key)
        tv = {}
        for p, v in vias_at.items():
            on = {L: set(s) for L, s in held.get(p, {}).items()}
            for t, L, a, c, w in segs:
                if pt_seg(p[0], p[1], a[1], a[2], c[1], c[2]) <= w / 2.0 + 1e-6:
                    on.setdefault(L, set()).add(id(t))
            if len(on) >= 2:
                tv[p] = on
        ps = sorted(tv)
        root = {p: p for p in ps}

        def find(p):
            while root[p] != p:
                root[p] = root[root[p]]
                p = root[p]
            return p
        for i, p in enumerate(ps):
            for q_ in ps[i + 1:]:
                shared = set(tv[p]) & set(tv[q_])
                if len(shared) >= 2 and all(tv[p][L] & tv[q_][L] for L in shared):
                    root[find(p)] = find(q_)
        groups = collections.defaultdict(list)
        for p in ps:
            groups[find(p)].append(p)
        for grp in groups.values():
            if len(grp) < 2:
                continue
            grp.sort()
            w = sum(via_barrel_mm(MM(vias_at[p].GetDrillValue())) for p in grp)
            p0 = grp[0]
            for a, c in zip(layers, layers[1:]):
                if (a,) + p0 in self.g and (c,) + p0 in self.g:
                    self._edge((a,) + p0, (c,) + p0, w, "vias", "all", p0, self.VIA_OHM / len(grp))

    def _edge(self, a, c, w, kind, layer, at, ohm=0.0):
        self.g[a].append((c, w, kind, layer, at))
        self.g[c].append((a, w, kind, layer, at))
        self.r[a].append((c, ohm))
        self.r[c].append((a, ohm))

    def _ohm(self, a, c, w, layer):
        """Resistance of a track from node a to node c: copper at 20 C, the layer's foil."""
        length = math.hypot(a[1] - c[1], a[2] - c[2])
        return 1.72e-5 * length / (max(w, 1e-3) * foil_mm(layer, self.q))   # ohm; mm throughout

    def resistance(self, src, dst):
        """Ohms along the LEAST-RESISTANCE copper path from pad `src` to pad `dst` (pours
        and pads count as zero, so this is a floor on the track part), or None."""
        s, d = self.pad_keys.get(src), self.pad_keys.get(dst)
        if s is None or d is None:
            return None
        best, pq, n = {s: 0.0}, [(0.0, 0, s)], 0
        while pq:
            r, _i, u = heapq.heappop(pq)
            if r > best[u]:
                continue
            if u == d:
                return r
            for v, ohm in self.r[u]:
                if r + ohm < best.get(v, float("inf")):
                    best[v] = r + ohm
                    n += 1
                    heapq.heappush(pq, (r + ohm, n, v))
        return None

    def shared_drop(self, src, dsts, amps):
        """Volts lost from pad `src` to each pad in `dsts` when `amps` IN TOTAL is drawn by
        them in equal shares: the copper solved as one resistor network, so a trunk
        carries what is downstream of it and parallel paths share. {dst: volts}, or None
        without numpy or when a pad is not on the net."""
        try:
            import numpy as np
        except Exception:
            return None
        keys = [self.pad_keys.get(d) for d in dsts]
        s = self.pad_keys.get(src)
        if s is None or any(k is None for k in keys):
            return None
        # only the island the source is on: a cut rail is reported by widest(), not here
        seen, st = {s}, [s]
        while st:
            u = st.pop()
            for v, _ohm in self.r[u]:
                if v not in seen:
                    seen.add(v)
                    st.append(v)
        if any(k not in seen for k in keys):
            return None
        nodes = list(seen)
        ix = {n: i for i, n in enumerate(nodes)}
        A = np.zeros((len(nodes), len(nodes)))
        rhs = np.zeros(len(nodes))
        for a in nodes:
            for c, ohm in self.r[a]:
                g = 1.0 / max(ohm, 1e-5)       # pads and pours: a 10 micro-ohm link
                A[ix[a], ix[a]] += g
                A[ix[a], ix[c]] -= g
        for k in keys:
            rhs[ix[k]] -= amps / len(keys)
        A[ix[s], :] = 0.0
        A[ix[s], ix[s]] = 1.0
        rhs[ix[s]] = 0.0
        v = np.linalg.solve(A, rhs)
        return {d: float(-v[ix[k]]) for d, k in zip(dsts, keys)}

    def widest(self, src, dst):
        """The path from pad `src` to pad `dst` whose NARROWEST edge is widest:
        (bottleneck width, kind, layer, (x, y)) or None. A1 uses it for connectivity only;
        the width verdict is the power gate's (power_gate.py)."""
        s, d = self.pad_keys.get(src), self.pad_keys.get(dst)
        if s is None or d is None:
            return None
        best = {s: (float("inf"), None)}
        pq = [(-float("inf"), 0, s)]
        n = 0
        while pq:
            negw, _i, u = heapq.heappop(pq)
            if -negw < best[u][0]:
                continue
            if u == d:
                break
            for v, w, kind, layer, at in self.g[u]:
                cand = min(-negw, w)
                if cand > best.get(v, (-1.0, None))[0]:
                    info = (w, kind, layer, at) if w <= -negw else best[u][1]
                    best[v] = (cand, info)
                    n += 1
                    heapq.heappush(pq, (-cand, n, v))
        if d not in best:
            return None
        w, info = best[d]
        return (w,) + ((info[1], info[2], info[3]) if info else ("pour", "-", (0.0, 0.0)))


def _rail_volts(net):
    """The voltage a rail's NAME states: "+24V" 24, "+3V3A" 3.3, "+5V_PI" 5, "VBUS" 5."""
    m = re.match(r"^\+?(\d+)V(\d*)", net)
    if m:
        return float("%s.%s" % (m.group(1), m.group(2) or "0"))
    return 5.0 if net.upper().startswith("VBUS") else None


def _gate_row(gate, net, frm, dst):
    """The power gate's verdict for the A1 row net frm>dst, else None. power_specs makes one
    path per net and PART pair (every pad of each part on the net is that end), so the row is
    matched by net and the two parts."""
    fr, dr = frm.split(".")[0], dst.split(".")[0]
    for row in (gate or {}).get("paths", ()):
        if (row["net"] == net and fr in {x.split(".")[0] for x in row.get("frm") or ()}
                and dr in {x.split(".")[0] for x in row.get("to") or ()}):
            return row
    return None


@rule("A1")
def power_paths(ctx):
    out = []
    paths = ctx.q.get("power_paths", []) or []
    import power_gate
    gate = power_gate.verdicts(ctx.stem) if paths else None
    declared = {p["net"] for p in paths}
    for net in sorted(ctx.power - declared):
        loads = len(ctx.by_net.get(net, ()))
        out.append((net, False,
                    "%s looks like a supply (%d pads) and declares no power_paths entry: say "
                    "where it enters, where it goes and how many amps, or list it in "
                    "quality.not_power" % (net, loads)))
    graphs = {}
    for p in paths:
        net, amps = p["net"], float(p["amps"])
        if net not in graphs:
            graphs[net] = _Net(ctx, net)
        g = graphs[net]
        dsts = p["to"] if isinstance(p["to"], (list, tuple)) else [p["to"]]
        # "split": the amps are what the listed pads draw TOGETHER (one IC's supply pins),
        # so the drop is solved on the network rather than charged in full to each path
        shared = (g.shared_drop(p["from"], list(dsts), amps)
                  if p.get("split") and all(e in g.pad_keys for e in dsts) else None)
        for dst in dsts:
            subject = "%s %s>%s" % (net, p["from"], dst)
            for end in (p["from"], dst):
                if end not in g.pad_keys:
                    out.append((subject, False, "%s is not a pad on %s" % (end, net)))
                    break
            else:
                r = g.widest(p["from"], dst)
                # ⚠ CONNECTIVITY IS THE GATE'S TOO, WHERE THE GATE FOUND COPPER (bronner 2026-11-29,
                # brain_board kept v2). _Net is a graph of track ends, via centres and pad
                # centres; it reported the HARD "no copper joins" on 13 paths of a board with
                # 0 unconnected in KiCad's DRC and a gate PASS on every one of them (+3V3D
                # U21.2 > U1.49: gate 0.52 mm). The gate rasterises the copper as fabbed and
                # joins layers through the plated holes; copper of two nets never touches, so a
                # join in that raster IS the net. A path the gate measured wider than zero is
                # joined; what A1 loses there is its own DC drop, and the row says so.
                gr0 = _gate_row(gate, net, p["from"], dst)
                graph_miss = (r is None and gr0 is not None and gr0["verdict"] in ("PASS", "WARN", "FAIL")
                              and float(gr0.get("width") or 0.0) > 0.0)
                if r is None and not graph_miss:
                    out.append((subject, False, "no copper joins %s to %s on %s"
                                % (p["from"], dst, net)))
                    continue
                # ⚠ THE WIDTH IS THE POWER GATE'S, NOT A1's OWN (lead, 2026-11-26; power_gate.py
                # says why). A1 measured one layer's pour by axis-aligned cuts and graded pin
                # entries by its own rule; the gate rasterises the fabbed copper on every layer,
                # joins the layers through the plated holes and reads declared necks. Two judges
                # of one quantity disagreed (brain_board fold10 +24V: A1 0.08 mm, gate 0.95 PASS),
                # so there is one.
                gr = _gate_row(gate, net, p["from"], dst)
                if gate is None:
                    width_ok, width_txt = None, ("its width is NOT judged: the power gate did not "
                                                 "run on this board (power_gate.py)")
                elif gr is None:
                    width_ok, width_txt = False, ("the power gate has no verdict for this path "
                                                  "(power_specs did not build it)")
                elif gr["verdict"] in ("PASS", "WARN"):
                    width_ok = True
                    width_txt = "power gate %s: narrowest %.2f mm outer-equivalent (wants %.2f)" % (
                        gr["verdict"], gr["width"], gr["need"])
                    if gr["verdict"] == "WARN":
                        width_txt += (", a %.2f mm neck %s" % (
                            gr["neck"] or 0.0,
                            "within its declaration (%s)" % gr["declared"] if gr.get("declared")
                            else "no longer than %.1f x its width" % float(gate.get("neck_ratio", 2.0))))
                else:
                    width_ok = False
                    width_txt = "power gate %s: narrowest %.2f mm outer-equivalent, %.2f mm needed%s%s -- CHOKE POINT" % (
                        gr["verdict"], gr["width"], gr["need"],
                        "; a %.2f mm neck" % gr["neck"] if gr.get("neck") else "",
                        "; DECLARED NECK BROKEN (%s)" % gr["declared_broken"] if gr.get("declared_broken") else "")
                    if gr.get("where"):
                        width_txt += "; " + gr["where"]
                # ...and the DROP: a path can be wide enough not to heat and still be long
                # and thin enough to starve the load
                ohm = 0.0 if graph_miss else (g.resistance(p["from"], dst) or 0.0)
                drop_mv = 0.0 if graph_miss else (shared[dst] if shared else ohm * amps) * 1000.0
                if graph_miss:
                    width_txt += "; joined by the gate's raster, not by A1's graph -- DC drop NOT computed"
                limit_mv = p.get("max_drop_mv", ctx.q.get("max_drop_mv"))
                if limit_mv is None:
                    volts = _rail_volts(net)
                    pct = float(ctx.q.get("max_drop_pct", 2.0))
                    limit_mv = volts * 10.0 * pct if volts else 50.0
                limit_mv = float(limit_mv)
                if drop_mv > limit_mv:
                    out.append((subject + " drop", False,
                                "%s %s -> %s, %.2f A%s: %.0f mOhm of track drops %.0f mV "
                                "(limit %.0f mV) -- widen it, shorten it, or pour it"
                                % (net, p["from"], dst, amps,
                                   " shared by %d pads" % len(dsts) if shared else "",
                                   ohm * 1000.0, drop_mv, limit_mv)))
                out.append((subject, width_ok,
                            "%s %s -> %s, %.2f A: %s (track %.0f mOhm, %.0f mV)"
                            % (net, p["from"], dst, amps, width_txt, ohm * 1000.0, drop_mv)))
    return out


# ── A2: every supply pin has a capacitor beside it ───────────────────────────────────
@rule("A2")
def decoupling(ctx):
    cfg = ctx.q.get("decoupling", {}) or {}
    ic_mm = float(cfg.get("ic_mm", 5.0))
    conn_mm = float(cfg.get("connector_mm", 25.0))
    exempt = cfg.get("exempt", {}) or {}
    # notes["supply_pins"] (place_intent.auto_decaps): an IC listed there is judged at its
    # datasheet supply pins only -- a mute or enable strap tied to the rail is not one
    sp = {u: {str(n) for n in v} for u, v in (ctx.notes.get("supply_pins") or {}).items()}
    caps = collections.defaultdict(list)            # net -> [(x, y, ref)]
    for ref, fp in ctx.fps.items():
        if _prefix(ref) != "C":
            continue
        pads = list(fp.Pads())
        nets = {p.GetNetname() for p in pads}
        if not (nets & ctx.grounds):
            continue                                # not a cap to ground: not a bypass
        for p in pads:
            if p.GetNetname() in ctx.power:
                caps[p.GetNetname()].append(_xy(p) + (ref,))
    out = []
    for net in sorted(ctx.power):
        rows = {}                    # subject -> (limit, best distance, cap ref)
        active = any(_prefix(r) in ("U", "Q", "D", "L", "K", "F", "FB", "R")
                     for r, _n, _p in ctx.by_net[net])
        for ref, num, pad in ctx.by_net[net]:
            kind = _prefix(ref)
            if kind not in ("U", "J", "P"):
                continue
            if kind == "U" and ref in sp and str(num) not in sp[ref]:
                rows.setdefault("%s.%s" % (ref, num), "strap")
                continue
            # an IC is judged PIN BY PIN; a connector once per net, by its nearest pin
            subject = "%s.%s" % (ref, num) if kind == "U" else ref
            x, y = _xy(pad)
            near = min([(math.hypot(cx - x, cy - y), cref) for cx, cy, cref in caps[net]],
                       default=(None, None))
            old = rows.get(subject)
            if old is None or (near[0] is not None and (old[1] is None or near[0] < old[1])):
                rows[subject] = (ic_mm if kind == "U" else conn_mm, near[0], near[1])
        for subject in sorted(rows):
            if rows[subject] == "strap":
                out.append((subject, None, "%s on %s is not a supply pin (notes supply_pins): "
                            "a strap to the rail needs no capacitor" % (subject, net)))
                continue
            limit, dist, cref = rows[subject]
            why = exempt.get(subject) or exempt.get(subject.split(".")[0])
            if why:
                out.append((subject, None, "exempt: %s" % why))
            elif not active and (dist is None or dist > limit):
                # a rail that only passes between connectors has no load here to step
                out.append((subject, None,
                            "%s passes through this board with no load on it: no "
                            "capacitor required at %s" % (net, subject)))
            elif dist is not None and dist <= limit:
                out.append((subject, True, "%s: %s at %.1f mm" % (net, cref, dist)))
            else:
                out.append((subject, False,
                            "%s on %s has no capacitor to ground within %.1f mm (%s)"
                            % (subject, net, limit,
                               "nearest %s at %.1f mm" % (cref, dist) if dist is not None
                               else "the net has none at all")))
    return out


# ── A3: pairs are declared, matched, and stay a pair ─────────────────────────────────
@rule("A3")
def matched_lengths(ctx):
    out = []
    groups = ctx.notes.get("match", []) or []
    grouped = {n for g in groups for n in g["nets"]}
    ok_unmatched = ctx.q.get("unmatched_ok", {}) or {}
    nets = set(ctx.by_net)
    seen = set()
    for n in sorted(nets):
        for pat, rep in PAIR:
            m = re.match(pat, n)
            if not m:
                continue
            other = re.sub(pat, rep, n)
            if other in nets and (n, other) not in seen:
                seen.add((n, other))
                if n in grouped and other in grouped:
                    continue
                why = ok_unmatched.get(n) or ok_unmatched.get(other)
                out.append(("%s/%s" % (n, other), None if why else False,
                            ("not matched, declared: %s" % why) if why else
                            "%s and %s look like a differential pair and are in no `match` "
                            "group: declare one (max_skew_mm, same_layer, max_vias, why) or "
                            "say why not in quality.unmatched_ok" % (n, other)))
    if groups:
        sys.path.insert(0, HERE)
        import verify                                    # noqa: E402
        buf, old = io.StringIO(), sys.stdout
        sys.stdout = buf
        try:
            verify.check(ctx.stem)
        finally:
            sys.stdout = old
        for line in buf.getvalue().splitlines():
            s = line.strip()
            if s.startswith("ok  ") or s.startswith("FAIL"):
                parts = s.split()
                out.append((parts[1], s.startswith("ok"), s[4:].strip()))
    return out


# ── A4: pinouts -- pads exist, and every multi-pin part cites where its pinout came from ─
def _netlist_pins(stem):
    """{ref: (value, footprint, {pin numbers})} from the netlist beside the board."""
    try:
        t = open(stem + ".net", encoding="utf-8").read()
    except OSError:
        return {}
    comps = {}
    for m in re.finditer(r'\(comp\s*\(ref "([^"]+)"\)\s*\(value "([^"]*)"\).*?'
                         r'\(footprint "([^"]+)"\)', t, re.S):
        comps[m.group(1)] = [m.group(2), m.group(3), set()]
    for blk in re.finditer(r'\(net\s+\(code \d+\).*?(?=\(net\s+\(code|\Z)', t, re.S):
        for ref, pin in re.findall(r'\(ref "([^"]+)"\)\s*\(pin "([^"]+)"\)', blk.group(0)):
            if ref in comps:
                comps[ref][2].add(pin)
    return comps


@rule("A4")
def pinouts(ctx):
    out = []
    cited = ctx.q.get("pinouts", {}) or {}
    comps = _netlist_pins(ctx.stem)
    seen_kinds = set()
    for ref in sorted(ctx.fps):
        fp = ctx.fps[ref]
        pads = {p.GetNumber() for p in fp.Pads() if p.GetNumber()}
        value, fpid, pins = comps.get(ref, ("", fp.GetFPIDAsString(), set()))
        missing = sorted(pins - pads)
        if missing:
            out.append((ref, False, "%s: the netlist connects pin(s) %s that footprint %s "
                                    "does not have -- those pins are wired to nothing"
                        % (ref, ", ".join(missing), fpid.split(":")[-1])))
        if len(pads) < 3:
            continue                    # a two-pad part cannot be mirrored (polarity: M-list)
        name = fpid.split(":")[-1]
        cite = cited.get(ref) or cited.get(value) or cited.get(name)
        kind = (value, name)
        if cite:
            if kind not in seen_kinds and CITE_PAGE and not _CITE_LOC.search(cite):
                out.append((value or ref, False,
                            "%s: its pinout citation names no page, table, figure or section "
                            "-- a document number alone is how a pin list typed from memory "
                            "passes; cite where the pin table was read: %s" % (value or ref, cite)))
            elif kind not in seen_kinds:
                out.append((value or ref, True, "pinout checked against: %s" % cite))
        elif kind not in seen_kinds:
            out.append((value or ref, False,
                        "%s (%s, %d pads, e.g. %s): no pinout citation"
                        % (value or ref, name, len(pads), ref)))
        seen_kinds.add(kind)
    out += _pin_roles(ctx)
    return out


# A4 (pinout citation): the pin table's place in the sheet -- "p.4", "pp.17-24", "Table 6-1",
# "Fig 4-2", "s7.1", "section 6". PCBFLOW_CITE_PAGE=1 makes a citation without one a FAIL
# (lead, 2026-11-18: "TI doc, no page" is how brain_board's TPS22965 pin 8 passed as GND).
CITE_PAGE = os.environ.get("PCBFLOW_CITE_PAGE", "1") == "1"
_CITE_LOC = re.compile(r"\b(pp?\.\s*\d|pages?\s+\d|table\s*\d|fig(ure|\.)?\s*\d|"
                       r"s\d+(\.\d+)*\b|sections?\s*\d|sheets?\s*\d)|§\s*\d", re.I)
# a pin whose name says it carries power or an output -- never on a ground net
_SUPPLY_PIN = re.compile(r"^(V(IN|OUT|CC|DD|BUS|BAT|S|M|REG|BIAS|IO)\w*|P?VIN\w*|AVDD|DVDD|"
                         r"SW\d*|LX\d*|BOOT\d*|BST|\+V\w*|V\+|V5V?|V18|EXTVCC)$", re.I)


def _pin_roles(ctx):
    """A4: quality.pin_roles {"U221.8": {"n": "VOUT"} | {"n": "PAD", "gnd": true}} -- each IC
    pin's name and ground role as the maker's sheet gives them (a project emits it from its
    ratings table). A ground pin off every ground net, or a supply / output pin ON one, is a
    FAIL: brain_board's TPS22965 pad 8 (VOUT) sat on GND until 2026-11-18. It sees only a
    pin list that disagrees with the netlist; one typed wrong into both is A4's citation."""
    roles = ctx.q.get("pin_roles") or {}
    if not roles:
        return []
    where = {}
    for net, pads in ctx.by_net.items():
        for r, n, _p in pads:
            where[(r, str(n))] = net
    out, bad, seen = [], 0, 0
    for key in sorted(roles, key=_nat):
        ref, _, pin = key.partition(".")
        spec = roles[key] if isinstance(roles[key], dict) else {"n": str(roles[key])}
        net = where.get((ref, pin))
        if net is None:
            continue                    # unconnected or not on this board: A2 / A4's own
        seen += 1
        name, gnd = str(spec.get("n", "")), bool(spec.get("gnd"))
        if gnd and net not in ctx.grounds:
            bad += 1
            out.append((key, False, "%s (%s) is a ground pin by its sheet and sits on %s, "
                                    "not a ground net" % (key, name or "GND", net)))
        elif not gnd and _SUPPLY_PIN.match(name) and net in ctx.grounds:
            bad += 1
            out.append((key, False, "%s is %s by its sheet and sits on ground net %s -- a "
                                    "supply or output pin on ground is a short the moment "
                                    "it drives" % (key, name, net)))
    if not bad:
        out.append((ctx.name + " pin roles", True, "%d pin(s) graded against their sheets' "
                    "names: every ground pin on ground, no supply or output pin on it" % seen))
    return out


# ── the manual list, read from the markdown ──────────────────────────────────────────
# ── shared: a resistor's ohms from its value text ────────────────────────────────────
def _ohms(value):
    """"4.7k" / "4k7" / "5K1" / "600R" / "120" / "1M" -> ohms, or None."""
    raw = (value or "").strip().replace("Ω", "").replace("ohm", "")
    v = raw.replace(" ", "")
    # ⚠ THE VALUE TOKEN ONLY (bronner 2026-11-29): "2k67 1%" lost its space, failed the
    # anchored 4k7 form on the "1%", and read as 2k -- so 2k67 and 2k74 were "the same value
    # written two ways" (A11, brain_board R305 / R43). The first token is the value unless
    # it is a bare number with its unit after a space ("4.7 k").
    tok = re.split(r"[\s/]", raw, 1)[0] if raw else ""
    if tok and not (re.fullmatch(r"\d+(?:\.\d+)?", tok) and re.match(r"[RrkKM]", v[len(tok):] or "")):
        v = tok
    m = re.match(r"^(\d+)([RrkKmM])(\d+)$", v)                 # 4k7, 5K1, 0R5
    if m:
        num, unit = float("%s.%s" % (m.group(1), m.group(3))), m.group(2)
    else:
        m = re.match(r"^(\d+(?:\.\d+)?)([RrkKM]?)", v)
        if not m:
            return None
        num, unit = float(m.group(1)), m.group(2)
    return num * {"k": 1e3, "K": 1e3, "M": 1e6}.get(unit, 1.0)


def _resistors_to(ctx, net, targets):
    """[(ref, ohms or None)] for resistors with one pad on `net` and the other on a net in
    `targets`."""
    out = []
    for ref, _num, _pad in ctx.by_net.get(net, ()):
        if _prefix(ref) != "R":
            continue
        others = {p.GetNetname() for p in ctx.fps[ref].Pads()} - {net}
        if others & targets:
            out.append((ref, _ohms(ctx.fps[ref].GetValue())))
    return out


# ── A5: the netlist says what the designer meant ─────────────────────────────────────
AUTO_NET = re.compile(r"^(N\$|Net-\(|unconnected-|\$)")


@rule("A5")
def net_sanity(ctx):
    out = []
    ok_single = set(ctx.q.get("single_pin_ok", ()))
    for net in sorted(ctx.by_net):
        pads = ctx.by_net[net]
        if (len(pads) == 1 and not AUTO_NET.match(net) and not NOT_CONNECTED.search(net)
                and net not in ok_single):
            out.append((net, False,
                        "net %s reaches only %s.%s: a label that connects to nothing (a "
                        "typo, or a pin that was meant to go somewhere)"
                        % (net, pads[0][0], pads[0][1])))
        else:
            out.append((net, True, "%s: %d pads" % (net, len(pads))))
    folded = collections.defaultdict(set)
    for net in ctx.by_net:
        if not AUTO_NET.match(net):
            folded[re.sub(r"[^A-Z0-9+]", "", net.upper())].add(net)
    for key in sorted(folded):
        if len(folded[key]) > 1:
            names = sorted(folded[key])
            out.append(("/".join(names), False,
                        "nets %s differ only in case or punctuation: one net typed two "
                        "ways is two nets" % " and ".join(names)))
    return out


# ── A6: USB-C configuration channel ──────────────────────────────────────────────────
@rule("A6")
def usb_c_cc(ctx):
    out = []
    for ref in sorted(ctx.fps):
        pads = {p.GetNumber(): p for p in ctx.fps[ref].Pads()}
        if "A5" not in pads or "B5" not in pads:
            continue                                    # not a USB-C receptacle
        cc = [pads["A5"].GetNetname(), pads["B5"].GetNetname()]
        if cc[0] and cc[0] == cc[1]:
            out.append((ref, False,
                        "%s: CC1 and CC2 are ONE net (%s). An e-marked cable then puts its "
                        "Ra in parallel with the shared resistor and the source supplies "
                        "nothing: each CC pin needs its own resistor" % (ref, cc[0])))
            continue
        for pin, net in zip(("A5", "B5"), cc):
            subject = "%s.%s" % (ref, pin)
            if not net:
                out.append((subject, False, "%s (CC) is not connected: a USB-C source "
                                            "will not turn VBUS on" % subject))
                continue
            down = _resistors_to(ctx, net, ctx.grounds)
            up = _resistors_to(ctx, net, ctx.power)
            ics = [r for r, _n, _p in ctx.by_net[net] if _prefix(r) == "U"]
            if down:
                bad = [(r, o) for r, o in down if o is None or abs(o - 5100.0) > 5100 * 0.011]
                if bad:
                    out.append((subject, False, "%s: Rd %s is %s, not 5.1 k 1%%"
                                % (subject, bad[0][0], ctx.fps[bad[0][0]].GetValue())))
                elif len(down) > 1:
                    out.append((subject, False, "%s: %d resistors to ground on one CC pin"
                                % (subject, len(down))))
                else:
                    out.append((subject, True, "%s: 5.1 k to ground (%s)"
                                % (subject, down[0][0])))
            elif up or ics:
                out.append((subject, True, "%s: %s" % (subject, "pulled up (a source port)"
                                                       if up else "on %s" % ics[0])))
            else:
                out.append((subject, False, "%s (CC, net %s) has no resistor to ground, no "
                                            "pull-up and no controller" % (subject, net)))
    return out


# ── A7: I2C pull-ups ─────────────────────────────────────────────────────────────────
I2C = re.compile(r"(^|_)(SDA|SCL)\d*($|_)")


@rule("A7")
def i2c_pullups(ctx):
    out = []
    lo = float(ctx.q.get("i2c_min_ohm", 1000.0))
    for net in sorted(n for n in ctx.by_net if I2C.search(n.upper())):
        ups = _resistors_to(ctx, net, ctx.power)
        if not ups:
            out.append((net, False,
                        "%s has no pull-up on this board. If it is on the other end of the "
                        "bus, waive this saying WHERE -- one pair per bus, not zero"
                        % net))
            continue
        vals = [o for _r, o in ups if o]
        par = 1.0 / sum(1.0 / o for o in vals) if vals else 0.0
        ok = par >= lo
        out.append((net, ok, "%s: %s = %.0f ohm%s"
                    % (net, " || ".join(r for r, _o in ups), par,
                       "" if ok else " -- below %.0f: more than the pins can sink (and count "
                                     "the pull-ups on every other board on this bus)" % lo)))
    return out


# ── A8: exposed pads are connected and stitched ──────────────────────────────────────
@rule("A8")
def exposed_pads(ctx):
    out = []
    vias = collections.defaultdict(list)
    for t in ctx.board.GetTracks():
        if t.GetClass() == "PCB_VIA":
            vias[t.GetNetname()].append(t.GetPosition())
    for ref in sorted(ctx.fps):
        fp = ctx.fps[ref]
        if not re.search(r"\dEP|_EP\d|-EP", fp.GetFPIDAsString().split(":")[-1]):
            continue
        smd = [p for p in fp.Pads() if p.GetNumber() and p.GetAttribute() == pcbnew.PAD_ATTRIB_SMD]
        if not smd:
            continue
        ep = max(smd, key=lambda p: p.GetSize().x * p.GetSize().y)
        net = ep.GetNetname()
        if not net:
            out.append((ref, False, "%s: the exposed pad (pad %s) is not connected. It is "
                                    "usually the part's main ground AND its heat path"
                        % (ref, ep.GetNumber())))
            continue
        bb = ep.GetBoundingBox()
        n = sum(1 for v in vias[net] if bb.Contains(v))
        ok = n >= int(ctx.q.get("ep_min_vias", 1))
        out.append((ref, ok, "%s: exposed pad on %s, %d via(s) in it%s"
                    % (ref, net, n, "" if ok else " -- no path to the plane or for heat")))
    return out


# ── A9: crystals sit beside the pins they drive ──────────────────────────────────────
@rule("A9")
def crystal_distance(ctx):
    out = []
    limit = float(ctx.q.get("crystal_mm", 10.0))
    for ref in sorted(ctx.fps):
        if _prefix(ref) not in ("Y", "X") or "rystal" not in ctx.fps[ref].GetFPIDAsString():
            continue
        for pad in ctx.fps[ref].Pads():
            net = pad.GetNetname()
            if not net or net in ctx.grounds or net in ctx.power:
                continue
            x, y = _xy(pad)
            ics = [(math.hypot(_xy(p)[0] - x, _xy(p)[1] - y), "%s.%s" % (r, n))
                   for r, n, p in ctx.by_net[net] if _prefix(r) == "U"]
            if not ics:
                # through a series resistor: one hop is enough to find the oscillator pin
                continue
            d, pin = min(ics)
            ok = d <= limit
            nvia = sum(1 for t in ctx.board.GetTracks()
                       if t.GetClass() == "PCB_VIA" and t.GetNetname() == net)
            if nvia:
                out.append(("%s vias" % net, None,
                            "%s changes layer (%d via(s)): better kept on the crystal's "
                            "own layer" % (net, nvia)))
            out.append(("%s.%s" % (ref, pad.GetNumber()), ok,
                        "%s.%s to %s on %s: %.1f mm%s"
                        % (ref, pad.GetNumber(), pin, net, d,
                           "" if ok else " (limit %.0f) -- a long crystal trace is stray "
                                         "capacitance and an antenna" % limit)))
    return out

# ── A10: a USB device's VBUS capacitance is inside the inrush limit ──────────────────
def _farads(value):
    """"100n" / "4.7uF" / "4u7" / "22p" -> farads, or None."""
    v = (value or "").strip().replace("µ", "u").replace(" ", "")
    mult = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "m": 1e-3}
    m = re.match(r"^(\d+)([pnum])(\d+)", v)
    if m:
        return float("%s.%s" % (m.group(1), m.group(3))) * mult[m.group(2)]
    m = re.match(r"^(\d+(?:\.\d+)?)([pnum])F?", v)
    return float(m.group(1)) * mult[m.group(2)] if m else None


@rule("A10")
def usb_vbus_capacitance(ctx):
    out = []
    lo, hi = 1e-6, 10e-6
    for ref in sorted(ctx.fps):
        pads = {p.GetNumber(): p for p in ctx.fps[ref].Pads()}
        if "A5" not in pads or "B5" not in pads or "A4" not in pads:
            continue
        cc = [pads[k].GetNetname() for k in ("A5", "B5")]
        if not any(n and _resistors_to(ctx, n, ctx.grounds) for n in cc):
            continue                        # not a device (sink) port: the limit is the sink's
        vbus = pads["A4"].GetNetname()
        if not vbus or NOT_CONNECTED.search(vbus):
            continue
        total, caps, unknown = 0.0, [], []
        for cref, _n, _p in ctx.by_net[vbus]:
            if _prefix(cref) != "C":
                continue
            if not ({p.GetNetname() for p in ctx.fps[cref].Pads()} & ctx.grounds):
                continue
            f = _farads(ctx.fps[cref].GetValue())
            if f is None:
                unknown.append(cref)
            else:
                total += f
                caps.append(cref)
        if unknown:
            out.append((ref, False, "%s: cannot read the value of %s on %s"
                        % (ref, ", ".join(unknown), vbus)))
            continue
        if total > hi:
            ok, tail = False, (" -- over 10 uF at plug-in trips a host's inrush limit: put "
                               "the rest behind a load switch or a soft-start")
        elif total < lo:
            # guidance, not the specification's hard limit: reported, never a FAIL
            ok, tail = None, " -- under the 1 uF usually recommended on a device's VBUS"
        else:
            ok, tail = True, ""
        out.append((ref, ok, "%s: %.1f uF directly on %s (%s)%s"
                    % (ref, total * 1e6, vbus, ", ".join(sorted(caps)) or "no capacitor",
                       tail)))
    return out

# ── A11: one value, one spelling ─────────────────────────────────────────────────────
@rule("A11")
def value_spelling(ctx):
    """The same resistance or capacitance written two ways ("100n" and "0.1uF") is two
    BOM lines, two feeders and a part that can drift apart."""
    out = []
    seen = collections.defaultdict(lambda: collections.defaultdict(list))
    for ref, fp in ctx.fps.items():
        kind = _prefix(ref)
        if kind not in ("R", "C"):
            continue
        text = (fp.GetValue() or "").strip()
        num = _ohms(text) if kind == "R" else _farads(text)
        if num is None:
            continue
        # the VALUE token and whatever qualifies it ("10k" + "0.1%"): a different rating
        # or tolerance is a different part on purpose, a different spelling of the same
        # number is not
        token = re.split(r"[\s/]", text, 1)[0]
        qualifier = re.sub(r"\s+", "", text[len(token):].lower())
        key = (kind, fp.GetFPIDAsString().split(":")[-1], "%.4g" % num, qualifier)
        seen[key][token].append(ref)
    for key in sorted(seen):
        spellings = seen[key]
        if len(spellings) > 1:
            out.append(("/".join(sorted(spellings)), False,
                        "%s in %s is written %s: one part, one spelling"
                        % ("the same value", key[1],
                           " and ".join("'%s' (%s)" % (t, ", ".join(sorted(r)[:3]))
                                        for t, r in sorted(spellings.items())))))
        else:
            out.append((next(iter(spellings)), True, "one spelling"))
    return out


# ── A12: the board, measured against what the fab says it can make ───────────────────
# The numbers a board is ROUTED to live in its design rules, and those were typed by
# someone: on the first seven boards this was run on they were looser than the fab's own
# page in five places (pad-hole spacing, plated-hole to track, silk height and stroke,
# pad-to-pad). So this does not read the rules. It measures the copper, the holes and the
# text that will be sent, against the fab's published minimums.
FAB = {     # JLCPCB, standard (not "advanced") service, 1 oz -- capabilities page read 2026-10-04
    "name": "JLCPCB standard 1 oz (capabilities page, read 2026-10-04)",
    "track_2l": 0.10, "track_ml": 0.09,     # minimum track width, 1-2 layer / multilayer
    "via_drill": 0.15,                      # smallest via hole at all
    "via_drill_std": 0.30,                  # smaller than this costs more: a note
    "via_ring": 0.05,                       # via pad at least 0.1 larger than its hole
    "pth_ring_2l": 0.18, "pth_ring_ml": 0.15,   # component-hole annular ring, absolute min
    "npth_min": 0.50,                       # smallest non-plated hole
    "hole_hole_via": 0.20,                  # via hole to via hole, edge to edge
    "hole_hole_pad": 0.45,                  # a pad hole to any other hole
    "via_track": 0.20, "pth_track": 0.28, "npth_track": 0.20,   # hole edge to foreign copper
    "pad_gap": 0.15,                        # SMD pad to pad, different nets
    "silk_height": 1.0, "silk_stroke": 0.15,
}


def _seg_d(a, b, c, d):
    """Least distance between segments a-b and c-d (points are (x, y) in mm)."""
    def pt_seg(p, u, v):
        ux, uy = v[0] - u[0], v[1] - u[1]
        L2 = ux * ux + uy * uy
        t = 0.0 if L2 == 0 else max(0.0, min(1.0, ((p[0] - u[0]) * ux + (p[1] - u[1]) * uy) / L2))
        return math.hypot(p[0] - u[0] - t * ux, p[1] - u[1] - t * uy)

    def ccw(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
    if a != b and c != d:
        d1, d2, d3, d4 = ccw(c, d, a), ccw(c, d, b), ccw(a, b, c), ccw(a, b, d)
        if ((d1 > 0) != (d2 > 0)) and ((d3 > 0) != (d4 > 0)):
            return 0.0
    return min(pt_seg(a, c, d), pt_seg(b, c, d), pt_seg(c, a, b), pt_seg(d, a, b))


def _via_dia(v):
    for args in ((pcbnew.F_Cu,), ()):
        try:
            return MM(v.GetWidth(*args))
        except Exception:               # noqa: BLE001 -- the signature moved between KiCad versions
            pass
    return 0.0


def _pad_size(p):
    for args in ((pcbnew.F_Cu,), ()):
        try:
            sz = p.GetSize(*args)
            return MM(sz.x), MM(sz.y)
        except Exception:               # noqa: BLE001
            pass
    return 0.0, 0.0


@rule("A12")
def fab_capability(ctx):
    b = ctx.board
    fab = dict(FAB)
    fab.update(ctx.q.get("fab", {}) or {})
    multi = b.GetCopperLayerCount() > 2
    lim_track = fab["track_ml"] if multi else fab["track_2l"]
    lim_ring = fab["pth_ring_ml"] if multi else fab["pth_ring_2l"]
    out = [("fab", None, "measured against: %s%s" % (
        fab["name"], "" if "fab" not in ctx.q else " + quality.fab"))]

    def worst(subject, items, limit, what, unit="mm"):
        """items: [(value, where)] -- one finding per check, naming the worst and the count."""
        if not items:
            return
        bad = sorted(i for i in items if i[0] < limit - 1e-6)
        v, where = min(items)
        if bad:
            out.append((subject, False, "%s: %.3f %s at %s, the fab's minimum is %.2f (%d place(s))"
                        % (what, v, unit, where, limit, len(bad))))
        else:
            out.append((subject, True, "%s: least %.3f %s (minimum %.2f), %d checked"
                        % (what, v, unit, limit, len(items))))

    # holes: (kind, a, b, radius, net, name) -- a round hole has a == b, a slot is a-b
    holes, tracks, small_vias = [], [], 0
    for t in b.GetTracks():
        if t.GetClass() == "PCB_VIA":
            xy = (MM(t.GetPosition().x), MM(t.GetPosition().y))
            dr, dia = MM(t.GetDrillValue()), _via_dia(t)
            holes.append(("via", xy, xy, dr / 2.0, t.GetNetname(), "via %s" % _where(ctx, xy), dia))
            if dr < fab["via_drill_std"] - 1e-6:
                small_vias += 1
        else:
            a = (MM(t.GetStart().x), MM(t.GetStart().y))
            c = (MM(t.GetEnd().x), MM(t.GetEnd().y))
            tracks.append((a, c, MM(t.GetWidth()), t.GetNetname(), t.GetLayerName()))
    rings = []
    for ref, fp in ctx.fps.items():
        for pad in fp.Pads():
            att = pad.GetAttribute()
            if att not in (pcbnew.PAD_ATTRIB_PTH, pcbnew.PAD_ATTRIB_NPTH):
                continue
            ds = pad.GetDrillSize()
            dx, dy = MM(ds.x), MM(ds.y)
            if min(dx, dy) <= 0:
                continue
            x, y = _xy(pad)
            r = min(dx, dy) / 2.0
            half = (max(dx, dy) - min(dx, dy)) / 2.0
            ang = math.radians(pad.GetOrientation().AsDegrees())
            ux, uy = (math.cos(ang), -math.sin(ang)) if dx >= dy else (math.sin(ang), math.cos(ang))
            a, c = (x - ux * half, y - uy * half), (x + ux * half, y + uy * half)
            name = "%s.%s" % (ref, pad.GetNumber() or "hole")
            if att == pcbnew.PAD_ATTRIB_PTH:
                holes.append(("pth", a, c, r, pad.GetNetname(), name, 0.0))
                sx, sy = _pad_size(pad)
                if sx and sy:
                    rings.append((min(sx - dx, sy - dy) / 2.0, name))
            else:
                holes.append(("npth", a, c, r, "", name, 0.0))

    worst("track width", [(w, "%s on %s %s" % (n or "no net", L, _where(ctx, a)))
                          for a, c, w, n, L in tracks], lim_track, "narrowest track width")
    vias = [h for h in holes if h[0] == "via"]
    worst("via hole", [(2 * h[3], h[5]) for h in vias], fab["via_drill"], "smallest via hole")
    worst("via ring", [((h[6] - 2 * h[3]) / 2.0, h[5]) for h in vias if h[6]],
          fab["via_ring"], "thinnest via ring")
    if small_vias:
        out.append(("via cost", None, "%d via(s) are drilled under %.2f mm: the fab charges "
                    "more for them -- select that option on the order" % (small_vias, fab["via_drill_std"])))
    worst("pad ring", rings, lim_ring, "thinnest plated-hole annular ring")
    worst("npth hole", [(2 * h[3], h[5]) for h in holes if h[0] == "npth"], fab["npth_min"],
          "smallest non-plated hole")

    # hole to hole, edge to edge
    hh_via, hh_pad = [], []
    order = sorted(range(len(holes)), key=lambda i: holes[i][1][0])
    for ii, i in enumerate(order):
        hi = holes[i]
        for j in order[ii + 1:]:
            hj = holes[j]
            if hj[1][0] - hi[2][0] > 8.0 and hj[1][0] - hi[1][0] > 8.0:
                break
            if abs(hj[1][1] - hi[1][1]) > 8.0:
                continue
            gap = _seg_d(hi[1], hi[2], hj[1], hj[2]) - hi[3] - hj[3]
            if gap > 1.0:
                continue
            (hh_via if hi[0] == hj[0] == "via" else hh_pad).append((gap, "%s / %s" % (hi[5], hj[5])))
    worst("via hole spacing", hh_via or [(1.0, "none nearer than 1 mm")], fab["hole_hole_via"],
          "via hole to via hole")
    worst("pad hole spacing", hh_pad or [(1.0, "none nearer than 1 mm")], fab["hole_hole_pad"],
          "pad hole to its nearest hole")

    # hole edge to copper of another net (tracks; pads and pours keep their own clearance
    # from the PAD, which is the ring further out -- so the ring check covers them)
    grid = collections.defaultdict(list)
    cell = 2.0
    for k, (a, c, w, n, L) in enumerate(tracks):
        for gx in range(int(math.floor(min(a[0], c[0]) / cell)) - 1, int(math.floor(max(a[0], c[0]) / cell)) + 2):
            for gy in range(int(math.floor(min(a[1], c[1]) / cell)) - 1, int(math.floor(max(a[1], c[1]) / cell)) + 2):
                grid[(gx, gy)].append(k)
    near = {"via": [], "pth": [], "npth": []}
    for kind, a, c, r, net, name, _d in holes:
        seen = set()
        for pt in (a, c):
            for k in grid.get((int(math.floor(pt[0] / cell)), int(math.floor(pt[1] / cell))), ()):
                if k in seen:
                    continue
                seen.add(k)
                ta, tc, w, tn, L = tracks[k]
                if kind != "npth" and tn == net:
                    continue
                gap = _seg_d(a, c, ta, tc) - r - w / 2.0
                if gap < 1.0:
                    near[kind].append((gap, "%s / %s on %s" % (name, tn or "no net", L)))
    for kind, key, what in (("via", "via_track", "via hole to another net's track"),
                            ("pth", "pth_track", "plated pad hole to another net's track"),
                            ("npth", "npth_track", "non-plated hole to a track")):
        if any(h[0] == kind for h in holes):
            worst("%s hole to track" % kind, near[kind] or [(1.0, "none nearer than 1 mm")],
                  fab[key], what)

    # SMD pad to pad, different nets, same face
    gaps = []
    smd = []
    # A PASTE DAB IS NOT COPPER, AND THIS RULE MEASURES COPPER. KiCad's
    # thermal-tab footprints subdivide one big land into several solder-paste
    # openings so the stencil lays a controlled volume instead of one lake that
    # floats the part: SOIC-8-1EP_..._ThermalVias, DPAK and D2PAK all carry them.
    # They are SMD pads on F.Paste ONLY -- no F.Cu, no net, no number -- and the
    # layer pick below used to read "F_Cu if on F_Cu else B_Cu", so every one of
    # them fell through to B.Cu and was compared as though it were copper.
    #
    # On watering-backpack's main board that was 4 hard FAILs: U1's four paste
    # dabs sit ON the exposed pad they subdivide, so the measured gap is zero,
    # against a net they can never short to because they are the same land. The
    # other sixteen (Q1, Q2, D2, D3) escaped only because the 3 mm search window
    # happened to miss them -- an accident, not a pass.
    #
    # The gate is not weaker for this: a pad with no copper has no copper gap to
    # be under the fab's minimum. Requiring a copper layer is what the rule
    # always meant, and it is now what it says.
    #
    # MADE TO FAIL, so the fix is a correction and not a muzzle. On the same
    # board, 164 copper pads measured and exactly the 20 F.Paste-only ones
    # skipped; then the limit was walked up until real copper tripped it --
    # silent at 0.15 and 0.30, 46 pairs at 0.50, first U1.1/U1.9. Bisecting the
    # Collide gives the board's true tightest different-net copper gap as
    # 0.350 mm, at U3.1 VGATE <-> U3.2 GND on the SOT-23-5 gate driver: 2.3x
    # JLCPCB's 0.15 mm standard floor. The rule still bites; this board is
    # simply nowhere near the floor.
    for ref, fp in ctx.fps.items():
        for pad in fp.Pads():
            if pad.GetAttribute() in (pcbnew.PAD_ATTRIB_SMD,):
                if pad.IsOnLayer(pcbnew.F_Cu):
                    layer = pcbnew.F_Cu
                elif pad.IsOnLayer(pcbnew.B_Cu):
                    layer = pcbnew.B_Cu
                else:
                    continue           # paste- or mask-only: nothing to measure
                smd.append((_xy(pad), layer, pad, "%s.%s" % (ref, pad.GetNumber())))
    smd.sort(key=lambda e: e[0][0])
    lim_iu = pcbnew.FromMM(fab["pad_gap"] - 0.0005)
    try:
        for i, (xy, layer, pad, name) in enumerate(smd):
            for xy2, layer2, pad2, name2 in smd[i + 1:]:
                if xy2[0] - xy[0] > 3.0:
                    break
                if layer2 != layer or abs(xy2[1] - xy[1]) > 3.0:
                    continue
                if pad.GetNetname() == pad2.GetNetname() and pad.GetNetname():
                    continue
                if pad.GetParentFootprint() is not None and pad2.GetParentFootprint() is not None \
                        and pad.GetParentFootprint().GetReference() == pad2.GetParentFootprint().GetReference() \
                        and pad.GetNumber() == pad2.GetNumber():
                    continue
                if pad.GetEffectiveShape(layer).Collide(pad2.GetEffectiveShape(layer), lim_iu):
                    gaps.append("%s / %s" % (name, name2))
        if gaps:
            out.append(("pad gap", False, "SMD pad gap under the fab's %.2f mm between different "
                        "nets at %s (%d place(s))" % (fab["pad_gap"], gaps[0], len(gaps))))
        elif smd:
            out.append(("pad gap", True, "SMD pad gap: none under %.2f mm, %d pad(s) checked"
                        % (fab["pad_gap"], len(smd))))
    except Exception as e:              # noqa: BLE001 -- shape API differs by KiCad version
        out.append(("pad gap", None, "SMD pad gaps not measured on this KiCad (%s): check the "
                    "finest-pitch part by hand" % type(e).__name__))

    # an open via in an SMD pad wicks the paste down the barrel and starves the joint
    if smd and vias and not fab.get("via_in_pad"):
        inpad, touch, thermal, drained = [], [], 0, []
        _thick = MM(b.GetDesignSettings().GetBoardThickness()) or 1.6
        try:
            for xy, layer, pad, name in smd:
                # Where a via in a pad is harmless or wanted: a pad with NO PASTE (a test
                # pad: nothing is soldered), an exposed pad or its unnumbered paste
                # sub-pads (A8 asks for vias there), and any land of 4 mm2 or more -- a
                # 0.3 mm barrel through 1.6 mm holds 0.11 mm3, a quarter of what a 0.12 mm
                # stencil prints on 4 mm2; on a 1.4 x 1.2 crystal pad it is half.
                if not (pad.IsOnLayer(pcbnew.F_Paste) or pad.IsOnLayer(pcbnew.B_Paste)):
                    continue
                _sz = _pad_size(pad)
                _fp = pad.GetParentFootprint()
                _ep = bool(_fp is not None and re.search(
                    r"\dEP|_EP\d|-EP", _fp.GetFPIDAsString().split(":")[-1]))
                _big = 0.0
                if _ep:
                    _big = max(_pad_size(q)[0] * _pad_size(q)[1] for q in _fp.Pads()
                               if q.GetAttribute() == pcbnew.PAD_ATTRIB_SMD)
                _is_ep = _ep and (not pad.GetNumber() or _sz[0] * _sz[1] >= _big - 1e-6)
                is_thermal = _sz[0] * _sz[1] >= 4.0 or _is_ep
                _barrels = 0.0
                for t in b.GetTracks():
                    if t.GetClass() != "PCB_VIA":
                        continue
                    pos = t.GetPosition()
                    if abs(MM(pos.x) - xy[0]) > 6.0 or abs(MM(pos.y) - xy[1]) > 6.0:
                        continue
                    if pad.HitTest(pos, int(t.GetDrillValue() / 2)):
                        if is_thermal:
                            thermal += 1
                            _barrels += math.pi * (MM(t.GetDrillValue()) / 2.0) ** 2 * _thick
                        else:
                            inpad.append(name)
                    elif pad.HitTest(pos, int(pcbnew.FromMM(_via_dia(t) / 2.0))):
                        touch.append(name)
                # ...AND A BIG LAND IS ONLY EXEMPT FOR AS MANY BARRELS AS IT CAN FEED. The
                # 4 mm2 line is one 0.3 mm via; two 0.4 mm vias in a 5.9 mm2 connector land
                # are 0.40 mm3 out of 0.70 printed, and four are more than all of it. An
                # exposed pad is not counted: its datasheet asks for the vias and the
                # joint that matters there is thermal.
                _paste = _sz[0] * _sz[1] * 0.12
                if _barrels > 0.25 * _paste + 1e-9 and not _is_ep:
                    drained.append((name, _barrels, _paste))
            if drained:
                _n, _v, _p = max(drained, key=lambda d: d[1] / d[2])
                out.append(("via in pad volume", False, "open vias in SMD land %s hold %.2f mm3 "
                            "of the %.2f mm3 of paste printed on it (%d land(s) over a "
                            "quarter): move the vias beside the land, or order them filled "
                            "(quality.fab via_in_pad)" % (_n, _v, _p, len(drained))))
            if inpad:
                out.append(("via in pad", False, "open via hole inside SMD pad %s (%d place(s)): "
                            "solder wicks down it -- move the via off the pad, or order "
                            "filled-and-capped vias and say so (quality.fab via_in_pad)"
                            % (inpad[0], len(inpad))))
            else:
                out.append(("via in pad", True, "no via hole inside an SMD pad, %d via(s) checked"
                            % len(vias)))
            if thermal:
                out.append(("thermal vias", None, "%d via(s) in large or thermal pads (4 mm2 "
                            "or more, or an exposed pad): expected there" % thermal))
            if touch:
                out.append(("via at pad", None, "%d via ring(s) touch an SMD pad (first: %s): fine "
                            "if the via is tented, which the fab does by default"
                            % (len(touch), touch[0])))
        except Exception as e:          # noqa: BLE001
            out.append(("via in pad", None, "vias in pads not checked on this KiCad (%s)"
                        % type(e).__name__))

    # silk text that will be printed
    silk = (pcbnew.F_SilkS, pcbnew.B_SilkS)
    texts = []
    for d in b.GetDrawings():
        if d.GetClass() == "PCB_TEXT" and d.GetLayer() in silk:
            texts.append((d, (d.GetText() or "").split("\n")[0][:16]))
    for ref, fp in ctx.fps.items():
        items = []
        try:
            items = list(fp.GetFields())
        except Exception:               # noqa: BLE001
            items = [fp.Reference(), fp.Value()]
        for f in items:
            if f.GetLayer() in silk and f.IsVisible():
                texts.append((f, "%s %s" % (ref, (f.GetText() or "")[:12])))
        for g in fp.GraphicalItems():
            if g.GetClass() == "PCB_TEXT" and g.GetLayer() in silk:
                texts.append((g, "%s %s" % (ref, (g.GetText() or "")[:12])))
    worst("silk text height", [(MM(t.GetTextHeight()), "'%s'" % n) for t, n in texts],
          fab["silk_height"], "smallest silk text")

    # ⚠ AN OUTLINE FONT'S INK IS NOT IN THIS FIELD, AND THIS CHECK USED TO READ IT
    # ANYWAY. KiCad renders a TrueType/OpenType face from the glyph's own outlines;
    # GetTextThickness() still returns a number -- 0.30 mm on the board that found
    # this -- and it has nothing to do with how thin the ink gets. The real figure
    # there was 0.1533 mm, measured once through TransformTextToPolySet when the face
    # was chosen. So "thinnest silk stroke: least 0.300" was true of the field and
    # silent about the board, and at a size of 1.2 the same face would have inked
    # 0.12 mm with this check still reading 0.30 and still passing.
    #
    # The stroke measurement therefore applies to STROKE-FONT text only. Outline text
    # is MEASURED HERE (2026-10-23; it used to have to be declared per size in a
    # `silk_ink` note, which no board ever did, so every lettered board FAILED A12):
    # each glyph is drawn on its own in the text's face, size and style and its ink
    # eroded until its shape changes (a piece splits off or vanishes, a counter opens):
    # twice that radius is the glyph's thinnest ink (_glyph_ink). Per glyph, not per
    # text: two letters that touch make a neck between them that is not ink anyone
    # needs to print ("R3" on ui_board pinched at 0.042 while its thinnest stroke was
    # 0.15). A `silk_ink` note {size_mm: thinnest ink mm} still overrides a size.
    def _outline(t):
        try:
            return bool((t.GetFontName() or "").strip())
        except Exception:                   # noqa: BLE001
            return False        # a KiCad without GetFontName has no outline fonts

    stroked = [(t, n) for t, n in texts if not _outline(t)]
    outlined = [(t, n) for t, n in texts if _outline(t)]
    worst("silk text stroke",
          [(MM(t.GetTextThickness()), "'%s'" % n) for t, n in stroked],
          fab["silk_stroke"], "thinnest silk stroke (stroke font)")
    if outlined:
        decl = ctx.notes.get("silk_ink") or {}
        decl = {round(float(k), 3): float(v) for k, v in decl.items()}
        ink, cache = {}, {}             # size -> (thinnest ink mm, glyph, text, how)
        # the labeller's INK BLEED (cadkit/kicad_silk.py): a group "silk_ink_bleed <mm>"
        # of each text's ink grown by <mm> -- measured as printed, i.e. grown, and only
        # when the board actually carries it
        bleed = 0.0
        for _g in b.Groups():
            _w = _g.GetName().split(" ")
            if _w[0] == "silk_ink_bleed" and len(_w) > 1 and len(list(_g.GetItems())):
                bleed = float(_w[1])
        for t, n in outlined:
            size = round(MM(t.GetTextHeight()), 3)
            if size in decl:
                ink[size] = (decl[size], "", n, "declared")
                continue
            w, g = _glyph_ink(pcbnew, b, t, cache, bleed)
            if w is not None and (size not in ink or w < ink[size][0]):
                ink[size] = (w, g, n, "measured" + (" with %.3f bleed" % bleed
                                                    if bleed else ""))
            ink.setdefault(size, None)
        unread = sorted(s for s, v in ink.items() if v is None)
        thin = sorted(s for s, v in ink.items()
                      if v is not None and v[0] < fab["silk_stroke"] - 1e-6)
        if unread:
            out.append(("silk outline-font ink", False,
                        "%d outline-font silk text(s); the ink at %s mm could not be "
                        "measured (no glyph polygon from this KiCad) and no `silk_ink` "
                        "note declares it" % (len(outlined),
                                              ", ".join("%.3f" % s for s in unread))))
        elif thin:
            w, g, n, how = ink[thin[0]]
            out.append(("silk outline-font ink", False,
                        "%s ink %.4f mm at size %.3f (glyph %r in %s) is under the fab's "
                        "%.2f mm minimum (%d size(s)): the lettering may print broken or "
                        "not at all. Ink scales with size: %.3f mm would clear it"
                        % (how, w, thin[0], g, n, fab["silk_stroke"], len(thin),
                           thin[0] * fab["silk_stroke"] / w)))
        else:
            out.append(("silk outline-font ink", True,
                        "%d outline-font silk text(s); thinnest ink %s against the "
                        "fab's %.2f minimum"
                        % (len(outlined),
                           ", ".join("%.4f@%.3f (%s %r)" % (ink[s][0], s, ink[s][3], ink[s][1])
                                     for s in sorted(ink)),
                           fab["silk_stroke"])))

    # silk GRAPHICS -- outlines, polarity bands, pin-1 marks. Never measured before,
    # and on the board that found this every one of 264 was 0.12 mm, KiCad's default
    # and 80 % of the floor. finish.py's silkfit step raises them, so a board built
    # through the flow passes this; one that is not, does not, which is the point.
    inks = []
    for ref, fp in ctx.fps.items():
        for g in fp.GraphicalItems():
            if g.GetClass() != "PCB_TEXT" and g.GetLayer() in silk:
                try:
                    w = g.GetWidth()
                except Exception:           # noqa: BLE001
                    continue
                if w > 0:
                    inks.append((MM(w), "%s %s" % (ref, g.GetClass())))
    for d in b.GetDrawings():
        if d.GetClass() != "PCB_TEXT" and d.GetLayer() in silk:
            try:
                w = d.GetWidth()
            except Exception:               # noqa: BLE001
                continue
            if w > 0:
                inks.append((MM(w), "board %s" % d.GetClass()))
    worst("silk graphic width", inks, fab["silk_stroke"], "thinnest silk line")
    return out


# ── A13: every pin and every channel is accounted for ────────────────────────────────
# A netlist that is wrong but internally consistent routes clean and passes DRC: two
# channels wired to the same four driver outputs are simply fewer nets. The only thing
# that can see it is the number the DESIGN means, written down beside the board.
def _expand(ctx, pattern):
    """Pads ("REF.PIN") matching one fnmatch pattern over REF.PIN."""
    import fnmatch
    return sorted(k for k in ctx.pads if k.split(".")[-1] and fnmatch.fnmatchcase(k, pattern))


def _unconnected(ctx):
    """{"REF.PIN"} for every numbered pad of a part with three or more pin numbers that
    has no net, or sits alone on its net."""
    out = set()
    for ref, fp in ctx.fps.items():
        nums = {}
        for pad in fp.Pads():
            if pad.GetNumber():
                nums.setdefault(pad.GetNumber(), []).append(pad)
        if len(nums) < 3:
            continue
        for num, pads in nums.items():
            nets = {q.GetNetname() for q in pads} - {""}
            if not nets or all((r, n) == (ref, num) for x in nets
                               for r, n, _p in ctx.by_net[x]):
                out.add("%s.%s" % (ref, num))
    return out


def _nat(s):
    return [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", s)]


@rule("A13")
def accounted_for(ctx):
    out = []
    # 1. unconnected pins: the board's against the declaration, both ways
    actual = _unconnected(ctx)
    declared, why = set(), {}
    for key, val in (ctx.q.get("unconnected", {}) or {}).items():
        if isinstance(val, dict):
            pins = val.get("pins", "")
            pins = pins.split() if isinstance(pins, str) else [str(x) for x in pins]
            reason = val.get("why", "")
            refs = sorted({k.rsplit(".", 1)[0] for k in _expand(ctx, key + ".*")}) or [key]
            hits = ["%s.%s" % (r, n) for r in refs for n in pins]
            missing = [h for h in hits if h not in ctx.pads]
            if missing:
                out.append((key, False, "quality.unconnected names %s, which the board "
                                        "does not have" % ", ".join(missing[:6])))
            hits = [h for h in hits if h in ctx.pads]
        else:
            reason = val
            hits = _expand(ctx, key)
            if not hits:
                out.append((key, False, "quality.unconnected has %r, which matches no pin "
                                        "on the board: a stale declaration" % key))
        if not str(reason).strip():
            out.append((key, False, "quality.unconnected[%r] gives no reason" % key))
        for h in hits:
            declared.add(h)
            why[h] = reason
    for ref in sorted({k.rsplit(".", 1)[0] for k in actual - declared}, key=_nat):
        pins = sorted((k.rsplit(".", 1)[1] for k in actual - declared
                       if k.rsplit(".", 1)[0] == ref), key=_nat)
        out.append((ref, False, "%s (%s): pin(s) %s connect to nothing and are not declared "
                                "in quality.unconnected -- an idle pin on a part that was "
                                "meant to be full is how a mis-indexed loop shows"
                    % (ref, ctx.fps[ref].GetValue(), " ".join(pins))))
    for k in sorted(declared - actual, key=_nat):
        pad = ctx.pads[k]
        out.append((k, False, "%s is declared unconnected and is on net %s"
                    % (k, pad.GetNetname() or "(none)")))
    if not (actual - declared) and not (declared - actual):
        out.append(("unconnected", True, "%d unconnected pin(s), every one declared"
                    % len(actual)))
    # 2. functional groups: how many nets the design means, and how many pins on each
    groups = ctx.q.get("net_groups")
    if groups is None:
        out.append((ctx.name, False,
                    "%s declares no net_groups: say, for each repeated structure "
                    "(channels, zones, sensors, ways of a connector), how many distinct "
                    "nets its pins are on -- or [] with nothing repeated" % ctx.name))
        return out
    for g in groups:
        name = g.get("name", "?")
        if g.get("nets_like"):
            rx = re.compile(g["nets_like"])
            hit = sorted((n for n in ctx.by_net if rx.fullmatch(n)), key=_nat)
            problems = []
            if g.get("count") is not None and len(hit) != g["count"]:
                problems.append("%d net(s) named like %s where %d are meant"
                                % (len(hit), g["nets_like"], g["count"]))
            if g.get("pads") is not None:
                bad = [n for n in hit if len(ctx.by_net[n]) != g["pads"]]
                if bad:
                    problems.append("meant %d pads on each; %s" % (g["pads"], ", ".join(
                        "%s has %d" % (n, len(ctx.by_net[n])) for n in bad[:6])))
            if problems:
                out.append((name, False, "net group %r: %s" % (name, "; ".join(problems))))
            else:
                out.append((name, True, "net group %r: %d net(s)" % (name, len(hit))))
            continue
        pats = g.get("pins", [])
        pats = [pats] if isinstance(pats, str) else list(pats)
        pads = sorted({k for pat in pats for k in _expand(ctx, pat)}, key=_nat)
        if not pads:
            out.append((name, False, "net group %r: %s matches no pin" % (name, pats)))
            continue
        nets = collections.Counter()
        loose = []
        for k in pads:
            n = ctx.pads[k].GetNetname()
            if n:
                nets[n] += 1
            else:
                loose.append(k)
        problems = []
        if loose:
            problems.append("%s on no net" % ", ".join(loose[:6]))
        want = g.get("nets")
        if want is not None and len(nets) != want:
            problems.append("%d distinct net(s) where %d are meant" % (len(nets), want))
        each = g.get("each")
        if each is not None:
            bad = sorted((n for n, c in nets.items() if c != each), key=_nat)
            if bad:
                problems.append("meant %d of these pins per net; %s"
                                % (each, ", ".join("%s has %d" % (n, nets[n]) for n in bad[:6])))
        if g.get("pins_count") is not None and len(pads) != g["pins_count"]:
            problems.append("%d pin(s) match where %d are meant" % (len(pads), g["pins_count"]))
        if problems:
            out.append((name, False, "net group %r (%d pins): %s"
                        % (name, len(pads), "; ".join(problems))))
        else:
            out.append((name, True, "net group %r: %d pin(s) on %d net(s)%s"
                        % (name, len(pads), len(nets),
                           ", %d per net" % each if each is not None else "")))
    return out

# The longest cut a signal may straddle in its own return plane, in mm. Override with
# quality.return_slot. 5.0 is two 0.25 mm tracks side by side with full clearance either
# side and a little room: a single track crossing measures about 1.25, a pair about 3.0.
RETURN_SLOT = 5.0


@rule("A15")
def return_path_slots(ctx):
    """A signal's return runs in the plane beneath it. Where a track on the plane layer
    cuts that plane, the return has to go round the end of the cut, and the loop it makes
    is the area between the two."""
    b = ctx.board
    limit = float(ctx.q.get("return_slot", RETURN_SLOT))
    allowed = dict(ctx.q.get("return_slot_ok", {}) or {})
    step = 0.25                       # mm between samples along a track

    # the ground copper, by the layer it is on
    planes = {}
    for z in b.Zones():
        if z.GetIsRuleArea() or not GROUND.match(z.GetNetname() or ""):
            continue
        for lid in z.GetLayerSet().CuStack():
            if not z.IsOnLayer(lid):
                continue              # GetFilledPolysList asserts on an unfilled layer
            try:
                poly = z.GetFilledPolysList(lid)
            except Exception:         # noqa: BLE001 -- shape API differs by KiCad version
                continue
            if lid in planes:
                planes[lid].append(poly)
            else:
                planes[lid] = [poly]
    if not planes:
        return [("plane", None, "no ground pour on this board: nothing to slot, and "
                 "nothing is claimed about the return paths either")]

    def covered(lid, pt):
        return any(poly.Contains(pt) for poly in planes[lid])

    # copper layers in stack-up order, front to back
    order = {l: k for k, l in enumerate(b.GetEnabledLayers().CuStack())}

    # ⚠ THIS SAMPLES THE CHAINED POLYLINE, AND SAMPLING SEGMENTS WAS A REAL MISS.
    # KiCad splits a track at every vertex, so a run that leaves the plane, turns a
    # corner, and comes back is two segments -- and the old code tested each one on its
    # own and required plane on both sides WITHIN that segment. A crossing whose far
    # bank lay past a corner was therefore counted by NEITHER segment. On the board
    # that found this, JOY_FILT -- the joystick ADC input -- straddled 9.04 mm of slot
    # against a 5.00 mm limit and A15 reported its widest crossing as 4.56 mm and
    # passed. The two short jogs either side of the corner were also under the 1.0 mm
    # floor below, so they were skipped outright.
    #
    # The floor now applies to the CHAIN, not to each segment: a 0.4 mm jog inside a
    # 30 mm run is part of that run, and dropping it was how 29 mm of copper on that
    # board went unsampled.
    def _chains(segs):
        """Connected polylines, as point lists. Splits at a junction of three or more,
        where there is no single way to continue."""
        ends = {}
        for k, t in enumerate(segs):
            for p in (t.GetStart(), t.GetEnd()):
                ends.setdefault((p.x, p.y), []).append(k)
        used, out = set(), []
        for k, t in enumerate(segs):
            if k in used:
                continue
            used.add(k)
            pts = [t.GetStart(), t.GetEnd()]
            for head in (0, 1):
                while True:
                    tip = pts[0] if head == 0 else pts[-1]
                    nxt = [j for j in ends.get((tip.x, tip.y), []) if j not in used]
                    if len(nxt) != 1 or len(ends.get((tip.x, tip.y), [])) > 2:
                        break
                    used.add(nxt[0])
                    a2, e2 = segs[nxt[0]].GetStart(), segs[nxt[0]].GetEnd()
                    far = e2 if (a2.x, a2.y) == (tip.x, tip.y) else a2
                    pts.insert(0, far) if head == 0 else pts.append(far)
            out.append(pts)
        return out

    bychain = {}
    for t in b.GetTracks():
        if t.GetClass() == "PCB_VIA":
            continue
        lid, net = t.GetLayer(), (t.GetNetname() or "")
        if not net or GROUND.match(net):
            continue
        # The plane this signal references is the NEAREST ground copper in the stack-up,
        # not every ground polygon on the board: a track on In2 with a whole plane on In1
        # beside it returns in that plane, and a gap in the component-side pour two
        # layers away -- which every part on that side cuts -- is nothing to it. (Read
        # against every other layer, a four-layer board with an unbroken plane failed on
        # its own front pour.) Two ground layers at the same distance both count: the
        # return is in whichever is there.
        if lid not in order:
            continue
        bychain.setdefault((net, lid), []).append(t)

    gaps, checked = [], 0
    for (net, lid), segs in bychain.items():
        dist = {l: abs(order[l] - order[lid]) for l in planes if l != lid and l in order}
        if not dist:
            continue
        near = min(dist.values())
        others = [l for l in dist if dist[l] == near]
        for pts in _chains(segs):
            seglen = [math.hypot(pts[k + 1].x - pts[k].x, pts[k + 1].y - pts[k].y)
                      for k in range(len(pts) - 1)]
            total = MM(sum(seglen))
            if total < 1.0:
                continue
            checked += 1
            # one sample list for the WHOLE polyline, at the same 0.25 mm step
            samp, cov = [], []
            for k in range(len(pts) - 1):
                a, e = pts[k], pts[k + 1]
                n = max(1, int(MM(seglen[k]) / step))
                for i in range(n if k < len(pts) - 2 else n + 1):
                    f = i / float(n)
                    samp.append(pcbnew.VECTOR2I(int(a.x + (e.x - a.x) * f),
                                                int(a.y + (e.y - a.y) * f)))
            for pt in samp:
                cov.append(any(covered(lid2, pt) for lid2 in others))
            m = len(cov) - 1
            d = total / float(m) if m else 0.0
            i = 0
            while i <= m:
                if cov[i]:
                    i += 1
                    continue
                j = i
                while j <= m and not cov[j]:
                    j += 1
                # STRADDLED only: plane on BOTH sides. A track running off the edge of
                # the pour is a different thing, and is not what this rule is about.
                if i > 0 and j <= m:
                    mid = samp[(i + j) // 2]
                    gaps.append(((j - i) * d, net, MM(mid.x), MM(mid.y)))
                i = j + 1

    if not checked:
        return [("plane", None, "no signal track runs over a ground pour on another layer")]
    # ⚠ AN EXEMPTION CARRIES A NUMBER NOW, AND A BARE NET NAME IS REFUSED. This
    # used to be a set of net names and nothing else, which made it unbounded: a net
    # listed to excuse a measured 7.17 mm crossing would have gone on excusing the same
    # net at 30 mm, silently, forever. It is now {net: {"mm": <the measured figure it
    # was signed for>, "why": ...}}, a crossing is forgiven only up to that figure, and
    # anything over it is graded like any other net's.
    #
    # ⚠ AND A DECLARATION THAT NO LONGER MATCHES ANYTHING IS A FAILURE, not a
    # harmless leftover -- the same rule A13 applies to quality.unconnected. The
    # exemption that prompted this had been written for a crossing that a later re-route
    # removed: it covered nothing, nothing said so, and because the filter stripped the
    # net BEFORE anything was reported, no run could ever have shown that the number had
    # moved. An exemption for a slot that is gone is a licence nobody is using and the
    # next re-route might.
    stale = []
    for _net, _d in sorted(allowed.items()):
        if not isinstance(_d, dict) or "mm" not in _d or not str(_d.get("why", "")).strip():
            out_bad = ("return slot", False,
                       "quality.return_slot_ok[%r] must give both `mm` -- the measured "
                       "crossing it is signed for -- and `why`" % _net)
            return [out_bad]
        if not any(g[1] == _net for g in gaps):
            stale.append(_net)
    kept = []
    for g in gaps:
        d = allowed.get(g[1])
        if d is not None and g[0] <= float(d["mm"]) + 1e-6:
            continue                   # forgiven, and only up to the figure signed for
        kept.append(g)
    gaps = kept
    # A WARN, not a FAIL (lead, 2026-11-06): a nudged reroute moves which lines cross a fixed
    # cut, so the same signed list is stale on one route and used on the next. The copper is
    # what is graded; the board that ships prunes its own stale entries so the list does not rot.
    warn = ([("return slot", "warn",
              "quality.return_slot_ok names %s, which straddles nothing on this board: a "
              "stale exemption -- prune it from the board that ships" % ", ".join(stale))]
            if stale else [])
    bad = sorted((g for g in gaps if g[0] > limit + 1e-6), reverse=True)
    if bad:
        g = bad[0]
        return warn + [("return slot", False,
                 "%s straddles a %.2f mm cut in the ground plane at (%.2f, %.2f), and the "
                 "longest a signal may straddle is %.2f mm (%d crossing(s) over it, of %d "
                 "found on %d track(s))"
                 % (g[1], g[0], g[2], g[3], limit, len(bad), len(gaps), checked))]
    if not gaps:
        return warn + [("return slot", True, "%d signal track(s) checked, and not one "
                        "crosses a cut in the ground plane" % checked)]
    g = max(gaps)
    return warn + [("return slot", True,
             "widest cut a signal straddles: %.2f mm, by %s at (%.2f, %.2f); %d crossing(s) "
             "on %d track(s), limit %.2f mm" % (g[0], g[1], g[2], g[3], len(gaps), checked,
                                                limit))]


# A stencil foil and a board thickness, for the volume A14 compares. Both are what the
# fab's default service gives unless an order says otherwise; override in quality.
STENCIL_FOIL = 0.12
BOARD_THICK = 1.6


@rule("A14")
def via_in_land(ctx):
    """A via open inside a solder land drinks the joint. Measured as VOLUME: the barrel
    against the paste printed over it, not the barrel against the pad's area."""
    import math
    b = ctx.board
    foil = float(ctx.q.get("stencil_foil", STENCIL_FOIL))
    thick = float(ctx.q.get("board_thickness", BOARD_THICK))
    allowed = set(ctx.q.get("via_in_land_ok", {}) or {})

    # A land is COPPER. A footprint that windows the paste of a big pad (a QFN's exposed
    # pad: one copper pad with no paste of its own, and nine paste-only apertures over
    # it) prints ONE joint, so the apertures' paste is counted to the copper pad under
    # them and an aperture is never a land by itself -- read as lands, a single thermal
    # via under the centre window was "109 % of the joint" of a pad it is 12 % of.
    def _cu(p):
        return p.IsOnLayer(pcbnew.F_Cu) or p.IsOnLayer(pcbnew.B_Cu)

    def _pasted(p):
        return p.IsOnLayer(pcbnew.F_Paste) or p.IsOnLayer(pcbnew.B_Paste)

    def _area(p):
        return MM(p.GetSize().x) * MM(p.GetSize().y)

    lands = []
    for ref, fp in ctx.fps.items():
        smd = [p for p in fp.Pads() if p.GetAttribute() == pcbnew.PAD_ATTRIB_SMD]
        windows = [p for p in smd if _pasted(p) and not _cu(p)]
        for p in smd:
            if not _cu(p):
                continue
            box = p.GetBoundingBox()
            area = (_area(p) if _pasted(p) else 0.0) + sum(
                _area(w) for w in windows if box.Contains(w.GetPosition()))
            if area <= 0.0:
                continue          # no paste, no joint to starve: a bare test pad
            lands.append((p, "%s.%s" % (ref, p.GetNumber()), area))
    if not lands:
        return [("via in land", None, "no pasted SMD land on this board")]

    found = []
    for t in b.GetTracks():
        if t.GetClass() != "PCB_VIA":
            continue
        for p, name, area in lands:
            if name in allowed or not p.GetBoundingBox().Contains(t.GetPosition()):
                continue
            paste = area * foil
            barrel = math.pi * (MM(t.GetDrillValue()) / 2.0) ** 2 * thick
            found.append((barrel / paste, name, barrel, paste))

    if not found:
        return [("via in land", True, "no via sits in a pasted land, %d land(s) checked"
                 % len(lands))]
    # filled and capped vias ordered (quality.fab via_in_pad; fab_package refuses to package
    # the board without a POFV order option): a capped barrel holds no paste
    if (ctx.q.get("fab") or {}).get("via_in_pad"):
        return [("via in land", True, "%d via(s) sit in a pasted land, all filled and capped "
                 "(quality.fab via_in_pad): none can drink a joint" % len(found))]
    found.sort(reverse=True)
    r, name, barrel, paste = found[0]
    bad = [f for f in found if f[0] >= 0.5]
    if bad:
        return [("via in land", False,
                 "the via in %s can take the whole joint: its barrel holds %.3f mm3 and "
                 "only %.3f mm3 of paste is printed over it (%.0f %%). %d of %d via(s) in "
                 "a land are over half the deposit"
                 % (name, barrel, paste, 100 * r, len(bad), len(found)))]
    return [("via in land", True,
             "%d via(s) sit in a pasted land and the thirstiest, %s, can take %.0f %% of "
             "the paste printed over it -- under half, so the joint still forms"
             % (len(found), name, 100 * r))]


# ── A16: nothing sees more than it is rated for ──────────────────────────────────────
# Two pieces of data the board supplies, and NEITHER is a constant in here:
#   quality.net_volts  net (or fnmatch pattern) -> the WORST CASE that net reaches
#   quality.pin_volts  ref / ref.pin / value / footprint (or pattern) -> what the part is
#                      rated for, with `src` saying where the number was read
# A capacitor whose BOM value carries the usual voltage qualifier ("10u/25V") states its
# own rating there and needs no entry.
VALUE_VOLTS = re.compile(r"/\s*(\d+(?:\.\d+)?)\s*V\b", re.I)
NO_RATING = ("none", "n/a", "na", "-")          # "no rating in this quantity" (+ a why)


def _vnum(x):
    """A declared voltage: a float, the string "none" (no rating in this quantity), or
    None for 'not stated / unreadable'."""
    if isinstance(x, str) and x.strip().lower() in NO_RATING:
        return "none"
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _match_key(keys, name):
    """The declaration key that governs `name`: an exact key, else the fnmatch pattern with
    the most literal characters (so "U1" beats "U*", and "VBAT_LVL" beats "VBAT*")."""
    if name in keys:
        return name
    hits = [k for k in keys if any(c in k for c in "*?[") and fnmatch.fnmatchcase(name, k)]
    return max(hits, key=lambda k: (len(re.sub(r"[*?\[\]]", "", k)), k)) if hits else None


def _pin_rating(ctx, pv, ref, num):
    """(max, peak, src, why, where) for one pin, or None when nothing states a rating.
    `max`/`peak` are floats or the string "none". Resolution order: ref.pin, ref, value,
    footprint -- exact before pattern at each step -- then the part's own BOM value."""
    fp = ctx.fps[ref]
    value = fp.GetValue() or ""
    fpname = fp.GetFPIDAsString().split(":")[-1]
    ent = where = None
    for cand in ("%s.%s" % (ref, num), ref, value, fpname):
        k = _match_key(list(pv), cand)
        if k is not None:
            ent, where = pv[k], "quality.pin_volts[%r]" % k
            break
    if ent is None:
        m = VALUE_VOLTS.search(value)
        if not m:
            return None
        v = float(m.group(1))
        return (v, v, "the part's own BOM value %r" % value, "", "the value text", None)
    spec = dict(ent) if isinstance(ent, dict) else {"max": ent}
    pins = spec.pop("pins", None) or {}
    pk = _match_key(list(pins), str(num))
    if pk is not None:
        sub = pins[pk]
        spec.update(sub if isinstance(sub, dict) else {"max": sub})
        where += "[pins][%r]" % pk
    return (_vnum(spec.get("max")), _vnum(spec.get("peak", spec.get("max"))),
            spec.get("src", ""), spec.get("why", ""), where, spec.get("accepted"))


def _tie_parent(ctx, keys, net):
    """(key, net, [tie refs]) when `net` reaches a declared net through net ties (NT*), else None.

    A net tie is copper, not a part: the nets on its two sides are one conductor and reach one
    voltage. A Kelvin rail (PB_VCC_K) is born of a tie on its parent (PB_VCC), and asking for
    its net_volts again would be asking the same question twice -- and every future tie would
    FAIL A16 until someone remembered to copy the line (lead 2026-11-21). Walked breadth-first,
    so a chain of ties inherits from the nearest declared net."""
    seen, todo = {net}, [(net, [])]
    while todo:
        n, path = todo.pop(0)
        for ref, _num, _p in ctx.by_net.get(n, ()):
            if not is_net_tie(ref):
                continue
            for q in ctx.fps[ref].Pads():
                m = q.GetNetname()
                if not m or m in seen:
                    continue
                seen.add(m)
                k = _match_key(keys, m)
                if k is not None:
                    return k, m, path + [ref]
                todo.append((m, path + [ref]))
    return None


ACCEPT_FIELDS = ("v", "by", "date", "why")


def _accepted(acc, v):
    """(ok, text) for an `accepted` entry on a pin over its steady rating. An acceptance
    is a PERSON's decision to run a part over its maker's number, bounded to a stated
    voltage: who, when, why, and up to how many volts. It is not a waiver -- the rule
    stays hard, an entry missing a field or exceeded by the net fails exactly as before,
    and every run prints it and counts it."""
    if not isinstance(acc, dict):
        return False, "its `accepted` is not a dict of %s" % ", ".join(ACCEPT_FIELDS)
    miss = [k for k in ACCEPT_FIELDS if not str(acc.get(k, "")).strip()]
    if miss:
        return False, "its `accepted` entry lacks %s" % ", ".join(miss)
    lim = _vnum(acc["v"])
    if not isinstance(lim, float):
        return False, "its `accepted` entry's `v` is not a number"
    if v > lim:
        return False, "it is accepted only up to %.4g V" % lim
    return True, ("ACCEPTED up to %.4g V by %s on %s: %s"
                  % (lim, acc["by"], acc["date"], acc["why"]))


@rule("A16")
def pin_voltage_ratings(ctx):
    """Every net's worst-case voltage against the rating of every pin on it. A net at 0 V
    has nothing to exceed and its pins are not graded; everything else is."""
    out = []
    decl = ctx.q.get("net_volts") or {}
    pv = ctx.q.get("pin_volts") or {}
    nets = sorted(n for n in ctx.by_net if n)
    npins = sum(len({(r, n) for r, n, _p in ctx.by_net[x]}) for x in nets)
    if not nets:
        return [(ctx.name, None, "no named net on this board")]
    if not decl:
        out.append((ctx.name, False,
                    "%s declares no quality.net_volts, so not one net has a worst-case "
                    "voltage and A16 can make NO CLAIM about the %d pin(s) on its %d "
                    "net(s). That is an unmade check, not a clean board"
                    % (ctx.name, npins, len(nets))))
    priced = graded = rated = unratable = accepted = 0
    margins = []
    for net in nets:
        pads = sorted({(r, n) for r, n, _p in ctx.by_net[net]},
                      key=lambda t: _nat("%s.%s" % t))
        key = _match_key(list(decl), net)
        how = None
        if key is None:
            tp = _tie_parent(ctx, list(decl), net)
            if tp is not None:
                key, how = tp[0], "inherited from %s through net tie %s" % (tp[1], "/".join(tp[2]))
        if key is None:
            if decl:
                out.append((net, False,
                            "no worst-case voltage is declared for net %s (%d pin(s)): say "
                            "in quality.net_volts what this net actually reaches -- a fresh "
                            "pack, a supply's tolerance, a clamp -- not its nominal"
                            % (net, len(pads))))
            continue
        spec = dict(decl[key]) if isinstance(decl[key], dict) else {"v": decl[key]}
        v, peak = _vnum(spec.get("v")), _vnum(spec.get("peak", spec.get("v")))
        if not isinstance(v, float) or not isinstance(peak, float):
            out.append((net, False, "quality.net_volts[%r] does not give a number for net "
                                    "%s: %r" % (key, net, decl[key])))
            continue
        how = how or ("declared" if key == net else "declared by %r" % key)
        if max(v, peak) <= 0.0:
            out.append((net, True, "%s at %.3g V: nothing to exceed, so its %d pin(s) are "
                                   "not graded (%s)" % (net, v, len(pads), how)))
            continue
        out.append((net, True, "%s: %.4g V%s (%s)"
                    % (net, v, " steady, %.4g V transient" % peak if peak != v else "", how)))
        for ref, num in pads:
            if is_net_tie(ref):
                continue            # a net tie is copper (see _tie_parent): no part to rate
            priced += 1
            sub = "%s.%s" % (ref, num)
            part = ctx.fps[ref].GetValue() or ref
            r = _pin_rating(ctx, pv, ref, num)
            if r is None:
                out.append((sub, False,
                            "%s (%s) sits on %s at %.4g V and NO voltage rating is declared "
                            "for it: an unrated pin is a reading nobody has done, which is "
                            "not the same as a pin that passes. State it in "
                            "quality.pin_volts (by ref, ref.pin, value or footprint) with "
                            "where the number was read"
                            % (sub, part, net, max(v, peak))))
                continue
            graded += 1
            mx, pkv, src, why, where, acc = r
            if mx is None:
                out.append((sub, False, "%s (%s): %s states no `max` for this pin"
                            % (sub, part, where)))
                continue
            if mx == "none":
                if not str(why).strip():
                    out.append((sub, False,
                                "%s (%s) is declared to have no voltage rating and gives no "
                                "`why`: say what it is about this pin that %.4g V cannot "
                                "exceed" % (sub, part, max(v, peak))))
                    continue
                unratable += 1
                out.append((sub, True, "%s (%s) on %s: no net-to-ground rating -- %s"
                            % (sub, part, net, why)))
                continue
            if not str(src).strip():
                out.append((sub, False,
                            "%s (%s) is rated %s V by %s with no `src`: a rating is a "
                            "reading of a document, so say which one -- maker, document, "
                            "table" % (sub, part, mx, where)))
                continue
            rated += 1
            if v > mx:
                # The acceptance answers the STEADY case and nothing else: the transient
                # is still graded below against the pin's own `peak`, like any other pin's.
                a_ok, a_txt = _accepted(acc, v) if acc is not None else (False, "")
                if a_ok and pkv != "none" and peak > pkv:
                    out.append((sub, False,
                                "%s (%s) is rated %.4g V and the clamped transient on %s "
                                "reaches %.4g V: %.4g V over, for as long as the clamp "
                                "conducts (its steady case is accepted; the transient is "
                                "not part of that; rating read from %s, via %s)"
                                % (sub, part, pkv, net, peak, peak - pkv, src, where)))
                    continue
                if a_ok:
                    accepted += 1
                    out.append((sub, True,
                                "%s (%s) on %s: %.4g V against %.4g V rated, OVER ITS "
                                "RATING by %.3g V and %s (rating read from %s, via %s)"
                                % (sub, part, net, v, mx, v - mx, a_txt, src, where)))
                    continue
                out.append((sub, False,
                            "%s (%s) is rated %.4g V and the steady-state worst case on %s "
                            "is %.4g V: the pin is over its rating whenever the board is on "
                            "(rating read from %s, via %s)%s"
                            % (sub, part, mx, net, v, src, where,
                               "; " + a_txt if a_txt else "")))
                continue
            if pkv == "none":
                out.append((sub, True,
                            "%s (%s): %.4g V steady against %.4g V rated, and the %.4g V "
                            "transient is not graded -- %s"
                            % (sub, part, v, mx, peak, why or "no transient rating declared")))
                margins.append((mx - v, sub, part, mx, v, net))
                continue
            if peak > pkv:
                out.append((sub, False,
                            "%s (%s) is rated %.4g V and the clamped transient on %s reaches "
                            "%.4g V: %.4g V over, for as long as the clamp conducts (rating "
                            "read from %s, via %s)"
                            % (sub, part, pkv, net, peak, peak - pkv, src, where)))
                continue
            margins.append((mx - v, sub, part, mx, v, net))
            out.append((sub, True, "%s (%s) on %s: %.4g V against %.4g V rated%s"
                        % (sub, part, net, max(v, peak), mx,
                           ", %.4g V transient against %.4g V" % (peak, pkv)
                           if peak != v else "")))
    if priced and not rated:
        out.append((ctx.name, False,
                    "not one of the %d pin(s) on a live net has a NUMBER to be judged "
                    "against: no part on this board states a voltage rating, so A16 can "
                    "make NO CLAIM about any of them. Declare them in quality.pin_volts "
                    "(%d pin(s) have a declaration of some kind)" % (priced, graded)))
    if margins:
        m = min(margins)
        out.append(("margin", None,
                    "%d pin(s) graded, %d of them against a number; the tightest is %s (%s) "
                    "on %s -- %.4g V of steady-state margin at %.4g V rated%s"
                    % (graded, rated, m[1], m[2], m[5], m[0], m[3],
                       "; %d pin(s) declared to have no net-to-ground rating, each with a "
                       "reason" % unratable if unratable else "")))
    if accepted:
        out.append(("accepted", None,
                    "%d pin(s) run OVER their steady rating on a signed acceptance, each "
                    "printed above with who, when, why and up to what voltage" % accepted))
    return out


# ── which manual rules a board cannot need ───────────────────────────────────────────
# A manual rule about a kind of circuit is signed BY THE SCRIPT when the board has none of
# the parts that make that circuit, so a passive board is not asked thirty questions about
# regulators. Conservative on purpose: absence of the part, never a guess about its use.
# A signature in the board's notes always wins.
# ── A17: every connector is labelled on the side it is plugged from ──────────────────
LABEL_REACH = 6.0       # mm from a connector's courtyard to the nearest edge of its ink
DOT_MAX = 1.2           # mm: a silk circle this small or smaller is a mark, not an outline


def _names_net(word, net, aliases):
    """Is `word` a name for `net`? Its own name, a word the board gave it (`silk_labels`,
    `silk_short`), or a CONTRACTION of either: the word's letters and digits, in order,
    inside the name's ("G" for GND, "24" for +24V, "H" for CAN_A_H, "CK" for UI_SCLK).
    Ink that merely lies beside a contact -- the board's name, a test pad's label --
    is not one."""
    w = re.sub(r"[^A-Z0-9]", "", word.upper())
    if not w:
        return False
    for name in [net] + [a for a in aliases if a]:
        it = iter(re.sub(r"[^A-Z0-9]", "", name.upper()))
        if all(ch in it for ch in w):
            return True
    return False


def _glyph_ink(pcbnew, board, t, cache, bleed=0.0):
    """(thinnest ink mm, its glyph) of outline-font text `t`, or (None, None).

    Each distinct glyph is drawn alone in t's face, size and style, its ink taken as a
    polygon, and eroded (round corners) in a binary search for the smallest radius at
    which the polygon's shape changes -- an outline more or fewer, a hole more or fewer.
    The thinnest ink is twice that. `cache` is shared across the board's texts, keyed on
    everything that shapes a glyph."""
    err = pcbnew.FromMM(0.002)

    def topo(ps):
        return ps.OutlineCount(), sum(ps.HoleCount(i) for i in range(ps.OutlineCount()))

    def eroded(ps, r):
        c = pcbnew.SHAPE_POLY_SET(ps)
        c.Inflate(-r, pcbnew.CORNER_STRATEGY_ROUND_ALL_CORNERS, err)
        return c

    def thinnest(ps):
        base = topo(ps)
        if not base[0]:
            return None
        lo, hi = 0, pcbnew.FromMM(0.5)
        if topo(eroded(ps, hi)) == base:
            return None
        while hi - lo > pcbnew.FromMM(0.0005):
            mid = (lo + hi) // 2
            if topo(eroded(ps, mid)) == base:
                lo = mid
            else:
                hi = mid
        return 2.0 * pcbnew.ToMM(lo)

    try:
        text = t.GetShownText(False)
    except Exception:                   # noqa: BLE001
        text = t.GetText() or ""
    best = (None, None)
    for ch in sorted(set(text)):
        if ch.isspace():
            continue
        key = (t.GetFontName(), t.GetTextWidth(), t.GetTextHeight(), t.IsBold(),
               t.IsItalic(), ch, bleed)
        if key not in cache:
            try:
                g = pcbnew.PCB_TEXT(board)
                g.SetAttributes(t)
                g.SetText(ch)
                g.SetLayer(pcbnew.F_SilkS)
                ps = pcbnew.SHAPE_POLY_SET()
                g.TransformTextToPolySet(ps, 0, err, pcbnew.ERROR_INSIDE)
                ps.Simplify()
                # a bleed adds 2 x bleed to every STROKE. Measured on the unbled glyph
                # and added, not by eroding the bled one: growing a glyph closes its
                # hairline gaps ('9' at 1.5: tail onto bowl), and the bridge that makes
                # reads as 0.043 mm "ink" that is no stroke of the letter.
                w0 = thinnest(ps)
                cache[key] = None if w0 is None else w0 + 2.0 * bleed
            except Exception:           # noqa: BLE001
                cache[key] = None
        w = cache[key]
        if w is not None and (best[0] is None or w < best[0]):
            best = (w, ch)
    return best


def _silk_ink(ctx):
    """{back: {"texts": [(string, (x, y), (x0, y0, x1, y1))], "dots": [(x, y)]}} -- every
    printed text and every small filled circle on each silk layer, in mm."""
    ink = {False: {"texts": [], "dots": []}, True: {"texts": [], "dots": []}}
    side = {pcbnew.F_SilkS: False, pcbnew.B_SilkS: True}

    def add(item, string):
        if item.GetLayer() not in side or not string.strip():
            return
        b = item.GetBoundingBox()
        box = (MM(b.GetLeft()), MM(b.GetTop()), MM(b.GetRight()), MM(b.GetBottom()))
        ink[side[item.GetLayer()]]["texts"].append(
            (string, ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0), box))

    for d in ctx.board.GetDrawings():
        if d.GetClass() == "PCB_TEXT":
            add(d, d.GetText())
        elif (d.GetClass() == "PCB_SHAPE" and d.GetLayer() in side
              and d.GetShape() == pcbnew.SHAPE_T_CIRCLE and MM(d.GetRadius()) * 2 <= DOT_MAX):
            c = d.GetCenter()
            ink[side[d.GetLayer()]]["dots"].append((MM(c.x), MM(c.y)))
    for ref, fp in ctx.fps.items():
        if fp.Reference().IsVisible():
            add(fp.Reference(), ref)
        for g in fp.GraphicalItems():
            if g.GetClass() == "PCB_TEXT" and g.IsVisible():
                add(g, g.GetText().replace("${REFERENCE}", ref))
    return ink


def _box_gap(a, b):
    """Clear distance between two boxes (x0, y0, x1, y1); 0 where they touch or overlap."""
    return math.hypot(max(a[0] - b[2], 0.0, b[0] - a[2]), max(a[1] - b[3], 0.0, b[1] - a[3]))


@rule("A18")
def silk_prints_as_drawn(ctx):
    """Nothing is drawn on the silkscreen that the solder mask will clip away.

    ⚠ THE RULE IS THE OWNER'S AND IT IS ABOUT HONESTY, NOT TIDINESS: the design
    must not show a letter that is missing on the real board. A fab prints silk and
    then opens the mask, and ink over an opening is removed -- so a designator half
    over a neighbour's pad is drawn in full in every render, plot and review, and
    arrives with a letter gone.

    ⚠ WHY NOTHING CAUGHT IT FOR SO LONG, which is the part worth keeping. A12 had
    measured silk for HEIGHT and STROKE since the beginning and said nothing about
    position, and the one position claim anybody made -- 'the fitter holds 0.20 mm to
    any mask opening' -- was TRUE of the objects the fitter places and silent about
    the rest. A footprint's reference designator arrives with the land, from whoever
    drew it, and went onto the board untouched. One class of silk was fitted, another
    was not, and a sign-off read the first and asserted the board. The same shape as
    A1 waving a pour through and A15 reading one segment at a time.

    THERE IS NO DECLARATION FOR THIS RULE, deliberately. Every other hard rule here
    can be signed for with a measurement and a reason, because every other one is a
    judgement about whether something is good enough. This one is not: ink over an
    opening is not printed, full stop, so a declaration would be signing that the
    plot may lie about what arrives. The escape is to move the object to .Fab -- the
    assembly drawing, which is where something nobody can see once the board is
    populated belongs -- and silkfit does that automatically for anything it cannot
    place. `strip_silk` does it for footprint graphics.
    """
    try:
        # by path, not relatively: quality.py runs as a script too (see layout.py)
        _here = os.path.dirname(os.path.abspath(__file__))
        if _here not in sys.path:
            sys.path.insert(0, _here)
        import silkfit
    except Exception as e:                                  # noqa: BLE001
        # ⚠ FAIL, NOT None, AND THE CAREFUL HANDLER WAS WEAKER THAN NO HANDLER.
        # ok=None renders as a "note": counted in neither fails nor opens, printed
        # with "ok" in the margin. So the ONE rule here with no declaration
        # mechanism -- because ink over a mask opening is not printed, and signing
        # for it would be signing that the plot may lie -- had an accidental waiver
        # that no other rule has: break silkfit and every board ships green at
        # "0 FAIL, 0 OPEN". Letting the exception ESCAPE was already correct, since
        # run()'s own handler turns a broken check into a FAIL. A check that could
        # not run has not passed.
        return [("silk clipped", False,
                 "silkfit is not importable (%s), so this board's silk CANNOT be "
                 "graded -- and ungraded silk is silk nobody has checked for "
                 "clipping" % type(e).__name__)]
    try:
        bad = silkfit.clipped(ctx.board, pcbnew=pcbnew)
    except Exception as e:                                  # noqa: BLE001
        # FAIL for the reason given on the import handler above.
        return [("silk clipped", False,
                 "the check itself failed, so NOTHING on this board is graded: "
                 "%s: %s" % (type(e).__name__, e))]
    n_silk = 0
    for fp in ctx.fps.values():
        for f in fp.GetFields():
            if f.IsVisible() and f.GetLayer() in (pcbnew.F_SilkS, pcbnew.B_SilkS):
                n_silk += 1
        for g in fp.GraphicalItems():
            if g.GetLayer() in (pcbnew.F_SilkS, pcbnew.B_SilkS):
                n_silk += 1
    if not bad:
        return [("silk clipped", True,
                 "every one of the %d silk object(s) on this board prints as drawn: "
                 "none overlaps a solder-mask opening" % n_silk)]
    worst = bad[0]
    return [("silk clipped", False,
             "%d of %d silk object(s) will be clipped by the solder mask or the board "
            "outline and so are "
             "drawn but not printed; the worst is %s, losing %.4f mm2 at (%.2f, %.2f)"
             % (len(bad), n_silk, worst[0], worst[1], worst[2][0], worst[2][1]))]


def _labeller():
    """cadkit/kicad_silk.py, by path: quality.py runs as a script too (see layout.py)."""
    up = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if up not in sys.path:
        sys.path.insert(0, up)
    import kicad_silk
    return kicad_silk


@rule("A19")
def silk_says_what_it_spells(ctx):
    """Every character printed in an outline font is one somebody has looked at, drawn.

    ⚠ THE TEXT OBJECT IS NOT THE INK. A display face draws ornaments on ordinary code
    points, and the board, the netlist, the plot's own text and every rule here go on
    saying "+5V" while the fab prints "TH5V" -- found by a person reading a gerber,
    after five boards had passed. Nothing scripted can read a glyph, so the rule is
    about the RECORD: the labeller writes down the family it lettered in and the
    characters verified in it (`<board>.silk.json`, from the face's `glyphs`), and this
    holds every printed text to that list. No declaration: an unverified character is
    looked at and listed, or redrawn, or the label is reworded.
    """
    faced = []
    texts = [d for d in ctx.board.GetDrawings() if d.GetClass() == "PCB_TEXT"]
    texts += [f for fp in ctx.fps.values() for f in fp.GetFields() if f.IsVisible()]
    for t in texts:
        if t.GetLayer() in (pcbnew.F_SilkS, pcbnew.B_SilkS) and t.GetFontName():
            faced.append(t)
    if not faced:
        return [("silk glyphs", True,
                 "every silk text is in KiCad's stroke font, which draws each character "
                 "as itself")]
    try:
        with open(ctx.stem + ".silk.json", encoding="utf-8") as fh:
            rec = json.load(fh)
    except (OSError, ValueError):
        rec = {}
    fams = sorted({t.GetFontName() for t in faced})
    if not rec.get("glyphs") or fams != [rec.get("family")]:
        return [("silk glyphs", False,
                 "%d silk text(s) are in %s, and the labeller's record of the face it "
                 "lettered in (%s.silk.json) %s -- so no character on this board is "
                 "verified as drawn" % (len(faced), " / ".join(fams), ctx.name,
                                        "names %r" % rec.get("family") if rec.get("glyphs")
                                        else "lists no verified characters"))]
    try:
        bad = _labeller().unverified_glyphs(ctx.board, rec["glyphs"])
    except Exception as e:                                  # noqa: BLE001
        return [("silk glyphs", None, "the check itself failed: %s: %s"
                 % (type(e).__name__, e))]
    if bad:
        return [("silk glyphs", False,
                 "%d silk text(s) use a character not verified as drawn in %s: %s"
                 % (len(bad), fams[0], ", ".join("%r in %r" % (c, s) for s, c in bad[:8])))]
    return [("silk glyphs", True,
             "all %d silk text(s) in %s use only the %d characters verified as drawn in it"
             % (len(faced), fams[0], len(set(rec["glyphs"]))))]


@rule("A20")
def pinout_not_read_as_pin_labels(ctx):
    """No pinout LIST lies along a row of connector pins, where each line is read as the
    label of the pin it happens to sit beside.

    ⚠ RIGHT AS A LIST, WRONG BY POSITION. A block headed "J7" with "1 GND / 2 24V / 3 SW"
    is correct text. Turned so its lines step along the pad row, half a millimetre from
    the tails, at a line pitch within a few percent of the connector's, "1 GND" sits
    under the 24 V pin of a power connector -- and a person with a meter probe reads the
    board by position. A17 saw a pinout on the connector's side and passed it. Within
    3 mm of ANY connector's pads (its own or a neighbour's) a block's lines must step
    AWAY from the row; a word per way, each on its own pin, is the registered form and
    is not a block. No declaration: the labeller lays it elsewhere or not at all, and
    then A17 says what is missing.
    """
    try:
        bad = _labeller().misregistered(ctx.board)
    except Exception as e:                                  # noqa: BLE001
        return [("pinout position", None, "the check itself failed: %s: %s"
                 % (type(e).__name__, e))]
    if bad:
        return [("pinout position", False,
                 "%d pinout block(s) lie along a connector's pad row within 3 mm and "
                 "will be read as labels for those pins: %s"
                 % (len(bad), ", ".join("%s's list along %s" % (a, b) if a != b else
                                        "%s's list along its own pins" % a
                                        for a, b in bad)))]
    return [("pinout position", True,
             "no pinout block lies along a connector's pad row within 3 mm")]


@rule("A21")
def no_via_under_a_slug(ctx):
    """No via of another net stands under the largest exposed slug a part may arrive with.

    The land is the slug's NOMINAL size; the slug has a tolerance and is bare metal at
    the land's potential. notes["slug_max"] = {ref: (largest side in mm, source)} states
    it; undeclared, the land itself is taken and the pass says so.
    """
    out = []
    decl = ctx.notes.get("slug_max", {}) or {}
    vias = [v for v in ctx.board.GetTracks() if v.GetClass() == "PCB_VIA"]
    for ref in sorted(ctx.fps):
        fp = ctx.fps[ref]
        if not re.search(r"[0-9]EP|_EP[0-9]|-EP", fp.GetFPIDAsString().split(":")[-1]):
            continue
        smd = [p for p in fp.Pads() if p.GetNumber() and p.GetAttribute() == pcbnew.PAD_ATTRIB_SMD]
        if not smd:
            continue
        ep = max(smd, key=lambda p: p.GetSize().x * p.GetSize().y)
        bb = ep.GetBoundingBox()
        hx, hy = MM(bb.GetWidth()) / 2.0, MM(bb.GetHeight()) / 2.0
        said = ref in decl
        if said:
            hx = hy = max(hx, hy, float(decl[ref][0]) / 2.0)
        c = ep.GetPosition()
        bad = []
        for v in vias:
            if v.GetNetname() == ep.GetNetname():
                continue
            r = _via_dia(v) / 2.0
            dx, dy = abs(MM(v.GetPosition().x - c.x)), abs(MM(v.GetPosition().y - c.y))
            if dx < hx + r and dy < hy + r:
                bad.append("%s (%.2f mm inside)" % (v.GetNetname() or "no net",
                                                    min(hx + r - dx, hy + r - dy)))
        what = ("its slug's largest %.2f mm (%s)" % (2 * hx, decl[ref][1]) if said else
                "its %.1f x %.1f land (no slug_max declared: the land is taken as the slug)"
                % (2 * hx, 2 * hy))
        if bad:
            out.append((ref, False, "%s: %d via(s) of another net under %s, with solder mask "
                                    "alone between them and a slug on %s: %s"
                        % (ref, len(bad), what, ep.GetNetname(), ", ".join(sorted(bad)))))
        else:
            out.append((ref, True, "%s: no via of another net under %s" % (ref, what)))
    return out


@rule("A22")
def no_data_way_beside_power(ctx):
    """On a wire-to-board connector no way that carries a signal stands next to a way
    that carries a supply rail.

    Two faults put neighbours together: a strand or a whisker between two crimps in the
    housing, and a contact pushed into the next cavity when the lead is made. Ground
    beside power is a blown fuse; a 3.3 V pin beside 24 V is a dead part somewhere down
    the lead. Ways are read in pad-number order off wire-to-board footprints (JST, Molex
    and their like); a way with no net, or one named as not connected, is nothing.
    """
    out = []
    fam = re.compile(ctx.q.get("lead_footprints", r"JST|Molex|Hirose_DF|TE_|Wuerth_WR"), re.I)
    for ref in sorted(ctx.fps, key=_nat):
        fp = ctx.fps[ref]
        if not fam.search(fp.GetFPIDAsString().split(":")[-1]):
            continue
        ways = {}
        for p in fp.Pads():
            if p.GetNumber().isdigit():
                ways.setdefault(int(p.GetNumber()), p.GetNetname())
        bad = []
        for n in sorted(ways):
            a, b = ways[n], ways.get(n + 1)
            if b is None:
                continue
            for pw, sig, npw, nsig in ((a, b, n, n + 1), (b, a, n + 1, n)):
                if (pw in ctx.power and sig and sig not in ctx.power
                        and sig not in ctx.grounds and not NOT_CONNECTED.search(sig)):
                    bad.append("way %d (%s) beside way %d (%s)" % (nsig, sig, npw, pw))
        if bad:
            out.append((ref, False, "%s: %s" % (ref, "; ".join(bad))))
        elif any(w in ctx.power for w in ways.values()):
            out.append((ref, True, "%s: %d ways, every way beside a supply is ground, a "
                                   "supply or empty" % (ref, len(ways))))
    return out


@rule("A23")
def closure_detours(ctx):
    """No net is joined by a closure much longer than the gap it closes.

    close_last.py writes each closure it lays to <stem>.closures.json: the two ends it
    joined, the straight distance between them and the track it laid. A record whose copper
    is not on this board any more (an attempt put back, prune_closures, an eco move) is
    skipped. A closure fails when it is longer than `closure_ratio` (default 1.5) times its
    gap AND more than `closure_excess` mm (default 10) longer than it: a 3 mm hop round a
    0.5 mm pad is not a detour, 38 mm of supply across a 2.4 mm gap is.
    """
    try:
        with open(ctx.stem + ".closures.json", encoding="utf-8") as fh:
            recs = json.load(fh)
    except (OSError, ValueError):
        return [("-", None, "no closures.json: close_last laid nothing on this board")]
    ratio = float(ctx.q.get("closure_ratio", 1.5))
    excess = float(ctx.q.get("closure_excess", 10.0))
    # per-net BOUNDED limits: {"NET": {"ratio": 2.0, "max_mm": 50, "why": "..."}} -- a net
    # whose closure passes inside them passes with the reason printed; past either bound it
    # fails as any other net. Unlike a waiver, it cannot pass an unbounded detour.
    per_net = ctx.q.get("closure_limits", {}) or {}
    have = collections.defaultdict(set)
    for t in ctx.board.GetTracks():
        if t.GetClass() == "PCB_VIA":
            continue
        a, b = t.GetStart(), t.GetEnd()
        k = [(round(pcbnew.ToMM(a.x), 3), round(pcbnew.ToMM(a.y), 3)),
             (round(pcbnew.ToMM(b.x), 3), round(pcbnew.ToMM(b.y), 3))]
        have[(t.GetNetname(), t.GetLayerName())].add(tuple(sorted(k)))
    out = []
    for r in recs:
        segs = r.get("tracks") or []
        if not segs:
            continue
        found = sum(1 for L, x0, y0, x1, y1 in segs
                    if tuple(sorted([(round(x0, 3), round(y0, 3)), (round(x1, 3), round(y1, 3))]))
                    in have[(r["net"], L)])
        if found * 2 < len(segs):
            continue
        gap, length = float(r["gap"]), float(r["length"])
        subject = r["net"]
        where = _where(ctx, r["a"])
        lim = per_net.get(r["net"])
        if lim is not None:
            if not str(lim.get("why", "")).strip():
                out.append((subject, False, "%s has closure_limits but no reason" % r["net"]))
                continue
            if (length <= float(lim["ratio"]) * gap + 1e-9
                  and length <= float(lim["max_mm"]) + 1e-9):
                out.append((subject, None, "%s: %.1f mm across %.1f mm (%.1fx), inside its own "
                            "limits (%.1fx, %.0f mm) -- %s" % (r["net"], length, gap,
                                                              length / max(gap, 0.01),
                                                              float(lim["ratio"]),
                                                              float(lim["max_mm"]), lim["why"])))
                continue
            else:
                out.append((subject, False,
                            "%s is closed by %.1f mm of track across a %.1f mm gap %s (%.1fx), "
                            "past its own closure_limits (%.1fx, %.0f mm)"
                            % (r["net"], length, gap, where, length / max(gap, 0.01),
                               float(lim["ratio"]), float(lim["max_mm"]))))
                continue
        if length > ratio * gap and length - gap > excess:
            out.append((subject, False,
                        "%s is closed by %.1f mm of track across a %.1f mm gap %s (%.1fx; the "
                        "limit is %.1fx or %.0f mm over)" % (r["net"], length, gap, where,
                                                             length / max(gap, 0.01), ratio,
                                                             excess)))
        else:
            out.append((subject, True, "%s: %.1f mm across %.1f mm" % (r["net"], length, gap)))
    if not out:
        out.append(("-", None, "no closure laid by close_last is on this board"))
    return out


@rule("A25")
def isolation_barrier(ctx):
    """quality.isolation: the isolated domain is reached from its ground only through the
    barrier parts (netlist), keeps moat_mm from every other net's copper on every layer
    (copper), and the smallest gap is reported (creepage). PCB_QUALITY.md A25."""
    iso = ctx.q.get("isolation")
    if not iso:
        return []
    rows = []
    dom_gnd, barrier = iso["ground"], set(iso.get("barrier", ()))
    moat = float(iso.get("moat_mm", 1.0))
    # 1. the netlist flood, barrier parts excluded
    part_nets = collections.defaultdict(set)
    for net, pads in ctx.by_net.items():
        for ref, _n, _p in pads:
            part_nets[ref].add(net)
    parent = {dom_gnd: None}
    todo = [dom_gnd]
    while todo:
        net = todo.pop()
        for ref, _n, _p in ctx.by_net.get(net, ()):
            if ref in barrier:
                continue
            for nxt in part_nets[ref]:
                if nxt not in parent:
                    parent[nxt] = (ref, net)
                    todo.append(nxt)
    domain = set(parent)
    leaks = sorted(n for n in domain if n in ctx.grounds and n != dom_gnd)
    for g in leaks:
        path, n = [], g
        while parent[n]:
            ref, prev = parent[n]
            path.append("%s -> %s" % (ref, n))
            n = prev
        rows.append((g, False, "the isolated domain (%s) reaches %s without a barrier part: "
                     "%s -> %s. A part bridges the barrier"
                     % (dom_gnd, g, dom_gnd, " -> ".join(reversed(path)))))
    for ref in sorted(barrier):
        nets = part_nets.get(ref, set())
        if not (nets & domain and nets - domain):
            rows.append((ref, False, "barrier part %s does not have pads on both sides of the "
                         "barrier (domain %s, other %s)" % (ref, sorted(nets & domain)[:3],
                                                            sorted(nets - domain)[:3])))
    if leaks:
        return rows                       # the copper sides mean nothing while the nets join
    # 2 / 3. the copper, layer by layer
    err = pcbnew.FromMM(0.005)
    corner = pcbnew.CORNER_STRATEGY_ROUND_ALL_CORNERS

    def part_pads(layer):
        """{barrier ref: (its domain-side pads, its other-side pads)} on this layer"""
        out = {}
        for fp in ctx.board.GetFootprints():
            if fp.GetReference() not in barrier:
                continue
            d_, o_ = pcbnew.SHAPE_POLY_SET(), pcbnew.SHAPE_POLY_SET()
            for pad in fp.Pads():
                if pad.IsOnLayer(layer) and pad.GetNetname():
                    pad.TransformShapeToPolygon(d_ if pad.GetNetname() in domain else o_,
                                                layer, 0, err, pcbnew.ERROR_INSIDE)
            out[fp.GetReference()] = (d_, o_)
        return out

    def sets(layer):
        dom, oth, dom_b, oth_b = (pcbnew.SHAPE_POLY_SET() for _ in range(4))
        for tr in ctx.board.GetTracks():
            if tr.IsOnLayer(layer) and tr.GetNetname():
                tr.TransformShapeToPolygon(dom if tr.GetNetname() in domain else oth,
                                           layer, 0, err, pcbnew.ERROR_INSIDE)
        for fp in ctx.board.GetFootprints():
            bar = fp.GetReference() in barrier
            for pad in fp.Pads():
                if not pad.IsOnLayer(layer) or not pad.GetNetname():
                    continue
                side = pad.GetNetname() in domain
                tgt = (dom_b if side else oth_b) if bar else (dom if side else oth)
                pad.TransformShapeToPolygon(tgt, layer, 0, err, pcbnew.ERROR_INSIDE)
        for z in ctx.board.Zones():
            if z.IsOnLayer(layer) and z.GetNetname() and not z.GetIsRuleArea():
                (dom if z.GetNetname() in domain else oth).BooleanAdd(
                    z.GetFilledPolysList(layer))
        return dom, oth, dom_b, oth_b

    def touches(a, b, gap):
        if a.OutlineCount() == 0 or b.OutlineCount() == 0:
            return False
        x = pcbnew.SHAPE_POLY_SET(a)
        if gap > 0:
            x.Inflate(pcbnew.FromMM(gap), corner, err)
        x.BooleanIntersection(b)
        return x.Area() > 1e3            # nm^2: past rounding

    def min_gap(pairs, hi=5.0):
        if not any(touches(a, b, hi) for a, b in pairs):
            return None                  # nothing within hi
        if any(touches(a, b, 0.0) for a, b in pairs):
            return 0.0
        lo = 0.0
        for _ in range(9):
            mid = (lo + hi) / 2
            if any(touches(a, b, mid) for a, b in pairs):
                hi = mid
            else:
                lo = mid
        return hi

    gaps = {}
    for layer in ctx.board.GetEnabledLayers().CuStack():
        dom, oth, dom_b, oth_b = sets(layer)
        # a barrier part's own side-1 / side-2 pads (dom_b vs oth_b) are its rating, not ours
        g = min_gap([(dom, oth)])
        # ⚠ AND SO IS WHAT THEY CARRY (output_board mK, 2026-11-13; lead: the moat is ground-
        # loop and noise separation, not safety creepage, so the part's pin pitch IS the
        # barrier there). U30, the B0509S, is THT at 2.54: the AGND pour joins its pin 3 and
        # fills round it, and so stood 0.90 from pin 2 on In1 and B.Cu -- the module's own
        # pin gap, reported as copper in the moat. A barrier part's pad is judged against
        # the domain's copper (and its domain-side pad against everyone else's) at the
        # smaller of the moat and that part's own pin-to-pin gap on the layer.
        for ref, (pd, po) in part_pads(layer).items():
            own = min_gap([(pd, po)])
            lim = moat if own is None else min(moat, own)
            for a_, b_ in ((dom, po), (pd, oth)):
                gp = min_gap([(a_, b_)])
                if gp is not None and gp < lim - 0.01:
                    g = gp if g is None else min(g, gp)
        name = ctx.board.GetLayerName(layer)
        gaps[name] = g
        if g is not None and g < moat - 0.01:
            # where: each piece of other-net copper inside the moat, with its net
            spots = []
            band = pcbnew.SHAPE_POLY_SET(dom)
            band.Inflate(pcbnew.FromMM(moat - 0.01), corner, err)
            band.BooleanAdd(pcbnew.SHAPE_POLY_SET(dom_b))
            for nm, items in (("track", ctx.board.GetTracks()), ("zone", ctx.board.Zones())):
                for it in items:
                    if not it.IsOnLayer(layer) or it.GetNetname() in domain or not it.GetNetname():
                        continue
                    ps = pcbnew.SHAPE_POLY_SET()
                    if nm == "zone":
                        ps = pcbnew.SHAPE_POLY_SET(it.GetFilledPolysList(layer))
                    else:
                        it.TransformShapeToPolygon(ps, layer, 0, err, pcbnew.ERROR_INSIDE)
                    ps.BooleanIntersection(band)
                    if ps.Area() > 1e3:
                        bb = ps.BBox()
                        c = (MM(bb.Centre().x), MM(bb.Centre().y))
                        spots.append("%s %s %s" % (it.GetNetname(), nm, _where(ctx, c)))
            rows.append((name, False, "on %s the isolated domain's copper comes within %.2f mm "
                         "of another net's (the moat is %.2f mm): copper is in the moat -- %s"
                         % (name, g, moat, "; ".join(spots[:6]) or "pads only")))
    need = iso.get("creepage_mm")
    shown = ", ".join("%s %s" % (k, "-" if v is None else "%.2f" % v) for k, v in gaps.items())
    found = [v for v in gaps.values() if v is not None]
    worst = min(found) if found else None
    short = need is not None and worst is not None and worst < need
    rows.append(("creepage", False if short else None,
                 "smallest gap between the isolated domain (%d nets) and everything else, per "
                 "layer (outer = creepage, inner = clearance; '-' = none within 5 mm): %s%s"
                 % (len(domain), shown, "" if need is None else "; declared need %.2f mm" % need)))
    if not any(ok is False for _s, ok, _t in rows):
        rows.insert(0, (dom_gnd, True, "isolated: %d net(s) reached from %s only through %s"
                        % (len(domain), dom_gnd, ", ".join(sorted(barrier)))))
    return rows


# ── A26-A30: power coverage, switch nodes, hot loops, gate drives, Kelvin sense pairs ──
# (lead 2026-11-21, brain_board esc10). The switch nodes of all three converters were never in
# power_paths: SW5_1 ran 20.7 mm of 0.2 mm track through In2, SW5_2 never routed, and nothing
# said so for twenty arms -- A1 only judges the paths it is given.
_SMALL_Q = re.compile(r"SOT-23|SOT-323|SOT-523|SC-70|SOT-883|SOT-363|SOT-563", re.I)
_SHUNT = re.compile(r"^\s*\d+(\.\d+)?\s*m(R|Ohm|Ω)", re.I)
_PWR_NAME = re.compile(r"^\+|VBUS|^VIN|VOUT|^V5|^V3|^VCC|^VDD|VSTBY|24V|_VCC$|^V\d", re.I)


def _power_parts_on(ctx, net):
    hits = set()
    for ref, num, _p in ctx.by_net.get(net, ()):
        fp = ctx.fps[ref]
        fpid = fp.GetFPIDAsString()
        if re.match(r"(L|FB)\d", ref):
            hits.add("inductor %s" % ref)
        if (re.match(r"Q\d", ref) and not _SMALL_Q.search(fpid) and "GATE" not in net.upper()
                and not net.upper().endswith("_G")):
            hits.add("power FET %s.%s" % (ref, num))
        if re.match(r"R\d", ref) and _SHUNT.match(fp.GetValue() or ""):
            hits.add("shunt %s (%s)" % (ref, fp.GetValue()))
        if re.match(r"F\d", ref):
            hits.add("fuse %s" % ref)
        if re.match(r"J\d", ref) and _PWR_NAME.search(net):
            hits.add("connector power pin %s.%s" % (ref, num))
    return sorted(hits)


@rule("A26")
def power_coverage(ctx):
    """Every net on an inductor or bead, a power FET's drain / source, a current shunt, a fuse or
    a connector power pin is in quality.power_paths, or in quality.power_exempt with a reason."""
    covered = {p["net"] for p in ctx.q.get("power_paths", ()) or ()}
    exempt = dict(ctx.q.get("power_exempt", {}) or {})
    out = []
    for net in sorted(ctx.by_net):
        if net in ctx.grounds or NOT_CONNECTED.search(net):
            continue
        hits = _power_parts_on(ctx, net)
        if not hits:
            continue
        if net in covered:
            out.append((net, True, "%s: in power_paths (%s)" % (net, "; ".join(hits[:3]))))
        elif net in exempt:
            ok = bool(str(exempt[net]).strip())
            out.append((net, ok, "%s: exempt -- %s" % (net, exempt[net] or "NO REASON GIVEN")))
        else:
            out.append((net, False, "%s touches %s and is not in power_paths: nothing sizes its "
                                    "copper. Declare the path (amps at the limit, cited) or exempt "
                                    "it with a reason a rule checks" % (net, "; ".join(hits[:4]))))
    return out


def _net_items(ctx, net):
    tr, vi = [], []
    for t in ctx.board.GetTracks():
        if t.GetNetname() == net:
            (vi if t.GetClass() == "PCB_VIA" else tr).append(t)
    return tr, vi


def _pad_gap_mm(a, b):
    """Edge-to-edge distance between two pads on F.Cu (mm), to 0.01."""
    sa = a.GetEffectiveShape(pcbnew.F_Cu)
    sb = b.GetEffectiveShape(pcbnew.F_Cu)
    if sa.Collide(sb, 0):
        return 0.0
    lo, hi = 0, pcbnew.FromMM(100)
    while hi - lo > pcbnew.FromMM(0.01):
        mid = (lo + hi) // 2
        if sa.Collide(sb, mid):
            hi = mid
        else:
            lo = mid
    return MM(hi)


@rule("A27")
def switch_nodes(ctx):
    """A declared switch node (power_paths switch_node) stays on F.Cu with no via, and its ends
    sit within quality.switch_node_mm (default 5) of each other, edge to edge: a switch node is
    an EMI antenna, so a long one is wrong even at full width (lead 2026-11-21)."""
    lim = float(ctx.q.get("switch_node_mm", 5.0))
    out, seen = [], set()
    for p in ctx.q.get("power_paths", ()) or ():
        if not p.get("switch_node"):
            continue
        net = p["net"]
        a = ctx.pads.get(p["from"])
        for t in p["to"]:
            b = ctx.pads.get(t)
            if a is None or b is None:
                out.append((net, False, "%s: %s or %s is not a pad on this board" % (net, p["from"], t)))
                continue
            g = _pad_gap_mm(a, b)
            out.append(("%s %s>%s" % (net, p["from"], t), g <= lim,
                        "%s %s > %s: %.1f mm edge to edge%s" % (
                            net, p["from"], t, g,
                            "" if g <= lim else " -- over %.0f mm: seat the inductor / FET at the pin" % lim)))
        if net in seen:
            continue
        seen.add(net)
        tr, vi = _net_items(ctx, net)
        off = sorted({ctx.board.GetLayerName(t.GetLayer()) for t in tr} - {"F.Cu"})
        zl = sorted({ctx.board.GetLayerName(z.GetFirstLayer()) for z in ctx.board.Zones()
                     if z.GetNetname() == net and not z.GetIsRuleArea()} - {"F.Cu"})
        ok = not vi and not off and not zl
        out.append((net + " layers", ok, "%s: %d via(s), copper on %s%s" % (
            net, len(vi), ", ".join(["F.Cu"] + off + zl),
            "" if ok else " -- a switch node stays on the parts' layer with no via")))
    return out


@rule("A28")
def hot_loops(ctx):
    """quality.hot_loops [{name, cap, pins: [supply pin, ground pin], max_mm}]: the converter's
    input / output HF cap sits on the IC's layer with each land within max_mm (default 2) of its
    pin, edge to edge -- the hot loop as tight as the switch node (TI SLVSGT7 8.4.1)."""
    out = []
    for h in ctx.q.get("hot_loops", ()) or ():
        cap, lim = h["cap"], float(h.get("max_mm", 2.0))
        fp = ctx.fps.get(cap)
        pins = [ctx.pads.get(x) for x in h["pins"]]
        if fp is None or any(p_ is None for p_ in pins):
            out.append((h["name"], False, "%s: %s or a pin of %s is not on this board"
                        % (h["name"], cap, h["pins"])))
            continue
        same = fp.GetLayer() == ctx.fps[h["pins"][0].split(".")[0]].GetLayer()
        worst = []
        for pin in pins:
            lands = [q for q in fp.Pads() if q.GetNetname() == pin.GetNetname()]
            # a pin named for its net: any pad of that part on the net is the pin (a FET's three
            # source pins are one terminal -- boost loop read Q208.1 at 4.2 with Q208.3 at 1.7)
            sib = [q for q in pin.GetParentFootprint().Pads() if q.GetNetname() == pin.GetNetname()]
            worst.append(min((_pad_gap_mm(q, t) for q in lands for t in sib), default=99.0))
        ok = same and max(worst) <= lim
        out.append((h["name"], ok, "%s: %s %s, lands %s mm from %s%s" % (
            h["name"], cap, "same layer" if same else "OTHER LAYER", "/".join("%.1f" % w for w in worst),
            "/".join(h["pins"]), "" if ok else " -- over %.1f mm or off the IC's layer" % lim)))
    return out


def _off_plane(ctx, pts, net, layer):
    L = ctx.board.GetLayerID(layer)
    fills = [z.GetFilledPolysList(L) for z in ctx.board.Zones()
             if z.GetNetname() == net and z.IsOnLayer(L) and not z.GetIsRuleArea()]
    return sum(1 for x, y in pts
               if not any(f.Contains(pcbnew.VECTOR2I(int(x), int(y))) for f in fills))


def _samples(tracks, step):
    pts = []
    for t in tracks:
        s, e = t.GetStart(), t.GetEnd()
        n = max(1, int(t.GetLength() / step))
        pts += [(s.x + (e.x - s.x) * k / n, s.y + (e.y - s.y) * k / n) for k in range(n + 1)]
    return pts


@rule("A29")
def gate_drives(ctx):
    """quality.gate_drives [{net, driver, gate, max_mm, return, plane_layer}]: the drive's copper
    is at most max_mm long and every point of it lies over an unbroken `return` plane (default
    GND on In1.Cu) -- what makes a gate drive's power_exempt true (lead 2026-11-21)."""
    out = []
    for g in ctx.q.get("gate_drives", ()) or ():
        net, lim = g["net"], float(g.get("max_mm", 10.0))
        tr, vi = _net_items(ctx, net)
        a, b = ctx.pads.get(g["driver"]), ctx.pads.get(g["gate"])
        if a is None or b is None:
            out.append((net, False, "%s: %s or %s is not a pad" % (net, g["driver"], g["gate"])))
            continue
        span = max(sum(MM(t.GetLength()) for t in tr), _pad_gap_mm(a, b))
        rn, pl = g.get("return", "GND"), g.get("plane_layer", "In1.Cu")
        # ⚠ A DRIVE'S OWN VIA CUTS ITS OWN HOLE IN THE PLANE (esc12_pre1, 2026-11-21): BST_HO's two vias
        # read 17 of 52 points "off GND" -- every one inside the antipad In1 must leave round the barrel,
        # so no drive with a via could pass. Points within the antipad (via radius + `antipad_mm`, 0.6)
        # of the drive's own vias are not judged; instead each such via needs a `return` via within
        # `return_via_mm` (1.5), the return current's way to the plane (lead 2026-11-22).
        ap = pcbnew.FromMM(float(g.get("antipad_mm", 0.6)))
        vpos = [(v.GetPosition(), v.GetWidth(pcbnew.F_Cu) // 2) for v in vi]
        pts = [(x, y) for x, y in _samples(tr, pcbnew.FromMM(0.25))
               if not any(math.hypot(x - c.x, y - c.y) <= r + ap for c, r in vpos)]
        bad = _off_plane(ctx, pts, rn, pl)
        rlim = float(g.get("return_via_mm", 1.5))
        rvias = [t.GetPosition() for t in ctx.board.GetTracks() if t.GetClass() == "PCB_VIA" and t.GetNetname() == rn]
        far = [MM(min((math.hypot(c.x - q.x, c.y - q.y) for q in rvias), default=1e9)) for c, _r in vpos]
        far = [d for d in far if d > rlim]
        joined = bool(tr) or a.GetEffectiveShape(pcbnew.F_Cu).Collide(b.GetEffectiveShape(pcbnew.F_Cu), 0)
        ok = joined and span <= lim and bad == 0 and not far
        out.append((net, ok, "%s %s > %s: %.1f mm, %d via(s)%s, %d of %d point(s) off %s on %s%s" % (
            net, g["driver"], g["gate"], span, len(vi),
            (" -- %d without a %s via within %.1f mm" % (len(far), rn, rlim)) if far else
            (" each with a %s via within %.1f mm" % (rn, rlim) if vi else ""),
            bad, len(pts), rn, pl, "" if ok else " -- keep the drive short and over unbroken ground")))
    return out


@rule("A30")
def sense_pairs(ctx):
    """quality.sense_pairs [{nets: [a, b], max_sep_mm, end_mm}]: the two rails of a Kelvin sense
    pair run side by side -- every point of each rail, beyond end_mm of a pad, has the other rail
    within max_sep_mm (centre to centre) -- and each rail's net tie sits ON the shunt: its other
    pad overlaps a shunt land (an R valued in milliohms) of that pad's net (lead 2026-11-21)."""
    out = []
    for sp in ctx.q.get("sense_pairs", ()) or ():
        na, nb = sp["nets"]
        lim = float(sp.get("max_sep_mm", 0.5))
        end = pcbnew.FromMM(float(sp.get("end_mm", 1.2)))
        ta, _ = _net_items(ctx, na)
        tb, _ = _net_items(ctx, nb)
        if not ta or not tb:
            out.append(("%s/%s" % (na, nb), False, "%s/%s: a rail has no tracks (open?)" % (na, nb)))
        else:
            pads = [p for n in (na, nb) for _r, _n, p in ctx.by_net.get(n, ())]
            vias = [v for n in (na, nb) for v in _net_items(ctx, n)[1]]
            worst = 0.0
            for mine, other in ((ta, tb), (tb, ta)):
                for x, y in _samples(mine, pcbnew.FromMM(0.1)):
                    v = pcbnew.VECTOR2I(int(x), int(y))
                    if any(p.GetEffectiveShape(pcbnew.F_Cu).Collide(v, end) for p in pads):
                        continue
                    if any((v - w.GetPosition()).EuclideanNorm() < end for w in vias):
                        continue            # a layer change: the rails take their vias side by side
                    d = min(pcbnew.SEG(t.GetStart(), t.GetEnd()).Distance(v) for t in other)
                    worst = max(worst, MM(d))
            ok = worst <= lim
            out.append(("%s/%s" % (na, nb), ok, "%s/%s: rails at most %.2f mm apart%s" % (
                na, nb, worst, "" if ok else " -- over %.2f: route the pair side by side" % lim)))
        for n in (na, nb):
            for r, _num, _p in ctx.by_net.get(n, ()):
                if not is_net_tie(r):
                    continue
                on = False
                for q in ctx.fps[r].Pads():
                    if q.GetNetname() == n:
                        continue
                    for r2, _n2, sp_ in ctx.by_net.get(q.GetNetname(), ()):
                        if (re.match(r"R\d", r2) and _SHUNT.match(ctx.fps[r2].GetValue() or "")
                                and q.GetEffectiveShape(pcbnew.F_Cu).Collide(
                                    sp_.GetEffectiveShape(pcbnew.F_Cu), 0)):
                            on = True
                out.append(("%s tie" % n, on, "%s: tie %s %s a shunt land" % (
                    n, r, "on" if on else "NOT ON -- the sense reads the pour, not the shunt")))
    return out


def _series_chain(paths):
    """[(part, net_in, amps_in, net_out, amps_out, rms_out)] -- a part where exactly one net's power
    paths END and exactly one other net's paths START: current goes in on one, out on the other.
    amps_in sums the sources (VIN_BUS: two ports and the service feed meet at R112); amps_out is
    the largest path leaving (branches after the part each carry their own load); rms_out says
    every path out ends on an inductor -- an inductor-current net is sized at its RMS, ripple
    included, over the DC that came in (BST_LMID 6.54 A after VIN_SW's 6.50)."""
    ends, starts, src, rms = {}, {}, {}, {}
    for p in paths:
        try:
            a = float(p.get("amps") or 0)
        except (TypeError, ValueError):
            continue
        if a <= 0:
            continue
        ra = p["from"].split(".")[0]
        tos = [t.split(".")[0] for t in (p["to"] if isinstance(p["to"], list) else [p["to"]])]
        starts.setdefault(ra, {}).setdefault(p["net"], []).append(a)
        rms.setdefault((ra, p["net"]), []).append(all(t.startswith("L") for t in tos))
        for t in tos:
            ends.setdefault(t, {}).setdefault(p["net"], []).append(a)
            key = (t, p["net"], ra)
            src[key] = max(src.get(key, 0.0), a)
    out = []
    for ref in sorted(set(ends) & set(starts)):
        ni = [n for n in ends[ref] if n not in starts[ref]]
        no = [n for n in starts[ref] if n not in ends[ref]]
        if len(ni) == 1 and len(no) == 1:
            ai = sum(v for (t, n, _r), v in src.items() if t == ref and n == ni[0])
            out.append((ref, ni[0], ai, no[0], max(starts[ref][no[0]]), all(rms[(ref, no[0])])))
    return out


@rule("A32")
def series_current(ctx):
    """Through a series part the current does not grow: the net after it never needs more than
    the net before it, and the net between two series parts, the second a 2-pin part (a fuse, a
    shunt, a bead, a 0R: nowhere to branch), needs exactly what the net after that part does."""
    paths = ctx.q.get("power_paths", ()) or ()
    chain = _series_chain(paths)
    if not chain:
        return [("series current", None, "no series part between two declared power paths")]
    # a 2-pin part that is not an inductor passes current straight through (a fuse, a shunt, a
    # bead, a 0R, an OR diode); a regulator (U5, U31) or a converter's inductor changes it
    two = {ref for ref, fp in ctx.fps.items()
           if len({p.GetNumber() for p in fp.Pads() if p.GetNumber()}) == 2 and not ref.startswith("L")}
    series = {c[0] for c in chain}
    starts_at = {}
    for p in paths:
        starts_at.setdefault(p["net"], set()).add(p["from"].split(".")[0])
    out = []
    for ref, ni, ai, no, ao, rms_out in chain:
        if ref not in two:
            continue
        if ao > ai + 1e-6 and not rms_out:
            out.append(("%s %s>%s" % (ref, ni, no), False,
                        "%s: %s after it is sized at %.2f A, %s before it at %.2f A -- a series part "
                        "passes on what it receives; one of the two is wrong" % (ref, no, ao, ni, ai)))
            continue
        # one source only: where several feeds meet (VIN_BUS at R112: two ports and the service
        # port, each at its own contract, ORed to a lower cap after), the sum is no figure to match
        feeds = {p["from"].split(".")[0] for p in paths if p["net"] == ni
                 and ref in [t.split(".")[0] for t in (p["to"] if isinstance(p["to"], list) else [p["to"]])]}
        if (len(feeds) == 1 and feeds & (series - {ref}) and abs(ai - ao) > 1e-6
                and not rms_out):
            out.append(("%s %s>%s" % (ref, ni, no), False,
                        "%s: %s runs between two series parts and is sized at %.2f A, %s after the "
                        "2-pin %s at %.2f A -- nothing branches inside %s, so the two carry the same "
                        "current" % (ref, ni, ai, no, ref, ao, ref)))
            continue
        out.append(("%s %s>%s" % (ref, ni, no), True,
                    "%s: %s %.2f A -> %s %.2f A" % (ref, ni, ai, no, ao)))
    return out


PROBE_CLEAR_MM = 0.75      # A33: courtyard to pad edge -- ~1.0 mm to the neighbour's body (a courtyard
                           # grows the body 0.25), the room a probe tip or a pogo pin's barrel needs


@rule("A33")
def test_pad_access(ctx):
    """A test pad keeps room for a probe: no other part's courtyard within PROBE_CLEAR_MM of the
    pad on its own face (a through-hole part's on either face). Another test pad is flat copper,
    not an obstacle: a cluster of pads (TP3 / TP5) is probed pad by pad.

    ⚠ A RELEASED PART CAN BURY A TEST PAD AND NOTHING SAYS SO (brain_board esc14, 2026-11-22):
    the HUB2 pair corridor released ten held parts in the column round TP2 (SWCLK), and whether
    the placer left the pad reachable was a matter of looking. Soft: the default is to fix."""
    tps = {r: f for r, f in ctx.fps.items() if _prefix(r) == "TP"}
    if not tps:
        return [("test pads", None, "no test pad on the board")]

    def body(fp):
        cy = fp.GetCourtyard(pcbnew.B_CrtYd if fp.IsFlipped() else pcbnew.F_CrtYd).BBox()
        b = (MM(cy.GetLeft()), MM(cy.GetTop()), MM(cy.GetRight()), MM(cy.GetBottom()))
        if b[2] - b[0] < 0.1 or b[3] - b[1] < 0.1:            # no courtyard drawn: its pads
            bb = [q.GetBoundingBox() for q in fp.Pads()]
            if not bb:
                return None
            b = (min(MM(x.GetLeft()) for x in bb), min(MM(x.GetTop()) for x in bb),
                 max(MM(x.GetRight()) for x in bb), max(MM(x.GetBottom()) for x in bb))
        return b
    parts = []
    for r, f in ctx.fps.items():
        b = body(f)
        if b is not None and r not in tps:
            tht = any(q.GetAttribute() == pcbnew.PAD_ATTRIB_PTH for q in f.Pads())
            parts.append((r, b, "B" if f.IsFlipped() else "F", tht))
    out = []
    for ref, fp in sorted(tps.items()):
        for pad in fp.Pads():
            faces = [s for s, L in (("F", pcbnew.F_Cu), ("B", pcbnew.B_Cu)) if pad.IsOnLayer(L)]
            if not faces:
                continue
            bb = pad.GetBoundingBox()
            box = (MM(bb.GetLeft()), MM(bb.GetTop()), MM(bb.GetRight()), MM(bb.GetBottom()))
            if pad.GetShape(pcbnew.F_Cu) == pcbnew.PAD_SHAPE_CIRCLE:
                # a round pad measures from its circle: its bounding box reads a diagonal
                # neighbour up to r(sqrt2 - 1) closer than it is (TestPoint_Pad_D1.5: 0.31 mm)
                c = pad.GetPosition()
                gap = (lambda b, cx=MM(c.x), cy=MM(c.y), rr=(box[2] - box[0]) / 2.0:
                       max(_box_gap((cx, cy, cx, cy), b) - rr, 0.0))
            else:
                gap = (lambda b, box=box: _box_gap(box, b))
            near = sorted((gap(b), r) for r, b, side, tht in parts
                          if r != ref and (tht or side in faces))
            subj = "%s.%s" % (ref, pad.GetNumber() or "1")
            if not near:
                out.append((subj, True, "%s: nothing beside it" % subj))
                continue
            d, who = near[0]
            out.append((subj, d >= PROBE_CLEAR_MM,
                        "%s (%s, %s face): %s %.2f mm from the pad, wants %.2f clear for a probe"
                        % (subj, pad.GetNetname() or "no net", "/".join(faces), who, d, PROBE_CLEAR_MM)))
    return out


# A34: assembly spacing between neighbouring parts, extent to extent (pads and body, as JLC's
# own drawing measures it: jlcpcb.com/help/article/minimum-spacing-for-smd-components).
#  HARD: JLC's assembly terms ("placement and gap of the components must comply with medium
#   density or low density standards listed in IPC-7351B", jlcpcb.com/help/article/
#   terms-and-conditions-of-jlcpcb-assembly-service): two parts' extents at least the sum of
#   their IPC-7351B Level B (medium) courtyard excesses apart -- 0.15 for a chip under 0603,
#   0.25 for anything else (KiCad KLC F5.3, the library's courtyards).
#  SOFT: JLC's RECOMMENDED minimums (the table on the first page, updated 2026-09-09) for the
#   package pairs it lists; a datasheet "cap at the pin" layout may be waived, with its cite.
ASM_EXCESS = {"chip_small": 0.15}
ASM_EXCESS_DEFAULT = 0.25
ASM_TOL = 0.02     # geometry, not slack: arcs to polygons and Fab line widths read two parts seated
                   # courtyard to courtyard ~0.01 under the excess sum (optical PD / U: 0.49 of 0.50)
_ASM_CLASS = [("chip_small", r"_(01005|0201|0402)_"), ("chip0603", r"_0603_"), ("chip0805", r"_0805_"),
              ("chip1206", r"_1206_"), ("BGA", r"BGA"), ("QFN", r"QFN|DFN|[^O]SON|X2SON|LGA"),
              ("QFP", r"QFP"), ("SOP", r"SOIC|SSOP|TSSOP|MSOP|SOP"), ("SOT", r"SOT|SC-70|SC70")]
# JLC recommended minimum (mm) by package pair; chip_small is the table's 0402 row (0201 has its own
# values in the table but no 0201 on our boards). Pairs not listed: no recommendation.
_ASM_REC = {}
for _a, _row in {"chip_small": {"chip_small": 0.15, "chip0603": 0.18, "chip0805": 0.18, "chip1206": 0.25,
                                "QFN": 1.0, "QFP": 0.5, "SOP": 0.4, "SOT": 0.2, "BGA": 1.0},
                 "chip0603": {"chip0603": 0.18, "chip0805": 0.18, "chip1206": 0.25, "QFN": 1.0, "QFP": 0.5,
                              "SOP": 0.4, "SOT": 0.2, "BGA": 1.0},
                 "QFN": {"QFN": 1.0, "QFP": 1.0, "SOP": 1.0, "SOT": 1.0, "BGA": 1.5}}.items():
    for _b, _v in _row.items():
        _ASM_REC[(_a, _b)] = _ASM_REC[(_b, _a)] = _v


def _asm_class(fp):
    fpid = fp.GetFPIDAsString().split(":")[-1].upper()
    for name, rx in _ASM_CLASS:
        if re.search(rx.upper(), fpid):
            return name
    return None


def _asm_extent(fp):
    """(bbox, segs) of the part's pads and body (Fab outline), as polygons: bbox (x0, y0, x1, y1)
    mm and segs an (N, 4) array of their outline edges. None for a part with no courtyard (a net
    tie, drawn ON another part's pad). Polygons, not boxes: a 10 x 10 can's box covers the corner
    a 0603 sits in (brain_board C314 / R308 read 0.00 by boxes)."""
    import numpy as np
    crt = fp.GetCourtyard(pcbnew.B_CrtYd if fp.IsFlipped() else pcbnew.F_CrtYd)
    if crt.OutlineCount() == 0:
        return None
    cb = crt.BBox()
    ps = pcbnew.SHAPE_POLY_SET()
    cu = pcbnew.B_Cu if fp.IsFlipped() else pcbnew.F_Cu
    fab = pcbnew.B_Fab if fp.IsFlipped() else pcbnew.F_Fab
    for q in fp.Pads():
        q.TransformShapeToPolygon(ps, cu, 0, pcbnew.FromMM(0.005), pcbnew.ERROR_INSIDE)
    for g in fp.GraphicalItems():
        # the body, not the Fab layer's markers: a pin-1 arrow drawn past the courtyard (optical U14's
        # WQFN read 5.4 mm wide) is not part of the part
        if g.GetLayer() == fab and g.GetClass() == "PCB_SHAPE" and cb.Contains(g.GetBoundingBox()):
            g.TransformShapeToPolygon(ps, fab, 0, pcbnew.FromMM(0.005), pcbnew.ERROR_INSIDE)
    segs = []
    for i in range(ps.OutlineCount()):
        o = ps.Outline(i)
        pts = [(MM(o.CPoint(k).x), MM(o.CPoint(k).y)) for k in range(o.PointCount())]
        segs += [(x0, y0, x1, y1) for (x0, y0), (x1, y1) in zip(pts, pts[1:] + pts[:1])]
    if not segs:
        return None
    a = np.asarray(segs, float)
    xs, ys = a[:, [0, 2]], a[:, [1, 3]]
    return (float(xs.min()), float(ys.min()), float(xs.max()), float(ys.max())), a, ps


def _asm_gap(ea, eb):
    """Least distance (mm) between two parts' outlines; 0 where they touch or overlap."""
    import numpy as np
    if _box_gap(ea[0], eb[0]) > 2.0:
        return _box_gap(ea[0], eb[0])
    x = ea[2].CloneDropTriangulation() if hasattr(ea[2], "CloneDropTriangulation") else pcbnew.SHAPE_POLY_SET(ea[2])
    x.BooleanIntersection(eb[2])
    if x.OutlineCount() and x.Area() > 0:
        return 0.0

    def pt_seg(p, s):            # every point of p (M, 2) to every segment of s (N, 4): least distance
        a, b = s[None, :, :2], s[None, :, 2:]
        d = b - a
        t = np.clip(((p[:, None, :] - a) * d).sum(-1) / np.maximum((d * d).sum(-1), 1e-12), 0.0, 1.0)
        q = a + t[..., None] * d
        return float(np.sqrt(((p[:, None, :] - q) ** 2).sum(-1)).min())
    A, B = ea[1], eb[1]
    return min(pt_seg(A[:, :2], B), pt_seg(B[:, :2], A))


@rule("A34")
def assembly_spacing(ctx):
    """Neighbouring SMD parts on one face keep the assembler's room, extent to extent: HARD at
    IPC-7351B medium density (JLC's assembly terms), SOFT at JLC's recommended table (lead
    2026-11-25: brain_board's datasheet-close decaps sit under JLC's 1.0 mm 0402-QFN figure by
    ruling, each waived with its layout cite; the medium-density floor has no exception)."""
    parts = []
    for r, f in ctx.fps.items():
        if any(q.GetAttribute() == pcbnew.PAD_ATTRIB_PTH for q in f.Pads()) or not f.Pads():
            continue
        e = _asm_extent(f)
        if e is not None:
            parts.append((r, e, f.IsFlipped(), _asm_class(f)))
    out = []
    for i, (a, ea, fa, ca) in enumerate(parts):
        for b, eb, fb, cb in parts[i + 1:]:
            if fa != fb:
                continue
            d = _asm_gap(ea, eb)
            hard = ASM_EXCESS.get(ca, ASM_EXCESS_DEFAULT) + ASM_EXCESS.get(cb, ASM_EXCESS_DEFAULT)
            rec = _ASM_REC.get((ca, cb))
            if d >= max(hard - ASM_TOL, rec or 0.0) - 1e-6 or d > 2.0:
                continue
            subj = "/".join(sorted((a, b), key=_nat))
            if d < hard - ASM_TOL - 1e-6:
                out.append((subj, False, "%s %.2f mm apart (%s / %s), under IPC-7351B medium density %.2f "
                                         "(JLC's assembly terms; no exception)" % (subj, d, ca or "part", cb or "part", hard)))
            else:
                out.append((subj, False, "%s %.2f mm apart (%s / %s), under JLC's recommended %.2f "
                                         "(AOI / rework room)" % (subj, d, ca, cb, rec)))
    if not out:
        out.append(("parts", True, "%d SMD parts: every neighbour at or over its spacing" % len(parts)))
    return out


@rule("A31")
def supply_pin_coverage(ctx):
    """Every IC (U) with a pin on a power net has a notes supply_pins entry naming its datasheet
    supply pins, or quality.supply_exempt {ref: reason} (lead 2026-11-21: U5, the board's 4 A
    logic buck, had none, so A2 judged its VIN by any cap within 5 mm and C3, its HF bypass, sat
    20 mm away unseen)."""
    sp = ctx.notes.get("supply_pins") or {}
    ex = ctx.q.get("supply_exempt", {}) or {}
    out = []
    ics = collections.defaultdict(set)
    for net in ctx.power:
        for ref, num, _p in ctx.by_net.get(net, ()):
            if _prefix(ref) == "U":
                ics[ref].add("%s(%s)" % (num, net))
    for ref in sorted(ics, key=lambda r: (len(r), r)):
        if ref in sp:
            out.append((ref, True, "%s: supply pins %s" % (ref, "/".join(sorted(map(str, sp[ref]))))))
        elif ex.get(ref):
            out.append((ref, True, "%s: exempt -- %s" % (ref, ex[ref])))
        else:
            out.append((ref, False, "%s has pins on power nets (%s) but no supply_pins entry: A2 "
                                    "cannot tell its supplies from its straps" % (ref, ", ".join(sorted(ics[ref])[:6]))))
    return out


MOUNT_BY = ("plastic", "part", "screw")
MOUNT_HOLE_TOL = 0.30        # a declared screw's xy against the board's hole, mm
MOUNT_HOLE_MIN = 2.0         # the least hole a screw passes through, mm


def _mount_holes(ctx):
    """[(x, y, d)] of the holes a screw could pass: notes cutouts and mounting_holes (the
    board's own frame, as placements are)."""
    out = []
    for c in ctx.notes.get("cutouts") or ():
        if isinstance(c, dict) and c.get("xy") and float(c.get("d", 0.0)) >= MOUNT_HOLE_MIN:
            out.append((float(c["xy"][0]), float(c["xy"][1]), float(c["d"])))
    for h in ctx.notes.get("mounting_holes") or ():
        try:
            x, y = float(h[0]), float(h[1])
        except (TypeError, ValueError, IndexError):
            continue
        d = float(h[2]) if len(h) > 2 else MOUNT_HOLE_MIN
        if d >= MOUNT_HOLE_MIN:
            out.append((x, y, d))
    return out


COUPLE_BAND_MM = 0.6        # A36 default: copper this close, edge to edge on one layer, couples
COUPLE_STEP_MM = 0.1        # the aggressor's track is walked in steps of this


def _couple_victims(ctx, rx):
    """The victim nets' copper: {layer: [(a, b, half width)]} for tracks, [(x, y, r)] for via
    barrels (every layer), {layer: [(x0, y0, x1, y1)]} for pad boxes."""
    segs, pads, vias, nets = collections.defaultdict(list), collections.defaultdict(list), [], set()
    for t in ctx.board.GetTracks():
        n = t.GetNetname()
        if not n or not rx.search(n):
            continue
        nets.add(n)
        if t.Type() == pcbnew.PCB_VIA_T:
            vias.append((MM(t.GetPosition().x), MM(t.GetPosition().y), _via_dia(t) / 2, n))
        else:
            segs[t.GetLayer()].append(((MM(t.GetStart().x), MM(t.GetStart().y)),
                                       (MM(t.GetEnd().x), MM(t.GetEnd().y)), MM(t.GetWidth()) / 2, n))
    for n, plist in ctx.by_net.items():
        if not rx.search(n):
            continue
        nets.add(n)
        for ref, num, q in plist:
            bb = q.GetBoundingBox()
            box = (MM(bb.GetLeft()), MM(bb.GetTop()), MM(bb.GetRight()), MM(bb.GetBottom()), "%s (%s.%s)" % (n, ref, num))
            for L in ctx.board.GetEnabledLayers().CuStack():
                if q.IsOnLayer(L):
                    pads[L].append(box)
    return segs, vias, pads, nets


def _couple_measure(ctx, victims, agg_rx, band):
    """(mm of aggressor track inside `band` of victim copper, closest approach mm, where, nets)."""
    segs, vias, pads, _ = victims
    tot, best, nets = 0.0, (float("inf"), None), set()
    for t in ctx.board.GetTracks():
        n = t.GetNetname()
        if t.Type() == pcbnew.PCB_VIA_T or not n or not agg_rx.search(n):
            continue
        nets.add(n)
        L, hw = t.GetLayer(), MM(t.GetWidth()) / 2
        a, b = (MM(t.GetStart().x), MM(t.GetStart().y)), (MM(t.GetEnd().x), MM(t.GetEnd().y))
        length = math.hypot(b[0] - a[0], b[1] - a[1])
        # nothing of the victim near this track at all: skip the walk
        reach = band + hw + 1.0
        near_s = [v for v in segs.get(L, ()) if _seg_d(a, b, v[0], v[1]) - v[2] < reach]
        near_v = [v for v in vias if _seg_d(a, b, (v[0], v[1]), (v[0], v[1])) - v[2] < reach]
        near_p = [q for q in pads.get(L, ())
                  if min(a[0], b[0]) - reach < q[2] and max(a[0], b[0]) + reach > q[0]
                  and min(a[1], b[1]) - reach < q[3] and max(a[1], b[1]) + reach > q[1]]
        if not (near_s or near_v or near_p):
            # still a candidate for the closest approach, coarsely (segment to segment)
            for v in segs.get(L, ()):
                d = _seg_d(a, b, v[0], v[1]) - v[2] - hw
                if d < best[0]:
                    best = (d, "%s by %s on %s near (%.1f, %.1f)" % (n, v[3], ctx.board.GetLayerName(L), a[0], a[1]))
            continue
        k = max(1, int(math.ceil(length / COUPLE_STEP_MM)))
        step = length / k
        for i in range(k + 1):
            pt = (a[0] + (b[0] - a[0]) * i / k, a[1] + (b[1] - a[1]) * i / k)
            d, who = float("inf"), None
            for v in near_s:
                q = _seg_d(pt, pt, v[0], v[1]) - v[2] - hw
                if q < d:
                    d, who = q, v[3]
            for v in near_v:
                q = math.hypot(pt[0] - v[0], pt[1] - v[1]) - v[2] - hw
                if q < d:
                    d, who = q, v[3] + " via"
            for q0 in near_p:
                dx = max(q0[0] - pt[0], 0.0, pt[0] - q0[2])
                dy = max(q0[1] - pt[1], 0.0, pt[1] - q0[3])
                q = math.hypot(dx, dy) - hw
                if q < d:
                    d, who = q, q0[4] + " pad"
            if d < band:
                tot += step if 0 < i < k else step / 2      # trapezoid: the ends count half
            if d < best[0]:
                best = (d, "%s by %s on %s at (%.1f, %.1f)" % (n, who, ctx.board.GetLayerName(L), pt[0], pt[1]))
    return tot, best[0], best[1], nets


@rule("A36")
def signal_coupling(ctx):
    """A sensitive node keeps switching copper out of its band (owner 2026-12-04: a board has to
    do its job WELL -- noise good layout avoids is a defect, and it is measured, not looked at).

    notes quality.coupling is a list; each entry names the victim nets, the aggressor classes
    and the limits:
        {"victims": "^TIA_IN", "why": "photodiode summing nodes, 10 pA/rtHz",
         "band": 0.6, "max_len": 0.0, "min_gap": 0.3,
         "aggressors": {"LED drive (48 kHz, 0.64 A)": "LED_ROW$",
                        "I2C (set-up only)": {"nets": "I2C2_", "max_len": 5.0, "why": "idle while sampling"}}}
    For each class: the length of its tracks within `band` (edge to edge, SAME LAYER) of any
    victim track, pad or via barrel must not exceed `max_len`, and nothing comes inside `min_gap`.
    Not judged: copper on the layer above or below (put a plane between and say so in `why`).
    A board with no declaration is not judged: declare the nodes, or {"none": "<why none>"}."""
    decl = ctx.q.get("coupling")
    if not decl:
        return [("coupling", None, "no sensitive node declared (notes quality.coupling)")]
    if isinstance(decl, dict):
        if decl.get("none"):
            return [("coupling", True, "declared: no sensitive node (%s)" % decl["none"])]
        decl = [decl]
    out = []
    for e in decl:
        vic = e.get("victims", "")
        subj = "victims %s" % vic
        if not e.get("why"):
            out.append((subj, False, "%s gives no `why` (what the node is and what noise matters)" % subj))
        try:
            vrx = re.compile(vic)
        except re.error as x:
            out.append((subj, False, "%s is not a regular expression (%s)" % (subj, x)))
            continue
        victims = _couple_victims(ctx, vrx)
        if not vic or not victims[3]:
            out.append((subj, False, "%s matches no net on the board: stale declaration" % subj))
            continue
        aggs = e.get("aggressors") or {}
        if not aggs:
            out.append((subj, False, "%s names no aggressor class" % subj))
            continue
        for name, a in aggs.items():
            a = a if isinstance(a, dict) else {"nets": a}
            band = float(a.get("band", e.get("band", COUPLE_BAND_MM)))
            max_len = float(a.get("max_len", e.get("max_len", 0.0)))
            min_gap = float(a.get("min_gap", e.get("min_gap", 0.0)))
            s2 = "%s <- %s" % (vic, name)
            try:
                arx = re.compile(a.get("nets", ""))
            except re.error as x:
                out.append((s2, False, "%s is not a regular expression (%s)" % (s2, x)))
                continue
            if max_len > 0 and not a.get("why", e.get("why")):
                out.append((s2, False, "%s allows %.1f mm but gives no `why`" % (s2, max_len)))
            tot, gap, where, nets = _couple_measure(ctx, victims, arx, band)
            if not a.get("nets") or not nets:
                out.append((s2, False, "%s matches no net with tracks on the board: stale declaration" % s2))
                continue
            near = "closest %.2f mm: %s" % (gap, where) if where else "nothing on a shared layer"
            if tot > max_len + 0.05:
                out.append((s2, False, "%s: %.1f mm of track within %.2f mm of the node (allowed %.1f); %s"
                            % (name, tot, band, max_len, near)))
            elif gap < min_gap - 1e-6:
                out.append((s2, False, "%s: comes to %.2f mm of the node, under min_gap %.2f; %s"
                            % (name, gap, min_gap, near)))
            else:
                out.append((s2, True, "%s: %.1f mm within %.2f mm (allowed %.1f); %s"
                            % (name, tot, band, max_len, near)))
    return out


@rule("A35")
def mounting_declared(ctx):
    """The board says how it is held in its place, and the least hardware does it (owner
    2026-12-03): notes mounting = {"into", "locate": {"x","y","z": {"by", "play"}}, "retain":
    [{"by": plastic|part|screw, "what", "xy"|"ref", "why"}], "critical_mm", "screws_why"}.
    Plastic first, then a neighbouring part held by its own screws, then ONE screw through the
    board; more than one only with a reason. Where the position is critical (critical_mm), each
    of x and y is held to it by the plastic's declared play, or by two screws."""
    m = ctx.notes.get("mounting")
    if not isinstance(m, dict) or not m:
        return [("mounting", False, "the board declares no mounting: nothing says what holds it "
                                    "in its place, or that anything does")]
    if "retired" in m:
        # a board no current assembly carries: it says so, with the reason, instead of a mount
        why = str(m.get("retired") or "").strip()
        if why:
            return [("mounting", True, "retired -- %s" % why)]
        return [("mounting", False, "the board declares no mounting: `retired` is empty -- say "
                                    "what replaced the board or why nothing carries it")]
    out = []
    loc = m.get("locate") or {}
    play = {}
    for ax in ("x", "y", "z"):
        e = loc.get(ax)
        if isinstance(e, str):
            e = {"by": e}
        if not isinstance(e, dict) or not str(e.get("by", "")).strip():
            out.append(("locate " + ax, False, "the board is not located in %s: name the feature "
                                               "that stops it each way along that axis" % ax))
            continue
        play[ax] = e.get("play")
        out.append(("locate " + ax, True, "%s: %s%s" % (
            ax, e["by"], "" if e.get("play") is None else " (%.2f mm play)" % float(e["play"]))))
    ret = [r for r in (m.get("retain") or ()) if isinstance(r, dict)]
    if not ret:
        out.append(("retain", False, "nothing keeps it there: declare what stops the board "
                                     "leaving the way it went in"))
    holes = _mount_holes(ctx)
    screws = []
    for i, r in enumerate(ret):
        by, what = str(r.get("by", "")), str(r.get("what", "")).strip()
        subj = "retain %d" % (i + 1)
        if by not in MOUNT_BY:
            out.append((subj, False, "retain %d: '%s' is not one of %s" % (i + 1, by, " / ".join(MOUNT_BY))))
            continue
        if not what:
            out.append((subj, False, "retain %d (%s) does not say what holds the board" % (i + 1, by)))
            continue
        if by != "screw":
            out.append((subj, True, "%s: %s" % (by, what)))
            continue
        screws.append(r)
        ok_hole = False
        if r.get("ref"):
            f = ctx.fps.get(str(r["ref"]))
            ok_hole = bool(f) and any(
                pcbnew.ToMM(q.GetDrillSize().x) >= MOUNT_HOLE_MIN for q in f.Pads())
            where = str(r["ref"])
        elif r.get("xy"):
            x, y = float(r["xy"][0]), float(r["xy"][1])
            ok_hole = any(math.hypot(x - hx, y - hy) <= MOUNT_HOLE_TOL for hx, hy, _d in holes)
            where = "(%.2f, %.2f)" % (x, y)
        else:
            where = "an undeclared place"
        if not ok_hole:
            out.append((subj, False, "retain %d: a screw (%s) with no hole at %s -- give its xy "
                                     "on a declared cutout / mounting hole, or the ref of the "
                                     "footprint it passes through" % (i + 1, what, where)))
        elif not str(r.get("why", "")).strip():
            out.append((subj, False, "retain %d: a screw (%s) at %s with no `why` -- say what "
                                     "plastic or a neighbouring part cannot do here" % (i + 1, what, where)))
        else:
            out.append((subj, True, "screw at %s: %s -- %s" % (where, what, r["why"])))
    if len(screws) > 1:
        why = str(m.get("screws_why", "")).strip()
        if why:
            out.append(("screws", True, "%d screws: %s" % (len(screws), why)))
        else:
            out.append(("screws", False, "%d screws through the board and no `screws_why`: one is "
                                         "the most a board should need; say what the second is "
                                         "for" % len(screws)))
    crit = m.get("critical_mm")
    if crit is not None:
        crit = float(crit)
        for ax in ("x", "y"):
            if ax not in play:
                continue
            p = play[ax]
            if len(screws) >= 2:
                out.append(("critical " + ax, True, "%s held by %d screws (position critical to "
                                                    "%.2f mm)" % (ax, len(screws), crit)))
            elif p is None:
                out.append(("critical " + ax, False, "the position is critical to %.2f mm and the "
                                                     "%s locator states no `play`" % (crit, ax)))
            elif float(p) > crit + 1e-9:
                out.append(("critical " + ax, False, "the position is critical to %.2f mm and the "
                                                     "plastic leaves %.2f in %s: tighten the fit, "
                                                     "or hold it with two screws" % (crit, float(p), ax)))
            else:
                out.append(("critical " + ax, True, "%s: %.2f mm play inside the %.2f the position "
                                                    "needs" % (ax, float(p), crit)))
    return out


@rule("A24")
def no_short_in_final_drc(ctx):
    """The board's last DRC (<stem>.finish.drc.json) reports no shorting_items.

    ⚠ "0 FAIL" PRINTED NEXT TO A POWER-TO-GROUND SHORT (2026-11-06). finish.py counts DRC
    errors as the route's score and this pass did not read DRC at all, so pi_cap seed 53
    G2 finished "1 unconnected, 3 violation(s) | quality: 0 FAIL" with +5V_PI on C1's GND
    pad. layout now refuses declared copper over a moved pad (cadkit 8698c5d); this is
    the backstop for a short from anywhere else -- the router, a repair, a fill.
    """
    try:
        with open(ctx.stem + ".finish.drc.json", encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        return [("final DRC", None, "no .finish.drc.json beside the board: not checked")]
    rows = []
    for v in d.get("violations", []):
        if v.get("type") != "shorting_items" or v.get("severity") == "warning":
            continue
        descs = [i.get("description", "") for i in v.get("items", [])]
        nets = sorted({n for t in descs for n in re.findall(r"\[([^\]]+)\]", t)})
        rows.append((" / ".join(nets) or "short", False,
                     "%s shorted: %s" % (" and ".join(nets) or "two nets", " + ".join(descs))))
    return rows or [("final DRC", True, "no shorting_items in the final DRC")]


@rule("A17")
def connector_labels(ctx):
    """Designator, a name for every way, and which contact is way 1 -- all three on the
    connector's OWN side, where the person holding the plug is looking."""
    out = []
    decl = ctx.q.get("connector_labels", {}) or {}
    extra = set(ctx.q.get("connectors", ()) or ())
    ink = _silk_ink(ctx)
    ctx.connector_ink = {}
    alias = [ctx.notes.get("silk_labels") or {}, ctx.notes.get("silk_short") or {}]
    # `silk_ways` (kicad_silk): a connector's OWN word per way -- a letter, with the board's
    # key saying what it carries (connector_board's motor plugs, user 2026-11-15). That word
    # at a way names the way, and at way 1 it says which end way 1 is.
    own_ways = {r: {int(k): str(v) for k, v in w.items()}
                for r, w in (ctx.notes.get("silk_ways") or {}).items()}
    # `silk_bare` (kicad_silk): {ref: {"name": "STR3", "key": "MOTOR PLUG"}} -- a connector named by
    # lettering the owner placed (`silk_fixed`) and whose ways are keyed ONCE for a row of
    # identical plugs (connector_board, owner 2026-12-01). The name must be in ink on its own
    # side within LABEL_REACH of its body; the key a block on that side, headed as declared,
    # that numbers every way. The way-1 mark is still asked of each plug.
    bare = ctx.notes.get("silk_bare") or {}
    bare = bare if isinstance(bare, dict) else {}
    conns, nets = {}, {}
    for ref, fp in ctx.fps.items():
        if not (re.match(r"^J\d+$", ref) or ref in extra):
            continue
        ways = {}
        for pad in fp.Pads():
            if pad.GetNumber().isdigit() and pad.GetNetname():
                ways.setdefault(int(pad.GetNumber()), _xy(pad))
                nets.setdefault((ref, int(pad.GetNumber())), pad.GetNetname())
        cy = fp.GetCourtyard(pcbnew.B_CrtYd if fp.IsFlipped() else pcbnew.F_CrtYd).BBox()
        body = (MM(cy.GetLeft()), MM(cy.GetTop()), MM(cy.GetRight()), MM(cy.GetBottom()))
        if body[2] - body[0] < 0.1 or body[3] - body[1] < 0.1:      # no courtyard drawn
            xs = [_xy(q)[0] for q in fp.Pads()] or [0.0]
            ys = [_xy(q)[1] for q in fp.Pads()] or [0.0]
            body = (min(xs), min(ys), max(xs), max(ys))
        conns[ref] = (fp, ways, body)

    def owner(box, centre, back):
        """(ref, way) the ink in `box` belongs to: the connector on that face whose body it
        is nearest (and within LABEL_REACH of), and that connector's contact nearest the
        ink's centre -- which is what "in line with the way" comes to on a row."""
        best = None
        for r, (f, ws, body) in conns.items():
            if bool(f.IsFlipped()) != back or not ws:
                continue
            g = _box_gap(box, body)
            if g <= LABEL_REACH and (best is None or g < best[0]):
                best = (g, r, min(ws, key=lambda k: math.dist(centre, ws[k])))
        return best[1:] if best else (None, None)

    # a test pad's label is the test pad's: ink whose nearest pad on the whole board is a
    # TP's names that pad, however close a connector's contact on the same net is
    # ...measured to each pad's COPPER, not its centre: a side-entry header's land is
    # 3.5 mm long, and a "1" 1 mm off its end is 2.8 mm from its centre -- further than a
    # test pad standing 2.3 mm away diagonally, which then took the mark for its own.
    # ...AND ONLY A PAD ON THE INK'S OWN FACE CAN CLAIM IT. An SMD test pad on the front
    # names nothing from the back: a connector's through-hole row, worded on the back
    # beside a front-only TP, lost all four words to it (lever_sensor J1, 2026-10-19).
    def _land(q):
        bb = q.GetBoundingBox()
        return ((MM(bb.GetLeft()), MM(bb.GetTop()), MM(bb.GetRight()), MM(bb.GetBottom())),
                q.IsOnLayer(pcbnew.F_Cu), q.IsOnLayer(pcbnew.B_Cu))

    def _on(lands, back):
        return [box for box, front_cu, back_cu in lands if (back_cu if back else front_cu)]

    probes = [_land(q) for r, f in ctx.fps.items() if _prefix(r) == "TP" for q in f.Pads()]

    def probe_label(centre, back):
        """True when the ink at `centre`, on the back face or not, is a test pad's."""
        tps, pads = _on(probes, back), _on(allpads, back)
        if not tps or not pads:
            return False
        at = (centre[0], centre[1], centre[0], centre[1])
        d = min(_box_gap(at, q) for q in tps)
        return d <= min(_box_gap(at, q) for q in pads)

    allpads = [_land(q) for _r, (f, ws, _b) in conns.items() for q in f.Pads()
               if q.GetNumber().isdigit() and int(q.GetNumber()) in ws]
    tally = collections.Counter()
    for ref in sorted(conns, key=_nat):
        fp, ways, _body = conns[ref]
        back = bool(fp.IsFlipped())
        mine, other = ink[back], ink[not back]
        face = "back" if back else "front"
        token = re.compile(r"(?<![A-Za-z0-9])%s(?![A-Za-z0-9])" % re.escape(ref))
        d = decl.get(ref, {}) or {}

        # (a) the designator, in ink, on the connector's own side
        # silk_legend: no site for the name, so one character on this side and "<id> <name>"
        # in the legend, on either face (kicad_silk step 7).
        ident = re.compile(r"^(\S) %s$" % re.escape(ref))
        legend = [m.group(1) for s, _c, _b in mine["texts"] + other["texts"]
                  for m in [ident.match(s)] if m]
        _bn = (bare.get(ref) or {}).get("name")
        if _bn and any(s == _bn and _box_gap(_b, _body) <= LABEL_REACH for s, _c, _b in mine["texts"]):
            out.append((ref, True, "%s is named %r on its own side (%s), beside it (silk_bare)"
                        % (ref, _bn, face)))
        elif any(token.search(s) for s, _c, _b in mine["texts"]):
            out.append((ref, True, "%s is named on its own side (%s)" % (ref, face)))
        elif any(s == i for i in legend for s, _c, _b in mine["texts"]):
            out.append((ref, True, "%s is named on its own side (%s) by its legend identifier"
                        % (ref, face)))
        else:
            elsewhere = any(token.search(s) for s, _c, _b in other["texts"])
            out.append((ref, False, "%s: its designator is not printed on its own side (the "
                                    "%s)%s" % (ref, face, " -- only on the other face"
                                               if elsewhere else " -- or anywhere")))
        if len(ways) < 2:
            continue                    # one contact: nothing to tell apart
        if d.get("standard"):
            tally["standard"] += 1
            out.append((ref + " ways", None,
                        "%s: a moulded standard connector, its ways not labelled -- %s"
                        % (ref, d["standard"])))
            continue

        # (b) every way has a name the person plugging it can read from that side
        def block(texts):
            for s, c, _b in texts:
                lines = s.split("\n")
                if len(lines) > 1 and token.search(lines[0]):
                    body = " ".join(lines[1:])
                    nums = {int(n) for n in re.findall(r"(?<![A-Za-z0-9+.])(\d+)(?= )", body)}
                    if set(ways) <= nums:
                        return (s, c)
            return None

        worded = {}
        way1 = min(ways)
        marked, marks = False, []
        for s, c, box in mine["texts"]:
            if "\n" in s:
                continue
            if _box_gap(box, _body) > LABEL_REACH or probe_label(c, back):
                continue
            k = min(ways, key=lambda n: math.dist(c, ways[n]))
            word = token.sub("", s).strip()         # "J1 GND": the designator rides on a word
            net = nets[(ref, k)]
            numbered = re.match(r"^%d(\s+|$)" % k, word)
            rest = word[numbered.end():] if numbered else word
            if not rest:
                # a bare number names nothing, so it is this connector's only if no other
                # connector's body is nearer it
                if k == way1 and owner(box, c, back) == (ref, k):
                    marked = True
                    marks.append(("text", s, c))
            elif ref in own_ways and rest == own_ways[ref].get(k):
                worded[k] = (s, c)
                marked = marked or k == way1
            elif _names_net(rest, net, [a.get(net) for a in alias]):
                # a word is this way's if it NAMES this way's net: two connectors side by
                # side each keep their own words, whichever body a word lies nearer
                worded[k] = (s, c)
                marked = marked or bool(numbered and k == way1)
        for c in mine["dots"]:
            if owner((c[0], c[1], c[0], c[1]), c, back) == (ref, way1):
                marked = True
                marks.append(("dot", "", c))
        unnamed = sorted(set(ways) - set(worded))
        own_block, far_block = block(mine["texts"]), block(other["texts"])
        _bk = (bare.get(ref) or {}).get("key")
        if _bk and not own_block:
            for s, c, _b in mine["texts"]:
                lines = s.split(chr(10))
                if len(lines) > 1 and lines[0].strip() == _bk:
                    nums = {int(n) for ln in lines[1:] for n in re.findall(r"^(\d+) ", ln)}
                    if set(ways) <= nums:
                        own_block = (s, c)
        if not far_block:
            # ...or, on the other face of a through-hole row, a NUMBERED word at each
            # tail ("2 24V" in line with tail 2): the pinout in the one form that is
            # also right read by position (A20), and it counts as the pinout there
            far = {}
            for s, c, box in other["texts"]:
                if "\n" in s or _box_gap(box, _body) > LABEL_REACH or probe_label(c, not back):
                    continue
                k = min(ways, key=lambda n: math.dist(c, ways[n]))
                m = re.match(r"^%d\s+(\S.*)$" % k, s.strip())
                if m and _names_net(m.group(1), nets[(ref, k)],
                                    [a.get(nets[(ref, k)]) for a in alias]):
                    far[k] = (s, c)
            if set(ways) <= set(far):
                far_block = ("a numbered word at each tail", None)
        # what was found, for the fail harness (test_quality_a17.py) to break
        ctx.connector_ink[ref] = {"back": back, "words": dict(worded), "marks": marks,
                                  "own_block": own_block, "far_block": far_block,
                                  "way1": way1}
        # back_if_full: the block goes on the back when the labeller finds no room on the
        # front, and the front is just as good when it does -- for a connector whose own side
        # is full on some routes and not on others (pi_cap R2 J3: front on 1 of 11 routes,
        # so back_only failed as stale there). Never stale, so the reason carries the weight.
        why = d.get("back_only") or d.get("back_if_full")
        if not unnamed:
            tally["a word at every way"] += 1
            out.append((ref + " ways", True, "%s: a word in line with each of its %d ways"
                        % (ref, len(ways))))
        elif own_block:
            tally["a pinout block on its own side"] += 1
            out.append((ref + " ways", True, "%s: a pinout block on its own side" % ref))
        elif far_block and why:
            tally["pinout on the OTHER face (declared)"] += 1
            out.append((ref + " ways", None,
                        "%s: its pinout is on the OTHER face only (the %s; the part is on "
                        "the %s) -- %s" % (ref, "front" if back else "back", face, why)))
        elif far_block:
            out.append((ref + " ways", False,
                        "%s: its pinout is printed on the other face only, and "
                        "quality.connector_labels does not say why (%d of %d ways have a "
                        "word on the %s)" % (ref, len(worded), len(ways), face)))
        else:
            out.append((ref + " ways", False,
                        "%s: way(s) %s have no name on the %s and there is no pinout block "
                        "for it on either face" % (ref, ", ".join(map(str, unnamed)), face)))
        for _k in ("back_only", "back_if_full"):
            if d.get(_k) is not None and not str(d[_k]).strip():
                out.append((ref + " ways", False, "%s is declared %s but gives no reason"
                            % (ref, _k)))
        if d.get("back_only") and (not unnamed or own_block):
            out.append((ref + " ways", False,
                        "%s: stale declaration -- back_only is declared and its ways ARE "
                        "named on its own side; delete the declaration" % ref))

        # (c) which contact is way 1, on its own side, in every case
        if way1 in worded or marked:
            out.append((ref + " way-1", True, "%s: way %d is marked on its own side"
                        % (ref, way1)))
        else:
            out.append((ref + " way-1", False,
                        "%s: nothing on its own side says which contact is way %d -- no "
                        "word at it, no bare %d, no dot (a pinout block says what way %d "
                        "CARRIES, not which end it is)" % (ref, way1, way1, way1)))
    stale = sorted(set(decl) - set(conns), key=_nat)
    for ref in stale:
        out.append((ref, False, "quality.connector_labels names %s, which is not a "
                                "connector on this board: stale declaration" % ref))
    if conns:
        out.append(("-", None, "%d connector(s): %s" % (
            len(conns), "; ".join("%d %s" % (n, k) for k, n in sorted(tally.items()))
            or "none passes on its ways")))
    return out


def _census(ctx):
    kinds = collections.Counter(_prefix(r) for r in ctx.fps)
    names = [fp.GetFPIDAsString().split(":")[-1] for fp in ctx.fps.values()]
    nets = [n.upper() for n in ctx.by_net]
    usb = any({"A5", "B5"} <= {p.GetNumber() for p in fp.Pads()} for fp in ctx.fps.values()) \
        or any(re.search(r"USB|(^|_)D[PM]$|D[+-]$|VBUS", n) for n in nets)
    return {
        "ic": kinds["U"] > 0,
        "active": kinds["U"] + kinds["Q"] > 0,
        "inductor": kinds["L"] > 0,
        "ferrite": kinds["FB"] > 0,
        "transistor": kinds["Q"] > 0,
        "crystal": kinds["Y"] + kinds["X"] > 0,
        "switch": kinds["SW"] + kinds["S"] + kinds["K"] > 0,
        "polarised": kinds["D"] + kinds["LED"] > 0 or any(n.startswith("CP_") for n in names),
        "usb": usb,
        "bus": kinds["U"] > 0 or any(I2C.search(n) or "CAN" in n for n in nets),
        "thermal": kinds["U"] + kinds["Q"] > 0,
    }


NOT_APPLICABLE = {      # rule -> (census key that must be true for it to apply, the reason)
    "M2": ("polarised", "no diode, LED or polarised capacitor"),
    "M6": ("ic", "no IC: no high-speed bus"),
    "M7": ("ic", "no IC"),
    "M8": ("ic", "no IC: no configuration pins"),
    "M13": ("inductor", "no inductor: no switching regulator"),
    "M14": ("inductor", "no inductor"),
    "M15": ("ic", "no IC: no regulator"),
    "M17": ("ferrite", "no ferrite bead"),
    "M18": ("active", "no IC or transistor to back-power"),
    "M19": ("transistor", "no discrete transistor"),
    "M20": ("bus", "no IC and no I2C or CAN net"),
    "M21": ("ic", "no IC: no converter"),
    "M22": ("ic", "no IC: no op-amp"),
    "M23": ("usb", "no USB connector or net"),
    "M24": ("crystal", "no crystal"),
    "M25": ("thermal", "no IC or transistor to cool"),
    "M26": ("ic", "no IC: no directional link ends here"),
    "M27": ("ic", "no IC: no strap or debug pins"),
    "M35": ("ic", "no IC"),
    "M39": ("ic", "no IC: no unused pins"),
    "M41": ("switch", "no switch, button or relay"),
    "M43": ("ic", "no IC: nothing to program"),
}


# ── MANUAL RULES WITH EVIDENCE A SCRIPT CAN READ (2026-11-10) ───────────────────────────
# ⚠ AN OPEN ITEM SHOULD BE A QUESTION ONLY A PERSON CAN ANSWER. On optical and
# output_panel M12, M30, M37 and M42 stood OPEN on every run, and output_panel M32 too,
# each asking for a paragraph of checks -- most of which a script already did (fab_package
# refuses an uncoded row, measures every part's rotation, checks drill hits) or could do
# (stock, pitch, a ground on every connector). A paragraph that is mostly done reads as
# mostly undone, and "5 OPEN" on every board teaches everyone to read OPEN as normal.
# Each rule below is split: the part a script can answer is answered here, every run --
# a broken part is a FAIL like any automatic rule -- and what is left over is the OPEN
# text, naming the exact thing a person still has to look at. With nothing left over and
# nothing broken the rule signs itself, with its evidence.
ORDER_MAX_AGE_DAYS = 7          # an order snapshot (order_check.py) older than this says nothing


def _order(ctx):
    """(order_check.py's snapshot, its age in days) or (None, None)."""
    import datetime
    try:
        d = json.load(open(ctx.stem + ".order.json", encoding="utf-8"))
        age = (datetime.date.today() - datetime.date.fromisoformat(d["checked"])).days
        return d, age
    except (OSError, ValueError, KeyError):
        return None, None


def _manifest(ctx):
    """fab_package's manifest for this board, and whether it describes THIS board file."""
    import hashlib
    path = os.path.join(os.path.dirname(os.path.abspath(ctx.stem)), "fab", ctx.name + ".fab.json")
    try:
        man = json.load(open(path, encoding="utf-8"))
    except (OSError, ValueError):
        return None, False
    sha = hashlib.sha256(open(ctx.stem + ".kicad_pcb", "rb").read()).hexdigest()
    return man, man.get("board_sha256") == sha


def _tokens(s):
    return set(re.findall(r"[A-Z0-9]+", (s or "").upper()))


def _ev_m37(ctx):
    man, same = _manifest(ctx)
    if man is None:
        return [], None, "package the board (fab_package): M37 is answered by the package's own manifest"
    if not same:
        return [], None, ("the package in fab/ was built from a different board file -- package "
                          "this one again")
    bad = [k for k in ("refilled", "drc_clean", "drill_check", "gerber_check", "independent",
                       "stackup_stated") if not man.get(k)]
    if bad:
        return ["package %s: %s" % (man.get("zip", "?"), ", ".join(
            "%s failed" % k for k in bad) + ("; " + man["independent_why"] if man.get("independent_why") else ""))], None, None
    return [], ("%s, built %s from this board file: zones refilled and DRC clean on that copy; "
                "gerbers and drill exported together from it; drill hits = the board's holes; "
                "an independent reader (gerbonara) finds every copper layer's pads and the outline "
                "where the board has them; stack-up and finish in ORDER.txt"
                % (man.get("zip"), man.get("built"))), None


# series -> (pitch mm, amps per contact). Recognised from the footprint name.
CONN_SERIES = [
    (r"JST_XH|_XH_", "JST XH", 2.50, 3.0), (r"JST_EH", "JST EH", 2.50, 3.0),
    (r"JST_PH|_PH_", "JST PH", 2.00, 2.0), (r"JST_ZH", "JST ZH", 1.50, 1.0),
    (r"JST_GH", "JST GH", 1.25, 1.0), (r"JST_SH|_SH_", "JST SH", 1.00, 1.0),
    (r"PicoBlade|53047|53048|53261", "Molex PicoBlade", 1.25, 1.0),
    (r"PinHeader|PinSocket", None, None, 3.0),
]


def _conn_pitch(fp):
    """Centre spacing of a connector's signal pads along its row (mm), or None."""
    pts = [(MM(p.GetPosition().x), MM(p.GetPosition().y)) for p in fp.Pads()
           if p.GetNumber() and re.match(r"^\d+$", p.GetNumber())]
    if len(pts) < 2:
        return None
    ds = sorted(math.hypot(a[0] - b[0], a[1] - b[1]) for i, a in enumerate(pts) for b in pts[i + 1:])
    return ds[0]


def _ev_m32(ctx):
    finds, ok, conns = [], [], []
    diff = set()
    for pr in (ctx.notes.get("diff_pairs") or []):
        for x in (pr if isinstance(pr, (list, tuple)) else pr.get("nets", ())):
            if isinstance(x, str):
                diff.add(x)
    # a path's current is shared by the contacts it names on one connector (J10.1 + J10.6
    # carry 3.8 A between them, 1.9 A each); the most any path asks of a contact is kept
    amps = collections.defaultdict(float)
    for pp in (ctx.q.get("power_paths") or []):
        for ends in ([pp.get("from")], list(pp.get("to") or [])):
            ends = [e for e in ends if e]
            by_ref = collections.Counter(e.split(".")[0] for e in ends)
            for end in ends:
                a = float(pp.get("amps", 0.0)) / by_ref[end.split(".")[0]]
                amps[end] = max(amps[end], a)
    for ref, fp in sorted(ctx.fps.items()):
        if _prefix(ref) != "J":                    # JP is a solder jumper, not a connector
            continue
        name = fp.GetFPIDAsString().split(":")[-1]
        nets = {p.GetNetname() for p in fp.Pads() if p.GetNetname() and not NOT_CONNECTED.search(p.GetNetname())}
        if not nets:
            continue
        conns.append(ref)
        ser = next(((n, pt, a) for rx, n, pt, a in CONN_SERIES if re.search(rx, name)), None)
        m = re.search(r"_P(\d+(?:\.\d+)?)mm", name)
        want = ser[1] if ser and ser[1] else (float(m.group(1)) if m else None)
        got = _conn_pitch(fp)
        if want and got and abs(got - want) > 0.03 and not re.search(r"USB|Audio|Jack|TerminalBlock", name):
            finds.append("%s (%s): pads %.2f mm apart, the series is %.2f" % (ref, name, got, want))
        elif want and got:
            ok.append("%s %s %.2f" % (ref, ser[0] if ser and ser[0] else "pitch", got))
        # every connector that carries a single-ended signal also carries a ground
        se = [n for n in nets if n not in ctx.grounds and n not in ctx.power and n not in diff]
        if se and not (nets & ctx.grounds):
            finds.append("%s carries %s and no ground" % (ref, ", ".join(sorted(se)[:4])))
        # contact rating against the declared current
        rating = ser[2] if ser else None
        if rating:
            for p in fp.Pads():
                a = amps.get("%s.%s" % (ref, p.GetNumber()))
                if a and a > rating:
                    finds.append("%s.%s carries %.2f A, the series is rated %.1f A a contact"
                                 % (ref, p.GetNumber(), a, rating))
    if not conns:
        return [], "no connector", None
    auto = "pitch measured on %s; a ground on every connector with a single-ended signal; " \
           "declared currents inside the contact ratings" % (", ".join(ok) or "-")
    return finds, auto, ("for %s: pad 1 against the maker's drawing from the mating face, and a "
                         "1:1 print offered to the real connector" % ", ".join(conns))


def _ev_order(ctx, mid):
    d, age = _order(ctx)
    if d is None:
        return None, "run order_check.py on this board (the fab's catalogue, read on order day)"
    if age > ORDER_MAX_AGE_DAYS:
        return None, ("order_check.py's snapshot is %d days old (more than %d): run it again on "
                      "order day" % (age, ORDER_MAX_AGE_DAYS))
    return d, None


def _ev_m12(ctx):
    d, why = _ev_order(ctx, "M12")
    if d is None:
        return [], None, why
    finds = []
    # quality.sourced = {code: how it is bought}: a part the fab's shelf does not hold, bought
    # ahead through the fab (global sourcing, pre-order) into the buyer's own stock. The shelf
    # count says nothing about it, so a short shelf is not a finding -- it is a line a person
    # confirms. A code NOT named there is still a finding when the shelf is short.
    sourced, ahead = dict(ctx.q.get("sourced") or {}), []
    for r in d["rows"]:
        if not r.get("code"):
            continue                    # an uncoded row is fab_package's refusal, not this one's
        if r.get("missing"):
            finds.append("%s (%s): code not in the fab's catalogue" % (r["code"], r["value"]))
            continue
        if not r.get("generic") and not (_tokens(r["value"]) <= _tokens(r.get("model"))):
            finds.append("%s is ordered as %s, which the catalogue lists as %s"
                         % (",".join(r["refs"][:3]), r["code"], r.get("model")))
        if (r.get("stock") or 0) < r["need"]:
            if r["code"] in sourced:    # bought ahead into the buyer's own stock at the fab
                ahead.append("%d x %s (%s): %s" % (r["need"], r["code"], r["value"], sourced[r["code"]]))
                continue
            finds.append("%s (%s): %s in stock, %d needed for %d build(s)"
                         % (r["code"], r["value"], r.get("stock"), r["need"], d["builds"]))
    man, same = _manifest(ctx)
    residual = None
    if man is None or not same:
        residual = "package this board (fab_package) so its rotation list and ORDER.txt exist"
    elif man.get("rotation_unchecked"):
        residual = ("in the fab's placement preview: %s (ROTATION-CHECK.txt 'not corrected')"
                    % ", ".join(man["rotation_unchecked"]))
    if ahead:                           # the shelf cannot show it, so a person confirms it
        residual = "; ".join(x for x in (residual, "in the buyer's own parts stock at the fab before "
                                         "the order is placed: " + "; ".join(ahead)) if x)
    auto = ("%d rows read on %s: every code is the part named, in stock for %d build(s); "
            "every placement's rotation measured against the fab's footprint; order-form "
            "settings in ORDER.txt" % (len(d["rows"]), d["checked"], d["builds"]))
    return finds, auto, residual


ECONOMIC_MAX_EXTENDED = 80        # the fab's cheaper assembly tier: extended part TYPES per board


def _ev_m30(ctx):
    d, why = _ev_order(ctx, "M30")
    if d is None:
        return [], None, why
    back = sorted(r for r, fp in ctx.fps.items() if fp.IsFlipped() and any(True for _ in fp.Pads()))
    ext = [r["code"] for r in d["rows"] if r.get("library") == "expand"]
    _oo = ctx.notes.get("order_options") or {}
    mask = str(_oo.get("soldermask") or _oo.get("mask") or "green").split()[0].lower()
    # THE CHEAPER TIER HAS A CEILING ON EXTENDED PART TYPES. Seen on the fab's order page
    # 2026-11-30 with a 111-type board: "Economic PCBA allows max 80 extended part types",
    # and the form would go no further until the tier was changed.
    many = len(set(ext)) > ECONOMIC_MAX_EXTENDED
    tier = "standard" if back or "green" not in mask or many else "economic"
    reason = ("parts on the back: " + ", ".join(back[:6]) if back else
              "mask " + mask if "green" not in mask else
              "%d extended part types, over the cheaper tier's %d" % (len(set(ext)), ECONOMIC_MAX_EXTENDED)
              if many else "all parts on top, %s mask" % mask)
    finds = []
    want = ctx.q.get("assembly_tier")
    if want and want != tier:
        finds.append("costed at the %s tier; this board needs %s (%s)" % (want, tier, reason))
    auto = ("every row coded (fab_package refuses otherwise); %s tier (%s); %d extended part "
            "line(s) at the fab's extra fee" % (tier, reason, len(ext)))
    return finds, auto, ("on the order page: every row shows a selected part and none quantity 0, "
                         "no option carried over from the previous board, and the %s tier quoted"
                         % tier)


def _ev_m42(ctx):
    d, why = _ev_order(ctx, "M42")
    if d is None:
        return [], None, why
    finds = []
    for r in d["rows"]:
        if r.get("code") and r.get("buyable") is False and r["code"] not in (ctx.q.get("sourced") or {}):
            finds.append("%s %s: the fab no longer sells it (%s)"
                         % (r["code"], r["value"], r.get("no_buy") or "not buyable"))
    alts = ctx.q.get("alternates") or {}
    named = [r for r in d["rows"] if r.get("code") and not r.get("generic")]
    missing = [r["value"] for r in named if r["value"] not in alts and r["code"] not in alts]
    auto = "%d distinct codes; every one sold by the fab today" % len({r["code"] for r in d["rows"] if r.get("code")})
    residual = None
    if missing:
        residual = ("the maker's lifecycle status, and a named alternate or 'none' in "
                    "quality.alternates, for: %s" % ", ".join(sorted(set(missing))[:12])
                    + (" (+%d more)" % (len(set(missing)) - 12) if len(set(missing)) > 12 else ""))
    return finds, auto, residual


# ── M2: A POLARISED PART WHOSE PADS LOOK THE SAME BOTH WAYS ROUND (2026-12-15) ─────────
# ⚠ THE FRAME FIT CANNOT SEE WHICH END IS WHICH. fab_frames fits the fab's footprint onto ours
# by pad NUMBER; a two-ended part (diode, LED, photodiode) has end lands that are the same size,
# so a library that numbers the other terminal 1 fits just as well a half turn out. On a
# sensor board ordered 2026-12-10 the fab's engineer drew all ten emitters with the cathode on
# the wrong end; the order-page reading of 12-03 that "proved" the angle had been misread, and
# nothing but that one reading stood between the fit and the build. So such a part FAILS here
# until a person has read the fab's own mark (its "+", its chamfer or its pin-1 dot) against
# our pad and recorded it -- and the reading stops counting the moment the angle sent changes.
# Readings live in the project, one per part number: polarity_reads.json beside the board's
# out/ directory (or the path in quality.polarity_reads), e.g.
#   {"C5137034": {"part": "VSMB2000X01", "mark": "+", "on_pad": "2", "means": "anode",
#                 "sent": ["bottom 90"], "order": "Y48", "read": "2026-12-15",
#                 "by": "fab engineer's 2D picture, against pcbnew"},
#    "C93623": {"part": "ESD5B5.0ST1G", "unpolarised": "bidirectional TVS", "src": "onsemi p.1"}}
POLAR_REF = re.compile(r"^(D|LED|PD|ZD|TVS|CP|VD|LD|IR)[A-Za-z]*\d", re.I)
POLAR_FP = re.compile(r"LED|Diode|SOD|SMA\b|SMB\b|SMC\b|CP_|Polarized|Photodiode|VEMD|VSMB", re.I)
CATHODE_NET = re.compile(r"(^|[_/])(K\d*|CATH\w*|KATH\w*)$|_K\d+$", re.I)
ANODE_NET = re.compile(r"(^|[_/])(A\d*|ANODE\w*)$|_A\d+$", re.I)


def half_turn_alike(lands, tol=0.05):
    """True if the copper lands [(x, y, w, h), ...] (footprint frame; w, h as drawn at the
    land's own angle) are the same set turned 180 degrees about their middle -- numbers aside."""
    if len(lands) < 2:
        return False
    cx = sum(l[0] for l in lands) / len(lands)
    cy = sum(l[1] for l in lands) / len(lands)
    left = list(lands)
    for x, y, w, h in lands:
        tx, ty = 2 * cx - x, 2 * cy - y
        hit = next((i for i, (a, b, c, d) in enumerate(left)
                    if abs(a - tx) <= tol and abs(b - ty) <= tol
                    and abs(c - w) <= tol and abs(d - h) <= tol), None)
        if hit is None:
            return False
        left.pop(hit)
    return True


def _lands(fp):
    out = []
    k = math.radians(fp.GetOrientationDegrees())
    o = fp.GetPosition()
    for p in fp.Pads():
        if p.GetAttribute() == pcbnew.PAD_ATTRIB_NPTH:
            continue
        q = p.GetPosition()
        dx, dy = (q.x - o.x) / 1e6, (q.y - o.y) / 1e6          # back to the footprint's frame
        x = dx * math.cos(k) - dy * math.sin(k)
        y = dx * math.sin(k) + dy * math.cos(k)
        s = p.GetSize()
        turn = (p.GetOrientationDegrees() - fp.GetOrientationDegrees()) % 180
        w, h = s.x / 1e6, s.y / 1e6
        if abs(turn - 90) < 1:
            w, h = h, w
        out.append((round(x, 3), round(y, 3), round(w, 3), round(h, 3)))
    return out


def _package_rows(ctx):
    """{ref: (code, 'top'|'bottom', angle)} from the fab package's own files, or None."""
    import zipfile
    man, same = _manifest(ctx)
    if man is None or not same:
        return None
    z = os.path.join(os.path.dirname(os.path.abspath(ctx.stem)), "fab", man.get("zip") or ctx.name + ".zip")
    import csv
    with zipfile.ZipFile(z) as zf:
        names = zf.namelist()
        bom = next(n for n in names if n.endswith("-bom.csv"))
        cpl = next(n for n in names if n.endswith("-cpl.csv"))
        code = {}
        for r in csv.DictReader(io.StringIO(zf.read(bom).decode("utf-8-sig"))):
            c = next((r[k] for k in r if k and "LCSC" in k.upper()), "")
            for d in (r.get("Designator") or "").split(","):
                code[d.strip()] = c.strip()
        rows = {}
        for r in csv.reader(io.StringIO(zf.read(cpl).decode("utf-8-sig"))):
            if len(r) >= 5 and r[0] in code:
                rows[r[0]] = (code[r[0]], r[3].strip().lower(), float(r[4]) % 360.0)
    return rows


def _polarity_reads(ctx):
    path = ctx.q.get("polarity_reads") or os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(ctx.stem))), "polarity_reads.json")
    try:
        return json.load(open(path, encoding="utf-8")), path
    except OSError:
        return {}, path


def _ev_m2(ctx):
    rows = _package_rows(ctx)
    if rows is None:
        return [], None, ("package this board (fab_package): M2 reads the angles the package "
                          "sends for every two-ended polarised part")
    reads, path = _polarity_reads(ctx)
    groups = collections.defaultdict(list)          # code -> [(ref, fp)]
    for ref, fp in ctx.fps.items():
        name = fp.GetFPIDAsString().split(":")[-1]
        if ref not in rows or not (POLAR_REF.match(ref) or POLAR_FP.search(name)):
            continue
        if re.match(r"^(U|Q|J|R|L|FB)\d", ref, re.I):
            continue
        if half_turn_alike(_lands(fp)):
            groups[rows[ref][0]].append((ref, fp))
    finds = []
    for code, parts in sorted(groups.items()):
        refs = sorted((r for r, _ in parts), key=_nat)
        who = refs[0] if len(refs) == 1 else "%s..%s (%d)" % (refs[0], refs[-1], len(refs))
        sent = sorted({"%s %g" % (rows[r][1], rows[r][2]) for r in refs})
        rd = reads.get(code)
        if rd and rd.get("unpolarised"):            # bidirectional: no wrong way round
            if not (rd.get("src") or "").strip():
                finds.append("%s %s: %s calls it unpolarised but gives no `src` (the datasheet "
                             "page that says it is bidirectional)" % (code, who, os.path.basename(path)))
            continue
        if not rd:
            finds.append("%s %s %s: its lands are the same turned round, so the frame fit cannot "
                         "show which end the fab puts pin 1 -- read the fab's mark against our pad "
                         "in its preview and record it in %s (sent: %s)"
                         % (code, who, ctx.fps[refs[0]].GetValue(), os.path.basename(path),
                            ", ".join(sent)))
            continue
        missing = [k for k in ("mark", "on_pad", "means", "sent", "order", "read") if not rd.get(k)]
        if missing:
            finds.append("%s %s: the reading in %s lacks %s" % (code, who, os.path.basename(path),
                                                              ", ".join(missing)))
            continue
        seen = {" ".join(str(s).lower().split()) for s in rd["sent"]}
        new = [s for s in sent if s.lower() not in seen]
        if new:
            finds.append("%s %s: now sent at %s, but the reading (%s, %s) saw %s -- read it again"
                         % (code, who, ", ".join(new), rd["order"], rd["read"], ", ".join(sorted(seen))))
            continue
        means = str(rd["means"]).lower()
        for ref, fp in parts:
            pad = ctx.pads.get("%s.%s" % (ref, rd["on_pad"]))
            if pad is None:
                finds.append("%s %s: the reading puts the mark on pad %s, which %s does not have"
                             % (code, who, rd["on_pad"], ref))
                break
            net = pad.GetNetname()
            if ("anode" in means and CATHODE_NET.search(net)) or ("cathode" in means and ANODE_NET.search(net)):
                finds.append("%s %s: the reading says the mark (%s) on pad %s is the %s, but %s pad %s "
                             "is net %s" % (code, who, rd["mark"], rd["on_pad"], means, ref, rd["on_pad"], net))
                break
    auto = ("%d two-ended polarised part number(s) whose lands look the same turned round, each "
            "read in the fab's preview at the angle sent now (%s)"
            % (len(groups), ", ".join(sorted(groups)) or "none")) if groups else \
        "no two-ended polarised part whose lands look the same turned round"
    return finds, auto, ("the rest of M2: for every other polarised part, the cathode/negative "
                         "pin in the generator is the pad the footprint numbers as that pin")


EVIDENCE = {"M2": _ev_m2, "M12": _ev_m12, "M30": _ev_m30, "M32": _ev_m32, "M37": _ev_m37,
            "M42": _ev_m42}


def doc_rules():
    """({A id: title}, [(M id, title, text)]) parsed from PCB_QUALITY.md."""
    auto, manual = {}, []
    try:
        text = open(DOC, encoding="utf-8").read()
    except OSError:
        return auto, manual
    for m in re.finditer(r"^### (A\d+) — (.+)$", text, re.M):
        auto[m.group(1)] = m.group(2).strip()
    for m in re.finditer(r"^- \*\*(M\d+) — (.+?)\*\*\s*(.*?)(?=^- \*\*M\d+|^#|^---|\Z)", text,
                         re.M | re.S):
        manual.append((m.group(1), m.group(2).strip().rstrip("."),
                       " ".join(m.group(3).split())))
    return auto, manual


def run(stem, verbose=True, brief=False):
    """Run every rule on the board at `stem`. Returns (fails, opens) and writes
    <stem>.quality.json. `brief` prints each open manual item as its title only."""
    auto, manual = doc_rules()
    if set(auto) != set(RULES):
        raise SystemExit("quality.py and PCB_QUALITY.md disagree about the automated rules: "
                         "code has %s, the document has %s"
                         % (sorted(RULES), sorted(auto)))
    ctx = Ctx(stem)
    results, fails, waived = [], 0, 0
    say = print if verbose else (lambda *a, **k: None)
    say("%s: quality pass (cadkit/PCB_QUALITY.md)" % ctx.name)
    import build_stamp
    built = build_stamp.check(stem, say=print)       # loud even when not verbose
    for rid in sorted(RULES, key=lambda r: int(r[1:])):
        try:
            rows = RULES[rid](ctx)
        except Exception as exc:                     # a check that breaks is a finding
            rows = [("-", False, "the check itself failed: %r" % (exc,))]
        bad = []
        for subject, ok, text in rows:
            # ok="warn" is bookkeeping, not copper: printed, counted in neither fails nor opens
            status = ("WARN" if ok == "warn" else "ok" if ok
                      else ("note" if ok is None else "FAIL"))
            hard = ok is False and is_hard(rid, text)
            if ok is False:
                why = ctx.waived(rid, subject)
                if why and hard:
                    text += "  [a waiver is written for this and is IGNORED: a hard finding"\
                            " is fixed, not waived]"
                elif why:
                    status, text = "WAIVED", "%s  [waived: %s]" % (text, why)
                    waived += 1
                if status == "FAIL":
                    text = ("[hard] " if hard else "[soft] ") + text
            results.append({"rule": rid, "subject": subject, "status": status, "text": text,
                            "hard": hard})
            if status != "ok":
                bad.append((status, subject, text))
        nfail = sum(1 for s, _a, _b in bad if s == "FAIL")
        fails += nfail
        say("  %s %-4s %s -- %d checked%s" % ("FAIL" if nfail else "ok  ", rid, auto[rid],
                                              len(rows),
                                              (", %d FAIL" % nfail) if nfail else ""))
        for status, subject, text in bad:
            say("        %-6s %s" % (status, text))
        if nfail and rid in HINT:
            say("        -> %s" % HINT[rid])
    signed = ctx.q.get("manual", {}) or {}
    opens = 0
    census = _census(ctx)
    for mid, title, text in manual:
        note = signed.get(mid)
        key, why = NOT_APPLICABLE.get(mid, (None, None))
        if not note and key and not census[key]:
            results.append({"rule": mid, "subject": title, "status": "n/a", "text": why})
            if not brief:
                say("  n/a  %-4s %s -- %s" % (mid, title, why))
            continue
        if mid in EVIDENCE:
            try:
                finds, auto_txt, residual = EVIDENCE[mid](ctx)
            except Exception as exc:                 # a check that breaks is a finding
                finds, auto_txt, residual = ["the check itself failed: %r" % (exc,)], None, text
            nf = 0
            for f in finds:
                why = ctx.waived(mid, f.split(" ")[0])
                st = "WAIVED" if why else "FAIL"
                results.append({"rule": mid, "subject": title, "status": st,
                                "text": f + ("  [waived: %s]" % why if why else "")})
                if why:
                    waived += 1
                else:
                    nf += 1
                say("        %-6s %s %s" % (st, mid, f))
            fails += nf
            if nf:
                # a failing rule is not also signed: the note beside it would read as "ok"
                say("  FAIL %-4s %s -- %d finding(s)" % (mid, title, nf))
                continue
            if residual is None and not nf:
                results.append({"rule": mid, "subject": title, "status": "signed",
                                "text": (note + " | " if note else "") + "auto: " + (auto_txt or "")})
                say("  ok   %-4s %s -- auto: %s" % (mid, title, auto_txt))
                continue
            if note:
                results.append({"rule": mid, "subject": title, "status": "signed",
                                "text": note + (" | auto: " + auto_txt if auto_txt else "")})
                say("  ok   %-4s %s -- %s" % (mid, title, note))
                continue
            if residual is None:                     # broken: the FAIL says it; no OPEN as well
                continue
            opens += 1
            results.append({"rule": mid, "subject": title, "status": "OPEN", "text": residual})
            say("  OPEN %-4s %s" % (mid, title))
            say("        left for a person: %s" % residual)
            if auto_txt and not brief:
                say("        done by the pass: %s" % auto_txt)
            continue
        results.append({"rule": mid, "subject": title, "status": "signed" if note else "OPEN",
                        "text": note or text})
        if note:
            say("  ok   %-4s %s -- %s" % (mid, title, note))
        else:
            opens += 1
            say("  OPEN %-4s %s" % (mid, title))
            if not brief:
                say("        %s" % text)
    stale = sorted(set(signed) - {m[0] for m in manual})
    for mid in stale:
        say("  !!   %s is signed in the board's notes and is not a rule in PCB_QUALITY.md" % mid)
    if opens and brief:
        say("        -> what each OPEN item asks for is in cadkit/PCB_QUALITY.md (or run "
            "quality.py without --brief); sign each in quality.manual with the evidence")
    with open(stem + ".quality.json", "w", encoding="utf-8") as fh:
        json.dump({"board": ctx.name, "fail": fails, "open": opens, "waived": waived, "built": built,
                   "results": results}, fh, indent=1)
    say("%s: quality %d FAIL, %d OPEN manual item(s)%s%s"
        % (ctx.name, fails, opens, (", %d waived" % waived) if waived else "",
           "" if built == "current" else "  [%s BOARD]" % built.upper()))
    return fails, opens


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if not args:
        raise SystemExit("usage: quality.py [--brief] <board stem> [<stem> ...]")
    total = 0
    for a in args:
        f, _o = run(os.path.abspath(a[:-10] if a.endswith(".kicad_pcb") else a),
                    brief="--brief" in sys.argv)
        total += f
    sys.exit(1 if total else 0)
