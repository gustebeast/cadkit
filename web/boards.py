"""Circuit boards in the web view with their REAL parts on them, not boxes.

The CAD draws a board as its laminate plus one box per footprint (cadkit/board_geom):
right for clearances, wrong to look at. KiCad's library has a coloured STEP model for
most of those footprints, and each board's geom.json says which model each footprint
names (cadkit/kicad_geom, "models"). This module swaps the boxes for the models IN THE
WEB EXPORT ONLY. The CAD, its gates and the STEP files are untouched.

    detail(meshed, shape_of, boards)      # cadkit.web.export calls it, given boards=

HOW A BOARD IS FOUND IN THE ASSEMBLY. Nothing records where a module put its board:
each calls BOARDS.solid(...) and moves the result as it likes. But every board also
places its LETTERING (BOARDS.ink), unmodified, and the lettering's corners are a rigid
copy of the reference's. So the pose is fitted: a part whose corner count equals a
board's reference lettering is matched to it by a registration that does not depend on
vertex order, and accepted only if every corner lands within a micron. The board's own
solid is then the part that holds the laminate's corners at that pose.

WHAT HAPPENS TO THE BOXES. A footprint gets a model only if this instance actually
draws that footprint: one of its box's top corners is in the solid, or (a board drawn
by hand) something stands on the footprint -- a package envelope of another size, a
side-entry header drawn mated, or a part of its own beside the board (a header, a
spring-pin header, the contacts one lands on). The model is
KiCad's file (this machine's library, else that one file fetched: fetch_model) and, placed by KiCad's own rule, it lands on the
footprint's F.Fab box; where KiCad's library has no file, the part is drawn by
cadkit.web.parts. What the model replaces is then cut off the board's solid. Anything
that fails keeps its box, and the run says how many did and why (set WEB_BOARDS_WHY to
have each named). With neither KiCad's models nor a network: the drawn parts and boxes.

A JST HEADER ALSO GETS ITS PLUG. Every XH / PH / ZH header that got a model is shown
mated: the crimp housing (XHP-n, PHR-n, ZHR-n) seated in it, a part of its own named
<board part>__<ref>_plug, so it is selected and hidden with its board like the header is
and can be picked out by name. It is Boards.plug_solid(): the same record
Boards.wire_exit() answers from, so a wire drawn to that point ends in the drawn cavity.
No plug is drawn where the project says nothing is plugged in (Boards(unmated=...)), or
where the assembly already has a part of its own standing where the plug would (a cable
drawn with its housing). And the room the CAD reserves for a mated side-entry plug -- a
block past the header's mouth, on the board's solid -- is cut away with the header's box:
it is a clearance envelope, right for the gates and not a thing to look at.

A SPRING PIN IS AS LONG AS ITS JOINT LEAVES IT. Its barrel is the footprint; its plunger
stands out past the F.Fab body, and how far is the project's to say: compressed against
what it lands on, or free. So where the project draws the plunger itself (a part of its
own that starts on the barrel's mouth) the model is the barrel alone; where the project
draws the whole pin as a part beside a board drawn by hand, the model takes that part's
place with its plungers as long as that part had them; and a pin nobody drew a plunger
for gets one at free length.

THE PLACEMENT RULE is KiCad's (pcbnew/exporters/step, getModelLocation), in the board
frame geom.json uses (centred, +Y up, underside at z = 0):
    board <- T(x, y, top ? thickness : 0) . Rz(rot) . [bottom: Rx(180)]
             . T(offset) . Rz(-rz) . Ry(-ry) . Rx(-rx) <- model
"""

from __future__ import annotations

import glob
import json
import math
import os
import pathlib
import pickle
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import numpy as np

from cadkit.pcbflow import kicad_env

MODEL_TOLERANCE = 0.03        # chord error for a component model: parts are small
from . import parts as WP

SEP = "__"                    # <board part>__<ref> names a component's own part
LOOSE = 0.25                  # how far outside its F.Fab box a hand-drawn body may stand
ENVELOPE = 1.2                # ...and a package envelope drawn with its leads
PLUG = 9.0                    # a mated side-entry header: its plug's reach past the mouth
PLUG_PART = "_plug"           # <board part>__<ref>_plug names a header's crimp housing
PLUG_RGB = WP.CREAM           # natural nylon, like the header it is seated in
LANDS_PART = "pads"           # <board part>__pads names a board's bare lands
BACK = 0.8                    # ...and how far its back may stand off the F.Fab box


# ── where KiCad keeps its models ──────────────────────────────────────────────────
def _model_dirs():
    out = {}
    for k, v in os.environ.items():
        if k.startswith("KICAD") and k.endswith("_3DMODEL_DIR") and os.path.isdir(v):
            out[k] = v
    d = kicad_env.kicad_share("3dmodels")
    return out, (d if os.path.isdir(d) else None)


# ONE MODEL AT A TIME, FROM KICAD ITSELF. The whole library is 3 GB and a project's boards use
# some tens of its files, so a machine needs none of it installed: a model that is not here is
# fetched from KiCad's public repository, at a fixed release, and kept for every project
# (user, 2026-12-15). Only a library file's own name is ever sent.
MODEL_RELEASE = "10.0.9"
MODEL_URL = "https://gitlab.com/kicad/libraries/kicad-packages3D/-/raw/%s/%s"
_LIBRARY_FILE = re.compile(r"[\w.,+()-]+\.3dshapes/[\w.,+()-]+\.(step|stp)", re.I)


def model_cache():
    """Where fetched models are kept: CADKIT_MODEL_CACHE, else ~/.cadkit/kicad-3dmodels/<release>."""
    env = os.environ.get("CADKIT_MODEL_CACHE")
    return pathlib.Path(env) if env else pathlib.Path.home() / ".cadkit" / "kicad-3dmodels" / MODEL_RELEASE


# A MODEL THAT HAS NOT COME YET IS NOT A GAP IN THE PROJECT: the part is a plain dark box until it does.
# (It stopped the whole view, as a footprint nobody has a model of does: no board and no update was shown
# for the hour KiCad's server said to wait, 2026-12-15.)
NOT_YET = "its KiCad model has not come yet"
LATE = set()                     # their names, this run
NOT_YET_BODY = ("epoxy", (0.012, 0.012, 0.013))


def fetch_model(rel, _state={"off": False}, late=LATE):
    """KiCad's model `rel` (<library>.3dshapes/<name>.step) as a file on this machine, fetched
    if it was not here yet, or None: KiCad has no such file (remembered), or it cannot be had
    now (said once, not asked again this run). Its server gives some tens of files an hour: told
    to wait, nothing is asked of it until then, by any run, and the views after that get the
    rest. CADKIT_MODEL_FETCH=0 never asks. `late` keeps the names of those that may yet come."""
    if not _LIBRARY_FILE.fullmatch(rel):
        return None
    to = model_cache() / rel
    none, wait = to.with_name(to.name + ".none"), model_cache() / "not-before.txt"
    if to.is_file():
        return str(to)
    if none.exists():
        return None
    late.add(to.stem.lower())
    if _state["off"] or os.environ.get("CADKIT_MODEL_FETCH") == "0":
        return None
    try:
        until = float(wait.read_text())
    except (OSError, ValueError):
        until = 0.0
    if time.time() >= until:
        try:
            to.parent.mkdir(parents=True, exist_ok=True)
            with urllib.request.urlopen(MODEL_URL % (MODEL_RELEASE, urllib.parse.quote(rel)), timeout=20) as r:
                data = r.read()
            if not data.lstrip().startswith(b"ISO-10303-21"):
                raise OSError("what came back is not a STEP file")
            tmp = to.with_name("%s.%d.tmp" % (to.name, os.getpid()))
            tmp.write_bytes(data)
            os.replace(tmp, to)
            late.discard(to.stem.lower())
            return str(to)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                none.touch()
                late.discard(to.stem.lower())
                return None
            if e.code == 429:
                after = e.headers.get("Retry-After", "")
                until = time.time() + (int(after) if after.isdigit() else 3600) + 5
                wait.write_text(str(until))
            why = str(e)
        except OSError as e:
            why = str(e)
    _state["off"] = True
    if until > time.time():
        why = "its server gives so many an hour; the rest come with views after %s" % \
              time.strftime("%H:%M", time.localtime(until))
    print("web view: not every KiCad part model is here yet (%s): those parts are drawn or boxes" % why)
    return None


