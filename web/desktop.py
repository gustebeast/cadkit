"""The viewer as a desktop app, path traced on the graphics card.

    python3.12 -m cadkit.web.desktop                 # this project's last-built model
    python3.12 -m cadkit.web.desktop --dir <folder>  # another model folder
    python3.12 -m cadkit.web.desktop --build         # (re)build the program first

ONE WINDOW, A TAB A PROJECT. The app (`cadkit/desktop`, Rust on wgpu: the card's
ray-tracing hardware, through Vulkan, or DirectX 12 on Windows) shows THE SAME PAGE the browser does
(`viewer/index.html`: every control, the parts list, the measure tool, the rig), laid
see-through over a path tracer that draws the picture. While anything moves the picture
is a few samples a pixel, denoised; at rest it gathers to a finished picture in a
second or two, and then the card does nothing.

IT STANDS ON ITS OWN. The page is built into the program and the model is read from
the project's folder: no server, and no Python once it is installed. Start it from the
taskbar and it comes back with the tabs it had; its "+" lists every project it has
ever shown. This module is only how a project REACHES it:

  * running this makes sure the app is built, current and running, and puts this
    project's tab in front. It returns at once: the app is nobody's child.
  * a build tells it there is a new model (`notify`, called by cadkit.web.view.show):
    the project's tab reloads if it is the one shown, gets a dot if it is not. Nothing
    is opened and nothing comes forward. If the app is not running, nothing happens.
  * the app is where a model is looked at whenever it is installed: `python3.12 -m
    cadkit.web.view` opens the project's tab in it, starting it if it is not running.
    A build never starts it (CADKIT_VIEWER=desktop in the environment lets it).

There is ONE of it: it listens on 127.0.0.1:8136 (`CADKIT_DESKTOP_PORT` moves that) and
answers /ping, /open?dir=..&focus=0|1 and /quit; a second start hands over and ends.

The program is built on this machine with Rust's `cargo` (rustup.rs; `CADKIT_CARGO`
names one that is not on the PATH), OUTSIDE the project and any synced folder, in
`%LOCALAPPDATA%/cadkit-desktop`, on Linux `~/.local/share/cadkit-desktop`
(`CADKIT_DESKTOP_HOME` moves it):
    target/                 the build
    app/CadkitViewer.exe    THE PROGRAM, at a path that never changes (pin THIS one);
                            `app/cadkit-viewer` on Linux
    data/                   what it remembers: its tabs, its projects, the window's place
It is built again when its source (or the page) is newer, and installed over the old
one: a running app is asked to quit, replaced, and started again with its tabs.
A BUILD KEEPS IT CURRENT (`refresh`, from `notify`'s caller): when this project's copy
of the source differs from what the installed program was built from, and is not an
older copy (another project's cadkit not yet brought up to date), a detached
`--update` rebuilds and reinstalls it. A running app is quit and started again (it
comes back with its tabs); one that is not running is not started. Nobody is asked.
WINDOWS AND LINUX (what differs in the program is in desktop/src/platform). On Linux it
needs a Wayland desktop (the page is laid over the picture by the compositor; `usable`)
and WebKitGTK (webkit2gtk-4.1), and an install puts it in the applications menu, where
it can be pinned from. Anywhere else the model is shown in the browser.

NVIDIA's DLSS Ray Reconstruction is built in when NVIDIA's DLSS SDK is on this machine
(`dlss_sdk()`: `CADKIT_DLSS_SDK`, else `sdk/` beside the build, else the new_codes
tracer's), and its two libraries are put beside the program. It is used unless
DESK_DLSS=0, on an RTX card. NVIDIA's SDK licence applies to those files: they are
never put in a repository.
"""

from __future__ import annotations

import argparse
import ctypes
import errno
import glob
import json
import os
import pathlib
import shutil
import socket
import struct
import subprocess
import sys
import time
import urllib.parse

