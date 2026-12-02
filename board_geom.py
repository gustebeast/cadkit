"""Printed-circuit boards in the CAD, READ BACK FROM THE ROUTED BOARD.

The KiCad side (`cadkit/kicad_geom.py`, run under KiCad's own Python) writes one
`<board>.geom.json` per routed `.kicad_pcb`: the outline polygon and its cutouts, the
laminate thickness, and for every footprint its position, rotation, side, F.Fab BODY
box, courtyard, through-hole pad extent -- plus the board-level silkscreen text. This
module is the CadQuery side: it turns that file into solids and answers the questions a
housing asks (where is that connector's mouth, how far do the tails hang, where does
the lead leave).

    from cadkit.board_geom import Boards
    BOARDS = Boards("elec/geom")                 # the folder the exporter writes to
    pcb   = BOARDS.solid("controller")           # laminate + every part body + THT tails
    env   = BOARDS.solid("controller", mated=True)   # ...with plugs seated: what to clear
    m     = BOARDS.mouth("controller", "J1")     # a panel connector's mouth, board frame
    p, d  = BOARDS.wire_exit("controller", "J3", 2)  # where way 2's wire leaves J3's plug
    plug  = BOARDS.plug_solid("controller", "J3")    # ...and the crimp housing it leaves
    ink   = BOARDS.ink("controller")             # the lettering, both faces, its own part

`cadkit/board_check.py` then closes the loop: it probes the solid your project actually
places in the assembly against the same file, so a board the CAD draws wrongly -- a part
missing, a board mirrored, a cutout forgotten -- fails a gate instead of shipping.

WHY READ IT BACK AT ALL. A board modelled from a hand-typed table of anchors can only be
checked against the numbers it was typed from, and that comparison always agrees with
itself. On the project this came from it agreed while two panel connectors' bodies
stopped 0.54 mm short of the board edge (their COURTYARDS were flush; a courtyard is the
keep-out, not the part), a barrel jack faced along the board instead of out of the panel,
and a USB-C hole was cut 7.85 mm above its receptacle. None of that is visible in a copy
of the placements. All of it is visible in the routed board.

WHAT KiCad DOES NOT CARRY lives in the tables below, keyed by FOOTPRINT NAME, because it
is a fact about the PART and the same on every board in every project:

    HEIGHT    how tall the body stands above the board face          (required)
    TAIL      how far through-hole legs hang below it, 0.0 = SMD     (required by tails())
    THT_LEGS  one box per leg, for a part whose legs are far apart   (optional)
    PANEL     a panel connector's mouth, axis height, nose, opening  (optional)

A footprint with no HEIGHT raises rather than being left out: a part with no height is a
part the CAD would silently not draw. Add what your project needs by passing dicts to
`Boards(...)` -- they are laid OVER the shared tables -- and promote a new part's entry
here once it has a source worth citing.

FRAME. A board's own frame: centred on its Edge.Cuts bounding box in XY (+Y UP -- the
exporter flips KiCad's), underside at z = 0, front-side parts rising +Z. Place the
result in your assembly with an ordinary translate/rotate.
"""
from __future__ import annotations

import json
import math
import os

import cadquery as cq

from . import pcb as _pcb

# ── BODY HEIGHT above the board face, per footprint ──────────────────────────────────
# 0.0 means bare copper (a test pad, a solder jumper): nothing stands there, and saying
# so here keeps it out of every solid without a special case at each call site.
HEIGHT = {
    # chip passives, diodes, small-signal packages: package maximum heights
    "C_0402_1005Metric": 0.55, "R_0402_1005Metric": 0.50, "R_0603_1608Metric": 0.55,
    "C_0603_1608Metric": 0.90, "R_0805_2012Metric": 0.65,
    "R_1206_3216Metric": 0.65,          # thick film, 0.55 +- 0.10 (UNI-ROYAL 1206 series)
    "C_0805_2012Metric": 1.45, "C_1206_3216Metric": 1.60, "C_1210_3225Metric": 1.80,
    "L_0603_1608Metric": 0.95, "Fuse_1206_3216Metric": 1.10,
    "Fuse_0805_2012Metric": 1.10,                # 0805 PTC: 1.0 max body + fillet
    "D_SMA": 2.20, "D_SMB": 2.45, "D_SOD-123": 1.10, "D_SOD-523": 0.75,
    "D_SMC": 2.62,                               # JEDEC DO-214AB, dim D max
                                                 # (Littelfuse SMCJ, Physical
                                                 # Specifications). The SMB
                                                 # beside it is DO-214AA.
    "SOT-23": 1.30, "SOT-23-5": 1.45, "SOT-23-6": 1.10,
    "TO-252-2": 2.40,                            # DPAK: 2.38 max seated height
    "SOT-363_SC-70-6": 1.10,                       # TI DCK, SCES424O section 11
    "SOIC-8_3.9x4.9mm_P1.27mm": 1.75, "SOIC-8-1EP_3.9x4.9mm_P1.27mm_EP2.29x3mm": 1.75,
    "TSSOP-14_4.4x5mm_P0.65mm": 1.20, "TSSOP-16_4.4x5mm_P0.65mm": 1.20,
    "TSSOP-20_4.4x6.5mm_P0.65mm": 1.20,
    "QSOP-16_3.9x4.9mm_P0.635mm": 1.75,                    # JEDEC MO-137 AB, A max (WCH CH334R)
    "HTSSOP-20-1EP_4.4x6.5mm_P0.65mm_EP3.4x6.5mm_Mask2.75x3.43mm": 1.20,   # TI PWP max
    "QFN-16-1EP_3x3mm_P0.5mm_EP1.45x1.45mm": 0.80,
    "QFN-28-1EP_4x4mm_P0.4mm_EP2.4x2.4mm": 0.90,
    "LQFP-48_7x7mm_P0.5mm": 1.60,                         # JEDEC MS-026 BBC, A max (WCH LQFP48)
    "Texas_UQFN-10_1.5x2mm_P0.5mm": 0.55,                  # TI RSE0010A, A max
    "QFN-68-1EP_8x8mm_P0.4mm_EP5.2x5.2mm": 0.90,
    "HVQFN-24-1EP_4x4mm_P0.5mm_EP2.5x2.5mm": 0.80,
    "Texas_RNX0012_VQFN-HR-12_2x3mm_P0.5mm": 0.90,          # TI RNX0012B, 0.8 +0.1
    "Crystal_SMD_3225-4Pin_3.2x2.5mm": 0.90,
    # inductors, relays, LEDs
    "L_Taiyo-Yuden_NR-30xx": 1.50, "L_Bourns-SRN6028": 2.80,
    "L_TDK_VLS6045EX_VLS6045AF": 4.50,
    "L_Sunlord_SWPA4030S": 3.00,                            # 4.0 x 4.0 x 3.0
    "Relay_DPDT_FRT5_SMD": 5.10,
    "Relay_DPDT_Omron_G6K-2F-Y": 5.20,                      # Omron: 10 x 6.5 x 5.2
    "XINGLIGHT_XL-5050RGBW": 1.60,                          # LCSC C7371891: 5.0x5.0x1.6
    "LED_0603_1608Metric": 0.80, "LED_0805_2012Metric": 1.10,   # TYPICAL chip-LED maxima, not one part's drawing
    # JST: top entry bodies, and side entry (cadkit.pcb carries the drawings' numbers)
    "JST_XH_B2B-XH-A_1x02_P2.50mm_Vertical": 7.0,
    "JST_XH_B4B-XH-A_1x04_P2.50mm_Vertical": 7.0, "JST_XH_B6B-XH-A_1x06_P2.50mm_Vertical": 7.0,
    "JST_PH_B4B-PH-K_1x04_P2.00mm_Vertical": 6.0,              # JST ePH p.2, top entry
    "JST_PH_B6B-PH-K_1x06_P2.00mm_Vertical": 6.0,
    "JST_PH_B8B-PH-K_1x08_P2.00mm_Vertical": 6.0,
    "JST_PH_S4B-PH-SM4-TB_1x04-1MP_P2.00mm_Horizontal": 5.5,   # cadkit.pcb PH_SIDE_H
    "JST_PH_S6B-PH-SM4-TB_1x06-1MP_P2.00mm_Horizontal": 5.5,
    "JST_PH_S8B-PH-SM4-TB_1x08-1MP_P2.00mm_Horizontal": 5.5,
    "JST_PH_S4B-PH-K_1x04_P2.00mm_Horizontal": 4.85,           # cadkit.pcb PH_THT_SIDE_H
    "Kangshen_DSHP01TSGER": 2.3,      # slide DIP: body 5.4 x 2.88 x 2.3 (drawing DSHP-001-S-A)
    "JST_XH_S4B-XH-SM4-TB_1x04-1MP_P2.50mm_Horizontal": 6.0,   # JST eXH p.6 (was 5.75,
                                                               # the TOP-entry part's depth)
    "JST_XH_S4B-XH-A_1x04_P2.50mm_Horizontal": 6.1,            # JST eXH p.5, side entry THT
    "JST_SH_SM04B-SRSS-TB_1x04-1MP_P1.00mm_Horizontal": 2.95,  # JST SH side view: 6.25 x 2.95
    # headers and sockets
    "PinSocket_2x20_P2.54mm_Vertical": 8.5,        # the Pi-HAT socket's body = its standoff
    "PinHeader_1x20_P2.54mm_Vertical": 8.54,       # 2.54 insulator + 6.0 of pin
    "PinHeader_2x07_P1.27mm_Horizontal": 4.0,      # HX PZ1.27-2x7P: LISTED 3.9, no drawing
    "IDC-Header_2x07_P2.54mm_Horizontal": 10.0,    # ESTIMATE: generous standard body
    # panel connectors (see PANEL for their mouths)
    "Jack_6.35mm_Neutrik_NMJ4HCD2_Horizontal": 15.67,     # Neutrik's STEP: body top
    "Jack_6.35mm_Neutrik_NMJ6HCD2_Horizontal": 15.67,     # same housing, two more contacts
    "Kycon_KPJX-4S-S": 15.0,                       # 14.4 of body + the 0.6 top boss
    "USB_A_Receptacle_GCT_USB1046": 6.60,
    "USB_C_Receptacle_HRO_TYPE-C-31-M-12": 3.25,   # HRO's model: shell z 0.05..3.25
    "TerminalBlock_MaiXu_MX126-5.0-02P_1x02_P5.00mm": 10.5,
    # controls and contacts
    "Alps_RKJXT1F42001": 8.30,                     # the 17x17 CASE only, off Alps' 3D model;
                                                   # collar to 10.20, D-shaft 11.10..17.10
    "Xinyangze_YZF0002-38080-02": 3.80,            # pogo BARREL; the plunger is not in F.Fab
    # bare copper: no body
    "TestPoint_Pad_D1.5mm": 0.0, "TestPoint_Pad_D1.0mm": 0.0,
    "SolderJumper-2_P1.3mm_Open_RoundedPad1.0x1.5mm": 0.0,
    "SolderJumper-3_P1.3mm_Bridged12_RoundedPad1.0x1.5mm": 0.0,
}

