"""Photos app: the parts that don't need the badge (tested on CPython).

The leading underscore keeps the app switcher from listing this file as an app;
photos.py imports it as apps._photos_core.

    wake_kind(reset_cause, wake_reason, ext1_status)  -> "timer", "b", "boot", ...
    ACTIONS[kind], INTERACTIVE                        what a wake does, and if it stays up
    press_color(), progress_lit(), progress_frame()   the LED bar's feedback (F1)
    scale(color, level)                               the LED brightness setting (O1)
    battery_from_uv(uv) / is_low(batt, was_low, pct)  GPIO14 sense -> {"mv", "pct", "usb"}
    request(url, token, method, path, black, red)     one bridge call, straight into the planes
    parse_http_date(), weekday(), fmt_since()         the clock comes from the bridge's Date
    predict_wake(), sleep_for_s(), status_text()      the "87% · next 3:05 PM" label (S1)
    label_size(), label_rect(), draw_label(), grab()  ... drawn straight into the planes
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
# GPIO39 can't wake the chip. "menu" is a launch from the app switcher;
# "menu_idle" is the switcher giving Photos the screen back after its menu sat
# untouched for a few minutes (M1): redraw the photo with a fresh label, sleep.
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
    "menu_idle": "current",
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


LED_LEVEL = 8  # the led_brightness setting that leaves the colours above as they are


def scale(color, level=LED_LEVEL):
    """A colour at the led_brightness setting (0..64; 8 = as above), or None
    when it comes out dark. Rounds up, so a lit channel stays lit.
    firmware/badge/boot.py repeats this for the wake colours."""
    if color is None or level is None or level <= 0:
        return None
    c = tuple((x * level + 7) // 8 for x in color)
    return c if any(c) else None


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
LOW_PCT = 10  # below this: "Charge me", no timer (the low_battery setting, O1)
LOW_CLEAR_PCT = 15  # back to normal at or above this (no flapping)
LOW_HYSTERESIS = LOW_CLEAR_PCT - LOW_PCT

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


def is_low(batt, was_low=False, low_pct=LOW_PCT):
    """Show "Charge me" and drop the timer? Never on USB or an unreadable sense.
    Below low_pct; once low, back to normal at low_pct + 5."""
    if batt is None or batt["usb"] or batt["pct"] is None:
        return False
    return batt["pct"] < (low_pct + LOW_HYSTERESIS if was_low else low_pct)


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


def _extra(panel, badge, why=None):
    q = "&panel=%s" % panel if panel else ""
    q += "&badge=%s" % _quote(badge) if badge else ""
    return q + ("&why=%s" % _quote(why) if why else "")


def frame_path(direction, panel, badge=None, why=None):
    """B1: badge=<name> keeps a per-badge history for prev. Q1: why=<wake>
    (timer, b, a, boot, reset, ...) tells the bridge a person's skip from the
    hourly wake, for its quality score; the bridge works without it."""
    return "/frame?dir=%s%s" % (direction, _extra(panel, badge, why))


def report_path(photo_id, panel=None, badge=None, why=None):
    return "/report?id=%s%s" % (_quote(photo_id), _extra(panel, badge, why))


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
            "corner": corner_or_default(headers.get("x-status-corner")),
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
STATUS_LINE_H = 20  # the "Bridge unreachable since ..." strip along the bottom

# ---------------------------------------------------------------- status label (S1)

# "87% · next 3:05 PM" (or "USB · next 3:05 PM") in a corner of every picture,
# black on white, drawn into the planes just before display.update(): no extra
# refresh, and never red.

# When the next timer wake comes. The app sleeps until exactly the time on the
# label (sleep_for_s), so the label is right to the RTC timer's drift. The
# prediction only decides when that is: the refresh (34.2 to 35 s on this
# panel, A1 and F1), the cache write and log (~1.5 s, I1), the awake window
# after a button wake, then the interval.
REFRESH_S = 35
SETTLE_S = 2


def predict_wake(now_s, interval_s, awake_s=0, refresh_s=REFRESH_S):
    """The timer wake after a picture drawn at now_s (seconds since the epoch),
    rounded to the nearest whole minute: the minute the label shows. awake_s is
    the awake window (0 for a timer wake, which sleeps straight away)."""
    t = now_s + refresh_s + SETTLE_S + awake_s + interval_s
    return (t + 30) // 60 * 60


def sleep_for_s(wake_at, now_s, interval_s):
    """How long to deep-sleep: until wake_at (the time on the panel) when that's
    plausible, else the plain interval (no label, or it's far off: say the app
    sat in the switcher's menu for a while)."""
    if wake_at is None:
        return interval_s
    left = int(wake_at - now_s)
    if interval_s // 2 <= left <= interval_s + 120:
        return left
    return interval_s


def fmt_clock(tm):
    """(y, m, d, hh, mm, ...) -> "3:05 PM"."""
    h = tm[3] % 12 or 12
    return "%d:%02d %s" % (h, tm[4], "AM" if tm[3] < 12 else "PM")


DOT = "·"


def status_text(batt, wake_tm=None, wake_in_s=None):
    """"87% · next 3:05 PM"; "USB · next ..." on USB (the sense pin sees USB,
    not the cell); just "next ..." when the battery can't be read. Without a
    clock (wake_tm None): "next in 60 min"."""
    if wake_tm is not None:
        nxt = "next " + fmt_clock(wake_tm)
    else:
        nxt = "next in %d min" % ((int(wake_in_s or 0) + 30) // 60)
    if batt is None:
        return nxt
    head = "USB" if batt["usb"] or batt["pct"] is None else "%d%%" % batt["pct"]
    return "%s %s %s" % (head, DOT, nxt)


# The glyphs framebuf.text() draws: MicroPython's 8x8 font
# (extmod/font_petme128_8x8.h, MIT licence), only the characters the label
# uses, plus a middle dot. 8 columns each, bit 0 = the top row; rows 0 to 6
# hold the ink. Drawn here rather than with framebuf so it's the same on the
# Mac (tests) and on the badge, and proportional (narrower than 8 px a letter).
FONT = {
    "0": b"\x00\x3e\x7f\x49\x45\x7f\x3e\x00",
    "1": b"\x00\x40\x44\x7f\x7f\x40\x40\x00",
    "2": b"\x00\x62\x73\x51\x49\x4f\x46\x00",
    "3": b"\x00\x22\x63\x49\x49\x7f\x36\x00",
    "4": b"\x00\x18\x18\x14\x16\x7f\x7f\x10",
    "5": b"\x00\x27\x67\x45\x45\x7d\x39\x00",
    "6": b"\x00\x3e\x7f\x49\x49\x7b\x32\x00",
    "7": b"\x00\x03\x03\x79\x7d\x07\x03\x00",
    "8": b"\x00\x36\x7f\x49\x49\x7f\x36\x00",
    "9": b"\x00\x26\x6f\x49\x49\x7f\x3e\x00",
    "%": b"\x00\x63\x33\x18\x0c\x66\x63\x00",
    ":": b"\x00\x00\x00\x24\x24\x00\x00\x00",
    "?": b"\x00\x02\x03\x51\x59\x0f\x06\x00",
    "A": b"\x00\x7c\x7e\x0b\x0b\x7e\x7c\x00",
    "B": b"\x00\x7f\x7f\x49\x49\x7f\x36\x00",
    "M": b"\x00\x7f\x7f\x06\x0c\x06\x7f\x7f",
    "P": b"\x00\x7f\x7f\x09\x09\x0f\x06\x00",
    "S": b"\x00\x26\x6f\x49\x49\x7b\x32\x00",
    "U": b"\x00\x3f\x7f\x40\x40\x7f\x3f\x00",
    "e": b"\x00\x38\x7c\x54\x54\x5c\x58\x00",
    "i": b"\x00\x00\x00\x7d\x7d\x00\x00\x00",
    "m": b"\x00\x7c\x7c\x18\x30\x18\x7c\x7c",
    "n": b"\x00\x7c\x7c\x04\x04\x7c\x78\x00",
    "t": b"\x04\x04\x3f\x7f\x44\x64\x20\x00",
    "x": b"\x00\x44\x6c\x38\x38\x6c\x44\x00",
    DOT: b"\x18\x18",
}
GLYPH_ROWS = 7
SPACE_COLS = 3
LABEL_SCALE = 3  # 21 px letters, ~4 mm on this panel: readable from a step away
LABEL_PAD = 8
LABEL_MARGIN = 12  # from the panel's edges, as the bridge's names label
CORNERS = ("tl", "tr", "bl", "br")
DEFAULT_CORNER = "tr"  # when the bridge doesn't say (X-Status-Corner)


def corner_or_default(v):
    v = (v or "").strip().lower()
    return v if v in CORNERS else DEFAULT_CORNER


def text_columns(text):
    """The label's ink, one byte per font column (bit 0 = top), proportional:
    each glyph trimmed to its ink, one blank column between glyphs."""
    out = bytearray()
    for i, ch in enumerate(text):
        if ch == " ":
            out.extend(bytes(SPACE_COLS))
            continue
        g = FONT.get(ch, FONT["?"])
        a, b = 0, len(g)
        while a < b and not g[a]:
            a += 1
        while b > a and not g[b - 1]:
            b -= 1
        if out and out[-1]:
            out.append(0)
        out.extend(g[a:b])
    return out


def label_size(text, scale=LABEL_SCALE):
    return len(text_columns(text)) * scale + 2 * LABEL_PAD, GLYPH_ROWS * scale + 2 * LABEL_PAD


def label_rect(corner, w, h, bottom=0):
    """(x, y, w, h) of a w x h label in `corner`, LABEL_MARGIN from the edges;
    `bottom` px more from the bottom edge (to clear the status line)."""
    corner = corner_or_default(corner)
    x = LABEL_MARGIN if corner[1] == "l" else WIDTH - LABEL_MARGIN - w
    y = LABEL_MARGIN if corner[0] == "t" else HEIGHT - LABEL_MARGIN - bottom - h
    return x, y, w, h


def fill_rect(plane, x, y, w, h, on):
    """Set (on) or clear the bits of a rectangle in a MONO_HLSB plane."""
    x0, x1 = max(0, x), min(WIDTH, x + w)
    y0, y1 = max(0, y), min(HEIGHT, y + h)
    if x0 >= x1 or y0 >= y1:
        return
    row = WIDTH // 8
    b0, b1 = x0 >> 3, (x1 - 1) >> 3
    m0 = 0xFF >> (x0 & 7)
    m1 = (0xFF << (7 - ((x1 - 1) & 7))) & 0xFF
    if b0 == b1:
        m0 = m1 = m0 & m1
    mid = (b"\xff" if on else b"\x00") * max(0, b1 - b0 - 1)
    for yy in range(y0, y1):
        r = yy * row
        for i, m in ((b0, m0), (b1, m1)):
            plane[r + i] = (plane[r + i] | m) if on else (plane[r + i] & ~m & 0xFF)
        if mid:
            plane[r + b0 + 1:r + b1] = mid


def _byte_span(rect):
    x, y, w, h = rect
    return x >> 3, (x + w + 7) >> 3, y, h


def grab(planes, rect):
    """A copy of what's under `rect` in each plane (whole bytes), for put()."""
    b0, b1, y, h = _byte_span(rect)
    row = WIDTH // 8
    out = []
    for p in planes:
        buf = bytearray((b1 - b0) * h)
        for i in range(h):
            r = (y + i) * row
            buf[i * (b1 - b0):(i + 1) * (b1 - b0)] = p[r + b0:r + b1]
        out.append(buf)
    return out


def put(planes, rect, saved):
    """Undo draw_label(): put back what grab() copied."""
    b0, b1, y, h = _byte_span(rect)
    row = WIDTH // 8
    n = b1 - b0
    for p, buf in zip(planes, saved):
        for i in range(h):
            r = (y + i) * row
            p[r + b0:r + b1] = buf[i * n:(i + 1) * n]


def draw_label(black, red, text, corner, bottom=0, scale=LABEL_SCALE):
    """Black text on a white box (white is no ink in either plane) in `corner`.
    Returns the box (x, y, w, h)."""
    cols = text_columns(text)
    w, h = label_size(text, scale)
    rect = label_rect(corner, w, h, bottom)
    x, y = rect[0], rect[1]
    fill_rect(black, x, y, w, h, False)
    fill_rect(red, x, y, w, h, False)
    for c, bits in enumerate(cols):
        if not bits:
            continue
        xx = x + LABEL_PAD + c * scale
        r = 0
        while r < GLYPH_ROWS:
            if bits >> r & 1:
                n = 1  # a vertical run of ink in this column: one rectangle
                while r + n < GLYPH_ROWS and bits >> (r + n) & 1:
                    n += 1
                fill_rect(black, xx, y + LABEL_PAD + r * scale, scale, n * scale, True)
                r += n
            else:
                r += 1
    return rect


# ---------------------------------------------------------------- log

LOG_FIELDS = ("time", "wake", "action", "result", "photo", "mixed", "mv", "pct", "usb",
              "start_ms", "wifi_ms", "dl_ms", "refresh_ms", "cycle_ms", "uptime_ms",
              "fails", "rssi", "led_ms", "next", "remote", "rm_ms", "fw", "rm_note")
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