SRC = pathlib.Path(__file__).resolve().parents[1] / "desktop"
PAGE = pathlib.Path(__file__).resolve().parent / "viewer" / "index.html"
PORT = 8136
PROBE_PORT = 18136     # a `desk --probe` run's door (desktop/src/door.rs): tests never touch the user's app
WINDOWS = os.name == "nt"
LINUX = sys.platform.startswith("linux")
NAME = "CadkitViewer.exe" if WINDOWS else "cadkit-viewer"
APP_ID = "cadkit-viewer"        # Linux: the .desktop file's name, which the window says too (platform/linux)


def port():
    try:
        return int(os.environ.get("CADKIT_DESKTOP_PORT") or PORT)
    except ValueError:
        return PORT


# ── the app's door ────────────────────────────────────────────────────────────────
def _ask(path, timeout=5.0, connect=0.3):
    """A GET through the running app's door: its JSON answer, or None if no app
    answers. Never raises, and gives up on an app that is not there in `connect` s."""
    try:
        with socket.create_connection(("127.0.0.1", port()), timeout=connect) as s:
            s.settimeout(timeout)
            s.sendall(("GET %s HTTP/1.0\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n" % path).encode())
            data = b""
            while True:
                more = s.recv(65536)
                if not more:
                    break
                data += more
        head, _, body = data.partition(b"\r\n\r\n")
        return json.loads(body) if head.startswith(b"HTTP/1.0 200") else None
    except Exception:
        return None


def ping():
    """What the running app says of itself ({app, version, pid, exe, data}), or None."""
    got = _ask("/ping", timeout=1.0)
    return got if isinstance(got, dict) and got.get("app") == "cadkit-desktop" else None


def _open(folder, focus):
    """The tab of `folder` (None: whichever is shown), and with `focus` the window in front."""
    q = {"focus": int(bool(focus))}
    if folder is not None:
        q["dir"] = str(pathlib.Path(folder).resolve())
    token = os.environ.get("XDG_ACTIVATION_TOKEN")     # Linux: what started us was given leave to come in front
    if focus and token:
        q["token"] = token
    return _ask("/open?" + urllib.parse.urlencode(q))


def _may_come_forward(app):
    """This process may come in front: the running app is given that (Windows; see _open for Linux)."""
    if WINDOWS:
        ctypes.windll.user32.AllowSetForegroundWindow(int(app.get("pid", 0)))


def notify(model_dir):
    """A build has written a new model into `model_dir`: the app shows it, IF IT IS
    RUNNING (its tab reloads, or gets its dot; the window does not come forward). Costs
    a third of a second at most when there is no app, and never raises."""
    try:
        got = _ask("/open?" + urllib.parse.urlencode({"dir": str(pathlib.Path(model_dir).resolve()), "focus": 0}),
                   timeout=2.0)
        return bool(got and got.get("ok"))
    except Exception:
        return False


# ── where the program lives ───────────────────────────────────────────────────────
def usable():
    """The app can show itself on this system: Windows, or a Linux Wayland desktop."""
    return WINDOWS or (LINUX and bool(os.environ.get("WAYLAND_DISPLAY")))


def _data_home():
    """Linux: where a user's programs keep their files."""
    return pathlib.Path(os.environ.get("XDG_DATA_HOME") or pathlib.Path.home() / ".local" / "share")


def home():
    """The folder the program is built, installed and keeps its data in.
    CADKIT_DESKTOP_HOME says; else a running app's own (the folder above its app/);
    else ~/.local/share/cadkit-desktop on Linux, and on Windows
    %LOCALAPPDATA%/cadkit-desktop -- but a packaged Python is shown a private copy
    of AppData, and what it writes there REALLY lives under
    %LOCALAPPDATA%/Packages/<package>/LocalCache/Local: if the app is installed there
    and not in the plain place, that is where it is."""
    env = os.environ.get("CADKIT_DESKTOP_HOME")
    if env:
        return pathlib.Path(env)
    app = ping()
    if app and pathlib.Path(app.get("exe", "")).parent.name == "app":
        return pathlib.Path(app["exe"]).parent.parent
    base = os.environ.get("LOCALAPPDATA")
    if not WINDOWS or not base:
        return _data_home() / "cadkit-desktop"
    plain = pathlib.Path(base) / "cadkit-desktop"
    if not (plain / "app" / NAME).exists():
        for exe in glob.glob(os.path.join(glob.escape(base), "Packages", "*", "LocalCache", "Local",
                                          "cadkit-desktop", "app", NAME)):
            return pathlib.Path(exe).parent.parent
    return plain


