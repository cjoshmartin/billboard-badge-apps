"""F1: the LED bar's feedback on a press. The colours, the progress steps, the
log's new column, and firmware/badge/boot.py run on CPython with a fake
machine and neopixel."""

import sys
import time
import types
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "badge"))
import _photos_core as core  # noqa: E402

BOOT_PY = HERE.parents[2] / "firmware" / "badge" / "boot.py"

GREEN, BLUE, RED, WHITE = (0, 6, 0), (0, 0, 8), (8, 0, 0), (4, 4, 4)

# ---------------------------------------------------------------- colours


def test_press_colours():
    assert core.press_color("b") == GREEN  # next
    assert core.press_color("a") == BLUE  # previous
    assert core.press_color("boot") == RED  # report
    assert core.press_color("menu_minus") == WHITE
    for kind in ("timer", "reset", "power_on", "menu", "button"):
        assert core.press_color(kind) is None, kind  # no LEDs: battery


def test_colours_are_modest():
    for c in core.PRESS_COLORS.values():
        assert max(c) <= 8 and sum(c) <= 12  # on battery; the stock menu uses 1 to 3


# ---------------------------------------------------------------- progress


def test_progress_steps():
    assert core.progress_lit("start") == 1
    assert core.progress_lit("wifi") == 2
    assert core.progress_lit("download") == 3
    assert core.progress_lit("refresh", 0) == 4
    # the step's own time doesn't move the steps before the refresh
    assert core.progress_lit("wifi", 20000) == 2


def test_refresh_fills_the_bar_before_it_ends():
    seen = [core.progress_lit("refresh", ms) for ms in range(-100, 60000, 250)]
    assert seen == sorted(seen)  # never goes back
    assert core.progress_lit("refresh", -5) == 4
    assert core.progress_lit("refresh", 7999) == 4
    assert core.progress_lit("refresh", 8000) == 5
    assert core.progress_lit("refresh", 16000) == 6
    assert core.progress_lit("refresh", 31999) == 7
    # all 8 before the shortest refresh measured on this panel (34.2 s) ends
    assert core.progress_lit("refresh", 32000) == 8
    assert core.progress_lit("refresh", 34200) == 8
    assert core.progress_lit("refresh", 150000) == 8  # a slow refresh stays full


def test_progress_frame_blinks_the_leading_led():
    on = core.progress_frame(GREEN, 3, True)
    off = core.progress_frame(GREEN, 3, False)
    assert len(on) == len(off) == core.NUM_LEDS == 8
    assert on == [GREEN] * 3 + [core.OFF] * 5
    assert off == [GREEN] * 2 + [core.OFF] * 6
    assert core.progress_frame(RED, 8, True) == [RED] * 8
    assert core.progress_frame(RED, 1, False) == [core.OFF] * 8


# ---------------------------------------------------------------- the log


def test_log_has_led_ms_after_the_older_columns():
    # led_ms came with F1, after rssi; S1 added "next" after it
    assert core.LOG_FIELDS.index("led_ms") == core.LOG_FIELDS.index("rssi") + 1
    assert core.LOG_HEADER == ",".join(core.LOG_FIELDS) + "\n"
    cols = core.csv_line({"wake": "b", "led_ms": 512}).rstrip("\n").split(",")
    assert cols[core.LOG_FIELDS.index("led_ms")] == "512" and len(cols) == len(core.LOG_FIELDS)


def test_old_log_header_is_replaced():
    old = ",".join(core.LOG_FIELDS[:-1]) + "\n"
    lines = [old, "2026-12-20T22:00:00,timer,next,ok\n"]
    assert core.with_header(lines) == [core.LOG_HEADER, lines[1]]
    new = [core.LOG_HEADER, lines[1]]
    assert core.with_header(new) is new
    assert core.with_header([]) == [core.LOG_HEADER]


# ---------------------------------------------------------------- boot.py


class _Mem:
    def __init__(self, value):
        self.value = value

    def __getitem__(self, addr):
        assert addr == core.EXT1_STATUS_REG
        return self.value