def not_yet(f, model=None):
    """The model footprint record `f` is shown with may still come (fetch_model)."""
    names = {f["fpid"].split(":")[-1].lower()}
    if model:
        base = os.path.basename(model["file"])
        names |= {os.path.splitext(os.path.basename(x))[0].lower() for x in (base, WP.SAME_BODY.get(base, base))}
    return bool(names & LATE)


def resolve_model(path, _dirs=[]):
    """A model path as the footprint writes it -> a file on this machine (the installed
    library's, else fetched), or None."""
    if not _dirs:
        _dirs.append(_model_dirs())
    env, default = _dirs[0]
    p, rel = path, None
    if p.startswith("${"):
        var, _, rest = p[2:].partition("}")
        rel = rest.lstrip("/")
        base = env.get(var) or default
        p = base + rest if base else ""
    if p:
        for cand in (p, os.path.splitext(p)[0] + ".step", os.path.splitext(p)[0] + ".stp"):
            if os.path.isfile(cand) and cand.lower().endswith((".step", ".stp")):
                return cand
    return fetch_model(os.path.splitext(rel)[0] + ".step") if rel else None


def library_models(name, lib="", _index={}):
    """KiCad's own model of the footprint called `name` (of library `lib`), as a footprint
    would name it ([{file, offset, rot, scale}]), or []. For a board whose footprints name no
    model: one laid out by script from footprints that carry none, or a project's own footprint
    library. A library footprint and its model share a name, so the name finds it."""
    if not _index:
        _index[""] = None
        env, default = _model_dirs()
        for base in [default] + list(env.values()):
            for p in glob.glob(os.path.join(base, "*.3dshapes", "*.step")) if base else ():
                _index.setdefault(os.path.basename(p)[:-len(".step")], p.replace("\\", "/"))
    p = _index.get(name) or (fetch_model("%s.3dshapes/%s.step" % (lib, name)) if lib else None)
    return [{"file": p, "offset": [0.0, 0.0, 0.0], "rot": [0.0, 0.0, 0.0],
             "scale": [1.0, 1.0, 1.0]}] if p else []


def _models(f):
    """The models footprint record `f` is shown with: its own, else the library's."""
    lib, _, name = f["fpid"].rpartition(":")
    return f.get("models") or library_models(name, lib)


def load_model(path):
    """A STEP model -> (compound, [(face, (r, g, b) or None)]): colours as the file
    gives them, a face's own first, else its solid's."""
    from OCP.STEPCAFControl import STEPCAFControl_Reader
    from OCP.TDocStd import TDocStd_Document
    from OCP.TCollection import TCollection_ExtendedString
    from OCP.XCAFDoc import XCAFDoc_DocumentTool, XCAFDoc_ColorSurf, XCAFDoc_ColorGen
    from OCP.TDF import TDF_LabelSequence
    from OCP.Quantity import Quantity_Color
    from OCP.TopoDS import TopoDS_Iterator, TopoDS_Compound
    from OCP.TopAbs import TopAbs_FACE
    from OCP.BRep import BRep_Builder
    doc = TDocStd_Document(TCollection_ExtendedString("XmlOcaf"))
    rd = STEPCAFControl_Reader()
    rd.SetColorMode(True)
    rd.SetNameMode(False)
    if rd.ReadFile(path) != 1:
        raise IOError("cannot read " + path)
    rd.Transfer(doc)
    st = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())
    ct = XCAFDoc_DocumentTool.ColorTool_s(doc.Main())
    free = TDF_LabelSequence()
    st.GetFreeShapes(free)
    comp, bb = TopoDS_Compound(), BRep_Builder()
    bb.MakeCompound(comp)
    cols = []

    def own(s):
        c = Quantity_Color()
        for t in (XCAFDoc_ColorSurf, XCAFDoc_ColorGen):
            if ct.GetColor(s, t, c):
                return (c.Red(), c.Green(), c.Blue())
        return None

    def walk(s, inherited):
        c = own(s) or inherited
        if s.ShapeType() == TopAbs_FACE:
            cols.append((s, c))
            return
        it = TopoDS_Iterator(s)
        while it.More():
            walk(it.Value(), c)
            it.Next()

    for i in range(1, free.Length() + 1):
        s = st.GetShape_s(free.Value(i))
        bb.Add(comp, s)
        walk(s, None)
    return comp, cols


_MODELS = {}

# WHAT A COMPONENT'S MODEL COSTS IS PAID ONCE, not once a build: every mesh made here is
# kept in detail()'s cache_dir under a hash of EVERYTHING it was made from -- the model
# file's bytes, or the generator's inputs, and in both cases the source of the code that
# makes it (this module, cadkit.web.parts, cadkit.pcb and the mesher). Nothing is keyed
# on a time: a changed input or changed code is a different file name, so an entry
# cannot be stale, only unused (and one unread for KEEP_DAYS is deleted).
_KEEP = {"dir": None, "salt": None, "hits": 0, "made": 0}
KEEP_DAYS = 30


def _keep_in(cache_dir):
    import hashlib
    import inspect
    import importlib
    EX = importlib.import_module(__package__ + ".export")    # (the package's own `export` is the function)
    from .. import pcb as PCB
    from .. import board_geom as BG
    _KEEP.update(dir=None, hits=0, made=0)
    if cache_dir is None:
        return
    h = hashlib.sha1()
    for mod in (sys.modules[__name__], WP, PCB, BG):
        h.update(inspect.getsource(mod).encode("utf-8"))
    h.update(inspect.getsource(EX.mesh_shape).encode("utf-8"))
    h.update(repr((MODEL_TOLERANCE, EX.ANGULAR, EX.FORMAT)).encode())
    _KEEP.update(dir=pathlib.Path(cache_dir) / "models", salt=h.digest())


def _kept(what, make):
    """make()'s result, from the cache if `what` (bytes: all it is made from) has been
    made before by this same code."""
    import hashlib
    if _KEEP["dir"] is None:
        return make()
    f = _KEEP["dir"] / (hashlib.sha1(_KEEP["salt"] + what).hexdigest() + ".pkl")
    try:
        got = pickle.loads(f.read_bytes())
        os.utime(f)
        _KEEP["hits"] += 1
        return got
    except Exception:
        pass
    got = make()
    _KEEP["made"] += 1
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_name("%s.%d.tmp" % (f.name, os.getpid()))
        tmp.write_bytes(pickle.dumps(got, protocol=pickle.HIGHEST_PROTOCOL))
        os.replace(tmp, f)
    except OSError:
        pass
    return got


