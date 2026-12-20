"""Photos app: the parts that don't need the badge (tested on CPython).

The leading underscore keeps the app switcher from listing this file as an app;
photos.py imports it as apps._photos_core.

    wake_kind(reset_cause, wake_reason, ext1_status)  -> "timer", "b", "boot", ...
    ACTIONS[kind], INTERACTIVE                        what a wake does, and if it stays up
    press_color(), progress_lit(), progress_frame()   the LED bar's feedback (F1)
    battery_from_uv(uv) / is_low(batt, was_low)       GPIO14 sense -> {"mv", "pct", "usb"}
    request(url, token, method, path, black, red)     one bridge call, straight into the planes
    parse_http_date(), weekday(), fmt_since()         the clock comes from the bridge's Date
    csv_line(), LOG_FIELDS                            /data/photos_log.csv
"""

WIDTH = 960
HEIGHT = 672
PLANE_BYTES = WIDTH * HEIGHT // 8  # 80 640: one 1-bit plane, MONO_HLSB, 120 bytes a row
FRAME_BYTES = PLANE_BYTES * 2  # 161 280: black plane, then red plane

# ---------------------------------------------------------------- wake

# Wake buttons. All RTC GPIOs, active low, and none has an external pull-up
# (each reads 0 with the internal pull-down on), so sleep sets the RTC pad
# pull-ups by register. GPIO15 is the button whose silkscreen says "Menu -";
# lib/button.py calls it MenuPlus (its comment: the silkscreen is swapped).
PIN_BOOT = 0
PIN_MENU_MINUS = 15
PIN_USER_B = 16
WAKE_PINS = (PIN_BOOT, PIN_MENU_MINUS, PIN_USER_B)

# ESP32-S3 registers (ESP-IDF v5.2 soc/esp32s3 rtc_io_reg.h, rtc_cntl_reg.h)
PAD_REGS = {
    PIN_BOOT: 0x60008484,  # RTC_IO_TOUCH_PAD0_REG
    PIN_MENU_MINUS: 0x600084C0,  # RTC_IO_XTAL_32P_PAD_REG
    PIN_USER_B: 0x600084C4,  # RTC_IO_XTAL_32N_PAD_REG
}
PAD_RUE = 1 << 27  # RTC pad pull-up
PAD_RDE = 1 << 28  # RTC pad pull-down
EXT1_STATUS_REG = 0x600080E4  # RTC_CNTL_EXT_WAKEUP1_STATUS_REG: which pins woke it
EXT1_STATUS_MASK = 0x3FFFFF

# machine.reset_cause() and machine.wake_reason() on the esp32 port
PWRON_RESET, HARD_RESET, WDT_RESET, DEEPSLEEP_RESET, SOFT_RESET = 1, 2, 3, 4, 5
EXT0_WAKE, EXT1_WAKE, TIMER_WAKE = 2, 3, 4


def wake_kind(reset_cause, wake_reason, ext1_status=0):
    """What started this boot.

    "timer", "b" (User B), "boot" (BOOT), "menu_minus" (GPIO15), "button" (an
    ext wake with no pin recorded), "reset" (machine.reset(), soft reset,
    watchdog) or "power_on" (power or the RESET button: EN reads as power-on).
    """
    if reset_cause == DEEPSLEEP_RESET:
        if wake_reason == TIMER_WAKE:
            return "timer"
        if wake_reason in (EXT0_WAKE, EXT1_WAKE):
            if ext1_status & (1 << PIN_USER_B):
                return "b"
            if ext1_status & (1 << PIN_BOOT):
                return "boot"
            if ext1_status & (1 << PIN_MENU_MINUS):
                return "menu_minus"
            return "button"
        return "reset"
    if reset_cause == PWRON_RESET:
        return "power_on"
    return "reset"


# What each wake (or press while awake) does. "a" only happens while awake:
# GPIO39 can't wake the chip. "menu" is a launch from the app switcher.
ACTIONS = {
    "timer": "next",
    "b": "next",
    "a": "prev",
    "boot": "report",
    "menu_minus": "switcher",
    "power_on": "current",
    "reset": "current",
    "menu": "current",
    "button": "current",
}
# Wakes a person caused: stay up for the awake window (D-19) so User A works.
INTERACTIVE = ("b", "a", "boot", "power_on", "reset", "menu", "button")