def built():
    return home() / "target" / "release" / ("desk.exe" if os.name == "nt" else "desk")


def program():
    """THE program: the path a taskbar pin points at. It never changes."""
    return home() / "app" / NAME


def _sources():
    """Every file the program is made of. (The page is built INTO it: a newer page is a newer program.)"""
    return sorted([SRC / "Cargo.toml", SRC / "Cargo.lock", SRC / "build.rs", SRC / "icon.ico", PAGE,
                   *(f for f in (SRC / "src").rglob("*") if f.is_file())])


def _newest_source():
    return max(f.stat().st_mtime for f in _sources())


def stale():
    exe = built()
    return not exe.exists() or exe.stat().st_mtime < _newest_source()


# ── kept current by the builds ────────────────────────────────────────────────────
def _source_hash():
    import hashlib
    h = hashlib.sha256()
    for f in _sources():
        h.update(os.path.relpath(f, SRC).replace(os.sep, "/").encode() + b"\0" + f.read_bytes().replace(b"\r\n", b"\n") + b"\0")
    return h.hexdigest()


def _source_time():
    """When this copy of the source was last committed (git: a project's vendored copy
    carries the time it was brought up to date, so an older copy reads older whatever
    its files' dates), else its newest file's date."""
    try:
        r = subprocess.run(["git", "log", "-1", "--format=%ct", "--", *map(str, _sources())], cwd=str(SRC),
                           capture_output=True, text=True, timeout=10)
        dirty = subprocess.run(["git", "status", "--porcelain", "--", *map(str, _sources())], cwd=str(SRC),
                               capture_output=True, text=True, timeout=10)
        if r.returncode == 0 and r.stdout.strip() and dirty.returncode == 0 and not dirty.stdout.strip():
            return int(r.stdout.strip())
    except Exception:
        pass
    return int(_newest_source())


def _stamp_path():
    return program().parent / "source.json"


def _stamp():
    try:
        return json.loads(_stamp_path().read_text())
    except Exception:
        return {}


def wants_update():
    """The installed program was built from other source than this copy's. False when
    it is not installed (nothing to keep current) or cargo is missing."""
    if not (WINDOWS or LINUX) or not program().exists() or find_cargo()[0] is None:
        return False
    return _stamp().get("hash") != _source_hash()


def refresh():
    """Called by a build: if the program wants updating, a detached `--update` does it
    (a cargo build takes minutes; the build that asked does not wait). Never raises."""
    try:
        if not wants_update():
            return False
        home().mkdir(parents=True, exist_ok=True)
        _detached([sys.executable, "-m", "cadkit.web.desktop", "--update"], SRC.parents[1], home() / "update.log")
        return True
    except Exception:
        return False