def run_boot_py(monkeypatch, reset_cause, wake_reason, ext1=0, broken_neopixel=False, files=None,
                modules=None):
    """Run firmware/badge/boot.py as the badge would; return (globals, calls).
    files: {badge path: text} boot.py may open (O1: /data/photos_led);
    modules: extra fake modules (O1: fwguard)."""
    calls = []

    class Pin:
        OUT = 3

        def __init__(self, n, *args, **kw):
            calls.append(("pin", n, kw))

    machine = types.ModuleType("machine")
    machine.DEEPSLEEP_RESET = core.DEEPSLEEP_RESET
    machine.EXT1_WAKE = core.EXT1_WAKE
    machine.reset_cause = lambda: reset_cause
    machine.wake_reason = lambda: wake_reason
    machine.mem32 = _Mem(ext1)
    machine.Pin = Pin

    class NeoPixel:
        def __init__(self, pin, n):
            if broken_neopixel:
                raise OSError("RMT")
            calls.append(("neopixel", n))

        def fill(self, c):
            calls.append(("fill", c))

        def write(self):
            calls.append(("write",))

    neopixel = types.ModuleType("neopixel")
    neopixel.NeoPixel = NeoPixel
    fake_time = types.ModuleType("time")
    fake_time.__dict__.update(time.__dict__)
    fake_time.ticks_ms = lambda: 431

    monkeypatch.setitem(sys.modules, "machine", machine)
    monkeypatch.setitem(sys.modules, "neopixel", neopixel)
    monkeypatch.setitem(sys.modules, "time", fake_time)
    for name, mod in (modules or {}).items():
        monkeypatch.setitem(sys.modules, name, mod)
    g = {"__name__": "__main__"}
    if files is not None:
        import io

        def fake_open(path, *a, **kw):
            if path not in files:
                raise OSError(2, "no such file", path)
            return io.StringIO(files[path])

        g["open"] = fake_open
    exec(compile(BOOT_PY.read_text(), str(BOOT_PY), "exec"), g)
    monkeypatch.undo()
    return g, calls


@pytest.mark.parametrize("ext1", [1 << 16, 1 << 0, 1 << 15, (1 << 16) | 1, (1 << 15) | 1])
def test_boot_py_lights_the_waking_buttons_colour(monkeypatch, ext1):
    g, calls = run_boot_py(monkeypatch, core.DEEPSLEEP_RESET, core.EXT1_WAKE, ext1)
    kind = core.wake_kind(core.DEEPSLEEP_RESET, core.EXT1_WAKE, ext1)
    color = core.press_color(kind)  # boot.py's table matches the app's
    assert calls == [("pin", 38, {"hold": False}), ("pin", 38, {}), ("neopixel", 8),
                     ("fill", color), ("write",)]
    assert g["BOOT_LED"] == (431, color)


@pytest.mark.parametrize("rc,wr,ext1", [
    (core.DEEPSLEEP_RESET, core.TIMER_WAKE, 0),  # the hourly wake: battery
    (core.DEEPSLEEP_RESET, core.TIMER_WAKE, 1 << 16),  # a stale status
    (core.DEEPSLEEP_RESET, core.EXT1_WAKE, 0),  # no pin recorded
    (core.PWRON_RESET, 0, 1 << 16),
    (core.HARD_RESET, 0, 0),
    (core.SOFT_RESET, 0, 1 << 0),
])
def test_boot_py_leaves_the_leds_alone(monkeypatch, rc, wr, ext1):
    g, calls = run_boot_py(monkeypatch, rc, wr, ext1)
    assert calls == []
    assert "BOOT_LED" not in g


def test_boot_py_never_raises(monkeypatch, capsys):
    g, calls = run_boot_py(monkeypatch, core.DEEPSLEEP_RESET, core.EXT1_WAKE, 1 << 16,
                           broken_neopixel=True)
    assert "BOOT_LED" not in g
    assert "boot.py: RMT" in capsys.readouterr().out