def _keep_done(log):
    import time
    if _KEEP["dir"] is None:
        return
    old = time.time() - KEEP_DAYS * 86400
    try:
        for f in _KEEP["dir"].glob("*.pkl"):
            if f.stat().st_mtime < old:
                f.unlink()
    except OSError:
        pass
    log("web boards: %d component mesh(es) kept from earlier builds, %d made"
        % (_KEEP["hits"], _KEEP["made"]))


def _facts(*things):
    """Bytes that say what `things` are, the same in every run: numbers by repr, arrays
    by their own bytes, dicts by sorted key."""
    def norm(x):
        if isinstance(x, np.ndarray):
            return ["nd", x.shape, x.astype(np.float64).tobytes().hex()]
        if isinstance(x, dict):
            return {str(k): norm(v) for k, v in sorted(x.items(), key=lambda kv: str(kv[0]))}
        if isinstance(x, (list, tuple)):
            return [norm(v) for v in x]
        if isinstance(x, (str, int, float, bool)) or x is None:
            return x
        return repr(x)
    return json.dumps(norm(things), sort_keys=True).encode("utf-8")


def model_mesh(path):
    """mesh_shape() of a model file, with per-vertex colour; None if it will not load."""
    if path not in _MODELS:
        from .export import mesh_shape, ANGULAR

        def make():
            comp, cols = load_model(path)
            return mesh_shape(comp, MODEL_TOLERANCE, ANGULAR, face_colors=cols, copy=False)
        try:
            with open(path, "rb") as fh:
                _MODELS[path] = _kept(b"model" + fh.read(), make)
        except Exception as exc:
            print("web boards: %s will not load (%s)" % (os.path.basename(path), exc))
            _MODELS[path] = None
    return _MODELS[path]


# ── small rigid-transform kit (4x4, column vectors) ───────────────────────────────
def _T(x, y, z):
    m = np.eye(4)
    m[:3, 3] = (x, y, z)
    return m


def _R(axis, deg):
    a = math.radians(deg)
    c, s = math.cos(a), math.sin(a)
    m = np.eye(4)
    i, j = {"x": (1, 2), "y": (2, 0), "z": (0, 1)}[axis]
    m[i, i], m[i, j], m[j, i], m[j, j] = c, -s, s, c
    return m


def footprint_matrix(f, model, thickness):
    ox, oy, oz = model["offset"]
    rx, ry, rz = model["rot"]
    m = _T(f["x"], f["y"], 0.0 if f["side"] == "B" else thickness) @ _R("z", f["rot"])
    if f["side"] == "B":
        m = m @ _R("x", 180.0)
    return m @ _T(ox, oy, oz) @ _R("z", -rz) @ _R("y", -ry) @ _R("x", -rx)


def _apply(m, pts):
    return pts @ m[:3, :3].T + m[:3, 3]


# ── finding a board in the assembly ───────────────────────────────────────────────
def _frames(P, k=3):
    """Candidate frames of a point set, built from points a rigid motion cannot move
    relative to the rest: the centroid, a point far from it, and a point far from that.
    Several candidates, because "the farthest" is a tie on a symmetric layout and
    float32 noise picks a different winner each side."""
    c = P.mean(0)
    d = np.linalg.norm(P - c, axis=1)
    out = []
    for i in np.argsort(-d)[:k]:
        a1 = P[i]
        d1 = np.linalg.norm(P - a1, axis=1)
        for j in np.argsort(-d1)[:k]:
            x = a1 - c
            z = np.cross(x, P[j] - c)
            if np.linalg.norm(x) < 1e-6 or np.linalg.norm(z) < 1e-6:
                continue
            x, z = x / np.linalg.norm(x), z / np.linalg.norm(z)
            m = np.eye(4)
            m[:3, 0], m[:3, 1], m[:3, 2], m[:3, 3] = x, np.cross(z, x), z, c
            out.append(m)
    return out


def _frame(c, a1, a2):
    x = a1 - c
    z = np.cross(x, a2 - c)
    if np.linalg.norm(x) < 1e-6 or np.linalg.norm(z) < 1e-6:
        return None
    x, z = x / np.linalg.norm(x), z / np.linalg.norm(z)
    m = np.eye(4)
    m[:3, 0], m[:3, 1], m[:3, 2], m[:3, 3] = x, np.cross(z, x), z, c
    return m


def _anchor_frames(ref, pts, tol=1e-3):
    """[(ref frame, pts frame)] built on corners a rigid motion cannot confuse.

    ⚠ "THE FARTHEST CORNER" IS NOT AN ANCHOR ON LETTERING (output_board in
    new_boards_view, 2026-11-14): glyph corners tie on their distance from the centroid,
    the reference took its single farthest and the posed copy tried only its three
    farthest -- under one rotation float noise put the matching corner fourth, the board
    was never found and every part on it stayed a green box. Anchors here are corners
    whose distance stands apart from every other corner's by more than the noise, and a
    posed corner is matched to one by that DISTANCE, not by its rank."""
    c_r, c_p = ref.mean(0), pts.mean(0)
    d_r, d_p = np.linalg.norm(ref - c_r, axis=1), np.linalg.norm(pts - c_p, axis=1)

    def unique(d):
        o = np.argsort(d)
        s_ = d[o]
        gap = np.minimum(np.r_[np.inf, np.diff(s_)], np.r_[np.diff(s_), np.inf])
        return o[gap > 4 * tol][::-1]          # unique distances, farthest first

    out = []
    for i in unique(d_r)[:3]:
        ci = np.nonzero(np.abs(d_p - d_r[i]) < tol)[0]
        if ci.size != 1:
            continue
        e_r = np.linalg.norm(ref - ref[i], axis=1)
        e_p = np.linalg.norm(pts - pts[ci[0]], axis=1)
        for j in unique(e_r)[:3]:
            cj = np.nonzero(np.abs(e_p - e_r[j]) < tol)[0]
            if cj.size != 1:
                continue
            fa_, fb = _frame(c_r, ref[i], ref[j]), _frame(c_p, pts[ci[0]], pts[cj[0]])
            if fa_ is not None and fb is not None:
                out.append((fa_, fb))
    return out


def _nearest(A, B):
    """For each row of A the index of the nearest row of B (brute force, in slices)."""
    out = np.empty(len(A), dtype=np.int64)
    for s in range(0, len(A), 512):
        d = ((A[s:s + 512, None, :] - B[None, :, :]) ** 2).sum(-1)
        out[s:s + 512] = d.argmin(1)
    return out