def update():
    """Build and install this copy of the source if the program wants it, WITHOUT
    starting an app that was not running: a running one is quit, replaced and started
    again (it comes back with its tabs). An older copy than the installed one's is let
    be. One update at a time (a lock beside the program)."""
    if not wants_update():
        return
    when, stamp = _source_time(), _stamp()
    if when < stamp.get("time", 0):
        print("cadkit desktop: this copy of the source is older than the installed one's; let be")
        return
    lock = home() / "update.lock"
    try:
        if lock.exists() and time.time() - lock.stat().st_mtime > 3600:
            lock.unlink()                             # (one left by an update that died)
        fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        print("cadkit desktop: another update is running")
        return
    try:
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
        print("cadkit desktop: %s: updating from %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), SRC))
        sys.stdout.flush()
        build()
        _, was_running = install()
        _stamp_path().write_text(json.dumps({"hash": _source_hash(), "time": when, "src": str(SRC)}))
        if was_running and not start_surely():
            raise SystemExit("cadkit desktop: %s was started again and never answered" % program())
        if was_running:                               # (answering once is not staying up: see start)
            time.sleep(5.0)
            app = ping()
            if app is None or not _alive(app.get("pid")):
                raise SystemExit("cadkit desktop: %s was started again but is NOT running 5 s later: "
                                 "start it by hand" % _real(program()))
            print("cadkit desktop: up to date, and started again (pid %s, still up 5 s later)" % app.get("pid"))
        else:
            print("cadkit desktop: up to date")
    finally:
        lock.unlink(missing_ok=True)


def find_cargo():
    """(cargo, extra environment), or (None, {})."""
    env = os.environ.get("CADKIT_CARGO")
    if env and os.path.isfile(env):
        return env, {}
    found = shutil.which("cargo")
    if found:
        return found, {}
    # a toolchain kept to itself beside the build (rustup with --no-modify-path)
    roots = [home(), home().parent / "cadkit-rt"]
    if os.environ.get("LOCALAPPDATA"):
        roots.append(pathlib.Path(os.environ["LOCALAPPDATA"]) / "cadkit-rt")
    for root in roots:
        exe = root / "cargo" / "bin" / ("cargo.exe" if os.name == "nt" else "cargo")
        if exe.exists():
            return str(exe), {"CARGO_HOME": str(root / "cargo"), "RUSTUP_HOME": str(root / "rustup"),
                              "PATH": str(exe.parent) + os.pathsep + os.environ.get("PATH", "")}
    return None, {}


# what DLSS Ray Reconstruction needs beside the program (both: without the second NGX says "not supported")
DLSS_LIBS = (("nvngx_dlssd.dll", "nvngx_dlss.dll") if WINDOWS
             else ("libnvidia-ngx-dlssd.so.*", "libnvidia-ngx-dlss.so.*"))      # (the version is in the name)


def _dlss_libs(folder):
    """DLSS's own files in `folder`, or [] if one of them is missing."""
    found = [sorted(pathlib.Path(folder).glob(d)) for d in DLSS_LIBS]
    return [f[-1] for f in found] if all(found) else []


def dlss_sdk():
    """(the folder of DLSS's libraries, extra environment for cargo) when NVIDIA's DLSS SDK is on this
    machine, else None. A folder holding DLSS/ (NVIDIA's SDK, github.com/NVIDIA/DLSS at the version
    dlss_wgpu names: its include/ and lib/<this system>/ are enough) and Vulkan-Headers/ (Khronos', named as
    VULKAN_SDK); on Windows clang/ too (any folder below it with libclang.dll, e.g. the PyPI wheel's), on
    Linux the system's libclang."""
    roots = [os.environ.get("CADKIT_DLSS_SDK"), str(home() / "sdk")]
    if os.environ.get("LOCALAPPDATA"):
        roots.append(str(pathlib.Path(os.environ["LOCALAPPDATA"]) / "new_codes-tracer" / "sdk"))
    for root in filter(None, roots):
        root = pathlib.Path(root)
        libs = root / "DLSS" / "lib" / ("Windows_x86_64" if WINDOWS else "Linux_x86_64") / "rel"
        if not _dlss_libs(libs):
            continue
        headers = root / "Vulkan-Headers"
        if not WINDOWS and not (headers / "include").is_dir():
            headers = pathlib.Path("/usr")                      # (the distribution's vulkan-headers)
        if not (headers / "include" / "vulkan" / "vulkan.h").is_file():
            continue
        env = {"DLSS_SDK": str(root / "DLSS"), "VULKAN_SDK": str(headers)}
        if WINDOWS:
            clang = next((f.parent for f in (root / "clang").rglob("libclang.dll")), None) if (root / "clang").is_dir() else None
            if clang is None:
                continue
            env["LIBCLANG_PATH"] = str(clang)
        elif not any(glob.glob(d + "/libclang*.so*") for d in ("/usr/lib", "/usr/lib64", "/usr/lib/*-linux-gnu", "/usr/lib/llvm*/lib")):
            print("cadkit desktop: NVIDIA's DLSS SDK is here, but not libclang (Arch: clang): built without DLSS")
            continue
        return libs, env
    return None


def _put_dlss(src_dir, dst_dir):
    for a in _dlss_libs(src_dir):
        b = dst_dir / a.name
        if not (b.is_file() and b.stat().st_size == a.stat().st_size):
            shutil.copy2(a, b)


def build():
    cargo, extra = find_cargo()
    if cargo is None:
        raise SystemExit("cadkit desktop: Rust's cargo was not found. Install Rust (https://rustup.rs), "
                         "or set CADKIT_CARGO to a cargo executable, and run this again.")
    if LINUX and shutil.which("pkg-config") and subprocess.run(["pkg-config", "--exists", "webkit2gtk-4.1"]).returncode:
        raise SystemExit("cadkit desktop: WebKitGTK was not found: install your distribution's webkit2gtk-4.1 "
                         "(Arch: webkit2gtk-4.1, Fedora: webkit2gtk4.1-devel, Debian/Ubuntu: libwebkit2gtk-4.1-dev), "
                         "and run this again.")
    home().mkdir(parents=True, exist_ok=True)
    print("cadkit desktop: building (the first build takes a few minutes)")
    sys.stdout.flush()
    dlss = dlss_sdk()
    if dlss:
        print("cadkit desktop: with DLSS Ray Reconstruction (NVIDIA's SDK found; DESK_DLSS=0 turns it off)")
    r = subprocess.run([cargo, "build", "--release", "--manifest-path", str(SRC / "Cargo.toml"),
                        "--target-dir", str(home() / "target")] + (["--features", "dlss"] if dlss else []),
                       env={**os.environ, **extra, **(dlss[1] if dlss else {})},
                       creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
    if r.returncode != 0:
        raise SystemExit("cadkit desktop: the build failed")
    if dlss:
        _put_dlss(dlss[0], built().parent)


def quit_app(wait=10.0):
    """Ask the running app to end (it saves its tabs and its place), and wait for it."""
    if ping() is None:
        return True
    _ask("/quit")
    end = time.time() + wait
    while time.time() < end:
        if ping() is None:
            return True
        time.sleep(0.1)
    return False


def install():
    """The built program put at its lasting path, app/CadkitViewer.exe, if what is
    there is not it. A running app is in the way of that (a running file cannot be
    replaced): it is asked to quit first. Returns (installed anew, an app was quit)."""
    src, dst = built(), program()
    dst.parent.mkdir(parents=True, exist_ok=True)
    _put_dlss(src.parent, dst.parent)
    _menu_entry()
    if dst.exists() and (dst.stat().st_size, int(dst.stat().st_mtime)) == (src.stat().st_size, int(src.stat().st_mtime)):
        return False, False
    was = ping() is not None
    if was:
        print("cadkit desktop: the program has changed -- the app comes back on the new one, with its tabs")
        if not quit_app():
            raise SystemExit("cadkit desktop: the running app did not end; close it and run this again")
    dst.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(50):                               # (the file is let go a moment after the app ends)
        try:
            shutil.copy2(src, dst)
            break
        except OSError as e:
            if not isinstance(e, PermissionError) and e.errno != errno.ETXTBSY:     # (in use: Windows', Linux's word)
                raise
            time.sleep(0.1)
    else:
        raise SystemExit("cadkit desktop: %s is in use and could not be replaced" % dst)
    print("cadkit desktop: installed %s" % dst)
    return True, was


def _menu_entry():
    """Linux: the program in the applications menu, with its icon (the largest picture of icon.ico). The
    window says it is this entry's (its Wayland app id), so the taskbar shows both, and pins it."""
    if not LINUX:
        return
    ico = (SRC / "icon.ico").read_bytes()
    entries = [struct.unpack_from("<BBBBHHII", ico, 6 + 16 * i) for i in range(struct.unpack_from("<H", ico, 4)[0])]
    size, at = max(((e[0] or 256, e[6], e[7]) for e in entries if ico[e[7]:e[7] + 4] == b"\x89PNG"))[1:]
    icon = _data_home() / "icons" / "hicolor" / "256x256" / "apps" / (APP_ID + ".png")
    entry = _data_home() / "applications" / (APP_ID + ".desktop")
    text = ("[Desktop Entry]\nType=Application\nName=CADkit Viewer\nComment=3D models, path traced\n"
            'Exec="%s"\nIcon=%s\nCategories=Graphics;3DGraphics;Viewer;\nStartupNotify=true\n'
            "StartupWMClass=%s\n" % (program(), APP_ID, APP_ID))
    for f, data in ((icon, ico[at:at + size]), (entry, text.encode())):
        if not f.is_file() or f.read_bytes() != data:
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(data)


def _detached(argv, cwd, log=None):
    """Run `argv` as nobody's child: what started it is free to end. Returns its pid (None: not known).
    ON LINUX THE USER'S SYSTEMD RUNS IT: a child, even in a session of its own, stays in the control group of
    the shell or memory-capped job that started it, and goes when that group is ended. Without systemd, a
    session of its own is what there is."""
    argv = [str(a) for a in argv]
    if WINDOWS:
        # CREATE_NO_WINDOW, NOT DETACHED_PROCESS: Windows ignores NO_WINDOW beside DETACHED, and a
        # detached process has no console, so every console child it runs (cargo, rustc, build
        # scripts) opened a VISIBLE console of its own. A hidden console is inherited instead.
        how = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
    else:
        how = {"start_new_session": True}
        if shutil.which("systemd-run"):
            unit = "cadkit-viewer-%d-%d.service" % (os.getpid(), time.time_ns() % 10**9)
            keep = [k for k in os.environ if k in ("PATH", "DISPLAY", "WAYLAND_DISPLAY", "XDG_ACTIVATION_TOKEN",
                                                   "XDG_DATA_HOME", "XDG_CACHE_HOME", "PYTHONPATH", "LANG")
                    or k.startswith(("CADKIT_", "DESK_", "WEBKIT_", "CARGO_", "RUSTUP_"))]
            cmd = ["systemd-run", "--user", "--collect", "--quiet", "--unit", unit, "--working-directory", str(cwd),
                   *("--setenv=" + k for k in keep)]
            if log:
                cmd += ["-p", "StandardOutput=append:%s" % log, "-p", "StandardError=append:%s" % log]
            if subprocess.run(cmd + ["--", *argv], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL).returncode == 0:
                r = subprocess.run(["systemctl", "--user", "show", "-p", "MainPID", "--value", unit],
                                   capture_output=True, text=True)
                return int(r.stdout.strip() or 0) or None
    out = open(log, "ab") if log else subprocess.DEVNULL
    return subprocess.Popen(argv, cwd=str(cwd), stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                            close_fds=True, **how).pid


def _in_job():
    """This process runs inside a Windows job. A tool's shell is one, and when it ends it ends every
    process in it, a DETACHED child too; breaking away from it is refused (2026-11-22)."""
    if os.name != "nt":
        return False
    try:
        k = ctypes.windll.kernel32
        k.GetCurrentProcess.restype = ctypes.c_void_p
        r = ctypes.c_int(0)
        return bool(k.IsProcessInJob(ctypes.c_void_p(k.GetCurrentProcess()), None, ctypes.byref(r))) and bool(r.value)
    except Exception:
        return False


def _real(path):
    """`path` as a process OUTSIDE this one's sandbox sees it. The desktop app's tools are shown a
    private copy of AppData (even a Python that is not packaged): what they wrote under
    %LOCALAPPDATA% really lives under %LOCALAPPDATA%/Packages/<package>/LocalCache/Local, and from
    outside the plain path is not there at all. The copy that is the same file (size and time) is
    that one; else `path` itself."""
    path = pathlib.Path(path)
    base = os.environ.get("LOCALAPPDATA")
    try:
        rel = path.relative_to(base) if base else None
    except ValueError:
        rel = None
    if rel is None or rel.parts[:1] == ("Packages",) or not path.exists():
        return path
    want = (path.stat().st_size, int(path.stat().st_mtime))
    for c in glob.glob(os.path.join(glob.escape(base), "Packages", "*", "LocalCache", "Local", str(rel))):
        c = pathlib.Path(c)
        if c.is_file() == path.is_file() and (not path.is_file() or (c.stat().st_size, int(c.stat().st_mtime)) == want):
            return c
    return path


def _launch_by_shell(target):
    """Open `target` (a program, or a file its program opens) as the user's own shell does: explorer
    starts it as ITS child, outside any job of ours, with no console. No arguments go through it."""
    subprocess.run(["explorer.exe", str(_real(target))], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, timeout=60, creationflags=subprocess.CREATE_NO_WINDOW)


def _alive(pid):
    """The process `pid` is running."""
    if not pid:
        return False
    if not WINDOWS:
        try:
            os.kill(int(pid), 0)
            return True
        except PermissionError:
            return True
        except OSError:
            return False
    k = ctypes.windll.kernel32
    k.OpenProcess.restype = ctypes.c_void_p
    h = k.OpenProcess(0x1000, False, int(pid))         # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    code = ctypes.c_ulong(0)
    ok = k.GetExitCodeProcess(ctypes.c_void_p(h), ctypes.byref(code))
    k.CloseHandle(ctypes.c_void_p(h))
    return bool(ok) and code.value == 259               # STILL_ACTIVE


def start(*args):
    """Start the app (it is nobody's child: what started it is free to end). From inside a job --
    a tool's shell -- a DETACHED child still died with the shell (`--update` printed "started
    again" and no app was left, 2026-11-22), so there the user's shell starts it (`_launch_by_shell`)
    by the program's real path (`_real`: the app finds its data from where it is). Explorer passes
    no arguments: an --open is handed to the app once it answers (`start_surely`)."""
    if not WINDOWS:
        _detached([program(), *args], program().parent)
        return
    if _in_job():
        _launch_by_shell(program())
        return
    flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    subprocess.Popen([str(program()), *args], cwd=str(program().parent), stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags, close_fds=True)


def check_launch(secs=4.0):
    """Self-check of `start`'s way out of a job, with nothing on the screen: a script that only
    waits 60 s, opened as start() opens the app (its program, wscript, has no window); True when it
    is alive `secs` later. Its pid is printed: a caller in a tool's shell looks again after that
    shell has ended -- the real test, that it outlives the job."""
    if not WINDOWS:
        pid = _detached(["sleep", "60"], pathlib.Path.home())
        time.sleep(secs)
        ok = _alive(pid)
        print("cadkit desktop: launch check: pid %s; alive after %.0f s: %s" % (pid, secs, ok))
        return ok
    import tempfile
    vbs = pathlib.Path(tempfile.gettempdir()) / ("cadkit_launch_check_%d.vbs" % os.getpid())
    vbs.write_text("WScript.Sleep 60000\n"                    # (when done it tidies itself away)
                   "CreateObject(\"Scripting.FileSystemObject\").DeleteFile WScript.ScriptFullName\n", encoding="ascii")
    if _in_job():
        _launch_by_shell(vbs)
        how = "the shell (explorer)"
    else:
        subprocess.Popen(["wscript.exe", str(vbs)], creationflags=subprocess.DETACHED_PROCESS)
        how = "a child"
    pid = None
    end = time.time() + 10
    while pid is None and time.time() < end:
        time.sleep(0.5)
        out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                              "(Get-CimInstance Win32_Process -Filter \"Name='wscript.exe'\" | Where-Object "
                              "{ $_.CommandLine -like '*%s*' } | Select-Object -First 1).ProcessId" % vbs.name],
                             capture_output=True, text=True, timeout=60, creationflags=subprocess.CREATE_NO_WINDOW).stdout.strip()
        pid = int(out) if out.isdigit() else None
    if pid is None:
        print("cadkit desktop: launch check: the test script never started (by %s)" % how)
        return False
    time.sleep(secs)
    ok = _alive(pid)
    print("cadkit desktop: launch check: in a job: %s; started by %s, pid %d; alive after %.0f s: %s"
          % (_in_job(), how, pid, secs, ok))
    return ok


