"""The print queue: ONE folder of STEPs the user is to print now (user, 2026-12-03).

    <main worktree>/step_files/
        petg-gf-collar-3.step          one part, its material first
        mixed-joint-trial.step         a plate of several parts, several materials
        queue.json                     who asked for each file, and why

The folder sits EMPTY. When the user asks an agent for a print, the agent writes it here
and registers it; the user prints and tests it; once it is confirmed, `done` deletes the
file and its entry, and it does not come back until someone asks for it again.

WHERE: always the MAIN worktree's step_files/, found through git, so an agent in its own
worktree writes into the same folder the user looks at. Never a worktree's own copy.

NAMES: `<material>-<name>.step`, the name with "_" written "-" (petg-gf-collar-3.step).
A plate whose parts are in more than one material is `mixed-<name>.step` (printed "by
object", each object given its own filament in the slicer).

SEVERAL PARTS AT ONCE go in ONE file, laid out on the bed (`export_plate`), each part its
own top-level object in its own print pose -- never several files to arrange by hand.

SHARED BY EVERY AGENT. Each entry records the worktree that wrote it. `sweep` deletes
every file in the folder that has NO entry, and nothing that has one, so two agents can
queue test pieces side by side without deleting each other's. A project build rewrites
only the entries its own worktree made (`mine`), so main's build never overwrites a
branch's trial print with main's version of the part.

    python3.12 -m cadkit.print_queue list
    python3.12 -m cadkit.print_queue done petg-gf-collar-3.step     # tested: remove it
    python3.12 -m cadkit.print_queue sweep                          # drop unregistered files

Self-test: ``python3.12 -m cadkit.print_queue --self-test``.
"""
import contextlib
import datetime
import json
import os
import pathlib
import subprocess
import sys
import time

DIR_NAME = "step_files"
QUEUE = "queue.json"
_LOCK = ".queue.lock"
MIXED = "mixed"
BED_W, BED_D = 235.0, 250.0     # mm: Bambu's usable plate (the left-nozzle strip comes off X)
GAP = 6.0                       # mm between parts on a plate


# ── where ─────────────────────────────────────────────────────────────────────────────────
def _git(args, cwd):
    return subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True,
                          check=True).stdout.strip()


def worktree(project=None) -> pathlib.Path:
    """The worktree `project` (default: the cwd) is in."""
    return pathlib.Path(_git(["rev-parse", "--show-toplevel"], project or os.getcwd())).resolve()


def step_dir(project=None) -> pathlib.Path:
    """<main worktree>/step_files, created if missing. The main worktree is the parent of
    git's COMMON dir, which every linked worktree shares."""
    common = _git(["rev-parse", "--path-format=absolute", "--git-common-dir"],
                  project or os.getcwd())
    d = pathlib.Path(common).resolve().parent / DIR_NAME
    d.mkdir(exist_ok=True)
    return d


def file_name(material: str, name: str) -> str:
    """'petg-gf', 'collar_3' -> 'petg-gf-collar-3.step'."""
    m = material.strip().lower().replace("_", "-").replace(" ", "-")
    n = name.strip().replace("_", "-").replace(" ", "-")
    if not m or not n:
        raise ValueError("a queued STEP needs a material and a name, got %r %r" % (material, name))
    return "%s-%s.step" % (m, n)


# ── the register ──────────────────────────────────────────────────────────────────────────
@contextlib.contextmanager
def _locked(d: pathlib.Path):
    """One writer of queue.json at a time, across processes and worktrees. A lock older
    than 60 s is a crashed writer's and is taken over."""
    lock = d / _LOCK
    t0 = time.time()
    while True:
        try:
            fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode())
            os.close(fd)
            break
        except FileExistsError:
            try:
                if time.time() - lock.stat().st_mtime > 60:
                    lock.unlink()
                    continue
            except FileNotFoundError:
                continue
            if time.time() - t0 > 120:
                raise TimeoutError("print queue lock %s held for 2 min" % lock)
            time.sleep(0.1)
    try:
        yield
    finally:
        with contextlib.suppress(FileNotFoundError):
            lock.unlink()


def _read(d: pathlib.Path) -> dict:
    q = d / QUEUE
    if not q.exists():
        return {}
    try:
        return json.loads(q.read_text(encoding="utf-8"))
    except ValueError:
        raise ValueError("%s is not valid JSON -- fix it by hand, nothing was changed" % q)