# ── TAIL LENGTH below the board, per footprint; 0.0 = surface mount ──────────────────
# The other side of HEIGHT and needed for the same reason: KiCad does not carry it, and a
# part that has it goes straight through anything mounted against the board's underside.
# tails() REQUIRES an entry for every footprint on the board it is asked about, so a new
# part forces the decision instead of defaulting to "no tail" and being wrong silently.
TAIL = {
    "Alps_RKJXT1F42001": 3.5,                    # ten terminals + the position lug
    "PinHeader_1x20_P2.54mm_Vertical": 3.0,
    "IDC-Header_2x07_P2.54mm_Horizontal": 3.0,
    "PinHeader_2x07_P1.27mm_Horizontal": 1.5,    # ESTIMATE: ~3 mm tail less a 1.6 board
    "R_0402_1005Metric": 0.0, "C_0402_1005Metric": 0.0, "C_0805_2012Metric": 0.0,
    "R_0603_1608Metric": 0.0, "LED_0603_1608Metric": 0.0, "LED_0805_2012Metric": 0.0,
    "C_0603_1608Metric": 0.0, "R_0805_2012Metric": 0.0,
    "JST_XH_B2B-XH-A_1x02_P2.50mm_Vertical": 3.4, "JST_XH_B4B-XH-A_1x04_P2.50mm_Vertical": 3.4, "JST_XH_B6B-XH-A_1x06_P2.50mm_Vertical": 3.4,   # cadkit.pcb XH_POST_TAIL
    "TestPoint_Pad_D1.5mm": 0.0, "TestPoint_Pad_D1.0mm": 0.0,
    "C_1206_3216Metric": 0.0, "Fuse_1206_3216Metric": 0.0, "R_1206_3216Metric": 0.0,
    "Fuse_0805_2012Metric": 0.0, "TO-252-2": 0.0,
    "SolderJumper-3_P1.3mm_Bridged12_RoundedPad1.0x1.5mm": 0.0,
    "XINGLIGHT_XL-5050RGBW": 0.0,
    "HTSSOP-20-1EP_4.4x6.5mm_P0.65mm_EP3.4x6.5mm_Mask2.75x3.43mm": 0.0,
    "Texas_RNX0012_VQFN-HR-12_2x3mm_P0.5mm": 0.0, "L_Sunlord_SWPA4030S": 0.0,
    "JST_PH_S6B-PH-SM4-TB_1x06-1MP_P2.00mm_Horizontal": 0.0,
    # through-hole JST posts stand 3.4 mm below the seating plane, top or side entry
    "JST_PH_B4B-PH-K_1x04_P2.00mm_Vertical": 3.4, "JST_PH_B6B-PH-K_1x06_P2.00mm_Vertical": 3.4,
    "JST_XH_S4B-XH-A_1x04_P2.50mm_Horizontal": 3.4,
    "JST_PH_S4B-PH-K_1x04_P2.00mm_Horizontal": 3.4,            # cadkit.pcb PH_THT_TAIL
    "JST_SH_SM04B-SRSS-TB_1x04-1MP_P1.00mm_Horizontal": 0.0,
    "Xinyangze_YZF0002-38080-02": 0.0,
}