def start_surely(*args, tries=3, wait=12.0):
    """Start the app and SEE IT ANSWER. One started the moment another has ended can
    come to nothing without a word (seen 2026-10-12, straight after an install: the one
    before it had only just let go), so a start nobody answers for is made again.
    True: the app is up."""
    for _ in range(tries):
        start(*args)
        end = time.time() + wait
        while time.time() < end:
            if ping() is not None:
                if "--open" in args and os.name == "nt" and _in_job():   # (the shell passed no arguments)
                    _open(pathlib.Path(args[args.index("--open") + 1]), True)
                return True
            time.sleep(0.25)
    return False


def open_project(model_dir, focus=True, launch=True):
    """`model_dir`'s tab in the app: opened in the running one (and, with `focus`, shown
    and brought in front), else in one started for it, if the program is installed and
    `launch` says so. True: the app has it. Never raises."""
    try:
        app = ping()
        if app is not None:
            if focus:
                _may_come_forward(app)
            got = _open(model_dir, focus)
            return bool(got and got.get("ok"))
        if launch and usable() and program().exists():
            start("--open", str(pathlib.Path(model_dir).resolve()))
            return True
    except Exception:
        pass
    return False


def main(argv=None):
    ap = argparse.ArgumentParser(description="the cadkit viewer as a desktop app")
    ap.add_argument("--dir", default=None, help="the model folder (default: ./.webview)")
    ap.add_argument("--build", action="store_true", help="build the program even if it is current")
    ap.add_argument("--update", action="store_true",
                    help="only bring the program up to date (a running app comes back on it; none is started)")
    ap.add_argument("--check-launch", action="store_true",
                    help="self-check: open a windowless 60 s script the way the app is started; see it stay up")
    a = ap.parse_args(argv)
    if not (WINDOWS or LINUX):
        raise SystemExit("cadkit desktop: Windows and Linux only; here `python3.12 -m cadkit.web.view` shows the "
                         "model in the browser")
    if a.check_launch:
        raise SystemExit(0 if check_launch() else "cadkit desktop: the launch check FAILED")
    if a.update:
        return update()
    if a.build or stale():
        build()
    anew, was_running = install()
    try:                                              # (what it was built from: a build's refresh lets it be)
        _stamp_path().write_text(json.dumps({"hash": _source_hash(), "time": _source_time(), "src": str(SRC)}))
    except Exception:
        pass
    folder = pathlib.Path(a.dir) if a.dir else pathlib.Path(os.getcwd()) / ".webview"
    has_model = (folder / "assembly.glb").exists()
    if not has_model:
        print("cadkit desktop: no model in %s (build the project, and it shows itself)" % folder)
    app = ping()
    if app is None and not usable():
        raise SystemExit("cadkit desktop: the app needs a Wayland desktop (WAYLAND_DISPLAY is not set); "
                         "`python3.12 -m cadkit.web.view` shows the model in the browser")
    if app is None:
        if not start_surely(*(["--open", str(folder.resolve())] if has_model else [])):
            raise SystemExit("cadkit desktop: %s was started and never answered" % program())
        print("cadkit desktop: started %s" % program())
    else:
        _may_come_forward(app)
        got = _open(folder if has_model else None, True)
        if has_model and not (got and got.get("ok")):
            raise SystemExit("cadkit desktop: the app did not open %s: %s" % (folder, got and got.get("error")))
        print("cadkit desktop: %s" % ("its tab is in front" if has_model else "the app is in front"))


if __name__ == "__main__":
    main(sys.argv[1:])