def _write(d: pathlib.Path, entries: dict):
    tmp = d / (QUEUE + ".tmp")
    tmp.write_text(json.dumps(entries, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(str(tmp), str(d / QUEUE))


def entries(project=None) -> dict:
    """{file name: entry} of everything queued."""
    return _read(step_dir(project))


def register(fname: str, parts, note: str = "", by: str = None, kind: str = "part",
             project=None) -> pathlib.Path:
    """Enter `fname` in the queue BEFORE its file is written, so no sweep can take it
    in between. Returns its path. Re-registering a file updates its entry."""
    d = step_dir(project)
    wt = worktree(project)
    try:
        branch = _git(["rev-parse", "--abbrev-ref", "HEAD"], wt)
    except subprocess.CalledProcessError:
        branch = "?"
    with _locked(d):
        q = _read(d)
        old = q.get(fname, {})
        q[fname] = {
            "parts": list(parts), "kind": kind, "note": note or old.get("note", ""),
            "by": by or os.environ.get("CADKIT_AGENT") or old.get("by") or branch,
            "source": wt.as_posix(), "branch": branch,
            "requested": old.get("requested") or datetime.datetime.now().isoformat(timespec="seconds"),
            "written": datetime.datetime.now().isoformat(timespec="seconds"),
        }
        _write(d, q)
    return d / fname


def done(fname: str, project=None) -> bool:
    """The user has printed and confirmed `fname`: delete the file and its entry."""
    d = step_dir(project)
    with _locked(d):
        q = _read(d)
        had = q.pop(fname, None) is not None
        _write(d, q)
    with contextlib.suppress(FileNotFoundError):
        (d / fname).unlink()
        had = True
    return had


def mine(project=None) -> dict:
    """The entries the worktree `project` is in wrote: the ones its build keeps current."""
    wt = worktree(project).as_posix()
    return {f: e for f, e in entries(project).items() if e.get("source") == wt}


BEING_WRITTEN_S = 600.0      # how long an entry may stand with no file before a sweep takes it


def sweep(project=None) -> list:
    """Delete every file in step_files/ that has no queue entry (the queue and its lock
    excepted), and every entry whose file is gone and was not registered in the last ten
    minutes. Returns the names removed. Entries
    are never dropped for belonging to another worktree."""
    d = step_dir(project)
    gone = []
    with _locked(d):
        q = _read(d)
        for p in sorted(d.iterdir()):
            if p.name in (QUEUE, _LOCK, QUEUE + ".tmp") or p.name in q or p.is_dir():
                continue
            p.unlink()
            gone.append(p.name)
        now = datetime.datetime.now()
        for f in [f for f in q if not (d / f).exists()]:
            # an entry is made BEFORE its file (register), and a STEP takes seconds to write: an
            # entry this fresh with no file yet is another agent's export under way, and dropping
            # it left the file unregistered for the next sweep to delete (2026-12-17)
            try:
                fresh = (now - datetime.datetime.fromisoformat(q[f].get("written", ""))).total_seconds() < BEING_WRITTEN_S
            except (TypeError, ValueError):
                fresh = False
            if fresh:
                continue
            del q[f]
            gone.append(f + " (entry: its file was gone)")
        _write(d, q)
    return gone


# ── writing ───────────────────────────────────────────────────────────────────────────────
def export_part(name: str, obj, orientation, material: str, note: str = "", by: str = None,
                project=None, parts=None) -> pathlib.Path:
    """Queue ONE printed part: `<material>-<name>.step`, in its print pose. `parts` are the
    build's names for what is in it (default [name]); a project build uses them to
    rewrite the file when the part changes."""
    from .step_export import export_print
    fname = file_name(material, name)
    path = register(fname, parts or [name], note, by, "part", project)
    export_print(obj, orientation, str(path), file_name(material, name)[:-5])
    return path


def export_bodies(name: str, bodies, orientation, material: str, note: str = "", by: str = None,
                  project=None, parts=None) -> pathlib.Path:
    """Queue bodies that print as ONE object, one body per filament (step_export's
    export_print_parts): `bodies` is [(body name, obj)]."""
    from .step_export import export_print_parts
    fname = file_name(material, name)
    path = register(fname, parts or [n for n, _ in bodies], note, by, "part", project)
    export_print_parts(bodies, orientation, str(path), fname[:-5])
    return path


def layout(sizes, bed=(BED_W, BED_D), gap=GAP):
    """Shelf-pack footprints [(w, d)] on the bed, biggest first. Returns the centre (x, y)
    of each, in the order given, around the bed's centre. Raises if they do not fit."""
    order = sorted(range(len(sizes)), key=lambda i: -sizes[i][1])
    at = [None] * len(sizes)
    x = y = row_d = 0.0
    for i in order:
        w, dp = sizes[i]
        if w > bed[0] or dp > bed[1]:
            raise ValueError("part %d (%.0f x %.0f) is bigger than the bed %.0f x %.0f"
                             % (i, w, dp, bed[0], bed[1]))
        if x and x + w > bed[0]:
            x, y, row_d = 0.0, y + row_d + gap, 0.0
        at[i] = (x + w / 2, y + dp / 2)
        x += w + gap
        row_d = max(row_d, dp)
    used_w = max(c[0] + sizes[i][0] / 2 for i, c in enumerate(at))
    used_d = y + row_d
    if used_d > bed[1]:
        raise ValueError("the parts need %.0f x %.0f, the bed is %.0f x %.0f: make two plates"
                         % (used_w, used_d, bed[0], bed[1]))
    return [(cx - used_w / 2, cy - used_d / 2) for cx, cy in at]


def export_plate(name: str, items, note: str = "", by: str = None, project=None,
                 material: str = None) -> pathlib.Path:
    """Queue SEVERAL parts as ONE plate: `items` is [(part name, obj, PrintOrientation,
    material)]. Each part is posed for print and laid out on the bed, and each is its own
    top-level object (its own product, named after it) so the slicer can print by object
    and give each its own filament. The prefix is the parts' one material, or `mixed`."""
    import cadquery as cq
    from .orientation import PrintOrientation
    from .step_export import print_pose
    mats = {m.strip().lower() for *_x, m in items}
    mat = material or (mats.pop() if len(mats) == 1 else MIXED)
    posed = []
    for n, o, po, _m in items:
        if not isinstance(po, PrintOrientation):
            raise TypeError("export_plate needs a PrintOrientation for %s, not %r" % (n, po))
        posed.append((n, print_pose(o, po)))
    bbs = [cq.Compound.makeCompound(w.vals()).BoundingBox() for _n, w in posed]
    at = layout([(b.xlen, b.ylen) for b in bbs])
    placed = [(n, w.translate((cx - (b.xmin + b.xmax) / 2, cy - (b.ymin + b.ymax) / 2, -b.zmin)))
              for (n, w), b, (cx, cy) in zip(posed, bbs, at)]
    fname = file_name(mat, name)
    path = register(fname, [n for n, *_x in items], note, by, "plate", project)
    _write_roots(placed, path)
    return path


def _write_roots(named, path):
    """One STEP with each (name, Workplane) a separate ROOT product named after it."""
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPCAFControl import STEPCAFControl_Writer
    from OCP.STEPControl import STEPControl_AsIs
    from OCP.TCollection import TCollection_ExtendedString
    from OCP.TDataStd import TDataStd_Name
    from OCP.TDocStd import TDocStd_Document
    from OCP.XCAFDoc import XCAFDoc_DocumentTool
    import cadquery as cq
    doc = TDocStd_Document(TCollection_ExtendedString("XmlOcaf"))
    tool = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())
    for n, wp in named:
        lab = tool.AddShape(cq.Compound.makeCompound(wp.vals()).wrapped, False)
        TDataStd_Name.Set_s(lab, TCollection_ExtendedString(n))
    w = STEPCAFControl_Writer()
    w.SetNameMode(True)
    w.Transfer(doc, STEPControl_AsIs)
    if w.Write(str(path)) != IFSelect_RetDone:
        raise OSError("could not write %s" % path)


# ── command line ──────────────────────────────────────────────────────────────────────────
def _self_test():
    import tempfile
    import cadquery as cq
    from .orientation import PrintOrientation as PO
    at = layout([(100, 50), (100, 80), (60, 60)])
    assert len(at) == 3
    try:
        layout([(300, 10)])
        raise AssertionError("an oversize part was laid out")
    except ValueError:
        pass
    assert file_name("PETG-GF", "collar_3") == "petg-gf-collar-3.step"
    with tempfile.TemporaryDirectory() as t:
        root = pathlib.Path(t) / "proj"
        root.mkdir()
        _git(["init", "-q"], root)
        a = export_part("cube_a", cq.Workplane().box(10, 10, 10), PO(None, "test"), "petg-gf",
                        note="self-test", by="test", project=root)
        p = export_plate("pair", [("c1", cq.Workplane().box(20, 20, 5), PO(None, "t"), "pctg"),
                                  ("c2", cq.Workplane().cylinder(8, 6), PO(None, "t"), "petg-gf")],
                         by="test", project=root)
        assert p.name == "mixed-pair.step" and p.exists() and a.exists()
        stray = step_dir(root) / "stray.step"
        stray.write_text("x")
        gone = sweep(root)
        assert gone == ["stray.step"], gone
        assert set(mine(root)) == {"petg-gf-cube-a.step", "mixed-pair.step"}
        text = p.read_text(errors="replace")
        assert "'c1'" in text and "'c2'" in text, "plate products not named after the parts"
        assert done("petg-gf-cube-a.step", root) and not a.exists()
        assert set(entries(root)) == {"mixed-pair.step"}
    print("print_queue self-test ok")


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(prog="cadkit.print_queue", description=__doc__.split("\n")[0])
    ap.add_argument("cmd", nargs="?", default="list", choices=["list", "done", "sweep"])
    ap.add_argument("files", nargs="*")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args(argv)
    if a.self_test:
        return _self_test()
    d = step_dir()
    if a.cmd == "list":
        q = entries()
        print(d)
        for f, e in sorted(q.items()):
            print("  %-40s %-6s by %-10s %s  %s" % (f, e.get("kind", ""), e.get("by", ""),
                                                    e.get("written", ""), e.get("note", "")))
        if not q:
            print("  (empty)")
    elif a.cmd == "done":
        for f in a.files:
            print(("removed " if done(f) else "not queued: ") + f)
    else:
        for f in sweep():
            print("removed " + f)


if __name__ == "__main__":
    sys.exit(main())