# ---------------------------------------------------------------- LED bar (F1)

# A press, and the wake it causes, lights the bar in the button's colour.
# Modest values: it runs on battery. firmware/badge/boot.py has the wake
# colours too (it can't import this file: it runs before anything else).
NUM_LEDS = 8
PRESS_COLORS = {
    "b": (0, 6, 0),  # User B, next: green
    "a": (0, 0, 8),  # User A, previous: blue
    "boot": (8, 0, 0),  # BOOT, report: red
    "menu_minus": (4, 4, 4),  # Menu -: white (then the app menu's own LEDs)
}
OFF = (0, 0, 0)
FLASH_MS = 400  # a press while awake: the whole bar, before the progress
BLINK_MS = 500  # the progress bar's leading LED blinks at this rate: it's alive

# How many LEDs are lit at each step of a fetch. The refresh fills the rest:
# it takes 34.2 to 35 s on this panel, so all 8 are lit for its last few
# seconds rather than never.
STEP_LIT = {"start": 1, "wifi": 2, "download": 3, "refresh": 4}
REFRESH_EXPECT_MS = 32000


def press_color(kind):
    """The colour for a press or wake, or None (timer, reset, menu: no LEDs)."""
    return PRESS_COLORS.get(kind)


def progress_lit(step, refresh_ms=0):
    """LEDs lit at `step`; during "refresh", 4 at its start to all 8 at 32 s."""
    lit = STEP_LIT[step]
    if step == "refresh":
        lit += (NUM_LEDS - lit) * max(0, refresh_ms) // REFRESH_EXPECT_MS
    return min(lit, NUM_LEDS)


def progress_frame(color, lit, blink_on=True):
    """The bar: `lit` LEDs from the left in `color`, the last one blinking."""
    frame = []
    for i in range(NUM_LEDS):
        on = i < lit - 1 or (i == lit - 1 and blink_on)
        frame.append(color if on else OFF)
    return frame


# ---------------------------------------------------------------- battery

# GPIO14 is the middle of a 10 k / 10 k divider on the regulator's input: the
# cell on battery, VBUS through a Schottky diode on USB. GPIO14 is on ADC2, so
# read it before Wi-Fi is on. The calendar badge read 4.32 to 4.34 V on USB
# with a cell; this badge reads ~4.81 V on USB with no cell. A full cell is
# 4.20 V, so anything from USB_MV up is USB power, never a cell.
DIVIDER = 2
USB_MV = 4270
LOW_PCT = 10  # below this: "Charge me", no timer
LOW_CLEAR_PCT = 15  # back to normal at or above this (no flapping)

# Single-cell LiPo, resting voltage -> %, as the calendar's cal/power.py
CURVE = (
    (4200, 100), (4150, 95), (4110, 90), (4080, 85), (4020, 80), (3980, 75),
    (3950, 70), (3910, 65), (3870, 60), (3850, 55), (3840, 50), (3820, 45),
    (3800, 40), (3790, 35), (3770, 30), (3750, 25), (3730, 20), (3710, 15),
    (3690, 10), (3610, 5), (3300, 0),
)


def pct_from_mv(mv):
    if mv >= CURVE[0][0]:
        return 100
    for (v1, p1), (v0, p0) in zip(CURVE, CURVE[1:]):
        if mv >= v0:
            return int(p0 + (p1 - p0) * (mv - v0) / (v1 - v0) + 0.5)
    return 0


def battery_from_uv(uv):
    """Sense-pin microvolts (median of a few reads) -> {"mv", "pct", "usb"},
    or None for a reading nothing real gives. On USB pct is None: the pin sees
    USB, not the cell."""
    if uv is None:
        return None
    mv = uv * DIVIDER // 1000
    if not 2500 <= mv <= 5500:
        return None
    usb = mv >= USB_MV
    return {"mv": mv, "pct": None if usb else pct_from_mv(mv), "usb": usb}


