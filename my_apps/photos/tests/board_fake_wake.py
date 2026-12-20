"""On the badge: deep-sleep as Photos does, but with one wake pin's RTC pad
pulled DOWN instead of up, so the chip wakes at once through the real ext1
path, as if that button had been pressed (and held through the boot).

No finger needed: this is how A1 checked the B, BOOT and Menu - wakes.

    BADGE_WHO=me .venv/bin/python tools/badge.py run --timeout 5 \
        -c "$(sed 's/^PIN = .*/PIN = 16/' my_apps/photos/tests/board_fake_wake.py)"
    # the USB port drops and comes back; then read /data/photos_log.csv

PIN: 16 (User B), 0 (BOOT) or 15 (Menu -). The other two get pull-ups, as in
Photos' own sleep. A timer of 120 s is armed too, in case nothing fires.
"""

import esp32
import machine
import time
from machine import Pin, mem32

PIN = 16
PAD = {0: 0x60008484, 15: 0x600084C0, 16: 0x600084C4}
RUE, RDE = 1 << 27, 1 << 28

pins = [Pin(n, Pin.IN, Pin.PULL_UP) for n in (0, 15, 16)]
esp32.wake_on_ext1(pins=pins, level=esp32.WAKEUP_ALL_LOW)
for n, reg in PAD.items():
    v = mem32[reg] & ~(RUE | RDE)
    mem32[reg] = v | (RDE if n == PIN else RUE)
print("fake wake on GPIO%d" % PIN)
time.sleep_ms(100)
machine.deepsleep(120000)
