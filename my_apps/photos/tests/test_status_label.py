"""The status label (S1): "87% · next 3:05 PM" in a corner, on CPython.

The text, the battery %, when the next timer wake comes (and that the app's
sleep lands on it), the corner, and the drawing into the two planes."""

import importlib.util
import sys
import threading
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "badge"))
import _photos_core as core  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "stub_server", HERE.parents[2] / "bridge" / "stub_server.py")
stub = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(stub)

W, H, ROW = core.WIDTH, core.HEIGHT, core.WIDTH // 8
DOT = "·"

# ---------------------------------------------------------------- the text


def tm(hh, mm):
    return (2026, 12, 21, hh, mm, 0)


@pytest.mark.parametrize("hh,mm,want", [
    (0, 5, "12:05 AM"), (9, 0, "9:00 AM"), (11, 59, "11:59 AM"),
    (12, 0, "12:00 PM"), (15, 5, "3:05 PM"), (23, 30, "11:30 PM"),
])
def test_twelve_hour_clock(hh, mm, want):
    assert core.fmt_clock(tm(hh, mm)) == want


def test_label_text():
    on_cell = core.battery_from_uv(1_935_000)  # 3.87 V: 60 %
    assert core.status_text(on_cell, tm(15, 5)) == "60% " + DOT + " next 3:05 PM"
    usb = core.battery_from_uv(2_410_000)  # this badge on USB with no cell (A1, I1)
    assert usb["usb"] and core.status_text(usb, tm(15, 5)) == "USB " + DOT + " next 3:05 PM"
    assert core.status_text(None, tm(9, 0)) == "next 9:00 AM"  # sense unreadable
    assert core.status_text(on_cell, None, 3697) == "60% " + DOT + " next in 62 min"  # no clock


@pytest.mark.parametrize("mv,pct", [(4200, 100), (4250, 100), (3870, 60), (3840, 50), (3690, 10),
                                    (3650, 8), (3300, 0), (3000, 0)])