def is_low(batt, was_low=False):
    """Show "Charge me" and drop the timer? Never on USB or an unreadable sense."""
    if batt is None or batt["usb"] or batt["pct"] is None:
        return False
    return batt["pct"] < (LOW_CLEAR_PCT if was_low else LOW_PCT)


# ---------------------------------------------------------------- the bridge


class BridgeError(Exception):
    """kind: "config", "wifi", "connect", "auth", "unavailable" (503: the
    bridge has nothing to serve), "http", "short"."""

    def __init__(self, kind, detail=""):
        super().__init__(kind, detail)
        self.kind = kind
        self.detail = detail

    def __str__(self):
        return self.kind + (": " + str(self.detail) if self.detail else "")


def parse_url(url):
    """"http://host:port/prefix" -> (host, port, prefix). http only (LAN)."""
    if not url or not url.startswith("http://"):
        raise BridgeError("config", "url must start with http://")
    rest = url[7:]
    slash = rest.find("/")
    hostport, prefix = (rest, "") if slash < 0 else (rest[:slash], rest[slash:].rstrip("/"))
    if ":" in hostport:
        host, port = hostport.rsplit(":", 1)
        port = int(port)
    else:
        host, port = hostport, 80
    if not host:
        raise BridgeError("config", "no host in url")
    return host, port, prefix


def _extra(panel, badge):
    q = "&panel=%s" % panel if panel else ""
    return q + ("&badge=%s" % _quote(badge) if badge else "")


def frame_path(direction, panel, badge=None):
    """B1: badge=<name> keeps a per-badge history for prev."""
    return "/frame?dir=%s%s" % (direction, _extra(panel, badge))


def report_path(photo_id, panel=None, badge=None):
    return "/report?id=%s%s" % (_quote(photo_id), _extra(panel, badge))


def _quote(s):
    out = []
    for ch in str(s):
        if ch.isalpha() or ch.isdigit() or ch in "-_.~":
            out.append(ch)
        else:
            for b in ch.encode():
                out.append("%%%02X" % b)
    return "".join(out)


def _read_exact(f, mv):
    got = 0
    n = len(mv)
    while got < n:
        k = f.readinto(mv[got:])
        if not k:
            raise BridgeError("short", "%d of %d bytes" % (got, n))
        got += k
    return got


def request(url, token, method, path, black, red, timeout_s=20, sock_mod=None):
    """One call to the bridge. A 200 with exactly FRAME_BYTES goes straight
    into `black` and `red` (the display's framebuffers: no 161 KB copy).
    Returns {"id", "mixed", "date", "utc_offset", "reported"}; raises BridgeError.

    On a failure part of a plane may already be overwritten; the panel keeps
    its picture because nothing calls display.update() then."""
    if sock_mod is None:
        import socket as sock_mod
    host, port, prefix = parse_url(url)
    try:
        addr = sock_mod.getaddrinfo(host, port)[0][-1]
    except Exception as ex:
        raise BridgeError("connect", "dns %r" % (ex,))
    s = sock_mod.socket()
    f = None
    try:
        s.settimeout(timeout_s)
        try:
            s.connect(addr)
            req = ("%s %s%s HTTP/1.0\r\nHost: %s:%d\r\nAuthorization: Bearer %s\r\n"
                   "Content-Length: 0\r\nConnection: close\r\n\r\n"
                   % (method, prefix, path, host, port, token))
            s.sendall(req.encode())
            f = s.makefile("rb")
            line = f.readline()
        except BridgeError:
            raise
        except Exception as ex:
            raise BridgeError("connect", repr(ex))
        parts = line.split(None, 2)
        if len(parts) < 2 or not parts[0].startswith(b"HTTP/"):
            raise BridgeError("http", "bad status line")
        status = int(parts[1].decode())
        headers = {}
        while True:
            h = f.readline()
            if not h or h in (b"\r\n", b"\n"):
                break
            if b":" in h:
                k, v = h.split(b":", 1)
                headers[k.strip().lower().decode()] = v.strip().decode()
        if status in (401, 403):
            raise BridgeError("auth", str(status))
        if status != 200:
            try:
                body = f.read(200)
                body = body.decode().strip() if body else ""
            except Exception:
                body = ""
            raise BridgeError("unavailable" if status == 503 else "http",
                              ("%d %s" % (status, body)).strip()[:120])
        n = int(headers.get("content-length", "-1"))
        if n != FRAME_BYTES:
            raise BridgeError("http", "content-length %d" % n)
        try:
            _read_exact(f, memoryview(black)[:PLANE_BYTES])
            _read_exact(f, memoryview(red)[:PLANE_BYTES])
        except BridgeError:
            raise
        except Exception as ex:
            raise BridgeError("short", repr(ex))
        off = headers.get("x-utc-offset")
        try:
            off = int(off) if off is not None else None
        except ValueError:
            off = None
        return {
            "id": headers.get("x-photo-id", ""),
            "mixed": headers.get("x-mixed", "0").strip() == "1",
            "date": headers.get("date"),
            "utc_offset": off,
            "reported": headers.get("x-reported"),
        }
    finally:
        if f is not None and f is not s:
            try:
                f.close()
            except Exception:
                pass
        s.close()


