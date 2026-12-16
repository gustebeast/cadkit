"""Where this machine keeps KiCad, and the two Pythons the board tools run under.

THE ONE PLACE THAT KNOWS (2026-12-15, the move to Linux): some fifteen scripts each had a
Windows path of their own typed in. Import it by bare name from this folder, or
`from cadkit.pcbflow import kicad_env`.

    kicad_python()   the Python that can `import pcbnew` (runs layout, finish, quality, fab)
    kicad_cli()      kicad-cli
    kicad_share(..)  a folder of KiCad's own data: kicad_share("footprints")
    cad_python()     [the project's Python 3.12: CadQuery, scipy, numba], a command's start
    font_file(name)  an installed font, as a file
    state_dir(..)    this machine's folder for what cadkit remembers or caches

Each takes an environment variable first (KICAD_PYTHON, KICAD_CLI, KICAD10_FOOTPRINT_DIR and
its like, CAD_PYTHON), then looks where the system puts it. On Windows and macOS KiCad brings a
Python of its own; on Linux its `pcbnew` belongs to the system's Python. Nothing here raises:
where KiCad is missing the usual path comes back, and running it says what is missing.

TO RUN A BOARD SCRIPT FROM A SHELL, the same on every system:
    python3.12 cadkit/kicad.py <script.py> [arguments]
"""
import glob
import os
import shutil
import subprocess
import sys

WINDOWS = os.name == "nt"
_EXE = ".exe" if WINDOWS else ""
MAC_APP = "/Applications/KiCad/KiCad.app/Contents"


def _version(p):
    return [int(x) if x.isdigit() else -1 for x in os.path.basename(p).split(".")]


def _windows_bin(root=None):
    """The newest <ProgramFiles>/KiCad/<version>/bin (numeric order), else the 10.0 one."""
    top = os.path.join(root or os.environ.get("ProgramFiles", r"C:\Program Files"), "KiCad")
    have = [d for d in glob.glob(os.path.join(top, "*"))
            if os.path.isfile(os.path.join(d, "bin", "python.exe"))]
    return os.path.join(max(have, key=_version) if have else os.path.join(top, "10.0"), "bin")


def _here_is_kicad():
    import importlib.util
    return "pcbnew" in sys.modules or importlib.util.find_spec("pcbnew") is not None


def kicad_python(windows_root=None):
    env = os.environ.get("KICAD_PYTHON")
    if env:
        return env
    if WINDOWS or windows_root:
        return os.path.join(_windows_bin(windows_root), "python.exe")
    if _here_is_kicad():
        return sys.executable
    if sys.platform == "darwin":
        return MAC_APP + "/Frameworks/Python.framework/Versions/Current/bin/python3"
    # the system's own Python, not whatever environment comes first on the PATH
    return next((p for p in ("/usr/bin/python3", "/usr/local/bin/python3") if os.path.isfile(p)), "python3")


def kicad_cli():
    env = os.environ.get("KICAD_CLI")
    if env:
        return env
    beside = os.path.join(os.path.dirname(os.path.abspath(sys.executable)), "kicad-cli" + _EXE)
    if os.path.isfile(beside):
        return beside
    if WINDOWS:
        return os.path.join(_windows_bin(), "kicad-cli.exe")
    if sys.platform == "darwin":
        return MAC_APP + "/MacOS/kicad-cli"
    return shutil.which("kicad-cli") or "/usr/bin/kicad-cli"


def kicad_share(*sub):
    """KiCad's data folder, or one in it: "footprints", "symbols", "3dmodels"."""
    names = {"footprints": "FOOTPRINT", "symbols": "SYMBOL", "3dmodels": "3DMODEL"}
    env = os.environ.get("KICAD10_%s_DIR" % names[sub[0]]) if sub and sub[0] in names else None
    if env:
        return os.path.join(env, *sub[1:])
    if WINDOWS:
        top = os.path.join(os.path.dirname(_windows_bin()), "share", "kicad")
    elif sys.platform == "darwin":
        top = MAC_APP + "/SharedSupport"
    else:
        top = next((p for p in ("/usr/share/kicad", "/usr/local/share/kicad") if os.path.isdir(p)),
                   "/usr/share/kicad")
    return os.path.join(top, *sub)


def cad_python(_found=[]):
    """The project's Python 3.12 as the start of a command, [path]: $CAD_PYTHON (or the older
    $CADKIT_SCIPY_PY, $PCBFLOW_PYTHON), this one if it is a 3.12 that is not KiCad's, else the
    installed one. ⚠ THE INTERPRETER ITSELF, NOT WINDOWS' `py` LAUNCHER: the launcher runs it as
    ITS child, so the CPU read off the process we started was the launcher's, ~0 s."""
    for k in ("CAD_PYTHON", "CADKIT_SCIPY_PY", "PCBFLOW_PYTHON"):
        if os.environ.get(k):
            # (a path, spaces and all; or, as PCBFLOW_PYTHON allowed, a command)
            v = os.environ[k]
            return [v] if os.path.isfile(v) else v.split()
    if not _found:
        got = None
        if sys.version_info[:2] == (3, 12) and not _here_is_kicad():
            got = sys.executable
        elif WINDOWS and shutil.which("py"):
            r = subprocess.run([shutil.which("py"), "-3.12", "-c", "import sys; print(sys.executable)"],
                               capture_output=True, text=True)
            got = r.stdout.strip() if r.returncode == 0 else None
        _found.append(got or shutil.which("python3.12") or shutil.which("python3") or "python")
    return list(_found)


def state_dir(*sub):
    """%LOCALAPPDATA%/<sub> on Windows, $XDG_CACHE_HOME (~/.cache)/<sub> elsewhere. Not made."""
    base = (os.environ.get("LOCALAPPDATA") if WINDOWS else os.environ.get("XDG_CACHE_HOME")) \
        or os.path.join(os.path.expanduser("~"), ".cache")
    return os.path.join(base, *sub)


def font_file(name, *first):
    """The file `name` of a font: in one of the folders `first`, else where this system keeps
    installed fonts (the user's own, then everyone's), else None."""
    home = os.path.expanduser("~")
    if WINDOWS:
        dirs = [os.path.join(os.environ.get("LOCALAPPDATA", home), "Microsoft", "Windows", "Fonts"),
                os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")]
    elif sys.platform == "darwin":
        dirs = [home + "/Library/Fonts", "/Library/Fonts"]
    else:
        dirs = [os.path.join(os.environ.get("XDG_DATA_HOME") or home + "/.local/share", "fonts"),
                home + "/.fonts", "/usr/local/share/fonts", "/usr/share/fonts"]
    for d in list(first) + dirs:
        for at, _, files in os.walk(d):
            if name in files:
                return os.path.join(at, name)
    return None
