"""On the badge: deep-sleep as Photos does, but with one wake pin's RTC pad
pulled DOWN instead of up, so the chip wakes at once through the real ext1
path, as if that button had been pressed (and held through the boot).

No finger needed: this is how A1 checked the B, BOOT and Menu - wakes.

    BADGE_WHO=me .venv/bin/python tools/badge.py run --timeout 5 \
        -c "$(sed 's/^PIN = .*/PIN = 16/' my_apps/photos/tests/board_fake_wake.py)"
    # the USB port drops and comes back; then read /data/photos_log.csv

PIN: 16 (User B), 0 (BOOT) or 15 (Menu -). The other two get pull-ups, as in
Photos' own sleep. A timer of 120 s is armed too, in case nothing fires. The
status LED, LED data line and panel power are held low through sleep, as Photos
does, so boot.py has to release the LED line to light the bar (F1).

Wake to first LED (F1): the RTC keeps time through deep sleep, so this writes
time.time_ns() to STAMP just before sleeping; after the wake, with the badge
still up (catch it, or "stay_awake": true), compare it with boot.py's BOOT_LED:

    import __main__, time
    t, tk = time.time_ns(), time.ticks_ms()
    s = int(open("/data/fake_wake_ns").read())
    print(__main__.BOOT_LED, (t - (tk - __main__.BOOT_LED[0]) * 1000000 - s) // 1000000, "ms")
"""

import esp32
import machine
import time
from machine import Pin, mem32

PIN = 16
STAMP = "/data/fake_wake_ns"  # None: don't write it
PAD = {0: 0x60008484, 15: 0x600084C0, 16: 0x600084C4}
RUE, RDE = 1 << 27, 1 << 28

pins = [Pin(n, Pin.IN, Pin.PULL_UP) for n in (0, 15, 16)]
esp32.wake_on_ext1(pins=pins, level=esp32.WAKEUP_ALL_LOW)
for n, reg in PAD.items():
    v = mem32[reg] & ~(RUE | RDE)
    mem32[reg] = v | (RDE if n == PIN else RUE)
Pin(1, Pin.OUT, value=1, hold=True)  # status LED, active low: off
Pin(38, Pin.OUT, value=0, hold=True)  # LED bar data
Pin(48, Pin.OUT, value=0, hold=True)  # panel power enable
esp32.gpio_deep_sleep_hold(True)
print("fake wake on GPIO%d" % PIN)
time.sleep_ms(100)
if STAMP:
    with open(STAMP, "w") as f:
        f.write(str(time.time_ns()))
machine.deepsleep(120000)
