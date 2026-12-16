#!/usr/bin/env python3
"""A mouse and keyboard for the hidden desktop (hidden_desktop.sh), whose windows nothing else can reach:

    hidden_input.py move X Y | click X Y | drag X Y X2 Y2 | key CODE [CODE ...]     (several may follow on)

X Y are the hidden screen's own points (its pixels over its scale). CODE is Linux's number of a key
(input-event-codes.h: 1 Esc, 33 f, 34 g); several are held together. It speaks KWin's fake_input itself, so
nothing has to be installed, and only ever to the hidden desktop's socket: never to the real one."""
import os, socket, struct, sys, time

SOCKET = os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/run/user/%d" % os.getuid()), "cadkit-test")
WANT = b"org_kde_kwin_fake_input"


class Input:
    def __init__(self):
        self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.s.connect(SOCKET)
        self.send(1, 1, struct.pack("<I", 2))                       # wl_display.get_registry -> 2
        self.send(1, 0, struct.pack("<I", 3))                       # wl_display.sync -> 3
        name = version = None
        for obj, op, body in self.events():
            if obj == 3:
                break
            if obj == 2 and op == 0:
                n, size = struct.unpack_from("<II", body)
                if body[8:8 + size - 1] == WANT:
                    name, version = n, struct.unpack_from("<I", body, 8 + (size + 3) // 4 * 4)[0]
        if name is None:
            sys.exit("the hidden desktop offers no fake input (started by an older hidden_desktop.sh? stop it and start it again)")
        self.send(2, 0, struct.pack("<I", name) + self.text(WANT) + struct.pack("<II", min(version, 4), 4))
        self.send(4, 0, self.text(b"cadkit") + self.text(b"tests"))  # authenticate
        self.sync()

    @staticmethod
    def text(b):
        b += b"\0"
        return struct.pack("<I", len(b)) + b.ljust((len(b) + 3) // 4 * 4, b"\0")

    def send(self, obj, op, body=b""):
        self.s.sendall(struct.pack("<II", obj, (8 + len(body)) << 16 | op) + body)

    def events(self):
        buf = b""
        while True:
            while len(buf) >= 8:
                obj, word = struct.unpack_from("<II", buf)
                if len(buf) < word >> 16:
                    break
                body, buf = buf[8:word >> 16], buf[word >> 16:]
                if obj == 1 and word & 0xffff == 0:
                    sys.exit("the hidden desktop refused: %r" % body)
                yield obj, word & 0xffff, body
            got = self.s.recv(65536)
            if not got:
                sys.exit("the hidden desktop hung up")
            buf += got

    def sync(self):
        self.n = getattr(self, "n", 4) + 1
        self.send(1, 0, struct.pack("<I", self.n))
        next(e for e in self.events() if e[0] == self.n)

    def move(self, x, y):
        self.send(4, 9, struct.pack("<ii", int(x * 256), int(y * 256)))
        self.sync()

    def button(self, down):
        self.send(4, 2, struct.pack("<II", 0x110, int(down)))
        self.sync()

    def click(self, x, y):
        self.move(x, y)
        time.sleep(0.1)
        self.button(True)
        time.sleep(0.05)
        self.button(False)

    def drag(self, x, y, x2, y2, steps=60):
        self.move(x, y)
        self.button(True)
        for i in range(1, steps + 1):
            self.move(x + (x2 - x) * i / steps, y + (y2 - y) * i / steps)
            time.sleep(1 / 60)
        self.button(False)

    def key(self, *codes):
        for down, cs in ((1, codes), (0, codes[::-1])):
            for c in cs:
                self.send(4, 10, struct.pack("<II", int(c), down))
                self.sync()
            time.sleep(0.05)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    i, do, args = Input(), None, []
    for a in sys.argv[1:] + ["end"]:
        if a.lstrip("-").replace(".", "", 1).isdigit():
            args.append(float(a))
            continue
        if do:
            getattr(i, do)(*args)
            time.sleep(0.3)
        do, args = a, []
        if a not in ("move", "click", "drag", "key", "end"):
            sys.exit(__doc__)
