"""On the badge (M1): run a reset wake as main.py does and watch for the app
switcher's menu opening. Every change on the two menu buttons' pins, as the
button scan reads them, is printed with the time since boot, and so is every
change between Photos and the menu. Where Photos would deep-sleep it stops
instead (the badge stays at the REPL for the next run); if the menu is still
up STUCK_S after the start, it stops and says so.

    BADGE_WHO=me .venv/bin/python tools/badge.py run --timeout 300 \\
        my_apps/photos/tests/board_menu_watch.py

`run` hard-resets the badge first, so this is the same reset wake that
tools/install.py's reset starts (reset_cause SOFT_RESET -> "reset"), with the
real settings from /data/photos.json. Ends with KeyboardInterrupt either way
(not SystemExit: that soft-reboots the REPL with LVGL up).

PRESS: (seconds after the start, GPIO, ms) presses made by pulling the pin
low (the internal pull-down beats nothing: the buttons have no external
pull-up), for example ((70, 15, 300),) for Menu - in the awake window.
IDLE_MS replaces lib/app_switcher.MENU_IDLE_MS (3 min) for a shorter check of
the idle menu going back to Photos.
"""

import asyncio as aio
import time

import machine
from machine import mem32

STUCK_S = 200  # a reset wake: ~5 s boot, ~45 s picture, 60 s window, then sleep
PRESS = ()
IDLE_MS = None

T0 = time.ticks_ms()
RTC_PAD15 = 0x600084C0  # RTC_IO_XTAL_32P_PAD_REG: GPIO15's RTC side


def iomux(n):
    return 0x60009004 + 4 * n  # IO_MUX_GPIOn_REG


def pads(tag):
    r = mem32[RTC_PAD15]
    print("[watch] %s: GPIO15 rtc RUE=%d RDE=%d MUX_SEL=%d, io_mux WPU=%d WPD=%d; GPIO40 io_mux WPU=%d WPD=%d" % (
        tag, r >> 27 & 1, r >> 28 & 1, r >> 19 & 1, mem32[iomux(15)] >> 8 & 1, mem32[iomux(15)] >> 7 & 1,
        mem32[iomux(40)] >> 8 & 1, mem32[iomux(40)] >> 7 & 1))


import lib.app_switcher as sw  # noqa: E402  (imports Photos: _release_holds runs)
from lib import button  # noqa: E402
from lib.epd import display  # noqa: E402
from lib.led_bar import leds  # noqa: E402

pads("after the imports")
print("[watch] reset_cause", machine.reset_cause())

from apps import photos  # noqa: E402

s = sw.switcher
if IDLE_MS is not None and hasattr(sw, "MENU_IDLE_MS"):
    sw.MENU_IDLE_MS = IDLE_MS
lows = {}


def watch(b):
    scan = b.scan
    state = {"v": None, "at": 0}

    def traced():
        scan()
        if b.value != state["v"]:
            now = time.ticks_ms()
            if state["v"] is not None:
                lows[b.name] = lows.get(b.name, 0) + (1 if b.value else 0)
                print("[watch] %7d ms %s %s%s" % (
                    now, b.name, "DOWN" if b.value else "up",
                    "" if b.value else " after %d ms" % time.ticks_diff(now, state["at"])))
            state["v"], state["at"] = b.value, now

    b.scan = traced


for _b in (button.MenuMinus, button.MenuPlus):
    watch(_b)


class _NoSleep:
    def __getattr__(self, name):
        return getattr(machine, name)

    def deepsleep(self, ms=None):
        print("[watch] %d ms: Photos would deep-sleep now, timer %s; menu presses seen %s"
              % (time.ticks_ms(), ms, lows))
        raise KeyboardInterrupt


photos.machine = _NoSleep()


async def watcher():
    last = None
    while True:
        state = "menu" if s.selecting_mode else s.apps[s.active_idx].name
        if state != last:
            print("[watch] %7d ms: %s" % (time.ticks_ms(), state))
            last = state
        if time.ticks_diff(time.ticks_ms(), T0) > STUCK_S * 1000:
            pads("at the end")
            print("[watch] STUCK: still %s after %d s; menu presses seen %s" % (state, STUCK_S, lows))
            raise KeyboardInterrupt
        await aio.sleep_ms(100)


async def presser():
    for at, pin, ms in PRESS:
        while time.ticks_diff(time.ticks_ms(), T0) < at * 1000:
            await aio.sleep_ms(50)
        print("[watch] %7d ms: pressing GPIO%d for %d ms" % (time.ticks_ms(), pin, ms))
        machine.Pin(pin, machine.Pin.IN, machine.Pin.PULL_DOWN)
        await aio.sleep_ms(ms)
        machine.Pin(pin, machine.Pin.IN, machine.Pin.PULL_UP)


async def main():
    aio.create_task(button.scan())
    aio.create_task(display.run())
    aio.create_task(leds.update())
    aio.create_task(watcher())
    aio.create_task(presser())
    await s.arun()


try:
    aio.run(main())
finally:
    pads("at the end")
