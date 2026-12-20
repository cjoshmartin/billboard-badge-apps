#!/usr/bin/env python3
"""Drive the one Billboard Badge over USB, safely shared between agents.

Copied from cjoshmartin/2026-Billboard_Badge (the calendar fork's tools/badge.py).
The lock lives in ~/.cache/badge-cal on purpose: both projects share the Mac's
one USB port, so they share one lock. tools/install.py adds the badge-id check.

Every command except `lock`, `status` and `wait-port` needs the caller's own
lock (plan section 9.4). Say who you are with `--who <phase>` on each command
or `BADGE_WHO=<phase>` in the environment.

    tools/badge.py lock --who r1 --minutes 20
    tools/badge.py --who r1 run firmware/badge/tests/board/hello.py
    tools/badge.py --who r1 run -c "import gc; print(gc.mem_free())"
    tools/badge.py --who r1 put local.py /apps/x.py
    tools/badge.py --who r1 get /data/log.txt log.txt
    tools/badge.py --who r1 ls /data
    tools/badge.py --who r1 rm /data/old.json
    tools/badge.py --who r1 reset --follow 40
    tools/badge.py --who r1 fbdump out.png [--raw out.bin] [--compare mockup.png]
    tools/badge.py --who r1 unlock
    tools/badge.py status                 # who holds the lock; is the port there
    tools/badge.py wait-port              # after a reset or a wake from sleep
    tools/badge.py fb2png fb.bin out.png  # host only: raw planes (e.g. from the simulator)

`run` starts from a fresh interpreter by default (soft reset; a hard reset if
LVGL was left initialised), because Ctrl-C leaves main.py's asyncio tasks
queued and a soft reset with a live LVGL display can crash. Use `--keep` to run
in the current interpreter instead (for example to draw, then `fbdump`).

Needs pyserial (and Pillow for `fbdump`): see tools/requirements.txt.
"""

import argparse
import base64
import binascii
import contextlib
import errno
import fcntl
import glob
import hashlib
import json
import os
import socket
import sys
import time

LOCK_DIR = os.path.expanduser(os.environ.get("BADGE_LOCK_DIR", "~/.cache/badge-cal"))
LOCK_FILE = os.path.join(LOCK_DIR, "board.lock")
GUARD_FILE = os.path.join(LOCK_DIR, "board.guard")
PORT_GLOB = "/dev/cu.usbmodem*"
STALE_AFTER_S = 30 * 60  # past `until`, and the PID is gone
MAX_LOCK_MIN = 8 * 60

SKIP_MAIN_PATH = "/data/dev_skip_main"  # honoured by the calendar's main.py; stock main.py ignores it (Ctrl-C stops it instead)
LOG_PATH = "/data/log.txt"

FB_W, FB_H = 960, 672
FB_BYTES = FB_W * FB_H // 8  # one colour plane, MONO_HLSB, 120 bytes per row


class BadgeError(Exception):
    pass


# ---------------------------------------------------------------- the lock