# ── ONE BOX PER LEG, for a part whose through-hole legs are far apart ────────────────
# solid() draws a THT part's tails as ONE slab under the bounding box of its through-hole
# pads, which is right for a pin row and wrong for a part like a barrel jack: eleven lands
# spanning 13 x 18.6 mm make a slab whose empty corner collides with things no leg touches.
# A footprint listed here gets one box per leg instead:
#   (x, y, size_x, size_y) in the FOOTPRINT's own frame -- KiCad's, +Y down, as the
#   .kicad_mod has it -- each the HOLE the leg passes through.
THT_LEGS = {
    "Kycon_KPJX-4S-S": [
        (-2.9, -14.65, 0.6, 2.7), (2.9, -14.65, 0.6, 2.7),      # pins 1, 2
        (-2.5, -11.0, 0.6, 2.7), (2.5, -11.0, 0.6, 2.7),        # pins 3, 4
        (-7.8, -16.0, 0.6, 2.7), (7.8, -16.0, 0.6, 2.7),        # rear shell legs
        (-7.8, -7.5, 2.2, 2.2), (7.8, -7.5, 2.2, 2.2),          # front shell legs
        (0.0, -5.5, 2.2, 1.0),                                  # shell tab
        (-2.5, -7.5, 1.7, 1.7), (2.5, -7.5, 1.7, 1.7),          # the two plastic pegs
    ],
}

# ── PANEL CONNECTORS: the facts a panel is cut to ───────────────────────────────────
#   mouth   the mouth's direction in the footprint's OWN frame (KiCad's, +Y DOWN)
#   axis_h  mouth axis above the board's top face
#   nose    what stands IN FRONT of the F.Fab body, along the mouth: ("round", d, length)
#   opening the panel hole: ("round", d) | ("stadium", w, h) | ("rect", w, h[, z_centre])
#   mount   "rear": the body's shoulder bears on the panel's INSIDE and a nut clamps it;
#           "through": the body itself passes into the panel toward its outer face
# A rear-mount part may also carry:
#   stub    (d, length) in front of the shoulder, INSIDE the F.Fab outline
#   nut     (head A/F, head thickness, shank d, shank length)
#   clamp   the panel thickness the nut clamps
#   boss_d / cbore_d   the pad behind the panel, and the face counterbore for the nut
# A through-mount part may also carry:
#   past_edge  "stadium": what stands PAST the board's outline is drawn as the shell's
#           rounded section (body width x height, ends of radius height / 2), not the fab
#           box -- the box's square corners would collide with a panel's stadium opening
#           that the real shell clears
PANEL = {
    # Neutrik NMJ4HCD2, off Neutrik's STEP and drawing ST-NMJ4HCD2: bore axis 8.14 above
    # the PCB; a 3.0 mm O11.4 stub in front of the shoulder, which F.Fab draws as the last
    # 3.0 of the outline; a nose nut (2.05 hex head, A/F 11, on a 3.74 shank) that clamps
    # a 3.0..4.7 panel against the shoulder. cbore 15.6 = a thin-wall 11 mm socket + 0.2.
    "Jack_6.35mm_Neutrik_NMJ4HCD2_Horizontal": dict(
        mouth=(1.0, 0.0), axis_h=8.14, nose=None, stub=(11.4, 3.0),
        nut=(11.0, 2.05, 9.0, 3.74), clamp=4.0, boss_d=18.8, cbore_d=15.6,
        opening=("round", 11.8), mount="rear"),
    # the TRS sibling: Neutrik's D-series housing is common to both
    "Jack_6.35mm_Neutrik_NMJ6HCD2_Horizontal": dict(
        mouth=(1.0, 0.0), axis_h=8.14, nose=None, stub=(11.4, 3.0),
        nut=(11.0, 2.05, 9.0, 3.74), clamp=4.0, boss_d=18.8, cbore_d=15.6,
        opening=("round", 11.8), mount="rear"),
    # HRO TYPE-C-31-M-12, off HRO's model: shell 8.94 x 3.20 on the board, axis 1.65 up,
    # mouth = footprint +Y. The opening is OVERMOLD-sized (USB-C plug overmold max
    # 12.35 x 6.50), so a plug can follow a receptacle that sits back from the face.
    "USB_C_Receptacle_HRO_TYPE-C-31-M-12": dict(
        mouth=(0.0, 1.0), axis_h=1.65, nose=None,
        opening=("stadium", 12.8, 7.0), mount="through", past_edge="stadium"),
    # Kycon KPJX-4S-S, drawing rev A17: body 16.0 x 13.4 x 14.4 (15.0 over the top boss),
    # axis 7.1 above the PCB, and a O12.9 x 4.0 nose in front of the body. Mouth = +Y.
    "Kycon_KPJX-4S-S": dict(
        mouth=(0.0, 1.0), axis_h=7.1, nose=("round", 12.9, 4.0),
        opening=("round", 13.5), mount="through"),
}

# A top-entry JST with its plug seated -- what a housing has to leave room for.
XH_MATED_H = 9.8          # JST's "assembled board height" for B*B-XH-A + XHP
PH_MATED_H = 8.0          # ESTIMATE: 6.0 body + the PHR's reach; confirm off JST ePH
# The protrusion below the board of an untrimmed 2.00/2.54 header post. Trimming is an
# assembly step nobody specifies, so the untrimmed case is the one that has to fit.
THT_TAIL = _pcb.XH_POST_TAIL                  # 3.4
# A SIDE-ENTRY connector's plug leaves through the board edge: how far the mated pair
# reaches past the socket body, by footprint-name prefix.
SIDE_PLUG_RUN = {"JST_PH_": _pcb.PH_PLUG_RUN, "JST_XH_": 7.5,
                 "JST_PH_S4B-PH-K_": _pcb.PH_THT_PLUG_RUN}   # THT side: the longest prefix wins

SILK_T = 0.02            # ink stands this far off the laminate, so its faces are not
                         # coplanar with the board's and a viewer does not fight over them
SILK_CAP = 0.72          # a KiCad text "size" is its capital height; a font size is its em
# THE BARE METAL OF A LAND, by the finish the board is ordered in
LAND_RGB = {"hasl": (0.88, 0.88, 0.86), "enig": (0.83, 0.68, 0.25)}


# A BOARD IS DRAWN THE COLOUR OF ITS SOLDER MASK, the one it is ordered in, so the model
# shows what will be in the hand. The laminate under a mask darkens it: these are the
# colours of a made board, not of the ink.
SOLDER_MASK = {
    "green":  (0.03, 0.33, 0.14),
    "black":  (0.035, 0.04, 0.045),
    "blue":   (0.04, 0.16, 0.45),
    "red":    (0.55, 0.06, 0.07),
    "yellow": (0.78, 0.62, 0.08),
    "white":  (0.93, 0.93, 0.91),
    "purple": (0.28, 0.10, 0.42),
}


def mask_rgb(order: str = "green"):
    """(r, g, b) for a solder mask as an order names it: 'black', 'Matte Black',
    'black -- and why'. Green, the fabs' default, if it names none."""
    words = str(order or "").lower().replace("-", " ").split()
    for w in words:
        if w in SOLDER_MASK:
            return SOLDER_MASK[w]
    return SOLDER_MASK["green"]


def fp_name(fpid: str) -> str:
    """'Library:Footprint' -> 'Footprint' -- the key every table here uses."""
    return fpid.split(":")[-1]


def _box(w, l, h, x=0.0, y=0.0, z=0.0) -> cq.Workplane:
    """A w x l x h box CENTRED on (x, y, z)."""
    return cq.Workplane("XY").box(w, l, h).translate((x, y, z))


def _rot(v, deg):
    """A footprint-frame vector (KiCad, +Y down) into the board frame (+Y up), for a
    footprint at KiCad orientation `deg` (counter-clockwise as drawn on screen)."""
    t = math.radians(deg)
    lx, ly = v
    x = lx * math.cos(t) + ly * math.sin(t)
    y = -lx * math.sin(t) + ly * math.cos(t)
    return (round(x, 9), round(-y, 9))


