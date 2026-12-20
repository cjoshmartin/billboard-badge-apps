# O1 update guard: keep these lines first (apps/_remote.py checks for them).
_fw = None
try:
    import os
    try:
        os.stat("/upd/state.json")
        _go = True
    except OSError:
        _go = False
    if _go:
        import fwguard
        _fw = fwguard.boot()
except Exception as _e:
    print("fwguard:", repr(_e))

# This file is executed on every boot (including wake-boot from deepsleep)
#import esp
#esp.osdebug(None)
#import webrepl
#webrepl.start()

# This repo's changes here: the update guard above (O1; it must stay first),
# and this (Photos, F1): when a button wakes the badge from deep sleep, light
# the LED bar in that button's colour at once, before main.py's ~5 s of
# imports, at the brightness /data/photos_led names (O1; 8 if it's missing).
# User B green, BOOT red, Menu - white (as apps/_photos_core.py's PRESS_COLORS).
# Timer wakes and resets: nothing. Kept tiny and never raises.
# BOOT_LED = (time.ticks_ms(), colour) for the log.
try:
    import machine
    if machine.reset_cause() == machine.DEEPSLEEP_RESET and machine.wake_reason() == machine.EXT1_WAKE:
        _s = machine.mem32[0x600080E4]  # RTC_CNTL_EXT_WAKEUP1_STATUS_REG: which pin
        _c = (0, 6, 0) if _s & 0x10000 else (8, 0, 0) if _s & 0x1 else (4, 4, 4) if _s & 0x8000 else None
        try:  # O1: the LED brightness setting (8 = as is), written by the Photos app
            with open("/data/photos_led") as _f:
                _b = int(_f.read())
            _c = tuple((x * _b + 7) // 8 for x in _c) if _c and _b > 0 else None
        except (OSError, ValueError):
            pass
        if _c:
            import neopixel
            import time
            machine.Pin(38, hold=False)  # Photos holds the LED data line low through sleep
            _np = neopixel.NeoPixel(machine.Pin(38), 8)
            _np.fill(_c)
            _np.write()
            BOOT_LED = (time.ticks_ms(), _c)
            del _np
        del _s, _c
except Exception as _e:
    print("boot.py:", _e)