@contextlib.contextmanager
def _guard():
    """Serialise lock-file read-modify-write between processes."""
    os.makedirs(LOCK_DIR, exist_ok=True)
    with open(GUARD_FILE, "a+") as g:
        fcntl.flock(g, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(g, fcntl.LOCK_UN)


def read_lock():
    try:
        with open(LOCK_FILE) as f:
            return json.load(f)
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {"who": "?", "pid": 0, "since": 0, "until": 0, "corrupt": True}


def _pid_alive(pid):
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def lock_is_stale(lk, now=None):
    now = time.time() if now is None else now
    return now > lk.get("until", 0) + STALE_AFTER_S and not _pid_alive(lk.get("pid"))


def _fmt_t(t):
    return time.strftime("%H:%M:%S", time.localtime(t))


def describe_lock(lk):
    if not lk:
        return "free"
    now = time.time()
    left = lk["until"] - now
    state = f"{int(left // 60)} min {int(left % 60)} s left" if left > 0 else f"expired {int(-left // 60)} min ago"
    if lock_is_stale(lk):
        state += ", STALE"
    return (f"held by {lk.get('who')!r} (pid {lk.get('pid')}, host {lk.get('host', '?')}) "
            f"since {_fmt_t(lk.get('since', 0))} until {_fmt_t(lk.get('until', 0))}: {state}")


def take_lock(who, minutes, note="", wait_s=0):
    """Take or renew the lock. Returns (ok, message)."""
    if not who:
        raise BadgeError("say who you are: --who <phase> or BADGE_WHO=<phase>")
    if minutes <= 0 or minutes > MAX_LOCK_MIN:
        raise BadgeError(f"--minutes must be 1..{MAX_LOCK_MIN}")
    deadline = time.time() + wait_s
    while True:
        with _guard():
            lk = read_lock()
            now = time.time()
            stale_note = ""
            if lk and lk.get("who") != who:
                if lock_is_stale(lk):
                    stale_note = f" (took a STALE lock from {lk.get('who')!r}: record this in your handoff)"
                else:
                    msg = "busy: " + describe_lock(lk)
                    if time.time() >= deadline:
                        return False, msg
                    lk = "wait"
            if lk != "wait":
                new = {"who": who, "pid": os.getppid(), "host": socket.gethostname(),
                       "since": now if not (lk and lk.get("who") == who) else lk.get("since", now),
                       "until": now + minutes * 60, "note": note}
                tmp = LOCK_FILE + ".tmp"
                with open(tmp, "w") as f:
                    json.dump(new, f)
                os.replace(tmp, LOCK_FILE)
                warn = "" if minutes <= 20 else " (more than 20 min: only when your brief says so)"
                return True, f"locked for {who!r} until {_fmt_t(new['until'])}{warn}{stale_note}"
        time.sleep(5)


def release_lock(who, force=False):
    with _guard():
        lk = read_lock()
        if not lk:
            return "already free"
        if lk.get("who") != who and not (force and lock_is_stale(lk)):
            raise BadgeError("not yours: " + describe_lock(lk))
        os.remove(LOCK_FILE)
        return f"released ({lk.get('who')!r})"


def require_lock(who):
    if not who:
        raise BadgeError("say who you are: --who <phase> or BADGE_WHO=<phase>")
    lk = read_lock()
    if not lk:
        raise BadgeError(f"take the lock first: tools/badge.py lock --who {who} --minutes 20")
    if lk.get("who") != who:
        raise BadgeError("board is locked by someone else: " + describe_lock(lk))
    if time.time() > lk.get("until", 0):
        raise BadgeError("your lock has expired; renew it: tools/badge.py lock "
                         f"--who {who} --minutes 20")


# ---------------------------------------------------------------- the port


def find_port(explicit=None):
    if explicit:
        return explicit
    env = os.environ.get("BADGE_PORT")
    if env:
        return env
    ports = sorted(glob.glob(PORT_GLOB))
    if not ports:
        raise BadgeError(f"no badge on {PORT_GLOB} (unplugged, asleep or resetting? try wait-port)")
    if len(ports) > 1:
        print(f"note: several ports {ports}, using {ports[0]} (set BADGE_PORT to choose)", file=sys.stderr)
    return ports[0]


def wait_port(timeout_s=60, explicit=None, settle_s=1.0):
    """Wait until the badge's USB serial port exists and can be opened."""
    import serial

    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            port = find_port(explicit)
        except BadgeError:
            time.sleep(0.2)
            continue
        try:
            s = _open_serial(port)
            s.close()
            time.sleep(settle_s)
            return port
        except (OSError, serial.SerialException):
            time.sleep(0.3)
    raise BadgeError(f"no badge port after {timeout_s} s")


def _open_serial(port):
    import serial

    s = serial.Serial()
    s.port = port
    s.baudrate = 115200
    s.timeout = 0.05
    # The firmware's USB is TinyUSB CDC (303a:4001). TinyUSB only keeps output
    # for a host that asserts DTR: without it the TX FIFO is overwritable and all
    # but the last 256 bytes are lost. RTS stays released: esptool's reset
    # sequences use RTS.
    s.dtr = True
    s.rts = False
    s.exclusive = True
    s.open()
    return s


class Board:
    """Raw-REPL session over the badge's USB serial port (the mpremote protocol)."""

    def __init__(self, port=None, verbose=False):
        self.port = find_port(port)
        self.verbose = verbose
        self.s = _open_serial(self.port)
        self.buf = bytearray()
        self.in_raw = False

    def close(self):
        try:
            if self.in_raw:
                self.s.write(b"\x02")  # back to the friendly REPL
                time.sleep(0.05)
        except Exception:
            pass
        try:
            self.s.close()
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # -- low level

    def _read_some(self):
        if self.buf:
            chunk, self.buf = bytes(self.buf), bytearray()
            return chunk
        return self.s.read(max(1, self.s.in_waiting))

    def read_exact(self, n, timeout_s=5):
        data = bytearray()
        deadline = time.time() + timeout_s
        while len(data) < n and time.time() < deadline:
            if self.buf:
                take = self.buf[:n - len(data)]
                del self.buf[:len(take)]
                data += take
            else:
                data += self.s.read(n - len(data))
        return bytes(data)

    def read_until(self, ending, timeout_s=10, echo=None):
        """Read up to and including `ending`; anything after it stays buffered.

        The timeout counts from the last byte received, so long-running code
        that keeps printing never times out."""
        data = bytearray()
        deadline = time.time() + timeout_s
        while True:
            chunk = self._read_some()
            if chunk:
                start = max(0, len(data) - len(ending) + 1)
                data += chunk
                k = data.find(ending, start)
                if k >= 0:
                    end = k + len(ending)
                    self.buf = bytearray(data[end:]) + self.buf
                    if echo:
                        echo(bytes(chunk[:len(chunk) - (len(data) - end)]))
                    return bytes(data[:end])
                if echo:
                    echo(chunk)
                deadline = time.time() + timeout_s
            elif time.time() > deadline:
                raise BadgeError(f"timed out waiting for {ending!r}; got {bytes(data[-200:])!r}")

    def drain(self, quiet_s=0.2):
        """Read and return whatever arrives until the line has been quiet a while."""
        data = bytearray(self.buf)
        self.buf = bytearray()
        last = time.time()
        while time.time() - last < quiet_s:
            chunk = self.s.read(max(1, self.s.in_waiting))
            if chunk:
                data += chunk
                last = time.time()
        return bytes(data)

    def interrupt(self):
        """Stop whatever runs (main.py included) and get to a prompt."""
        for _ in range(3):
            self.s.write(b"\r\x03")
            time.sleep(0.1)
        self.drain(0.3)

    def enter_raw(self, soft_reset=False, timeout_s=10):
        self.interrupt()
        self.s.write(b"\r\x01")
        self.read_until(b"raw REPL; CTRL-B to exit\r\n>", timeout_s)
        self.in_raw = True
        if soft_reset:
            self.s.write(b"\x04")
            self.read_until(b"soft reboot\r\n", timeout_s)
            # boot.py runs here; main.py does not in raw mode
            self.read_until(b"raw REPL; CTRL-B to exit\r\n>", timeout_s)

    def _raw_paste_write(self, code):
        window = int.from_bytes(self.read_exact(2), "little")
        remain = window
        i = 0
        while i < len(code):
            while remain == 0 or self.s.in_waiting or self.buf:
                b = self.read_exact(1, 10)
                if b == b"\x01":
                    remain += window
                elif b == b"\x04":
                    self.s.write(b"\x04")
                    return
                elif b:
                    raise BadgeError(f"raw-paste flow control got {b!r}")
            n = min(remain, len(code) - i)
            self.s.write(code[i:i + n])
            remain -= n
            i += n
        self.s.write(b"\x04")
        self.read_until(b"\x04", 10)

    def exec_no_follow(self, code):
        if isinstance(code, str):
            code = code.encode()
        self.s.write(b"\x05A\x01")
        resp = self.read_exact(2)
        if resp == b"R\x01":
            self._raw_paste_write(code)
            return
        if resp == b"R\x00":
            pass  # raw-paste not supported: fall back to plain raw mode
        else:
            # Older firmware echoes the bytes; resync to the prompt
            self.read_until(b"w REPL; CTRL-B to exit\r\n>", 5)
        for i in range(0, len(code), 256):
            self.s.write(code[i:i + 256])
            time.sleep(0.01)
        self.s.write(b"\x04")
        ok = self.read_exact(2)
        if ok != b"OK":
            raise BadgeError(f"could not exec command, got {ok!r}")

    def follow(self, timeout_s, stream=None):
        """Collect stdout and stderr of the command that is running."""
        out = self.read_until(b"\x04", timeout_s, echo=stream)[:-1]
        err = self.read_until(b"\x04", timeout_s)[:-1]
        self.read_until(b">", 5)
        return out, err

    def exec(self, code, timeout_s=30, stream=None):
        """Run code in raw mode; return stdout bytes, raise on a Python error."""
        if not self.in_raw:
            self.enter_raw()
        self.exec_no_follow(code)
        out, err = self.follow(timeout_s, stream)
        if err:
            raise BadgeError(f"error on the badge:\n{err.decode(errors='replace')}")
        return out

    def eval_json(self, expr, timeout_s=30):
        out = self.exec(f"import json\nprint(json.dumps({expr}))", timeout_s)
        return json.loads(out.decode().strip().splitlines()[-1])

    # -- higher level

    def fresh(self):
        """A clean interpreter, without running a wake.

        A soft reset isn't safe: `import lvgl` initialises LVGL, and after a soft
        reset its state points into the wiped heap. So: write the skip-once flag
        that main.py honours, hard-reset, and enter the raw REPL."""
        self.enter_raw()
        self.exec("open(%r,'w').close()" % SKIP_MAIN_PATH)
        self.hard_reset(wait=True, interrupt=True)

    def hard_reset(self, wait=True, interrupt=True):
        """machine.reset(), wait for the port to come back, and stop main.py."""
        self.exec_no_follow("import machine\nmachine.reset()")
        time.sleep(0.3)
        self.in_raw = False
        try:
            self.s.close()
        except Exception:
            pass
        if not wait:
            return
        time.sleep(1.0)
        self.port = wait_port(60, settle_s=0.0)
        self.s = _open_serial(self.port)
        self.buf = bytearray()
        if interrupt:
            self.enter_raw()

    def fs_write(self, remote, data, chunk=8192):
        parent = remote.rsplit("/", 1)[0]
        self.exec(
            "import os\n"
            "def _mk(p):\n"
            "  if not p: return\n"
            "  try: os.stat(p)\n"
            "  except OSError:\n"
            "    _mk(p.rsplit('/',1)[0]); os.mkdir(p)\n"
            f"_mk({parent!r})\n"
            f"_f=open({remote + '.part'!r},'wb')\n"
            "import binascii\n"
            "_w=lambda s:_f.write(binascii.a2b_base64(s))\n")
        for i in range(0, len(data), chunk):
            b64 = base64.b64encode(data[i:i + chunk]).decode()
            self.exec(f"_w({b64!r})")
        digest = self.exec(
            "_f.close()\n"
            "import os, hashlib\n"
            f"try: os.remove({remote!r})\nexcept OSError: pass\n"
            f"os.rename({remote + '.part'!r},{remote!r})\n"
            f"_h=hashlib.sha256()\n_f=open({remote!r},'rb')\n"
            "while True:\n  _b=_f.read(4096)\n  if not _b: break\n  _h.update(_b)\n"
            "_f.close()\nprint(binascii.hexlify(_h.digest()).decode())").decode().strip()
        if digest != hashlib.sha256(data).hexdigest():
            raise BadgeError(f"hash mismatch after writing {remote}")

    def fs_read(self, remote, chunk=8192):
        size = self.eval_json(f"__import__('os').stat({remote!r})[6]")
        self.exec(f"import binascii\n_f=open({remote!r},'rb')")
        data = bytearray()
        while len(data) < size:
            out = self.exec(f"print(binascii.b2a_base64(_f.read({chunk})).decode().strip())")
            data += base64.b64decode(out.strip())
        self.exec("_f.close()")
        return bytes(data)

    def fs_hashes(self, paths):
        """sha256 hex of each remote path, or None if missing."""
        code = (
            "import hashlib, binascii, json\n"
            "def _h(p):\n"
            "  try: f=open(p,'rb')\n"
            "  except OSError: return None\n"
            "  h=hashlib.sha256()\n"
            "  while True:\n"
            "    b=f.read(4096)\n"
            "    if not b: break\n"
            "    h.update(b)\n"
            "  f.close(); return binascii.hexlify(h.digest()).decode()\n"
            "for _p in %r:\n"
            "  print(json.dumps([_p, _h(_p)]))\n" % (list(paths),))
        out = self.exec(code, timeout_s=120)
        result = {}
        for line in out.decode().splitlines():
            line = line.strip()
            if line.startswith("["):
                p, h = json.loads(line)
                result[p] = h
        return result

    def fs_walk(self, top="/"):
        code = (
            "import os, json\n"
            "def _walk(d):\n"
            "  for e in os.ilistdir(d):\n"
            "    p=(d.rstrip('/')+'/'+e[0])\n"
            "    if e[1]==0x4000:\n"
            "      print(json.dumps([p,-1])); _walk(p)\n"
            "    else:\n"
            "      print(json.dumps([p,e[3] if len(e)>3 else 0]))\n"
            f"_walk({top!r})\n")
        out = self.exec(code, timeout_s=60)
        return [tuple(json.loads(l)) for l in out.decode().splitlines() if l.startswith("[")]

    def fs_rm(self, remote, recursive=False):
        self.exec(
            "import os\n"
            "def _rm(p):\n"
            "  if os.stat(p)[0] & 0x4000:\n"
            f"    if not {recursive!r}: raise OSError('is a directory (use -r)')\n"
            "    for e in os.ilistdir(p): _rm(p.rstrip('/')+'/'+e[0])\n"
            "    os.rmdir(p)\n"
            "  else: os.remove(p)\n"
            f"_rm({remote!r})\n")

    def framebuffers(self):
        """The black and red framebuffers of the running firmware (lib.epd.display)."""
        ok = self.exec(
            "import sys\n"
            "_m=sys.modules.get('lib.epd')\n"
            "print('yes' if _m and hasattr(_m,'display') else 'no')").strip()
        if ok != b"yes":
            raise BadgeError("lib.epd isn't loaded in this interpreter: nothing has been drawn "
                             "since the last reset (draw with `run --keep`, then fbdump)")
        # USB output from this firmware runs at ~11 KB/s, so send only the
        # 8-byte segments that aren't blank, with a bitmap of which ones they are.
        self.exec(
            "import binascii, micropython\n"
            "@micropython.viper\n"
            "def _pack(src: ptr8, n: int, bm: ptr8, out: ptr8) -> int:\n"
            "    i = 0\n    k = 0\n    c = 0\n"
            "    while i < n:\n"
            "        v = 0\n        j = 0\n"
            "        while j < 8:\n            v |= src[i + j]\n            j += 1\n"
            "        if v:\n"
            "            bm[k >> 3] |= 1 << (k & 7)\n"
            "            j = 0\n"
            "            while j < 8:\n                out[c] = src[i + j]\n                c += 1\n                j += 1\n"
            "        i += 8\n        k += 1\n"
            "    return c\n")
        planes = []
        nseg = FB_BYTES // 8
        for name in ("_framebuffer_black", "_framebuffer_red"):
            n = int(self.exec(
                f"_bm=bytearray({nseg // 8})\n_o=bytearray({FB_BYTES})\n"
                f"_n=_pack(_m.display.{name},{FB_BYTES},_bm,_o)\nprint(_n)").strip())
            packed = bytearray()
            for src, size in (("_bm", nseg // 8), ("_o", n)):
                got = bytearray()
                while len(got) < size:
                    step = min(6144, size - len(got))
                    out = self.exec(f"print(binascii.b2a_base64(memoryview({src})[{len(got)}:{len(got) + step}]).decode().strip())")
                    got += base64.b64decode(out.strip())
                packed += got
            bm, segs = packed[:nseg // 8], packed[nseg // 8:]
            plane = bytearray(FB_BYTES)
            c = 0
            for k in range(nseg):
                if bm[k >> 3] & (1 << (k & 7)):
                    plane[k * 8:k * 8 + 8] = segs[c:c + 8]
                    c += 8
            planes.append(bytes(plane))
        self.exec("del _bm, _o, _m, _pack")
        return planes


# ---------------------------------------------------------------- framebuffer <-> PNG

PALETTE = [255, 255, 255, 0, 0, 0, 255, 0, 0, 128, 128, 128]  # white, black, red, both bits


def planes_to_png(black, red, out_path):
    """Write a palette PNG: 0 white, 1 black, 2 red, 3 both bits set (gray in mixed mode)."""
    from PIL import Image

    idx = bytearray(FB_W * FB_H)
    for i in range(FB_BYTES):
        b = black[i]
        r = red[i]
        if not (b | r):
            continue
        base = i * 8
        for bit in range(8):
            m = 0x80 >> bit
            v = (1 if b & m else 0) | (2 if r & m else 0)
            if v:
                idx[base + bit] = 2 if v == 2 else (1 if v == 1 else 3)
    img = Image.frombytes("P", (FB_W, FB_H), bytes(idx))
    img.putpalette(PALETTE)
    img.save(out_path)
    return img


def png_to_kinds(path):
    """What lib/large_png.py would draw for a PNG: bytes of 0 white, 1 black, 2 red."""
    from PIL import Image

    im = Image.open(path).convert("RGB")
    if im.size != (FB_W, FB_H):
        raise BadgeError(f"{path} is {im.size}, not {FB_W}x{FB_H}")
    rgb = im.tobytes()
    out = bytearray(FB_W * FB_H)
    for i in range(FB_W * FB_H):
        r, g, b = rgb[3 * i], rgb[3 * i + 1], rgb[3 * i + 2]
        if r >= 128 and g < 128 and b < 128:
            out[i] = 2
        elif r < 128 and g < 128 and b < 128:
            out[i] = 1
    return bytes(out)


# ---------------------------------------------------------------- commands


def _session(args):
    require_lock(args.who)
    return Board(args.port, args.verbose)


def cmd_lock(args):
    ok, msg = take_lock(args.who, args.minutes, args.note or "", args.wait)
    print(msg)
    return 0 if ok else 2


def cmd_unlock(args):
    print(release_lock(args.who, force=args.force_stale))
    return 0


def cmd_status(args):
    print("lock:", describe_lock(read_lock()))
    ports = sorted(glob.glob(PORT_GLOB))
    print("ports:", ", ".join(ports) if ports else "none (unplugged, asleep or resetting)")
    return 0


def cmd_wait_port(args):
    print(wait_port(args.timeout))
    return 0


def _stream_out(chunk):
    sys.stdout.write(chunk.decode(errors="replace").replace("\x04", ""))
    sys.stdout.flush()


def cmd_run(args):
    if args.code is not None:
        code = args.code
    elif args.file:
        with open(args.file) as f:
            code = f.read()
    else:
        raise BadgeError("run needs a file or -c CODE")
    with _session(args) as b:
        if args.keep:
            b.enter_raw()
        else:
            b.fresh()
        b.exec_no_follow(code)
        out, err = b.follow(args.timeout, stream=_stream_out)
        if err:
            sys.stderr.write(err.decode(errors="replace"))
            return 1
    return 0


def cmd_put(args):
    with open(args.local, "rb") as f:
        data = f.read()
    remote = args.remote
    if remote.endswith("/"):
        remote += os.path.basename(args.local)
    with _session(args) as b:
        b.enter_raw()
        b.fs_write(remote, data)
    print(f"{args.local} -> {remote} ({len(data)} bytes, sha256 ok)")
    return 0


def cmd_get(args):
    local = args.local or os.path.basename(args.remote)
    with _session(args) as b:
        b.enter_raw()
        data = b.fs_read(args.remote)
    if local == "-":
        sys.stdout.buffer.write(data)
    else:
        with open(local, "wb") as f:
            f.write(data)
        print(f"{args.remote} -> {local} ({len(data)} bytes)")
    return 0


def cmd_ls(args):
    with _session(args) as b:
        b.enter_raw()
        if args.recursive:
            entries = b.fs_walk(args.path)
        else:
            entries = [tuple(e) for e in b.eval_json(
                f"[(({args.path!r}.rstrip('/')+'/'+e[0]), -1 if e[1]==0x4000 else (e[3] if len(e)>3 else 0)) "
                f"for e in __import__('os').ilistdir({args.path!r})]")]
    for p, size in sorted(entries):
        print(f"{'dir' if size < 0 else size:>9}  {p}{'/' if size < 0 else ''}")
    return 0


def cmd_rm(args):
    with _session(args) as b:
        b.enter_raw()
        for p in args.paths:
            b.fs_rm(p, args.recursive)
            print("removed", p)
    return 0


def follow_boot(b, seconds, log_from=None):
    """After a reset: print the serial output until the REPL answers or `seconds`
    pass, then the lines /data/log.txt gained since byte `log_from`.

    The USB port only comes back about a second after the reset, so whatever
    boot.py and a short main.py printed before that is only in the log file."""
    data = bytearray()
    deadline = time.time() + seconds
    poke = time.time() + 1.0
    seen = False
    while time.time() < deadline:
        chunk = b._read_some()
        if chunk:
            data += chunk
            _stream_out(chunk)
            if data.endswith(b">>> ") or b"\r\n>>> " in data[-64:]:
                seen = True
                break
        elif time.time() > poke:
            b.s.write(b"\r")  # a finished main.py leaves the REPL: it answers with a prompt
            poke = time.time() + 1.0
    if log_from is not None and seen:
        b.enter_raw()
        try:
            text = b.exec(
                "import os\n"
                "try:\n f=open(%r); f.seek(%d); print(f.read()); f.close()\n"
                "except OSError as e: print('(no log: %%r)' %% e)" % (LOG_PATH, log_from), 30)
            print("--- new lines in %s ---" % LOG_PATH)
            sys.stdout.write(text.decode(errors="replace"))
        except BadgeError as e:
            print("(couldn't read the log: %s)" % e)
    return seen


def log_size(b):
    try:
        return b.eval_json("__import__('os').stat(%r)[6]" % LOG_PATH)
    except BadgeError:
        return 0


def cmd_reset(args):
    with _session(args) as b:
        b.enter_raw()
        before = log_size(b)
        if args.soft:
            # Soft reset from the friendly REPL. main.py will hard-reset again if
            # LVGL was initialised (see fresh()), so this mostly tests that path.
            b.s.write(b"\x02")
            b.in_raw = False
            time.sleep(0.1)
            b.s.write(b"\x04")
        else:
            b.hard_reset(wait=True, interrupt=False)
        if args.follow:
            seen = follow_boot(b, args.follow, log_from=before)
            print("\n[badge.py] the REPL answered" if seen else "\n[badge.py] no REPL prompt yet")
    return 0


def cmd_fbdump(args):
    with _session(args) as b:
        b.enter_raw()
        black, red = b.framebuffers()
    if args.raw:
        with open(args.raw, "wb") as f:
            f.write(black + red)
    planes_to_png(black, red, args.out)
    nb = sum(bin(x).count("1") for x in black)
    nr = sum(bin(x).count("1") for x in red)
    print(f"{args.out}: {nb} black-plane and {nr} red-plane pixels set")
    if args.compare:
        want = png_to_kinds(args.compare)
        got = png_to_kinds_from_planes(black, red)
        diff = sum(1 for a, c in zip(want, got) if a != c)
        print(f"compare with {args.compare}: {diff} pixels differ")
        return 0 if diff == 0 else 3
    return 0


def png_to_kinds_from_planes(black, red):
    out = bytearray(FB_W * FB_H)
    for i in range(FB_BYTES):
        b, r = black[i], red[i]
        if not (b | r):
            continue
        for bit in range(8):
            m = 0x80 >> bit
            if r & m:
                out[i * 8 + bit] = 2 if not (b & m) else 3
            elif b & m:
                out[i * 8 + bit] = 1
    return bytes(out)


def cmd_fb2png(args):
    """Host only: raw planes (black then red, as fbdump --raw or the simulator
    writes them) -> the same PNG fbdump makes. Needs no lock."""
    with open(args.raw, "rb") as f:
        data = f.read()
    if len(data) != 2 * FB_BYTES:
        raise BadgeError(f"{args.raw} is {len(data)} bytes, not {2 * FB_BYTES}")
    black, red = data[:FB_BYTES], data[FB_BYTES:]
    planes_to_png(black, red, args.out)
    print(f"{args.out} written")
    if args.compare:
        want = png_to_kinds(args.compare)
        got = png_to_kinds_from_planes(black, red)
        diff = sum(1 for a, c in zip(want, got) if a != c)
        print(f"compare with {args.compare}: {diff} pixels differ")
        return 0 if diff == 0 else 3
    return 0


def build_parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--who", default=argparse.SUPPRESS, help="your phase id (or BADGE_WHO)")
    common.add_argument("--port", default=argparse.SUPPRESS, help="serial port (or BADGE_PORT)")
    common.add_argument("-v", "--verbose", action="store_true", default=argparse.SUPPRESS)

    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], parents=[common],
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("lock", parents=[common], help="take or renew the board lock")
    s.add_argument("--minutes", type=float, default=20)
    s.add_argument("--note", default="")
    s.add_argument("--wait", type=float, default=0, help="seconds to wait for a busy lock")
    s.set_defaults(func=cmd_lock)

    s = sub.add_parser("unlock", parents=[common], help="release your lock")
    s.add_argument("--force-stale", action="store_true", help="release someone else's STALE lock")
    s.set_defaults(func=cmd_unlock)

    s = sub.add_parser("status", parents=[common], help="who holds the lock; is the port there")
    s.set_defaults(func=cmd_status)

    s = sub.add_parser("wait-port", parents=[common], help="wait for the USB port (after reset or sleep)")
    s.add_argument("--timeout", type=float, default=60)
    s.set_defaults(func=cmd_wait_port)

    s = sub.add_parser("run", parents=[common], help="run a file or -c code on the badge")
    s.add_argument("file", nargs="?")
    s.add_argument("-c", dest="code")
    s.add_argument("--timeout", type=float, default=60, help="seconds of silence allowed")
    s.add_argument("--keep", action="store_true", help="reuse the current interpreter (no reset)")
    s.set_defaults(func=cmd_run)

    s = sub.add_parser("put", parents=[common], help="copy a local file to the badge")
    s.add_argument("local")
    s.add_argument("remote")
    s.set_defaults(func=cmd_put)

    s = sub.add_parser("get", parents=[common], help="copy a file from the badge (- for stdout)")
    s.add_argument("remote")
    s.add_argument("local", nargs="?")
    s.set_defaults(func=cmd_get)

    s = sub.add_parser("ls", parents=[common], help="list a directory")
    s.add_argument("path", nargs="?", default="/")
    s.add_argument("-r", "--recursive", action="store_true")
    s.set_defaults(func=cmd_ls)

    s = sub.add_parser("rm", parents=[common], help="remove files (-r for directories)")
    s.add_argument("paths", nargs="+")
    s.add_argument("-r", "--recursive", action="store_true")
    s.set_defaults(func=cmd_rm)

    s = sub.add_parser("reset", parents=[common], help="hard reset (machine.reset), boot.py + main.py run")
    s.add_argument("--follow", type=float, default=0, help="print the serial log for up to N s, until the REPL")
    s.add_argument("--soft", action="store_true", help="soft reset from the REPL instead (port stays up)")
    s.set_defaults(func=cmd_reset)

    s = sub.add_parser("fbdump", parents=[common], help="framebuffers -> 3-colour PNG")
    s.add_argument("out")
    s.add_argument("--raw", help="also save the raw planes (black then red, 80640 bytes each)")
    s.add_argument("--compare", help="PNG to compare against (exit 3 if any pixel differs)")
    s.set_defaults(func=cmd_fbdump)

    s = sub.add_parser("fb2png", parents=[common], help="host only: raw planes file -> PNG (no lock)")
    s.add_argument("raw")
    s.add_argument("out")
    s.add_argument("--compare", help="PNG to compare against (exit 3 if any pixel differs)")
    s.set_defaults(func=cmd_fb2png)
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    args.who = getattr(args, "who", None) or os.environ.get("BADGE_WHO")
    args.port = getattr(args, "port", None)
    args.verbose = getattr(args, "verbose", False)
    try:
        return args.func(args)
    except BadgeError as e:
        print(f"badge.py: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
