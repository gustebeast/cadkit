#!/bin/sh
# Make this machine ready for cadkit projects on Linux: a Python 3.12 of its own with CadQuery and
# the rest, and a `python3.12` command that runs it. No root; run again to bring it up to date.
#
#     sh cadkit/tools/setup_linux.sh
#
# The system's Python is usually newer than CadQuery allows, so `uv` brings a 3.12 and keeps it
# under ~/.local/share. What needs root is only said at the end, never installed from here.
set -eu
at="${XDG_DATA_HOME:-$HOME/.local/share}/cadkit"
mkdir -p "$at" "$HOME/.local/bin"
uv=$(command -v uv || true)
if [ -z "$uv" ]; then
    [ -x "$at/uv/bin/uv" ] || { python3 -m venv "$at/uv" && "$at/uv/bin/pip" install -q uv; }
    uv="$at/uv/bin/uv"
fi
[ -x "$at/py312/bin/python" ] || "$uv" venv -q --python 3.12 --seed "$at/py312"
# CadQuery 2.6 on OCP 7.8: what every project's geometry was made with (2.8 is on OCP 7.9)
"$uv" pip install -q --python "$at/py312/bin/python" \
    "cadquery>=2.6,<2.7" "cadquery-ocp==7.8.*" "skidl==2.3.0" \
    numpy scipy numba trimesh pillow matplotlib fonttools pypdf contourpy gerbonara \
    pyserial python-can pytest scikit-fem gmsh pyamg
bin="$HOME/.local/bin/python3.12"
if [ -e "$bin" ] && ! grep -q cadkit/py312 "$bin" 2>/dev/null; then
    echo "!! $bin is already something else: left alone. The project's Python is $at/py312/bin/python"
else
    printf '#!/bin/sh\n# cadkit: the Python its projects run under (cadkit/tools/setup_linux.sh)\nexec "%s" "$@"\n' \
        "$at/py312/bin/python" > "$bin"
    chmod +x "$bin"
fi
"$at/py312/bin/python" -c "import cadquery, scipy, numba; print('python3.12: cadquery', cadquery.__version__)"
case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) echo "!! add $HOME/.local/bin to your PATH";; esac

if [ -f /etc/arch-release ]; then
    want=""
    for p in kicad kicad-library python-numpy python-pillow webkit2gtk-4.1 rust; do
        # (satisfied by whatever provides it: rustup is a rust)
        pacman -T "$p" >/dev/null 2>&1 || want="$want $p"
    done
    [ -z "$want" ] || printf 'Still to install (boards need KiCad, the desktop viewer the rest):\n  sudo pacman -S --needed%s\n' "$want"
else
    echo "Also needed, from your distribution: KiCad 10 with its footprints (boards), and WebKitGTK 4.1 with Rust (the desktop viewer)."
fi