# ---------------------------------------------------------------- time

MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def parse_http_date(s):
    """"Sun, 20 Dec 2026 18:05:09 GMT" -> (2026, 12, 20, 18, 5, 9), or None."""
    try:
        p = s.split()
        d, mon, y = int(p[1]), MONTHS.index(p[2]) + 1, int(p[3])
        hh, mm, ss = (int(x) for x in p[4].split(":"))
        if y < 2024:
            return None
        return (y, mon, d, hh, mm, ss)
    except Exception:
        return None


def weekday(y, m, d):
    """0 = Monday (MicroPython's RTC and time.localtime)."""
    t = (0, 3, 2, 5, 0, 3, 5, 1, 4, 6, 2, 4)
    if m < 3:
        y -= 1
    return (y + y // 4 - y // 100 + y // 400 + t[m - 1] + d + 6) % 7


def clock_ok(tm):
    """Was the RTC ever set (it reads 2000-01-01 after power loss)?"""
    return tm[0] >= 2024


def fmt_since(tm):
    """(y, m, d, hh, mm, ...) -> "Dec 20 18:05"."""
    return "%s %d %02d:%02d" % (MONTHS[tm[1] - 1], tm[2], tm[3], tm[4])


def fmt_iso(tm):
    return "%04d-%02d-%02dT%02d:%02d:%02d" % tm[:6]


def status_line(since):
    return "Bridge unreachable since %s" % (since or "an unknown time")


FAILS_FOR_STATUS = 3

# ---------------------------------------------------------------- log

LOG_FIELDS = ("time", "wake", "action", "result", "photo", "mixed", "mv", "pct", "usb",
              "start_ms", "wifi_ms", "dl_ms", "refresh_ms", "cycle_ms", "uptime_ms",
              "fails", "rssi", "led_ms")
LOG_HEADER = ",".join(LOG_FIELDS) + "\n"
LOG_KEEP = 500
LOG_TRIM_BYTES = 60000  # trim to the last LOG_KEEP lines once the file passes this


def csv_line(row):
    out = []
    for k in LOG_FIELDS:
        v = row.get(k)
        if v is None:
            v = ""
        elif v is True:
            v = 1
        elif v is False:
            v = 0
        out.append(str(v).replace(",", ";").replace("\n", " "))
    return ",".join(out) + "\n"


def keep_last(lines, keep=LOG_KEEP):
    """The header plus the last `keep` data lines."""
    if not lines:
        return lines
    head, body = lines[0], lines[1:]
    return [head] + body[-keep:]


def with_header(lines):
    """The log with today's header: a column added at the end (led_ms, F1)
    leaves the older lines readable, they just lack it."""
    if lines and lines[0] == LOG_HEADER:
        return lines
    return [LOG_HEADER] + lines[1:]