def fit_pose(ref, pts, tol=2e-3):
    """The proper rigid motion taking `ref` onto `pts` (the same corners, in any order),
    or None. A first guess from matching frames, each corner paired with its nearest
    under that guess, then the least-squares motion for the pairing; accepted only if
    the pairing is one-to-one and every corner lands within `tol`."""
    if len(ref) != len(pts) or len(ref) < 4:
        return None
    ref, pts = np.asarray(ref, dtype=float), np.asarray(pts, dtype=float)
    pairs = _anchor_frames(ref, pts)
    fa = _frames(ref, 1)
    if fa:
        pairs += [(fa[0], fb) for fb in _frames(pts)]
    for fa_, fb in pairs:
        inv_a = np.linalg.inv(fa_)
        guess = fb @ inv_a
        moved = _apply(guess, ref)
        idx = _nearest(moved, pts)
        if len(np.unique(idx)) != len(idx) or np.abs(moved - pts[idx]).max() > 0.05:
            continue
        A, B = ref, pts[idx]
        ca, cb = A.mean(0), B.mean(0)
        U, _, Vt = np.linalg.svd((A - ca).T @ (B - cb))
        # ⚠ THE PROPER ROTATION, NOT A REJECTED REFLECTION (output_board in new_boards_view,
        # 2026-11-14). Lettering is FLAT: every corner at one z. For a planar set the SVD's
        # third axis is free, so it hands back the reflection through the plane as often as
        # the rotation -- equally good -- and "det < 0: a mirror image" threw the board
        # away on the SVD's sign alone: no models, every part a green box. Kabsch's
        # correction flips the least-determined axis. (Flat corners cannot tell a mirror
        # from the board turned over; detail() settles the side: the laminate's corners at
        # z 0 and t must lie in the board's solid at this pose.)
        d = 1.0 if np.linalg.det(Vt.T @ U.T) >= 0 else -1.0
        R = Vt.T @ np.diag([1.0, 1.0, d]) @ U.T
        t = cb - R @ ca
        if np.abs(A @ R.T + t - B).max() > tol:
            continue
        m = np.eye(4)
        m[:3, :3], m[:3, 3] = R, t
        return m
    return None


def _reference_inks(boards, cache_dir):
    """{(board, refs): corner array} for every board with a part there is a model for
    (KiCad's, or one drawn by cadkit.web.parts), cached on the geom file's time (drawing
    the lettering costs seconds a board)."""
    from .export import shape_vertices, _topods
    out = {}
    geom_dir = pathlib.Path(boards.geom_dir)
    if cache_dir is not None:
        pathlib.Path(cache_dir).mkdir(parents=True, exist_ok=True)
    for path in sorted(geom_dir.glob("*.geom.json")):
        board = path.name[:-len(".geom.json")]
        g = json.loads(path.read_text(encoding="utf-8"))
        if not any(_models(f) or WP.knows(f["fpid"].split(":")[-1]) for f in g["footprints"]):
            continue
        cf = pathlib.Path(cache_dir) / (board + ".ink.pkl") if cache_dir is not None else None
        key = (path.stat().st_size, path.stat().st_mtime_ns)
        got = None
        if cf is not None and cf.exists():
            try:
                k, got = pickle.loads(cf.read_bytes())
                if k != key:
                    got = None
            except Exception:
                got = None
        if got is None:
            got = {}
            for refs in (True, False):
                try:
                    got[refs] = shape_vertices(_topods(boards.ink(board, refs=refs)))
                except Exception:
                    pass
            if cf is not None:
                cf.write_bytes(pickle.dumps((key, got)))
        for refs, v in got.items():
            out[(board, refs)] = v
    return out


def _own_part(f, h, t, pose, panel, edge=None, tip=None):
    """A part drawn by cadkit.web.parts, meshed where it stands: a mesh_shape() result
    with per-vertex colour, or None when there is no generator for it (or it fails: a
    box is a complete model, so this never costs the export). Kept between builds by
    its inputs (_kept)."""
    return _kept(b"own" + _facts(f, h, t, pose, panel, edge, tip),
                 lambda: _own_part_made(f, h, t, pose, panel, edge, tip))


def _own_part_made(f, h, t, pose, panel, edge=None, tip=None):
    from .export import mesh_shape, ANGULAR
    from OCP.gp import gp_Trsf
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
    from OCP.TopoDS import TopoDS_Compound
    from OCP.BRep import BRep_Builder
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopAbs import TopAbs_FACE
    try:
        parts = WP.build(f, h, t, panel, edge, tip)
        if not parts:
            return None
        R, tr = pose[:3, :3], pose[:3, 3]
        trsf = gp_Trsf()
        trsf.SetValues(R[0, 0], R[0, 1], R[0, 2], tr[0], R[1, 0], R[1, 1], R[1, 2], tr[1],
                       R[2, 0], R[2, 1], R[2, 2], tr[2])
        comp, bb, cols = TopoDS_Compound(), BRep_Builder(), []
        bb.MakeCompound(comp)
        boxes = [s.BoundingBox() for s, _ in parts]                 # in the board's frame
        lo = (min(b.xmin for b in boxes), min(b.ymin for b in boxes), min(b.zmin for b in boxes))
        hi = (max(b.xmax for b in boxes), max(b.ymax for b in boxes), max(b.zmax for b in boxes))
        for s, rgb in parts:
            placed = BRepBuilderAPI_Transform(s.wrapped, trsf, True).Shape()
            bb.Add(comp, placed)
            lin = tuple(c ** 2.2 for c in rgb)          # glTF vertex colour is linear
            ex = TopExp_Explorer(placed, TopAbs_FACE)
            while ex.More():
                cols.append((ex.Current(), lin))
                ex.Next()
        return mesh_shape(comp, MODEL_TOLERANCE, ANGULAR, face_colors=cols, copy=False), (lo, hi)
    except Exception as exc:
        print("web boards: %s (%s) could not be drawn: %s" % (f["ref"], f["fpid"], exc))
        return None


def _body_part(box, material, pose):
    """A footprint's body box (board frame: x0, x1, y0, y1, z0, z1) meshed where the
    board is. `material` is a filament or a one-colour finish (its own colour), or
    (material, (r, g, b)) -- a finish such as "epoxy" or "nylon" and the body's colour
    (sRGB 0..1), as the part's datasheet shows it."""
    import cadquery as cq
    from .export import mesh_shape, ANGULAR
    from .finishes import FILAMENTS, COLOURS
    from OCP.gp import gp_Trsf
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopAbs import TopAbs_FACE
    from .finishes import known
    if isinstance(material, (tuple, list)):
        material, rgb = material
        lin = tuple(float(c) ** 2.2 for c in rgb)
    else:
        lin = (FILAMENTS[material][0] if material in FILAMENTS else COLOURS.get(material))
    if not known(material):
        raise ValueError("body_material %r is no material cadkit knows" % (material,))
    if lin is None:
        raise ValueError("body_material %r has no colour of its own: give (material, (r, g, "
                         "b)), or name a filament (%s) or a one-colour finish (%s)"
                         % (material, ", ".join(FILAMENTS), ", ".join(COLOURS)))
    x0, x1, y0, y1, z0, z1 = box
    b = cq.Solid.makeBox(x1 - x0, y1 - y0, z1 - z0, cq.Vector(x0, y0, z0)).wrapped
    R, tr = pose[:3, :3], pose[:3, 3]
    trsf = gp_Trsf()
    trsf.SetValues(R[0, 0], R[0, 1], R[0, 2], tr[0], R[1, 0], R[1, 1], R[1, 2], tr[1],
                   R[2, 0], R[2, 1], R[2, 2], tr[2])
    placed = BRepBuilderAPI_Transform(b, trsf, True).Shape()
    cols, ex = [], TopExp_Explorer(placed, TopAbs_FACE)
    while ex.More():
        cols.append((ex.Current(), tuple(lin)))
        ex.Next()
    return mesh_shape(placed, MODEL_TOLERANCE, ANGULAR, face_colors=cols, copy=False)