PLATE_HOLE_MIN = 1.5     # mm: a plated hole this wide or wider is cut through the laminate in plate()


class Boards:
    """Every routed board in one geom folder, with the part facts to draw them.

    `height`, `tail`, `tht_legs` and `panel` are laid OVER this module's tables, so a
    project adds its own parts (or overrides a figure) without editing cadkit. The merged
    tables are the instance's `.HEIGHT`, `.TAIL`, `.THT_LEGS`, `.PANEL`.

    `silk_font` is the path of a TTF/OTF to draw the lettering in, and `silk_cap` that
    font's capital height as a fraction of its em (OS/2 sCapHeight / unitsPerEm). Left
    out, the lettering is drawn in the CAD kernel's default face. Either way it is only
    as true as the font is the one the fab's ink was plotted in.

    `silk_subst` redraws characters the font draws wrongly, WITHOUT editing the font:
    {char: (stand_in, dy)} draws `char` as the font's own `stand_in` glyph moved `dy`
    capital-heights up (negative is down). {"_": ("-", -0.6)} is an underscore made of
    the hyphen's bar, for a display face whose underscore slot holds an ornament. The
    stand-in has to be ONE plain outline that no other character in the label shares a
    size with, because that size is how its faces are found again.
    """

    def __init__(self, geom_dir, *, height=None, tail=None, tht_legs=None, panel=None,
                 xh_mated_h=XH_MATED_H, ph_mated_h=PH_MATED_H, tht_tail=THT_TAIL,
                 side_plug_run=None, silk_font=None, silk_cap=SILK_CAP,
                 silk_subst=None, unmated=(), finish="hasl", body_material=None):
        self.geom_dir = os.fspath(geom_dir)
        self.HEIGHT = dict(HEIGHT, **(height or {}))
        self.TAIL = dict(TAIL, **(tail or {}))
        self.THT_LEGS = dict(THT_LEGS, **(tht_legs or {}))
        self.PANEL = dict(PANEL, **(panel or {}))
        self.xh_mated_h, self.ph_mated_h, self.tht_tail = xh_mated_h, ph_mated_h, tht_tail
        self.side_plug_run = dict(SIDE_PLUG_RUN, **(side_plug_run or {}))
        self.silk_font = os.fspath(silk_font) if silk_font else None
        self.silk_cap = silk_cap
        self.land_rgb = LAND_RGB[finish]         # the pads' colour: tin, or gold for ENIG
        self.silk_subst = dict(silk_subst or {})
        # connectors nothing is plugged into, as (board, ref): the viewer draws the
        # header and no housing in it (cadkit.web.boards) -- and a holder nothing is
        # fitted in, such as a fuse holder with its blade out, empty (cadkit.web.parts)
        self.UNMATED = {tuple(u) for u in unmated}
        # {footprint name: material} -- what a part's BODY is made of where the web view has
        # no model for it (KiCad's library has none here, cadkit.web.parts draws none): the
        # box is then shown as that material. THERE IS NO DEFAULT: an undeclared box fails
        # the web export (cadkit.web.boards.detail) rather than showing as board-green.
        self.BODY_MATERIAL = dict(body_material or {})
        self._cache = {}

    def __kept_key__(self) -> str:
        """What cadkit.kept names this by: the settings and every board file in geom_dir by
        content -- not the read cache, whose contents depend on what asked first."""
        import hashlib
        h = hashlib.sha1()
        for k, v in sorted(vars(self).items()):
            if k != "_cache":
                h.update(("%s=%r;" % (k, sorted(v) if isinstance(v, set) else v)).encode())
        try:
            names = sorted(os.listdir(self.geom_dir))
        except OSError:
            names = []
        for n in names:
            f = os.path.join(self.geom_dir, n)
            if n.endswith(".json") and os.path.isfile(f):
                with open(f, "rb") as fh:
                    h.update(n.encode() + hashlib.sha1(fh.read()).digest())
        return "Boards:" + h.hexdigest()

    # ── reading ──────────────────────────────────────────────────────────────────
    def load(self, board: str) -> dict:
        """The routed board's exported geometry (see cadkit/kicad_geom.py). Cached: the
        file is read once per process."""
        if board not in self._cache:
            path = os.path.join(self.geom_dir, board + ".geom.json")
            with open(path, encoding="utf-8") as fh:
                self._cache[board] = json.load(fh)
        return self._cache[board]

    def footprint(self, board: str, ref: str) -> dict:
        for f in self.load(board)["footprints"]:
            if f["ref"] == ref:
                return f
        raise KeyError("%s has no %s -- was the board re-routed and re-exported?"
                       % (board, ref))

    def tails(self, board: str):
        """[(ref, fab, tail)] for every footprint with a body, tail 0.0 for surface mount."""
        out = []
        for f in self.load(board)["footprints"]:
            if not f["fab"]:
                continue
            name = fp_name(f["fpid"])
            if name not in self.TAIL:
                raise KeyError("%s: no TAIL for %s -- say whether it has through-hole legs, "
                               "because anything against the board's underside has to clear "
                               "them" % (board, name))
            out.append((f["ref"], f["fab"], self.TAIL[name]))
        return out

    def holes(self, board: str):
        """[(x, y, d)] the board's cut holes (its mounting holes), board frame."""
        out = []
        for h in self.load(board).get("holes", []):
            # the BOX centre, not the vertex mean: KiCad spaces an arc's points unevenly,
            # and the mean of one board's came out 0.8 mm off its hole
            xs, ys = [p[0] for p in h], [p[1] for p in h]
            out.append(((min(xs) + max(xs)) / 2.0, (min(ys) + max(ys)) / 2.0,
                        max(max(xs) - min(xs), max(ys) - min(ys))))
        return out

    def silk_boxes(self, board: str, side: str = "F"):
        """[(x0, x1, y0, y1)] of every board-level label on that side, in solid()'s frame."""
        return [tuple(lab["box"]) for lab in self.load(board).get("silk", [])
                if lab["side"] == side and lab.get("kind") != "ref"]

    # ── where things are ─────────────────────────────────────────────────────────
    def plug(self, board: str, ref: str):
        """The crimp housing seated in JST header `ref`, in the board frame -- THE ONE
        PLACE that says where a plug is and where each of its wires leaves it. None for a
        part cadkit.pcb.JST_SERIES has no numbers for (then way() falls back to
        lead_exit(), as it always did).

            housing   "XHP-8", "PHR-4", "ZHR-4": what to order and crimp
            ways      {way number: (x, y, z)} the centre of that way's wire cavity ON THE
                      HOUSING'S BACK FACE -- where the insulation enters the plastic
            out       unit vector a wire leaves along: the board's normal off a top-entry
                      header, out of the mouth in the board's plane off a side-entry one
            row       unit vector along the row, way 1 toward way n
            up        unit vector to the housing's rail side (cadkit.pcb.JST_SERIES `near`)
            o         the middle of the row on the back face
            length, proud   the housing along `out`, and how much of it shows

        EVERY WAY IS ON ITS OWN PAD, READ from the routed board (the geom file's `pads`),
        not rebuilt from a pitch and the footprint's rotation. That arithmetic is right
        until a footprint numbers its ways from the other end, and then it is wrong by a
        mirror image -- every conductor exactly on a contact, the wrong one, which no
        clearance check can see (five lever boards and a leg joint were drawn that way).
        The MOUTH of a side-entry part is read off the geometry too: the pad row is at
        its back, so the mouth is the F.Fab edge on the other side of the body from the
        pads. Everything else -- how far the housing stands proud, how high its contact
        axis is -- is cadkit.pcb.JST_SERIES, which also says where each number is from.

        cadkit.pcb.jst_housing draws the housing from the same record (plug_solid), so
        the drawn cavity is centred on `ways[n]` by construction."""
        f = self.footprint(board, ref)
        name = fp_name(f["fpid"])
        part = _pcb.jst_part(name)
        if part is None or not f.get("fab"):
            return None
        s = _pcb.JST_SERIES[part["series"]]
        pads, n = f.get("pads") or {}, part["n"]
        gone = [k for k in range(1, n + 1) if str(k) not in pads]
        if gone:
            raise KeyError("%s %s (%s) has no way %s in its geom file (ways: %s). Re-export "
                           "the board with cadkit/kicad_geom.py if `pads` is missing altogether"
                           % (board, ref, name, gone, ", ".join(sorted(pads)) or "none exported"))
        P = [pads[str(k)] for k in range(1, n + 1)]
        ux, uy = P[-1][0] - P[0][0], P[-1][1] - P[0][1]
        span = math.hypot(ux, uy)
        if abs(span - (n - 1) * s["pitch"]) > 0.05:
            raise ValueError("%s %s: ways 1..%d span %.2f on the routed board, not the %.2f "
                             "of a %s at %.1f pitch" % (board, ref, n, span,
                                                        (n - 1) * s["pitch"], name, s["pitch"]))
        ux, uy = ux / span, uy / span
        vx, vy = -uy, ux                                  # across the row, in the board's plane
        x0, x1, y0, y1 = f["fab"]
        cx, cy = sum(q[0] for q in P) / n, sum(q[1] for q in P) / n
        # the body's centre from the pad row, across it: which way the body is off-centre
        off = ((x0 + x1) / 2.0 - cx) * vx + ((y0 + y1) / 2.0 - cy) * vy
        if abs(off) < 0.05:
            raise ValueError("%s %s: the pad row sits mid-body, so which side is the mouth "
                             "(or the rail wall) cannot be read from the geometry" % (board, ref))
        sg = 1.0 if off > 0 else -1.0
        t = self.load(board)["thickness_mm"]
        nz = -1.0 if f["side"] == "B" else 1.0
        z0 = 0.0 if f["side"] == "B" else t
        if not part["side"]:
            mated = {"XH": self.xh_mated_h, "PH": self.ph_mated_h}[part["series"]]
            header = s["top"][0]
            out, up = (0.0, 0.0, nz), (-sg * vx, -sg * vy, 0.0)     # rails: the pads' side
            ways = {k + 1: (q[0], q[1], z0 + nz * mated) for k, q in enumerate(P)}
            proud, length = mated - header, mated - (header - s["pocket"]) - _pcb.JST_FIT
            face = None
        else:
            axis, proud, pocket, _body = s["side"][part["smt"]]
            mx, my = sg * vx, sg * vy                             # out of the mouth
            face = max(x * mx + y * my for x in (x0, x1) for y in (y0, y1))
            out, up = (mx, my, 0.0), (0.0, 0.0, nz)
            ways = {}
            for k, q in enumerate(P):
                d = face + proud - (q[0] * mx + q[1] * my)
                ways[k + 1] = (q[0] + d * mx, q[1] + d * my, z0 + nz * axis)
            length = proud + pocket - _pcb.JST_FIT
        a, b = ways[1], ways[n]
        return dict(part, housing=s["housing"] % n, ways=ways, out=out, up=up,
                    row=(ux, uy, 0.0), o=tuple((a[i] + b[i]) / 2.0 for i in range(3)),
                    length=length, proud=proud, face=face)

    def plug_solid(self, board: str, ref: str):
        """plug()'s housing as a solid in the board frame (solid()'s), or None: the part
        the viewer shows seated in the header. Place it with the board, like ink()."""
        p = self.plug(board, ref)
        if p is None:
            return None
        o, out, up = p["o"], p["out"], p["up"]
        back = tuple(-c for c in out)                             # the housing's own +Y
        ex = (back[1] * up[2] - back[2] * up[1], back[2] * up[0] - back[0] * up[2],
              back[0] * up[1] - back[1] * up[0])                  # +-row: the housing is symmetric
        xs = [sum((p["ways"][k][i] - o[i]) * ex[i] for i in range(3))
              for k in range(1, p["n"] + 1)]
        h = _pcb.jst_housing(p["series"], p["length"], xs)
        loc = cq.Location(cq.Plane(origin=o, xDir=ex, normal=up))
        return cq.Workplane("XY").newObject([v.moved(loc) for v in h.vals()])

    def wire_exit(self, board: str, ref: str, n):
        """(point, direction) for WAY `n` of JST connector `ref`, in the board frame: the
        centre of that way's wire cavity on the back face of the seated crimp housing, and
        the unit vector the wire leaves along. plug() is the computation; this is the
        question a harness asks of it. Raises for a part plug() has no numbers for.

        IN THE WORLD: a board is placed by moving solid() (or a hand-drawn board) with an
        ordinary translate / rotate, and the point goes through the SAME move -- push it
        through the call that places the board, or, for a board whose pose is the sum of
        a module's worth of moves, read the pose off the placed solid:

            p, d = BOARDS.wire_exit("motor_ctrl", "J1", 3)
            mark = cq.Workplane("XY").add(cq.Vertex.makeVertex(*p))
            world = cadkit.board_check.place(placed_board, BOARDS.load("motor_ctrl"), mark)

        The direction is a vector: move it by the rotation alone (the difference of two
        placed points)."""
        p = self.plug(board, ref)
        if p is None:
            raise KeyError("%s %s (%s) is not a JST header cadkit.pcb.JST_SERIES has a "
                           "housing for" % (board, ref, self.footprint(board, ref)["fpid"]))
        if int(n) not in p["ways"]:
            raise KeyError("%s %s has no way %r (it is a %s)" % (board, ref, n, p["housing"]))
        return p["ways"][int(n)], p["out"]

    def way(self, board: str, ref: str, n):
        """Where the wire on WAY `n` of connector `ref` leaves its plug, in the board
        frame: the point a cable solid is drawn from.

        For a JST it is wire_exit()'s point -- that way's own cavity, read from the routed
        pads (see plug()), on the back face of the seated housing. A WIRE GOES IN TO THE
        PLASTIC, whatever room solid(mated=True) reserves behind it: for XH side entry
        that envelope is deliberately longer than the housing (7.5 reserved, 2.8 of
        housing: cadkit.pcb.jst_xh_side_header says why), and a cable drawn from the
        envelope's face stopped 4.7 mm short of the plug it belongs to. The cable's first
        millimetres are therefore inside the envelope of its own board, which is what the
        envelope is for.

        For anything else it is lead_exit()'s point, moved along the pin row onto that
        way's own pad."""
        f = self.footprint(board, ref)
        p = self.plug(board, ref)
        if p is not None and str(n).isdigit() and int(n) in p["ways"]:
            return tuple(p["ways"][int(n)])
        pads = f.get("pads") or {}
        if str(n) not in pads:
            raise KeyError("%s %s has no way %r in its geom file (ways: %s). Re-export the "
                           "board with cadkit/kicad_geom.py if `pads` is missing altogether"
                           % (board, ref, n, ", ".join(sorted(pads)) or "none exported"))
        px, py = pads[str(n)]
        ex, ey, ez = self.lead_exit(board, ref)
        if "Horizontal" not in f["fpid"]:
            return (px, py, ez)
        ax = self._side_mouth(board, f)[0]
        return (ex, py, ez) if ax == "x" else (px, ey, ez)

    def way_dir(self, board: str, ref: str):
        """The direction a wire travels LEAVING connector `ref`, in the board frame: up
        off a top-entry part, out of the mouth in the board's plane off a side-entry one.
        A lead drawn into a side-entry housing along the board normal goes through its
        body. A JST's is plug()'s `out`."""
        f = self.footprint(board, ref)
        p = self.plug(board, ref)
        if p is not None:
            return p["out"]
        if "Horizontal" not in f["fpid"]:
            return (0.0, 0.0, 1.0)
        ax, _lo, _hi, _o, towards_hi = self._side_mouth(board, f)
        s = 1.0 if towards_hi else -1.0
        return (s, 0.0, 0.0) if ax == "x" else (0.0, s, 0.0)

    def mouth(self, board: str, ref: str) -> dict:
        """Where a panel connector's mouth is, in the board frame: direction, the body's
        FRONT along that direction, the axis's position across it, and its height above
        the board top. Plus the part's PANEL facts as `spec`."""
        f = self.footprint(board, ref)
        spec = self.PANEL[fp_name(f["fpid"])]
        d = _rot(spec["mouth"], f["rot"])
        x0, x1, y0, y1 = f["fab"]
        if abs(d[0]) > 0.5:          # mouth along X
            front = x1 if d[0] > 0 else x0
            across = (y0 + y1) / 2.0     # the axis sits mid-body across the mouth
        else:
            front = y1 if d[1] > 0 else y0
            across = (x0 + x1) / 2.0
        return dict(dir=d, front=front, across=across, axis_h=spec["axis_h"], spec=spec)

    def _side_mouth(self, board, f):
        """(axis, lo, hi, origin, towards_hi) for a side-entry part: the mating axis is
        whichever of X/Y the footprint is turned onto, and the mouth is the end of the
        body FARTHER FROM THE ORIGIN -- the pad row sits behind the mouth. Read off the
        geometry rather than off `rot`, which only has to be right about which axis."""
        x0, x1, y0, y1 = f["fab"]
        ax = "x" if abs(round(f["rot"]) % 180 - 90) < 1e-6 else "y"
        lo, hi = (x0, x1) if ax == "x" else (y0, y1)
        o = f["x"] if ax == "x" else f["y"]
        if abs((hi - o) - (o - lo)) < 1.0:
            raise ValueError("%s %s: the footprint origin sits mid-body, so which end is "
                             "the mouth cannot be read from the geometry" % (board, f["ref"]))
        return ax, lo, hi, o, (hi - o > o - lo)


    def _stadium_past_edge(self, board, g, f, box, z0, h):
        """(x0, x1, y0, y1, nose): the fab box cut back to the board's outline along the
        part's mouth, and what stood past it as the shell's rounded section (None if the
        body does not pass the outline). The geom is centred on the outline's box."""
        x0, x1, y0, y1 = box
        d = self.mouth(board, f["ref"])["dir"]
        w, l = g["outline_mm"][0], g["outline_mm"][1]
        along_x = abs(d[0]) > 0.5
        sg = 1.0 if (d[0] if along_x else d[1]) > 0 else -1.0
        edge = sg * (w if along_x else l) / 2.0
        lo, hi = (x0, x1) if along_x else (y0, y1)
        a, b = (edge, hi) if sg > 0 else (lo, edge)
        if b - a < 1e-6:
            return x0, x1, y0, y1, None
        across = (y1 - y0) if along_x else (x1 - x0)
        zc = z0 + h / 2.0
        if along_x:
            nose = (cq.Workplane("YZ").slot2D(across, min(h, across)).extrude(b - a)
                    .translate((a, (y0 + y1) / 2.0, zc)))
            x0, x1 = (x0, edge) if sg > 0 else (edge, x1)
        else:
            nose = (cq.Workplane("XZ").slot2D(across, min(h, across)).extrude(b - a)
                    .translate(((x0 + x1) / 2.0, b, zc)))
            y0, y1 = (y0, edge) if sg > 0 else (edge, y1)
        return x0, x1, y0, y1, nose

    def _side_run(self, name):
        """The mated plug's run past the mouth for footprint `name`, by the LONGEST
        registered prefix (a footprint-specific key beats the series'), or None."""
        for key in sorted(self.side_plug_run, key=len, reverse=True):
            if name.startswith(key):
                return self.side_plug_run[key]
        return None
    def lead_exit(self, board: str, ref: str):
        """Where a LEAD LEAVES connector `ref`, in the board frame -- the point a cable
        should be drawn from.

        A top-entry part lets go straight up off its mated plug. A SIDE-ENTRY part does
        not: its plug leaves through the board edge, so the answer is the mouth end of
        the body pushed out by the mated plug's run, at the contact axis (mid-body in z).

        ⚠ A SIDE-ENTRY PART WITH NO REGISTERED PLUG RUN RAISES. It used to fall back to
        the top-entry formula, silently, and that is the worst thing this function can do:
        the answer it returned was a point 15.67 mm off the FACE of the board pointing at
        the lid, for five terminal blocks whose mouths all face the other way. A harness
        built on it would have drawn five cables leaving perpendicular to the board,
        missing the cable chase entirely, and every gate would have PASSED -- the wrong
        direction is still a valid point, so nothing downstream can tell. A caller that
        gets an exception writes down the direction it knows; a caller that gets a number
        believes it.
        """
        f = self.footprint(board, ref)
        t = self.load(board)["thickness_mm"]
        name = fp_name(f["fpid"])
        h = self.HEIGHT[name]
        x0, x1, y0, y1 = f["fab"]
        # the BODY's centre, not the footprint origin: the origin sits at the pad row,
        # which for a side-entry part is at the back
        cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
        if "Horizontal" not in f["fpid"]:
            if name.startswith("JST_XH_"):
                h = self.xh_mated_h
            elif name.startswith("JST_PH_"):
                h = self.ph_mated_h
            return (cx, cy, t + h)
        # LONGEST registered prefix, not name[:7]. Both keys in SIDE_PLUG_RUN happen to
        # be 7 characters long, so the slice worked by coincidence and silently stopped
        # working for any key of another length -- and the failure was a wrong number
        # rather than a miss, see the warning above.
        run = self._side_run(name)
        if run is None:
            raise KeyError(
                "%s %s: %s says Horizontal, so its plug leaves through the board EDGE, "
                "but no side_plug_run is registered for it (tried every prefix of %r "
                "against %s). Register the mated plug's run -- Boards(..., "
                "side_plug_run={'<fpid prefix>': <mm>}) -- or, if the direction is a "
                "CONVENTION rather than a measurement, declare it in the caller and say "
                "why there. This used to return the TOP-ENTRY point instead, which for a "
                "side-entry part is not merely imprecise, it points the wrong way."
                % (board, ref, f["fpid"], name,
                   ", ".join(sorted(self.side_plug_run)) or "an empty table"))
        ax, lo, hi, _o, towards_hi = self._side_mouth(board, f)
        out = (hi + run) if towards_hi else (lo - run)
        z = t + h / 2.0
        return (out, cy, z) if ax == "x" else (cx, out, z)

    # ── solids ───────────────────────────────────────────────────────────────────
    def plate(self, board: str) -> cq.Workplane:
        """The laminate itself: the routed OUTLINE (an L where the board has a mounting
        ear) minus its cutouts -- not the outline's bounding box."""
        g = self.load(board)
        t = g["thickness_mm"]
        poly = g.get("outline_poly")
        if not poly:
            w, l = g["outline_mm"]
            return _box(w, l, t, z=t / 2.0)
        plate = cq.Workplane("XY").polyline([tuple(p) for p in poly]).close().extrude(t)
        for h in g.get("holes", []):
            plate = plate.cut(cq.Workplane("XY").polyline([tuple(p) for p in h]).close()
                              .extrude(t + 2.0).translate((0, 0, -1.0)))
        # ...AND ITS LARGE PLATED HOLES. A drilled pad's hole is in the geometry (the land
        # carries it) but the laminate was never cut for it, which is right for a header pin
        # and wrong for a hole something passes THROUGH: an emitter mounted under the board
        # shines up a 2.3 mm plated hole, and the view showed a ring of metal round solid
        # board. Only holes PLATE_HOLE_MIN across or more, so a board's hundred pin holes
        # do not each cost a boolean.
        seen = set()
        for f in g.get("footprints", ()):
            for land in f.get("lands", ()):
                h = land.get("hole")
                if not h or h in seen:
                    continue
                seen.add(h)
                pts = [tuple(float(v) for v in q.split(",")) for q in h.split()]
                xs, ys = [q[0] for q in pts], [q[1] for q in pts]
                if min(max(xs) - min(xs), max(ys) - min(ys)) < PLATE_HOLE_MIN:
                    continue
                plate = plate.cut(cq.Workplane("XY").polyline(pts).close()
                                  .extrude(t + 2.0).translate((0, 0, -1.0)))
        return plate

    def bodies(self, board: str, refs) -> cq.Workplane:
        """Just the named parts' bodies, in the board's own frame -- for a board the CAD
        draws in more than one colour (LEDs that should read as lit). Pair it with
        solid(skip=refs): two parts with no shared volume, which an overlap gate requires
        of anything drawn twice."""
        g = self.load(board)
        t, want = g["thickness_mm"], set(refs)
        out = None
        for f in g["footprints"]:
            if f["ref"] not in want or not f["fab"]:
                continue
            h = self.HEIGHT[fp_name(f["fpid"])]
            x0, x1, y0, y1 = f["fab"]
            z0 = -h if f["side"] == "B" else t
            b = _box(x1 - x0, y1 - y0, h, x=(x0 + x1) / 2.0, y=(y0 + y1) / 2.0,
                     z=z0 + h / 2.0)
            out = b if out is None else out.union(b)
        if out is None:
            raise KeyError("%s has none of %s" % (board, sorted(want)[:6]))
        return out

    def silk(self, board: str, side: str = "F", refs: bool = True):
        """The board's own lettering as ONE part, in solid()'s frame -- separate, so a
        viewer can colour it ink-white against the mask and hide it. Read from the routed
        board, so it cannot say something the fab's ink does not. None where the board
        has no lettering on that side.

        THE PART IS FACES, NOT SOLIDS: one flat face per glyph, SILK_T off the laminate,
        facing out. Ink has no thickness worth drawing, and drawn as a raised solid every
        glyph carried a wall per outline segment: on the assembly this came from the
        lettering was 64 % of all faces and two thirds of all edges, and the viewer
        slowed to a crawl with the whole instrument in frame. It has no volume, so
        nothing can collide with it, and anything that measures it should count faces.

        `refs=False` leaves out the footprints' own designators (the entries the exporter
        marks "kind": "ref") and keeps the board-level text: a board with a designator
        beside every passive is a few hundred small text solids, which a large assembly
        may not want to carry. Designators laid by kicad_silk's `silk_refs` are
        board-level text and always drawn."""
        g = self.load(board)
        t = g["thickness_mm"]
        out = []
        face = {"fontPath": self.silk_font} if self.silk_font else {}
        for lab in g.get("silk", []):
            if lab["side"] != side or (not refs and lab.get("kind") == "ref"):
                continue
            lines = lab["text"].split("\n")
            pitch = lab["size"] * 1.62                     # KiCad's line spacing
            for k, line in enumerate(lines):
                if not line.strip():
                    continue
                drawn = "".join(self.silk_subst.get(c, (c,))[0] for c in line)
                w = (cq.Workplane("XY").text(drawn, lab["size"] / self.silk_cap, SILK_T,
                                             halign="center", valign="center", **face)
                     .translate((0.0, ((len(lines) - 1) / 2.0 - k) * pitch, 0.0)))
                # each glyph's TOP face and nothing else
                tops = [f for v in w.vals() if hasattr(v, "Faces") for f in v.Faces()
                        if f.Area() > 0 and abs(f.Center().z - SILK_T) < 1e-6
                        and abs(f.normalAt(f.Center()).z) > 0.99]
                if drawn != line:
                    tops = self._subst(line, drawn, tops, lab["size"], face)
                if not tops:
                    continue
                w = cq.Workplane("XY").newObject([cq.Compound.makeCompound(tops)])
                if side == "B":
                    # BACK-SIDE INK IS ON THE BACK, AND READS FROM THE BACK. Seen from
                    # above (the frame everything here is drawn in) it is mirror writing,
                    # hanging under the laminate. It used to be laid on the TOP face the
                    # right way round, i.e. in the one place the fab does not print it.
                    w = w.mirror("YZ").translate((0.0, 0.0, -2 * SILK_T))
                w = (w.rotate((0, 0, 0), (0, 0, 1), lab["angle"])
                     .translate((lab["x"], lab["y"], t if side == "F" else 0.0)))
                out += [f for v in w.vals() for f in v.Faces()]
        if not out:
            return None
        return cq.Workplane("XY").newObject([cq.Compound.makeCompound(out)])

    def _subst(self, line, drawn, tops, size, face):
        """Move the stand-in glyphs of `drawn` to where `line`'s own characters go.

        The text is laid out as one string, so which face is which glyph is not handed
        back; a stand-in's faces are found by SIZE (its glyph drawn alone is the
        pattern) and paired, left to right, with the characters that draw as it."""
        for stand in sorted({v[0] for v in self.silk_subst.values()}):
            one = cq.Workplane("XY").text(stand, size / self.silk_cap, SILK_T, **face)
            bb = one.val().BoundingBox()
            tol = 0.02 * size

            def is_stand(f):
                b = f.BoundingBox()
                return abs(b.xlen - bb.xlen) < tol and abs(b.ylen - bb.ylen) < tol

            hits = sorted((i for i, f in enumerate(tops) if is_stand(f)),
                          key=lambda i: tops[i].Center().x)
            want = [c for c, d in zip(line, drawn) if d == stand and not c.isspace()]
            if len(hits) != len(want):
                raise ValueError(
                    "silk_subst: %r has %d characters drawn as %r and %d faces that size "
                    "-- the stand-in is not one plain outline, or another glyph matches "
                    "it" % (line, len(want), stand, len(hits)))
            for i, c in zip(hits, want):
                if c in self.silk_subst:
                    tops[i] = tops[i].translate((0.0, self.silk_subst[c][1] * size, 0.0))
        return tops

    def lands(self, board: str):
        """The board's BARE PADS as one part, in solid()'s frame: every land the solder
        mask is open over, on both faces, each with its drilled hole. Read from the routed
        board (kicad_geom's "lands"), so it is the copper the fab exposes and nothing else.
        None for a board whose geometry file has none (one exported before lands were).

        FACES, NOT SOLIDS, SILK_T off the laminate and facing out, for silk()'s reasons:
        plating has no thickness worth drawing and nothing can collide with it. The viewer
        export (cadkit.web.boards) draws this on every board it finds, in `land_rgb`."""
        g = self.load(board)
        t = g["thickness_mm"]

        def wire(s, z):
            pts = [tuple(float(v) for v in p.split(",")) + (z,) for p in s.split()]
            return cq.Wire.makePolygon([cq.Vector(*p) for p in pts], close=True)
        out = []
        for f in g["footprints"]:
            for land in f.get("lands", ()):
                front = land["side"] == "F"
                z = t + SILK_T if front else -SILK_T
                try:
                    face = cq.Face.makeFromWires(
                        wire(land["poly"], z), [wire(land["hole"], z)] if land.get("hole") else [])
                    if not face.isValid() or face.Area() <= 0:
                        raise ValueError
                except Exception:               # a hole that breaks its land: the land whole
                    face = cq.Face.makeFromWires(wire(land["poly"], z), [])
                if (face.normalAt(face.Center()).z > 0) != front:
                    face = cq.Face(face.wrapped.Reversed())
                out.append(face)
        if not out:
            return None
        return cq.Workplane("XY").newObject([cq.Compound.makeCompound(out)])

    def ink(self, board: str, refs: bool = True):
        """ALL the board's lettering, both faces, as one part in solid()'s frame; None
        for a board that prints nothing. This is the one to place beside solid():
        `silk()` is one face, and an assembly that calls it once draws the front and
        silently leaves out the back -- where a connector's pinout usually is.
        `cadkit.board_check.check(..., ink=)` holds the assembly to it."""
        sides = [w for w in (self.silk(board, s, refs) for s in ("F", "B")) if w is not None]
        if not sides:
            return None
        faces = []
        for w in sides:
            for v in w.vals():
                faces += v.Faces()
        return cq.Workplane("XY").newObject([cq.Compound.makeCompound(faces)])

    def solid(self, board: str, mated: bool = False, omit: tuple = (),
              skip=()) -> cq.Workplane:
        """The board in its OWN frame: every part its routed F.Fab body extruded to its
        HEIGHT, through-hole tails below, and a panel connector's nose / stub / nut.

        `mated=True` stands every JST at its PLUGGED envelope -- taller for top entry,
        longer past the board edge for side entry: what a housing has to clear.

        `omit` and `skip` are NOT the same exclusion. `omit` = THIS INSTANCE DOES NOT FIT
        THAT PART (a DNP header on the last board of a chain): nothing draws it. `skip` =
        the part IS fitted and SOMEONE ELSE DRAWS IT (see bodies), so it can be another
        colour. Merge them and either a DNP part reappears or a part is drawn twice.
        """
        g = self.load(board)
        t = g["thickness_mm"]
        skip = set(skip)
        out = self.plate(board)
        missing = sorted({fp_name(f["fpid"]) for f in g["footprints"]
                          if f["fab"] and fp_name(f["fpid"]) not in self.HEIGHT})
        if missing:
            raise KeyError("%s: no HEIGHT for %s -- a part with no height is a part the "
                           "CAD would silently leave out" % (board, ", ".join(missing)))
        for f in g["footprints"]:
            if f["ref"] in omit:
                continue
            if not f["fab"] or f["ref"] in skip:
                continue
            name = fp_name(f["fpid"])
            h = self.HEIGHT[name]
            if mated and name.startswith("JST_XH_") and "Vertical" in f["fpid"]:
                h = self.xh_mated_h
            elif mated and name.startswith("JST_PH_") and "Vertical" in f["fpid"]:
                h = self.ph_mated_h
            if h <= 0.0:
                continue
            legs = self.THT_LEGS.get(name)
            if legs:
                # each leg where it is, not one slab under all of them (see THT_LEGS)
                for fx, fy, sx, sy in legs:
                    ox, oy = _rot((fx, fy), f["rot"])
                    wx, wy = (abs(v) for v in _rot((sx, sy), f["rot"]))
                    out = out.union(_box(wx, wy, self.tht_tail, x=f["x"] + ox,
                                         y=f["y"] + oy, z=-self.tht_tail / 2.0))
            elif f.get("tht"):
                tx0, tx1, ty0, ty1 = f["tht"]
                out = out.union(_box(tx1 - tx0, ty1 - ty0, self.tht_tail,
                                     x=(tx0 + tx1) / 2.0, y=(ty0 + ty1) / 2.0,
                                     z=-self.tht_tail / 2.0))
            x0, x1, y0, y1 = f["fab"]
            # a side-entry part grows ALONG the board when mated, not upward
            run = self._side_run(name) if (
                mated and "Horizontal" in f["fpid"]) else None
            if run:
                ax, _lo, _hi, _o, towards_hi = self._side_mouth(board, f)
                if towards_hi:
                    if ax == "x":
                        x1 += run
                    else:
                        y1 += run
                else:
                    if ax == "x":
                        x0 -= run
                    else:
                        y0 -= run
            z0 = -h if f["side"] == "B" else t
            spec = self.PANEL.get(name)
            if spec and spec.get("stub"):
                # the body box stops at the SHOULDER; the stub is a cylinder, not the
                # body's full width -- drawn as a box it could never pass its panel hole
                m = self.mouth(board, f["ref"])
                sd, sl = spec["stub"]
                # +X or -X (output_board, 2026-11-13: its panel is the board's -X edge). Drawn
                # along u = sg * x, so a -X panel is the +X one mirrored; +X is unchanged
                sg = 1.0 if m["dir"][0] > 0.99 else -1.0 if m["dir"][0] < -0.99 else 0.0
                assert sg, "a stubbed panel part must face +X or -X"
                ax_z = t + m["axis_h"]

                def _run(u0, u1, wp):        # wp extruded over u0..u1 (u0 < u1), in x
                    a, b = sorted((sg * u0, sg * u1))
                    return wp.extrude(b - a).translate((a, m["across"], ax_z))
                u_front = sg * m["front"]
                u_sh = u_front - sl                      # the shoulder: the body box ends here
                out = out.union(_run(u_sh, u_front, cq.Workplane("YZ").circle(sd / 2.0)))
                af, ht, shd, shl = spec["nut"]
                head0 = u_sh + spec["clamp"]            # the head bears on the clamp's face
                out = out.union(_run(head0, head0 + ht, cq.Workplane("YZ").polygon(
                    6, af / math.cos(math.pi / 6))))
                out = out.union(_run(head0 - shl, head0, cq.Workplane("YZ").circle(shd / 2.0)))
                if sg > 0:
                    x1 = sg * u_sh
                else:
                    x0 = sg * u_sh
            if spec and spec.get("past_edge") == "stadium":
                x0, x1, y0, y1, nose = self._stadium_past_edge(board, g, f, (x0, x1, y0, y1), z0, h)
                if nose is not None:
                    out = out.union(nose)
            out = out.union(_box(x1 - x0, y1 - y0, h, x=(x0 + x1) / 2.0,
                                 y=(y0 + y1) / 2.0, z=z0 + h / 2.0))
            if spec and spec["nose"]:
                m = self.mouth(board, f["ref"])
                kind, d, length = spec["nose"]
                assert kind == "round" and abs(m["dir"][0]) > 0.5
                sx = m["front"] if m["dir"][0] > 0 else m["front"] - length
                out = out.union(cq.Workplane("YZ").circle(d / 2.0).extrude(length)
                                .translate((sx, m["across"], t + m["axis_h"])))
        return out