def test_percent_is_the_low_battery_rules_curve(mv, pct):
    """The label uses the same voltage -> % as "Charge me" (A1's CURVE, the calendar's)."""
    batt = core.battery_from_uv(mv * 1000 // core.DIVIDER) if mv >= 2500 else None
    if batt is not None:
        assert batt["pct"] == pct == core.pct_from_mv(mv)
        assert core.status_text(batt, tm(1, 0)).startswith("%d%% " % pct)
    assert core.pct_from_mv(mv) == pct


def test_every_character_has_a_glyph():
    for hh in range(24):
        for mm in range(0, 60, 7):
            for batt in (None, {"usb": True, "pct": None}, {"usb": False, "pct": 100}):
                text = core.status_text(batt, tm(hh, mm))
                assert all(ch == " " or ch in core.FONT for ch in text), text
    assert all(ch == " " or ch in core.FONT for ch in core.status_text(None, None, 3600))


# ---------------------------------------------------------------- next wake


T = 1_798_000_000  # some time in 2026, seconds since the epoch (the badge's time.time())


def test_timer_wake_shows_refresh_plus_interval():
    """A timer wake sleeps straight after its ~35 s refresh: next = now + 35 + 2 + 3600, to the minute."""
    got = core.predict_wake(T, 3600)
    assert got % 60 == 0
    assert abs(got - (T + 35 + 2 + 3600)) <= 30


def test_button_wake_adds_the_awake_window():
    assert core.predict_wake(T, 3600, 60) - core.predict_wake(T, 3600) in (60,)
    assert abs(core.predict_wake(T, 3600, 60) - (T + 35 + 2 + 60 + 3600)) <= 30


def test_button_wake_restarts_the_hour():
    """A press 20 min into the hour: the next timer wake is an hour (and the window) from then."""
    first = core.predict_wake(T, 3600)
    press = T + 20 * 60
    after = core.predict_wake(press, 3600, 60)
    assert after - first == 20 * 60 + 60
    # ... and the app sleeps until it, so the old label's time doesn't happen
    sleep_at = press + 35 + 2 + 60  # picture up, then the 60 s window
    assert sleep_at + core.sleep_for_s(after, sleep_at, 3600) == after


@pytest.mark.parametrize("late_s", [-3, 0, 1.5, 4, 25])
def test_the_badge_wakes_at_the_minute_on_the_label(late_s):
    """However long the refresh and the cache write really take, the sleep ends on the label's minute."""
    for now in (T, T + 17, T + 29, T + 31, T + 59):
        wake_at = core.predict_wake(now, 3600)
        sleep_at = now + core.REFRESH_S + core.SETTLE_S + late_s
        woke = sleep_at + core.sleep_for_s(wake_at, sleep_at, 3600)
        assert abs(woke - wake_at) < 1  # whole seconds: the badge's time.time() is an int
        # the label: the local minute it wakes in (rounded: never more than 30 s off the hour after sleeping)
        assert abs(woke - sleep_at - 3600) <= 30 + abs(late_s)


def test_sleep_falls_back_to_the_interval():
    assert core.sleep_for_s(None, T, 3600) == 3600  # no label (a failed wake, Charge me)
    assert core.sleep_for_s(T + 600, T, 3600) == 3600  # label long past: it sat in a menu
    assert core.sleep_for_s(T + 3600 * 3, T, 3600) == 3600  # nonsense
    assert core.sleep_for_s(T + 3590, T, 3600) == 3590
    assert core.sleep_for_s(T + 3700, T, 3600) == 3700
    assert core.sleep_for_s(T + 100, T, 120) == 100  # a short dev interval works the same way


def test_label_minute_matches_the_local_wake_time():
    off = -5 * 3600  # any offset: the label is local time (X-Utc-Offset)
    wake_at = core.predict_wake(T, 3600, 60)
    local = time.gmtime(wake_at + off)
    text = core.status_text({"usb": True, "pct": None}, tuple(local))
    assert text.endswith(core.fmt_clock(tuple(local))) and local.tm_sec == 0


# ---------------------------------------------------------------- corner and drawing


def test_corner_header():
    assert core.corner_or_default("bl") == "bl"
    assert core.corner_or_default(" BR ") == "br"
    for bad in (None, "", "middle", "top right"):
        assert core.corner_or_default(bad) == "tr"


@pytest.mark.parametrize("corner", core.CORNERS)
def test_label_rect_in_its_corner(corner):
    w, h = core.label_size("100% " + DOT + " next 12:44 PM")
    x, y, rw, rh = core.label_rect(corner, w, h)
    m = core.LABEL_MARGIN
    assert (rw, rh) == (w, h)
    assert x == (m if corner[1] == "l" else W - m - w)
    assert y == (m if corner[0] == "t" else H - m - h)
    # above the "Bridge unreachable" strip when it's drawn
    x2, y2, _, _ = core.label_rect(corner, w, h, core.STATUS_LINE_H)
    assert y2 == (y if corner[0] == "t" else y - core.STATUS_LINE_H)
    assert y2 + h <= H - core.STATUS_LINE_H


def test_widest_label_fits_the_bridges_box():
    """The bridge picks the corner for a STATUS_W x STATUS_H box (bridge/badge_bridge/frame.py)."""
    widest = max((core.label_size(core.status_text({"usb": False, "pct": 100}, tm(hh, mm)))
                  for hh in range(24) for mm in range(60)), key=lambda s: s[0])
    usb = max(core.label_size(core.status_text({"usb": True, "pct": None}, tm(hh, mm)))[0]
              for hh in range(24) for mm in range(60))
    assert widest[0] <= 400 and usb <= 400 and widest[1] <= 44
    assert core.LABEL_SCALE * core.GLYPH_ROWS >= 16  # 2-3x the 8 px font


def pixel(plane, x, y):
    return plane[y * ROW + (x >> 3)] >> (7 - (x & 7)) & 1


def inked(text, corner="tr", bottom=0):
    """Draw onto a red-and-black frame (every bit set: what a label must cover)."""
    black = bytearray(b"\xff" * core.PLANE_BYTES)
    red = bytearray(b"\xff" * core.PLANE_BYTES)
    rect = core.draw_label(black, red, text, corner, bottom)
    return black, red, rect


@pytest.mark.parametrize("corner", core.CORNERS)
def test_label_is_black_on_white_inside_the_frame(corner):
    text = "87% " + DOT + " next 3:05 PM"
    black, red, (x, y, w, h) = inked(text, corner)
    assert 0 <= x and x + w <= W and 0 <= y and y + h <= H
    inside = [(pixel(black, xx, yy), pixel(red, xx, yy)) for yy in range(y, y + h) for xx in range(x, x + w)]
    assert set(inside) == {(0, 0), (1, 0)}  # white and black only: never red, never gray
    ink = sum(b for b, _ in inside)
    assert 0.1 < ink / len(inside) < 0.5
    # nothing outside the box changed
    for xx, yy in ((x - 1, y), (x + w, y + h - 1), (x, y - 1), (x + w - 1, y + h)):
        if 0 <= xx < W and 0 <= yy < H:
            assert pixel(black, xx, yy) == pixel(red, xx, yy) == 1
    out_b = sum(bin(v).count("1") for v in black)
    assert out_b == W * H - len(inside) + ink


def test_the_ink_spells_the_text():
    """Read the font columns back out of the black plane: they are the text's, scaled."""
    text = "USB " + DOT + " next 12:58 AM"
    black, _, (x, y, w, h) = inked(text, "bl")
    s, p = core.LABEL_SCALE, core.LABEL_PAD
    cols = core.text_columns(text)
    assert w == len(cols) * s + 2 * p
    for c, bits in enumerate(cols):
        for r in range(core.GLYPH_ROWS):
            for dx in range(s):
                for dy in range(s):
                    assert pixel(black, x + p + c * s + dx, y + p + r * s + dy) == (bits >> r & 1)
    # the padding is white
    assert not any(pixel(black, x + i, y + j) for i in range(w) for j in range(p))


def test_status_line_and_label_coexist():
    """Bottom corners move up past the 20 px strip; the strip's rows stay the strip's."""
    text = "87% " + DOT + " next 3:05 PM"
    black, red, (x, y, w, h) = inked(text, "br", core.STATUS_LINE_H)
    assert y + h == H - core.LABEL_MARGIN - core.STATUS_LINE_H
    for yy in range(H - core.STATUS_LINE_H, H):
        assert pixel(black, x + 5, yy) == 1  # untouched (the app draws the strip there)


def test_grab_and_put_restore_the_photo():
    import random
    rnd = random.Random(1)
    black = bytearray(rnd.getrandbits(8) for _ in range(core.PLANE_BYTES))
    red = bytearray(rnd.getrandbits(8) for _ in range(core.PLANE_BYTES))
    before = (bytes(black), bytes(red))
    text = "5% " + DOT + " next 11:11 AM"
    for corner in core.CORNERS:
        w, h = core.label_size(text)
        rect = core.label_rect(corner, w, h)
        saved = core.grab((black, red), rect)
        assert core.draw_label(black, red, text, corner) == rect
        assert (bytes(black), bytes(red)) != before
        core.put((black, red), rect, saved)
        assert (bytes(black), bytes(red)) == before


@pytest.mark.parametrize("x,w", [(0, 1), (3, 2), (7, 2), (8, 8), (5, 20), (12, 361), (W - 3, 3), (W - 20, 40)])
def test_fill_rect_bits(x, w):
    plane = bytearray(core.PLANE_BYTES)
    core.fill_rect(plane, x, 2, w, 3, True)
    for yy in range(6):
        for xx in range(W):
            want = 1 if (x <= xx < x + w and 2 <= yy < 5) else 0
            assert pixel(plane, xx, yy) == want, (xx, yy)
    core.fill_rect(plane, x, 2, w, 3, False)
    assert not any(plane)


# ---------------------------------------------------------------- the header, through the client


@pytest.fixture(scope="module")
def server():
    srv = stub.make_server("127.0.0.1", 0, "t0ken")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield "http://127.0.0.1:%d" % srv.server_address[1]
    srv.shutdown()
    srv.server_close()


def test_request_reads_the_status_corner(server):
    black, red = bytearray(core.PLANE_BYTES), bytearray(core.PLANE_BYTES)
    seen = set()
    for _ in range(len(stub.FRAMES)):
        res = core.request(server, "t0ken", "GET", core.frame_path("next", "84"), black, red)
        name = res["id"].rsplit("-", 1)[0]
        assert res["corner"] == stub.STATUS_CORNERS[name]
        seen.add(res["corner"])
    assert len(seen) > 1


def test_log_has_the_next_wake():
    i = core.LOG_FIELDS.index("next")
    assert core.LOG_FIELDS[:i] == core.LOG_FIELDS[:core.LOG_FIELDS.index("led_ms") + 1]  # after F1's
    cols = core.csv_line({"wake": "timer", "next": "2026-12-21T15:05:00"}).rstrip("\n").split(",")
    assert cols[i] == "2026-12-21T15:05:00"