def _plug_part(boards, board, ref, pose):
    """The crimp housing seated in JST header `ref` (Boards.plug_solid), meshed where the
    board is: a mesh_shape() result of ONE colour (the export gives it PLUG_RGB and the
    nylon finish), or None for a part there is no housing for."""
    from .export import mesh_shape, ANGULAR, _topods
    from OCP.gp import gp_Trsf
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
    try:
        def make():
            solid = boards.plug_solid(board, ref)
            if solid is None:
                return None
            R, tr = pose[:3, :3], pose[:3, 3]
            trsf = gp_Trsf()
            trsf.SetValues(R[0, 0], R[0, 1], R[0, 2], tr[0], R[1, 0], R[1, 1], R[1, 2], tr[1],
                           R[2, 0], R[2, 1], R[2, 2], tr[2])
            placed = BRepBuilderAPI_Transform(_topods(solid), trsf, True).Shape()
            return mesh_shape(placed, MODEL_TOLERANCE, ANGULAR, copy=False)
        # the plug is its record (series, ways, where it sits) and nothing else
        return _kept(b"plug" + _facts(boards.plug(board, ref), pose), make)
    except Exception as exc:
        print("web boards: %s %s -- its plug could not be drawn: %s" % (board, ref, exc))
        return None


def _lands_part(boards, board, pose, facts):
    """A board's bare pads (Boards.lands), meshed where the board is, in the finish's
    colour: a mesh_shape() result, or None for a board with none to draw."""
    from .export import mesh_shape, ANGULAR, _topods
    from OCP.gp import gp_Trsf
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopAbs import TopAbs_FACE
    if not hasattr(boards, "lands"):
        return None
    rgb = getattr(boards, "land_rgb", WP.TIN)
    try:
        def make():
            part = boards.lands(board)
            if part is None:
                return None
            R, tr = pose[:3, :3], pose[:3, 3]
            trsf = gp_Trsf()
            trsf.SetValues(R[0, 0], R[0, 1], R[0, 2], tr[0], R[1, 0], R[1, 1], R[1, 2], tr[1],
                           R[2, 0], R[2, 1], R[2, 2], tr[2])
            placed = BRepBuilderAPI_Transform(_topods(part), trsf, True).Shape()
            lin, cols = tuple(c ** 2.2 for c in rgb), []
            ex = TopExp_Explorer(placed, TopAbs_FACE)
            while ex.More():
                cols.append((ex.Current(), lin))
                ex.Next()
            return mesh_shape(placed, MODEL_TOLERANCE, ANGULAR, face_colors=cols, copy=False)
        return _kept(b"lands" + _facts(facts, rgb, pose), make)
    except Exception as exc:
        print("web boards: %s -- its pads could not be drawn: %s" % (board, exc))
        return None


def _has(points, p, tol=0.01):
    return bool((np.abs(points - p).max(axis=1) < tol).any()) if len(points) else False


