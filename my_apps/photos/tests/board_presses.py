"""On the badge: run the app switcher with Photos active, as main.py does, and
"press" buttons by pulling their pins low for 300 ms (the internal pull-down
beats nothing: none of the buttons has an external pull-up).

No finger needed: this is how A1 checked User A in the awake window, and that
Menu +/- hands over to the switcher (and then Photos doesn't sleep).

    BADGE_WHO=me .venv/bin/python tools/badge.py run --timeout 400 \
        -c "$(sed -e 's/^WAKE = .*/WAKE = "b"/' \
                  -e 's/^PRESSES = .*/PRESSES = ((55, 39), (130, 0))/' \
                  my_apps/photos/tests/board_presses.py)"

WAKE: the wake Photos starts with ("b", "boot", "reset", ...). PRESSES:
(seconds after the start, GPIO): 39 User A, 16 User B, 0 BOOT, 40 and 15 the
menu buttons. When the app's awake window runs out it deep-sleeps for real
(the port drops, which ends this command with a serial error).

FAKE_BATTERY replaces the battery reading; FAKE_SLEEP stops where it would
deep-sleep instead (the pins it held stay held until the next reset).

TRACE_LEDS prints the LED bar every time it changes (F1: you can't see the
LEDs from here): "[leds] <ms since start> r.g.b:r.g.b:..." for the 8 LEDs, left
to right. SETTINGS replaces keys of /data/photos.json for this run, for example
{"url": "http://<mac-lan-ip>:8766"} to fetch from bridge/stub_server.py, so a
BOOT press reports a synthetic frame instead of a real photo.
"""

import asyncio as aio
import time

from machine import Pin

import lib.app_switcher as sw
from lib.button import scan
from lib.epd import display
from lib.led_bar import leds

WAKE = "b"
PRESSES = ((55, 39),)
FAKE_BATTERY = None  # e.g. {"mv": 3650, "pct": 4, "usb": False} to try "Charge me"
FAKE_SLEEP = False  # True: stop where it would deep-sleep (then tools/badge.py fbdump)
TRACE_LEDS = False  # True: print the LED bar whenever it changes
SETTINGS = {}  # e.g. {"url": "http://<mac-lan-ip>:8766", "stay_awake": False}

from apps import photos

if TRACE_LEDS:
    _np = leds.leds
    _np_write = _np.write
    _t0 = time.ticks_ms()
    _last = [None]

    def _traced_write():
        _np_write()
        now = str(leds)
        if now != _last[0]:
            _last[0] = now
            print("[leds] %6d %s" % (time.ticks_diff(time.ticks_ms(), _t0), now))

    _np.write = _traced_write
if SETTINGS:
    _load_settings = photos.load_settings

    def _settings():
        s = _load_settings()
        s.update(SETTINGS)
        return s

    photos.load_settings = _settings
if FAKE_BATTERY is not None:
    photos.read_battery = lambda: FAKE_BATTERY
if FAKE_SLEEP:
    import machine as _machine

    class _NoSleep:
        def __getattr__(self, name):
            return getattr(_machine, name)

        def deepsleep(self, ms=None):
            print("[harness] would deep-sleep, timer", ms)
            raise KeyboardInterrupt  # not SystemExit: that soft-reboots the REPL

    photos.machine = _NoSleep()

s = sw.switcher
app = [a for a in s.apps if a.name == "Photos"][0]
s.active_idx = s.selection_idx = s.apps.index(app)
s.selecting_mode = False
app.launched = True
app.boot_wake = WAKE


async def presser():
    t0 = time.ticks_ms()
    for at, pin in PRESSES:
        while time.ticks_diff(time.ticks_ms(), t0) < at * 1000:
            await aio.sleep_ms(50)
        print("[harness] press GPIO%d at %d s" % (pin, at))
        Pin(pin, Pin.IN, Pin.PULL_DOWN)
        await aio.sleep_ms(300)
        Pin(pin, Pin.IN, Pin.PULL_UP)


async def watcher():
    last = None
    while True:
        state = "menu" if s.selecting_mode else s.apps[s.active_idx].name
        if state != last:
            print("[harness] %d s: %s" % (time.ticks_ms() // 1000, state))
            last = state
        await aio.sleep_ms(200)


async def main():
    aio.create_task(scan())
    aio.create_task(display.run())
    aio.create_task(leds.update())
    aio.create_task(presser())
    aio.create_task(watcher())
    await s.arun()


aio.run(main())
