#!/bin/sh
# Linux: a desktop of its own, on no screen, for testing the viewer without a window on the user's:
#
#     desktop/hidden_desktop.sh            start it (or say that it is there)
#     desktop/hidden_desktop.sh shot F     photograph it into F.png
#     desktop/hidden_desktop.sh stop
#     desktop/hidden_input.py ...          its mouse and keyboard
#     WAYLAND_DISPLAY=cadkit-test desk --probe ...     a program on it
#
# KWin draws it on the real card, with no output. Its settings are its own (XDG_CONFIG_HOME): a KWin started
# on the user's adds a screen to the user's. SCALE (default 1.45: not a whole number, on purpose).
set -e
D="${XDG_CACHE_HOME:-$HOME/.cache}/cadkit/hidden-desktop"
SOCK=cadkit-test
mkdir -p "$D/config"
case "${1:-start}" in
start)
    if [ -f "$D/pid" ] && kill -0 "$(cat "$D/pid")" 2>/dev/null; then echo "there already: WAYLAND_DISPLAY=$SOCK"; exit 0; fi
    rm -f "$XDG_RUNTIME_DIR/$SOCK" "$XDG_RUNTIME_DIR/$SOCK.lock"
    run() {
        env -u WAYLAND_DISPLAY -u DISPLAY XDG_CONFIG_HOME="$D/config" setsid dbus-run-session -- sh -c \
            'echo "$DBUS_SESSION_BUS_ADDRESS" > "$1/bus"; echo $$ > "$1/pid"; exec env KWIN_SCREENSHOT_NO_PERMISSION_CHECKS=1 KWIN_WAYLAND_NO_PERMISSION_CHECKS=1 kwin_wayland --virtual --width 3840 --height 2160 --no-lockscreen --no-global-shortcuts --socket "$2"' \
            sh "$D" "$SOCK" > "$D/log" 2>&1 &
        for _ in 1 2 3 4 5 6 7 8 9 10; do sleep 0.5; [ -S "$XDG_RUNTIME_DIR/$SOCK" ] && return 0; done
        echo "it did not start: $D/log" >&2; exit 1
    }
    run
    # (the scale is a setting of the screen KWin has by now made: it is started again with it)
    J="$D/config/kwinoutputconfig.json"
    for _ in 1 2 3 4 5 6; do [ -f "$J" ] && break; sleep 0.5; done
    if [ -f "$J" ] && ! grep -q "\"scale\": ${SCALE:-1.45}" "$J"; then
        kill "$(cat "$D/pid")"; sleep 1
        sed -i "s/\"scale\": [0-9.]*/\"scale\": ${SCALE:-1.45}/" "$J"
        run
    fi
    echo "WAYLAND_DISPLAY=$SOCK" ;;
shot)
    env DBUS_SESSION_BUS_ADDRESS="$(cat "$D/bus")" WAYLAND_DISPLAY=$SOCK XDG_CONFIG_HOME="$D/config" \
        QT_QPA_PLATFORM=wayland timeout 20 spectacle -b -n -f -o "$2.png" ;;
stop)
    kill "$(cat "$D/pid")" 2>/dev/null || true; rm -f "$D/pid" ;;
esac