def detail(meshed, shape_of, boards, cache_dir=None, log=print):
    """Swap footprint boxes for KiCad's models.

    meshed   {name: mesh_shape() result}, edited in place: a board's solid is re-meshed
             without the boxes that got a model, and each model is added as its own part
             named <board part>__<ref>.
    shape_of name -> the part's solid (cq.Workplane / cq.Shape / TopoDS_Shape); called
             only for the few board solids that have to be cut.
    Returns {model key: geo record} for the sidecar's shared table."""
    import cadquery as cq
    from .export import mesh_shape, _topods
    models_geo = {}
    _keep_in(cache_dir)
    inks = _reference_inks(boards, cache_dir)
    if not inks:
        return models_geo
    panel = getattr(boards, "PANEL", None) or {}
    geom_dir = pathlib.Path(boards.geom_dir)
    by_count = {}
    for key, v in inks.items():
        by_count.setdefault(len(v), []).append(key)
    found = []                                   # (board, pose, ink part)
    for name, m in meshed.items():
        v = m.get("verts")
        if v is None or len(v) not in by_count:
            continue
        for board, refs in by_count[len(v)]:
            pose = fit_pose(inks[(board, refs)], v.astype(float))
            if pose is not None:
                found.append((board, pose, name))
                break
    stats = {"boards": 0, "models": 0, "kept": {}, "plugs": 0, "theirs": 0}
    why = bool(os.environ.get("WEB_BOARDS_WHY"))
    # every part's box, to tell a plug the project already draws from an empty header
    boxes_of = {n: (m["pos"].min(0), m["pos"].max(0)) for n, m in meshed.items()
                if SEP not in n and len(m.get("pos", ())) and "inst" not in m}

    pending = []                                 # (board, solid, pose, t, local, f, why)

    def keep(why, f=None):
        """A footprint the view has no model for. Its body is shown as the material the
        project declares for it (Boards(body_material=)), or the export fails: there is no
        board-green default."""
        if f is not None:
            pending.append((board, solid_name, pose, t, local, f, why))
            return
        stats["kept"][why] = stats["kept"].get(why, 0) + 1

    used = set(n for _, _, n in found)
    per_board, counts = [], {}
    for board, pose, ink_name in found:
        g = json.loads((geom_dir / (board + ".geom.json")).read_text(encoding="utf-8"))
        t = g["thickness_mm"]
        poly = g.get("outline_poly") or [(-g["outline_mm"][0] / 2, -g["outline_mm"][1] / 2),
                                         (g["outline_mm"][0] / 2, -g["outline_mm"][1] / 2),
                                         (g["outline_mm"][0] / 2, g["outline_mm"][1] / 2),
                                         (-g["outline_mm"][0] / 2, g["outline_mm"][1] / 2)]
        corners = _apply(pose, np.array([(x, y, z) for x, y in poly for z in (0.0, t)]))
        edge = (min(p[0] for p in poly), max(p[0] for p in poly),
                min(p[1] for p in poly), max(p[1] for p in poly))
        centre = _apply(pose, np.array([[0.0, 0.0, t / 2.0]]))[0]
        solid_name, best = None, 0.0
        for name, m in meshed.items():
            if name in used or SEP in name or m.get("verts") is None:
                continue
            lo, hi = m["pos"].min(0) - 0.01, m["pos"].max(0) + 0.01
            if not ((centre >= lo).all() and (centre <= hi).all()):
                continue
            v = m["verts"]
            share = sum(_has(v, c) for c in corners) / len(corners)
            if share > best:
                solid_name, best = name, share
        if solid_name is None or best < 0.5:
            keep("no solid found for the board at %s" % ink_name)
            continue
        per_board.append("%s<-%s" % (solid_name, board))
        used.add(solid_name)
        pads = _lands_part(boards, board, pose,
                           [t] + [(f["ref"], f["lands"]) for f in g["footprints"] if f.get("lands")])
        if pads is not None:
            meshed[solid_name + SEP + LANDS_PART] = pads
            stats["pads"] = stats.get("pads", 0) + 1
        sv = meshed[solid_name]["verts"]
        local = _apply(np.linalg.inv(pose), sv.astype(float))    # the solid's corners, board frame
        cut, added, drawn = [], 0, 0

        def mate(f, h, on_board=True):
            """Header `f` got its model: clear the room the CAD reserved for its plug off
            the board's solid, and seat the plug itself."""
            try:
                rec = boards.plug(board, f["ref"]) if hasattr(boards, "plug") else None
            except Exception as exc:
                log("web boards: %s %s -- no plug (%s)" % (solid_name, f["ref"], exc))
                return
            if rec is None:
                return
            if rec["side"] and on_board:
                # THE MATED ENVELOPE, past the mouth: as wide as the header, as far as any
                # project reserves (PLUG), from the board's face up. A board drawn by hand
                # unions one such block per connector into ONE solid along a row, and its
                # corners then say nothing about where one connector's part of it ends --
                # so the room is cleared by where the routed board says the mouth is
                fx0, fx1, fy0, fy1 = f["fab"]
                ox, oy = rec["out"][0], rec["out"][1]
                # (`face` is the mouth's place along `out`; 0.02 back from it, so no
                # skin of the block is left standing on the header's own cut)
                face, sgn = rec["face"], (ox if abs(ox) > 0.5 else oy)
                a, b = sorted((sgn * (face - 0.02), sgn * (face + PLUG)))
                if abs(ox) > 0.5:
                    bx0, bx1, by0, by1 = a, b, fy0 - 0.5, fy1 + 0.5
                else:
                    bx0, bx1, by0, by1 = fx0 - 0.5, fx1 + 0.5, a, b
                top = max(h or 0.0, 8.0)
                cut.append((bx0, bx1, by0, by1) + ((-top - 0.05, -0.005) if f["side"] == "B"
                                                    else (t + 0.005, t + top + 0.05)))
            if (board, f["ref"]) in getattr(boards, "UNMATED", ()):
                return
            pm = _plug_part(boards, board, f["ref"], pose)
            if pm is None:
                return
            # IS THE PLUG ALREADY THERE? A project that draws a cable with its housing has
            # a part standing where this one would: something about a plug's size that
            # fills most of the room the plug takes OUTSIDE its header (a project draws
            # its housing in front of the mouth, not down in the pocket) and is as broad
            # as the housing there, along the row and across it -- which a wire that ends
            # in the plug is not, though its box can cover the same room.
            lo, hi = pm["pos"].min(0), pm["pos"].max(0)
            whole = float(np.prod(hi - lo))
            out_w = pose[:3, :3] @ np.array(rec["out"])
            back = float((_apply(pose, np.array([rec["o"]]))[0] * out_w).sum())
            shown = pm["pos"][(pm["pos"].astype(float) @ out_w) > back - rec["proud"] - 0.01]
            lo, hi = shown.min(0), shown.max(0)
            vol = float(np.prod(hi - lo))
            across = [pose[:3, :3] @ np.array(rec[k]) for k in ("row", "up")]
            need = [float(np.ptp(shown.astype(float) @ a)) for a in across]
            for cand, (clo, chi) in boxes_of.items():
                if cand in used or cand == solid_name:
                    continue
                both = float(np.prod(np.clip(np.minimum(hi, chi) - np.maximum(lo, clo), 0.0, None)))
                if both > 0.5 * vol and float(np.prod(chi - clo)) < 8.0 * whole:
                    q = meshed[cand]["pos"].astype(float)
                    q = q[((q > lo - 0.2) & (q < hi + 0.2)).all(axis=1)]
                    if len(q) < 4 or any(float(np.ptp(q @ a)) < 0.7 * n for a, n in zip(across, need)):
                        continue
                    # the assembly has its own part where the plug goes: that is the plug
                    stats["theirs"] += 1
                    if why:
                        log("  plug is the project's: %s %s <- %s" % (solid_name, f["ref"], cand))
                    return
            meshed[solid_name + SEP + f["ref"] + PLUG_PART] = pm
            stats["plugs"] += 1
        def plunger_drawn(f, h):
            """Does the project draw spring pin `f`'s plunger itself? True where a part
            of the assembly has corners ON the barrel's mouth face, inside its outline: a
            plunger starts there, and nothing else touches that face."""
            mx, my = WP.mouth(f, panel, edge)
            fx0, fx1, fy0, fy1 = f["fab"]
            if mx:
                a = fx1 if mx > 0 else fx0
                lo, hi = [a - 0.1, fy0, 0.0], [a + 0.1, fy1, 0.0]
            else:
                a = fy1 if my > 0 else fy0
                lo, hi = [fx0, a - 0.1, 0.0], [fx1, a + 0.1, 0.0]
            lo[2], hi[2] = (-h, 0.0) if f["side"] == "B" else (t, t + h)
            lo, hi = np.array(lo), np.array(hi)
            box = _apply(pose, np.array([(x, y, z) for x in (lo[0], hi[0])
                                         for y in (lo[1], hi[1]) for z in (lo[2], hi[2])]))
            wlo, whi = box.min(0), box.max(0)
            inv = np.linalg.inv(pose)
            for cand, (clo, chi) in boxes_of.items():
                if cand in used or cand == solid_name or "silk" in cand:
                    continue
                if (chi < wlo).any() or (clo > whi).any():
                    continue
                q = _apply(inv, meshed[cand]["pos"].astype(float))
                if int(((q > lo - 1e-3) & (q < hi + 1e-3)).all(axis=1).sum()) >= 3:
                    if why:
                        log("  plunger is the project's: %s %s <- %s" % (solid_name, f["ref"], cand))
                    return True
            return False

        for f in g["footprints"]:
            ms = _models(f)
            if not f.get("fab"):
                continue            # nothing to draw: a test pad, a fiducial, a logo
            if not (ms or WP.knows(f["fpid"].split(":")[-1])):
                # ⚠ SAID, NOT SKIPPED. This used to `continue` with the line above,
                # before the report counts anything -- so a part with a BODY and no
                # model anywhere kept its box and the run still said "boxes kept:
                # none". On one board that silently covered an ESP32 module, a fuse
                # holder and a SOIC-8: the three most visible things on it, reported
                # as a clean sweep. A box a project cannot see is a box nobody fixes.
                keep("the footprint names no model, and none is drawn in web_parts", f)
                if why:
                    log("  box: %s %s names no 3D model" % (solid_name, f["ref"]))
                continue
            x0, x1, y0, y1 = f["fab"]
            back = f["side"] == "B"
            # how tall this instance drew it: a top corner of its box, found in the solid
            h = None
            for cx in (x0, x1):
                for cy in (y0, y1):
                    col = local[(np.abs(local[:, 0] - cx) < 0.01) & (np.abs(local[:, 1] - cy) < 0.01), 2]
                    col = col[col < -0.01] if back else col[col > t + 0.01]
                    if len(col):
                        h = max(h or 0.0, float(np.abs(col - (0.0 if back else t)).max()))
            if h is None:
                # NOT A BOX ON THE F.FAB OUTLINE. Boards drawn by hand stand a part where
                # and how big their own tables say: a package envelope that takes in the
                # leads (optical), or a side-entry header drawn MATED, its plug's reach
                # past the mouth included (the lever boards, the tee). Look for what
                # stands on this footprint, in widening steps.
                name = f["fpid"].split(":")[-1]
                above = local[(local[:, 2] < -0.01) if back else (local[:, 2] > t + 0.01)]

                def within(gx0, gx1, gy0, gy1):
                    return above[(above[:, 0] > gx0) & (above[:, 0] < gx1)
                                 & (above[:, 1] > gy0) & (above[:, 1] < gy1)]

                on = within(x0 - LOOSE, x1 + LOOSE, y0 - LOOSE, y1 + LOOSE)
                if len(on) < 4 and WP.side_entry(name):
                    mx, my = WP.mouth(f, panel, edge)
                    on = within(x0 - (PLUG if mx < 0 else BACK), x1 + (PLUG if mx > 0 else BACK),
                                y0 - (PLUG if my < 0 else BACK), y1 + (PLUG if my > 0 else BACK))
                    on = on if len(on) >= 2 else on[:0]
                elif len(on) < 4:
                    # one box, centred on the footprint, of another size
                    wide = within(x0 - ENVELOPE, x1 + ENVELOPE, y0 - ENVELOPE, y1 + ENVELOPE)
                    if len(wide):
                        top = wide[np.abs(np.abs(wide[:, 2]) - np.abs(wide[:, 2]).max()) < 0.01]
                        cx, cy = (top[:, 0].min() + top[:, 0].max()) / 2, (top[:, 1].min() + top[:, 1].max()) / 2
                        if (len(top) >= 4 and abs(cx - (x0 + x1) / 2) < max(0.35, 0.12 * (x1 - x0))
                                and abs(cy - (y0 + y1) / 2) < max(0.35, 0.12 * (y1 - y0))):
                            on = top
                if len(on) < 2 and WP.stands_alone(name) and WP.knows(name):
                    # drawn as a PART OF ITS OWN beside the board (the leg joint boards):
                    # that part becomes the model, under its own name. It may reach past
                    # the mouth (a mated plug, a spring pin's plungers); a part with no
                    # mouth (the contacts a spring pin lands on) stays over its outline
                    mx, my = (WP.mouth(f, panel, edge)
                              if WP.side_entry(name) or WP.fires(name) else (0, 0))
                    gx0, gx1 = x0 - (PLUG if mx < 0 else BACK), x1 + (PLUG if mx > 0 else BACK)
                    gy0, gy1 = y0 - (PLUG if my < 0 else BACK), y1 + (PLUG if my > 0 else BACK)
                    inv = np.linalg.inv(pose)
                    best = None
                    for cand, cm in meshed.items():
                        if cand in used or SEP in cand or "silk" in cand or "inst" in cm:
                            continue
                        lo, hi = cm["pos"].min(0), cm["pos"].max(0)
                        if np.linalg.norm((lo + hi) / 2 - centre) > 60.0:
                            continue
                        q = _apply(inv, cm["pos"].astype(float))
                        lo, hi = q.min(0), q.max(0)
                        foot = (hi[2] if back else lo[2]) - (0.0 if back else t)
                        if (lo[0] > gx0 and hi[0] < gx1 and lo[1] > gy0 and hi[1] < gy1
                                and abs(foot) < 0.3):
                            size = float(np.prod(hi - lo))
                            if best is None or size > best[0]:
                                best = (size, cand, float(-lo[2] if back else hi[2] - t),
                                        (x0 - lo[0] if mx < 0 else hi[0] - x1 if mx > 0
                                         else y0 - lo[1] if my < 0 else hi[1] - y1))
                    # a spring pin's plungers are as long as the project drew them
                    tip = max(0.0, float(best[3])) if best and WP.fires(name) else None
                    own = _own_part(f, best[2], t, pose, panel, edge, tip) if best else None
                    if own is not None:
                        meshed[best[1]] = own[0]
                        used.add(best[1])
                        stats["models"] += 1
                        stats["drawn"] = stats.get("drawn", 0) + 1
                        if WP.side_entry(name):
                            mate(f, best[2], on_board=False)
                        continue
                if len(on) < 2:
                    keep("not drawn on this instance")
                    if os.environ.get("WEB_BOARDS_WHY"):
                        log("  not drawn: %s %s %s" % (solid_name, f["ref"], name))
                    continue
                h = float(np.abs(on[:, 2] - (0.0 if back else t)).max())
                x0, x1 = min(x0, float(on[:, 0].min())), max(x1, float(on[:, 0].max()))
                y0, y1 = min(y0, float(on[:, 1].min())), max(y1, float(on[:, 1].max()))
            model = ms[0] if ms else None
            path = None
            if model:
                if any(abs(s - 1.0) > 1e-6 for s in model["scale"]):
                    keep("scaled model", f)
                    continue
                path = resolve_model(model["file"])
                same = WP.SAME_BODY.get(os.path.basename(model["file"]))
                if path is None and same:               # the same body under another name
                    path = resolve_model("${KICAD10_3DMODEL_DIR}/" + same)
            if path is None:
                # no file anywhere: the part drawn here (cadkit.web.parts)
                tip = 0.0 if (WP.fires(f["fpid"].split(":")[-1])
                              and plunger_drawn(f, h)) else None
                # a holder the project says has nothing in it (Boards(unmated=...)):
                # the record says so, and so does the cache key that is made from it
                fe = (dict(f, empty=True)
                      if (board, f["ref"]) in getattr(boards, "UNMATED", ()) else f)
                own = _own_part(fe, h, t, pose, panel, edge, tip)
                if own is None:
                    keep(NOT_YET if not_yet(f, model) else
                         "no model in KiCad's library here, none drawn in web_parts", f)
                    continue
                own, (lo, hi) = own
                meshed[solid_name + SEP + f["ref"]] = own
                added += 1
                drawn += 1
                # what comes away is everything the drawn part covers: a panel
                # connector's nose and nut stand outside its F.Fab box
                z0, z1 = ((min(lo[2], -h) - 0.05, -0.005) if back
                          else (t + 0.005, max(hi[2], t + h) + 0.05))
                cut.append((min(x0, lo[0]) - 0.02, max(x1, hi[0]) + 0.02,
                            min(y0, lo[1]) - 0.02, max(y1, hi[1]) + 0.02, z0, z1))
                mate(f, h)
                continue
            mm = model_mesh(path)
            if mm is None:
                keep("model would not load", f)
                continue
            fm = footprint_matrix(f, model, t)
            p = _apply(fm, mm["pos"].astype(float))
            lo, hi = p.min(0), p.max(0)
            cx, cy = (lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2
            fx, fy = (f["fab"][0] + f["fab"][1]) / 2, (f["fab"][2] + f["fab"][3]) / 2
            slack_x = max(1.0, 0.5 * (x1 - x0))
            slack_y = max(1.0, 0.5 * (y1 - y0))
            if abs(cx - fx) > slack_x or abs(cy - fy) > slack_y:
                keep("model does not land on its footprint", f)
                continue
            full = pose @ fm
            key = os.path.basename(path)
            models_geo[key] = mm["geo"]
            meshed[solid_name + SEP + f["ref"]] = {
                "pos": _apply(full, mm["pos"].astype(float)).astype(np.float32),
                "tri": mm["tri"], "col": mm.get("col"),
                "inst": {"i": key, "m": [round(float(x), 6) for x in full[:3].ravel()]}}
            added += 1
            z0, z1 = (-h - 0.05, -0.005) if back else (t + 0.005, t + h + 0.05)
            cut.append((x0 - 0.02, x1 + 0.02, y0 - 0.02, y1 + 0.02, z0, z1))
            if f.get("tht"):
                a0, a1, b0, b1 = f["tht"]
                cut.append((a0 - 0.02, a1 + 0.02, b0 - 0.02, b1 + 0.02,
                            (t + 0.005, t + 30.0) if back else (-30.0, -0.005)))
            mate(f, h)
        # the bodies with no model: drawn as the material the project declares, else noted
        # for the failure below
        mine = [q for q in pending if q[1] == solid_name and not q[-1].startswith("drawn")]
        for q in mine:
            f, why = q[5], q[6]
            name = f["fpid"].split(":")[-1]
            mat = getattr(boards, "BODY_MATERIAL", {}).get(name)
            if mat is None and why == NOT_YET:
                mat = NOT_YET_BODY
            if mat is None:
                continue
            back = f["side"] == "B"
            x0, x1, y0, y1 = f["fab"]
            on = local[(local[:, 0] > x0 - 0.01) & (local[:, 0] < x1 + 0.01)
                       & (local[:, 1] > y0 - 0.01) & (local[:, 1] < y1 + 0.01)]
            on = on[on[:, 2] < -0.01] if back else on[on[:, 2] > t + 0.01]
            if not len(on):
                # nothing stands there: the project draws the part itself (output_panel's J8,
                # src/screw_terminal) and left it out of the solid -- declared, so not a gap
                pending[pending.index(q)] = q[:-1] + ("drawn by the project (no box)",)
                continue
            h = float(np.abs(on[:, 2] - (0.0 if back else t)).max())
            z0, z1 = (-h, 0.0) if back else (t, t + h)
            body = _body_part((x0, x1, y0, y1, z0, z1), mat, pose)
            meshed[solid_name + SEP + f["ref"]] = body
            added += 1
            cut.append((x0 - 0.02, x1 + 0.02, y0 - 0.02, y1 + 0.02,
                        (z0 - 0.05, -0.005) if back else (t + 0.005, z1 + 0.05)))
            pending[pending.index(q)] = q[:-1] + ("drawn as %s" % (mat if isinstance(mat, str) else mat[0]),)
        counts[board] = counts.get(board, [0, 0])
        counts[board][0] += 1
        counts[board][1] += added
        if not added:
            continue
        try:
            # CUTTERS THAT OVERLAP ONE ANOTHER ARE CUT ONE AT A TIME. Given a compound of
            # overlapping boxes OCCT returns a VALID solid with only some of them taken
            # out, and nothing about it says so: a tee came back 367 mm3 lighter where
            # 3350 should have gone, and its headers stood inside blocks of board-green
            # (a header's own box, its tails' box and its plug's room all overlap). So
            # the boxes that touch nothing else go as one compound, the rest singly.
            norm = [(c[0], c[1], c[2], c[3], c[4][0], c[4][1]) if len(c) == 5 else tuple(c)
                    for c in cut]

            def apart(p, q):
                return (p[1] <= q[0] or q[1] <= p[0] or p[3] <= q[2] or q[3] <= p[2]
                        or p[5] <= q[4] or q[5] <= p[4])

            free = [c for i, c in enumerate(norm)
                    if all(apart(c, q) for j, q in enumerate(norm) if j != i)]
            singly = [c for c in norm if c not in free]
            R, tr = pose[:3, :3], pose[:3, 3]
            from OCP.gp import gp_Trsf
            trsf = gp_Trsf()
            trsf.SetValues(R[0, 0], R[0, 1], R[0, 2], tr[0], R[1, 0], R[1, 1], R[1, 2], tr[1],
                           R[2, 0], R[2, 1], R[2, 2], tr[2])
            from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform

            def placed_box(c):
                x0, x1, y0, y1, z0, z1 = c
                b = cq.Workplane("XY").box(x1 - x0, y1 - y0, z1 - z0).translate(
                    ((x0 + x1) / 2, (y0 + y1) / 2, (z0 + z1) / 2)).val()
                return cq.Shape.cast(BRepBuilderAPI_Transform(b.wrapped, trsf, True).Shape())

            # a COPY is cut: OCCT writes to a boolean's operands, and the gates key their
            # pair caches on the caller's shape byte for byte
            from OCP.BRepBuilderAPI import BRepBuilderAPI_Copy
            solid = cq.Shape.cast(BRepBuilderAPI_Copy(_topods(shape_of(solid_name)), True, False).Shape())
            v0 = solid.Volume()
            trimmed = solid
            if free:
                tool = cq.Compound.makeCompound([placed_box(c) for c in free])
                nxt = solid.cut(tool)
                if nxt.isValid() and nxt.Volume() <= v0 + 1e-6:
                    trimmed = nxt
                else:
                    singly = free + singly
            for c in singly:
                nxt = trimmed.cut(placed_box(c))
                if nxt.isValid() and nxt.Volume() <= trimmed.Volume() + 1e-6:
                    trimmed = nxt
            if trimmed.Volume() > v0 - 1e-3:
                log("web boards: %s -- nothing came away under its models" % solid_name)
            new = mesh_shape(trimmed.wrapped)
            if new is not None:
                meshed[solid_name] = new
        except Exception as exc:
            log("web boards: %s kept its boxes under the models (%s)" % (solid_name, exc))
        stats["boards"] += 1
        stats["models"] += added
        stats["drawn"] = stats.get("drawn", 0) + drawn
    kept = "; ".join("%d %s" % (n, w) for w, n in sorted(stats["kept"].items())) or "none"
    # ⚠ NO BOARD-GREEN DEFAULT (user, 2026-11-14: "every component should be required to
    # provide material properties with no default"). A footprint with no model used to keep
    # its box inside the board's solid -- shown as the laminate, green -- and a board the
    # export could not find kept ALL its boxes: output_board's 280 parts went green and the
    # run printed only a count. Now a body is a model, a part drawn by cadkit.web.parts, or
    # a box in the material the project declares (Boards(body_material={footprint: ...}));
    # anything else stops the export, by name.
    undeclared = [q for q in pending if not q[-1].startswith("drawn")]
    for q in pending:
        if q[-1].startswith("drawn"):
            stats["models"] += 1
    lost = []

    def spread(P):
        P = np.asarray(P, float)
        return np.linalg.svd(P - P.mean(0), compute_uv=False) / math.sqrt(len(P))

    for name, m in meshed.items():
        v = m.get("verts")
        if v is None or name in used or len(v) not in by_count:
            continue
        # the same corner count AND the same shape (spread along its own axes, which no
        # move or turn changes): a screw can share a board's lettering's count by chance
        sv = spread(v)
        lost += ["%s (lettering of %s)" % (name, b) for b, refs in by_count[len(v)]
                 if np.allclose(spread(inks[(b, refs)]), sv, rtol=1e-3, atol=1e-3)]
    lost += [k for k in stats["kept"] if k.startswith("no solid found")]
    if undeclared or lost:
        msg = []
        if lost:
            msg.append("board(s) in the scene the export could not locate (every part on "
                       "them would be a board-green box): " + ", ".join(lost))
        if undeclared:
            byfp = {}
            for q in undeclared:
                byfp.setdefault(q[5]["fpid"].split(":")[-1], []).append(
                    "%s %s" % (q[1], q[5]["ref"]))
            msg.append("footprint(s) with no model and no declared body material (%s): %s. "
                       "Declare each in Boards(body_material={footprint: material}), or "
                       "draw it in cadkit.web.parts" % (
                           "; ".join(sorted({q[6] for q in undeclared})),
                           "; ".join("%s [%s]" % (k, ", ".join(v)) for k, v in sorted(byfp.items()))))
        raise ValueError("web boards: " + " | ".join(msg))
    log("web boards: %d board(s) carry %d part model(s), %d of them drawn here [%s]; boxes kept: %s"
        % (stats["boards"], stats["models"], stats.get("drawn", 0),
           ", ".join("%s x%d: %d" % (b, n, k) for b, (n, k) in sorted(counts.items())), kept))
    log("web boards: %d board(s) show their bare pads" % stats.get("pads", 0))
    log("web boards: %d JST plug(s) seated in their headers%s"
        % (stats["plugs"], ", %d more are parts of the project's own" % stats["theirs"]
           if stats["theirs"] else ""))
    _keep_done(log)
    return models_geo
