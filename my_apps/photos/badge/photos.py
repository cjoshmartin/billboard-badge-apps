"""Photos: a photo frame. Wakes, fetches a frame from the bridge, shows it, sleeps.

Settings: /data/photos.json (from the gitignored secrets/photos.json)
    {"url": "http://<mac-lan-ip>:8765", "token": "...",
     "interval_s": 3600,     timer wake (D-7)
     "awake_s": 60,          awake window after a button wake (D-19)
     "stay_awake": false,    dev: never deep-sleep, run the timer in-process
     "gray": true,           ask for gray (panel=b1) frames if the panel says it can
     "badge": "photo-frame", optional: the bridge keeps a per-badge history
     "led_brightness": 8,    the LED bar, 0..64 (O1)
     "low_battery": 10,      the "Charge me" level, %
     "status_label": true,   the "87% · next 3:05 PM" label (S1)
     "check_every": 1}       read remote/badge.json on every Nth timer wake (O1)

Remote settings and updates (O1): remote/badge.json on GitHub can override
the settings above except url, token, badge, gray, stay_awake and timeout_s,
force a clean redraw ("refresh") and pick the release ("firmware"; absent:
follow the latest, R1). The app reads it (apps/_remote.py) right after Wi-Fi,
before the frame, on button wakes and every check_every-th timer wake.
/fwguard.py swaps an update in and rolls it back if it doesn't finish 2
wakes; this app's _finish() confirms it. The log's fw column is the version.

Wakes (D-8, D-12), see _photos_core.ACTIONS:
    timer                -> GET /frame?dir=next, then sleep straight away
    User B (GPIO16)      -> dir=next          \
    BOOT (GPIO0)         -> POST /report?id=  |  then 60 s awake, one dim LED:
    power-on / reset     -> dir=current       /  A = prev, B = next, BOOT = report
    Menu - (GPIO15)      -> the app switcher's menu, no sleep
    menu idle 3 min      -> dir=current, then sleep straight away (M1)
User A (GPIO39) and Menu + (GPIO40) aren't RTC pins and can't wake the chip.

LED bar (F1): boot.py lights it in the waking button's colour (B green, BOOT
red, Menu - white) about 0.7 s after the press. This app then turns it
into a progress bar in that colour (1 LED at the start, 2 joining Wi-Fi, 3
downloading, then 4 to 8 across the refresh) and turns it off when the picture
is up. A press while awake flashes the whole bar in its colour (A blue) first.
Timer wakes keep the driver's own refresh blink.

Status label (S1): every picture gets "87% · next 3:05 PM" (battery, or USB,
and when the next timer wake comes) in black on white in a corner, drawn into
the planes before display.update(), so it costs no refresh. The bridge names
the corner (X-Status-Corner, clear of faces and the names label; top right
without it). The app then sleeps until exactly that minute.

Deep sleep only happens from this app's arun(), so only while Photos is the
active app. The switcher's menu keeps the badge awake, so when the menu came
from Photos and sits untouched for 3 minutes, the switcher hands the screen
back (on_menu_idle) and Photos sleeps again (M1). A menu press while Photos
runs is a line in the log (on_menu_open). A failure keeps the picture, blinks the LED bar red and tries again
at the next wake; on the 3rd failure in a row the last frame (cached in
/data/photos_frame.bin) is redrawn with a status line. Every cycle is a line in
/data/photos_log.csv. Under 10 % battery: "Charge me" and no timer.
"""

import asyncio as aio
import gc
import json
import os
import sys
import time

import esp32
import machine
import network
from machine import ADC, Pin, mem32

from apps import _photos_core as core
from apps.base_app import BaseApp
from lib.button import PRESSED_READ, Boot, MenuMinus, MenuPlus, UserA, UserB
from lib.epd import display
from lib.led_bar import NUM_LEDS, leds

SETTINGS_FILE = "/data/photos.json"
WLAN_FILE = "/data/wlan_credentials.json"
LOG_FILE = "/data/photos_log.csv"
CACHE_FILE = "/data/photos_frame.bin"
NOGRAY_FILE = "/data/photos_nogray"  # written when a gray refresh failed: no more gray

LED_FILE = "/data/photos_led"  # the LED brightness for boot.py (O1); absent = 8

# Remote reads cost REMOTE_COST (measured on the badge, docs/handoffs/O1.md):
# timer wakes read remote/badge.json every CHECK_EVERY-th time, button wakes always
CHECK_EVERY = 1
DEFAULTS = {"interval_s": 3600, "awake_s": 60, "stay_awake": False, "timeout_s": 20,
            "gray": True, "badge": None, "led_brightness": core.LED_LEVEL,
            "low_battery": core.LOW_PCT, "status_label": True, "check_every": CHECK_EVERY,
            "remote_branch": None, "remote_off": False}
JOIN_TIMEOUT_MS = 15000
REFRESH_TIMEOUT_MS = 150000  # a mixed refresh takes ~35 s plus its gray passes

BATT_SENSE_PIN = 14
STATUS_LED_PIN = 1  # active low
LED_DATA_PIN = 38
EPD_PWR_PIN = 48
HELD_PINS = (STATUS_LED_PIN, LED_DATA_PIN, EPD_PWR_PIN)

AWAKE_LED = NUM_LEDS - 1
AWAKE_LED_COLOR = (0, 0, 3)
FAIL_COLOR = (8, 0, 0)
LED_REWRITE_MS = 1000  # rewrite a lit bar this often: the display driver clears it
DARK = [core.OFF] * NUM_LEDS

RTC_MAX = 2048


def _release_holds():
    """Undo what _deep_sleep() held, first thing after a wake (at import, so it
    happens whichever app the switcher resumes). Only the holds and the RTC pad
    pulls change; pin modes and levels stay as lib/ set them."""
    try:
        esp32.gpio_deep_sleep_hold(False)
        for n in HELD_PINS:
            Pin(n, hold=False)
        for reg in core.PAD_REGS.values():
            mem32[reg] = mem32[reg] & ~(core.PAD_RUE | core.PAD_RDE)
    except Exception as ex:
        print("Photos: release holds:", ex)


def _boot_wake():
    try:
        status = mem32[core.EXT1_STATUS_REG] & core.EXT1_STATUS_MASK
    except Exception:
        status = 0
    return core.wake_kind(machine.reset_cause(), machine.wake_reason(), status)


def _carried_wake(wake):
    """O1: the first boot of a new version, after fwguard's swap and resets,
    carries on as the wake that installed it (boot.py's _fw)."""
    try:
        import __main__

        fw = __main__._fw
        if isinstance(fw, dict) and fw.get("wake") in core.ACTIONS:
            print("Photos: carrying on as the", fw["wake"], "wake that started the update")
            return fw["wake"]
    except Exception:
        pass
    return wake


def _remote():
    """apps/_remote.py, or None (an install without it, or /fwguard.py missing)."""
    try:
        from apps import _remote

        return _remote
    except Exception as ex:
        print("Photos: no remote:", ex)
        return None


def _boot_led_ms():
    """When boot.py lit the bar (ticks_ms since boot), or None. boot.py and
    main.py share __main__'s globals."""
    try:
        import __main__

        return __main__.BOOT_LED[0]
    except Exception:
        return None


def _version():
    """/version.json's semver (R1), or its O1-era ref, for the console."""
    try:
        with open("/version.json") as f:
            d = json.load(f)
        return d.get("version") or d.get("ref")
    except Exception:
        return None


_release_holds()
BOOT_WAKE = _carried_wake(_boot_wake())
BOOT_LED_MS = _boot_led_ms()
print("Photos: boot wake", BOOT_WAKE, "LED at", BOOT_LED_MS, "ms, version", _version())

# While Photos shows its own progress, the display driver's refresh blink (LED
# 0, red) would fight it: run() starts self._blink_red_while_refreshing() for
# every refresh, so an instance attribute takes its place. Other refreshes
# (timer wakes, other apps) still get the driver's blink. lib/ is unchanged.
_APP = None
_driver_blink = display._blink_red_while_refreshing


async def _refresh_blink():
    if _APP is None or _APP.progress is None:
        await _driver_blink()


display._blink_red_while_refreshing = _refresh_blink


# ---------------------------------------------------------------- state


def rtc_state():
    """Kept in RTC memory: survives deep sleep and machine.reset(), not power
    loss or the RESET button (then the bridge's dir=current fills it again)."""
    try:
        raw = machine.RTC().memory()
        d = json.loads(raw) if raw else {}
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def rtc_save(d):
    data = json.dumps(d).encode()
    if len(data) <= RTC_MAX:
        machine.RTC().memory(data)


def load_settings():
    """The badge's own settings: DEFAULTS and /data/photos.json."""
    s = dict(DEFAULTS)
    try:
        with open(SETTINGS_FILE) as f:
            s.update(json.load(f))
    except (OSError, ValueError) as ex:
        print("Photos: no settings:", ex)
    return s


def remote_settings(local, ov=None):
    """The settings in force: the badge's own, with remote/badge.json's
    overrides on top (the last ones read, unless `ov` is given)."""
    R = _remote()
    if R is None:
        return dict(local)
    try:
        return R.effective(local, R.load_cache() if ov is None else ov)
    except Exception as ex:
        print("Photos: remote settings:", ex)
        return dict(local)


def write_led_level(level):
    """boot.py lights the bar before anything is imported: tell it the
    brightness in a file of its own (absent when it's the default)."""
    try:
        level = int(level)
    except (TypeError, ValueError):
        level = core.LED_LEVEL
    try:
        with open(LED_FILE) as f:
            have = int(f.read())
    except (OSError, ValueError):
        have = core.LED_LEVEL
    if have == level:
        return
    try:
        if level == core.LED_LEVEL:
            os.remove(LED_FILE)
        else:
            with open(LED_FILE, "w") as f:
                f.write(str(level))
    except OSError as ex:
        print("Photos: led level:", ex)


def now_tm(utc_offset=0):
    return time.localtime(time.time() + (utc_offset or 0))


def set_rtc(tm):
    y, mo, d, hh, mm, ss = tm
    machine.RTC().datetime((y, mo, d, core.weekday(y, mo, d), hh, mm, ss, 0))


def set_clock(date_header):
    tm = core.parse_http_date(date_header) if date_header else None
    if tm:
        set_rtc(tm)
    return tm is not None


def read_battery():
    """Read before Wi-Fi: GPIO14 is on ADC2."""
    try:
        nic = network.WLAN(network.WLAN.IF_STA)
        if nic.active():
            return None
        adc = ADC(Pin(BATT_SENSE_PIN), atten=ADC.ATTN_11DB)
        vals = sorted(adc.read_uv() for _ in range(16))
        return core.battery_from_uv(vals[len(vals) // 2])
    except Exception as ex:
        print("Photos: battery:", ex)
        return None


def log_row(row):
    try:
        try:
            size = os.stat(LOG_FILE)[6]
        except OSError:
            size = -1
        if size < 0:
            with open(LOG_FILE, "w") as f:
                f.write(core.LOG_HEADER)
        else:
            with open(LOG_FILE) as f:
                old_header = f.readline() != core.LOG_HEADER
            if old_header or size > core.LOG_TRIM_BYTES:
                with open(LOG_FILE) as f:
                    lines = f.readlines()
                with open(LOG_FILE, "w") as f:
                    for line in core.keep_last(core.with_header(lines)):
                        f.write(line)
                del lines
        with open(LOG_FILE, "a") as f:
            f.write(core.csv_line(row))
    except Exception as ex:
        print("Photos: log:", ex)
    print("Photos:", core.csv_line(row).strip())


# ---------------------------------------------------------------- Wi-Fi


def wifi_off():
    try:
        nic = network.WLAN(network.WLAN.IF_STA)
        if nic.active():
            try:
                nic.disconnect()
            except Exception:
                pass
            nic.active(False)
        network.WLAN(network.WLAN.IF_AP).active(False)
    except Exception as ex:
        print("Photos: wifi off:", ex)


async def wifi_on():
    """Join the first network in /data/wlan_credentials.json that answers
    (the http_poller format). Returns the RSSI. Never prints names or keys."""
    try:
        with open(WLAN_FILE) as f:
            creds = json.load(f)
    except (OSError, ValueError):
        raise core.BridgeError("wifi", "no " + WLAN_FILE)
    nic = network.WLAN(network.WLAN.IF_STA)
    nic.active(True)
    for i, c in enumerate(creds):
        try:
            nic.connect(c["ssid"], c["key"])
        except Exception as ex:
            print("Photos: network %d: %r" % (i, ex))
            continue
        t0 = time.ticks_ms()
        while time.ticks_diff(time.ticks_ms(), t0) < JOIN_TIMEOUT_MS:
            if nic.isconnected():
                try:
                    return nic.status("rssi")
                except Exception:
                    return None
            await aio.sleep_ms(50)
        print("Photos: network %d didn't join" % i)
        try:
            nic.disconnect()
        except Exception:
            pass
    raise core.BridgeError("wifi", "no network joined")


# ---------------------------------------------------------------- drawing


def big_text(fb, text, x, y, scale, color=1):
    """framebuf's 8x8 font, `scale` times bigger."""
    import framebuf

    w = 8 * len(text)
    buf = bytearray((w + 7) // 8 * 8)
    small = framebuf.FrameBuffer(buf, w, 8, framebuf.MONO_HLSB)
    small.text(text, 0, 0, 1)
    for yy in range(8):
        for xx in range(w):
            if small.pixel(xx, yy):
                fb.fill_rect(x + xx * scale, y + yy * scale, scale, scale, color)


def draw_charge_me(batt):
    display.clear()
    msg = "Charge me"
    scale = 12
    big_text(display.black, msg, (960 - 8 * scale * len(msg)) // 2, 230, scale)
    display.red.fill_rect(240, 360, 480, 12, 1)
    note = "Battery low (%s%%). Plug in USB. The buttons still wake it." % (
        batt["pct"] if batt else "?")
    display.black.text(note, (960 - 8 * len(note)) // 2, 420, 1)


def draw_status_line(text):
    """A small black-on-white strip along the bottom (white is 00 in both planes)."""
    y = 672 - 20
    display.black.fill_rect(0, y, 960, 20, 0)
    display.red.fill_rect(0, y, 960, 20, 0)
    display.black.text(text[:118], 8, y + 6, 1)


def save_cache():
    with open(CACHE_FILE, "wb") as f:
        f.write(display._framebuffer_black)
        f.write(display._framebuffer_red)


def load_cache():
    try:
        with open(CACHE_FILE, "rb") as f:
            a = f.readinto(display._framebuffer_black)
            b = f.readinto(display._framebuffer_red)
        return a == core.PLANE_BYTES and b == core.PLANE_BYTES
    except OSError:
        return False


def gray_allowed(settings):
    if not (display.supports_grayscale and settings.get("gray", True)):
        return False
    try:
        os.stat(NOGRAY_FILE)
        return False
    except OSError:
        return True


async def refresh(mixed):
    """Queue the framebuffers and wait until the panel is done (the driver
    powers the panel's DC/DC down at the end of every refresh). False if it
    never finished: then the driver's task has died (seen when a gray pass
    times out on BUSY), so start a new one."""
    display.update(mixed=mixed)
    await aio.sleep_ms(100)
    t0 = time.ticks_ms()
    while not display.is_done_updating():
        if time.ticks_diff(time.ticks_ms(), t0) > REFRESH_TIMEOUT_MS:
            break
        await aio.sleep_ms(100)
    else:
        return True
    if not (display._refreshing_hw or display.lock.locked()):
        print("Photos: the display task died, starting a new one")
        display._framebuffer_ready.clear()
        display._display_updated.set()
        aio.create_task(display.run())
    return False


async def display_idle():
    while not display.is_done_updating() or display.lock.locked():
        await aio.sleep_ms(100)


async def blink_fail(level=core.LED_LEVEL):
    """Three red blinks of the whole bar; ends dark."""
    color = core.scale(FAIL_COLOR, level)
    if color is None:
        return
    for _ in range(3):
        leds.fill(color)
        await aio.sleep_ms(200)
        leds.fill((0, 0, 0))
        await aio.sleep_ms(200)


async def _feed_watchdog():
    import fwguard

    while True:
        fwguard.feed()
        await aio.sleep(30)


# ---------------------------------------------------------------- the app


class PhotosApp(BaseApp):
    def __init__(self):
        super().__init__("Photos")
        self.sleep_ms = 50
        self.boot_wake = BOOT_WAKE  # used by the first launch after this boot
        self.boot_led_ms = BOOT_LED_MS  # logged by the first fetch after this boot
        self.local = dict(DEFAULTS)  # the badge's own settings (/data/photos.json)
        self.settings = dict(DEFAULTS)  # with remote/badge.json's overrides (O1)
        self.feeding = False  # O1: feeding fwguard's watchdog after a trial wake finished
        self.task = None
        self.pending = None  # a press while busy: (wake, action), the last one wins
        self.window_until = None  # ticks_ms: end of the awake window, None = sleep when idle
        self.timer_at = None  # stay_awake only: ticks_ms of the in-process "timer wake"
        self.no_timer = False  # low battery: sleep until a button
        self.wake_at = None  # the timer wake the panel's label shows (time.time() seconds)
        # LED bar feedback (F1): [colour, step, ticks the step began] or None
        self.progress = None
        self.flash = None  # (colour, ticks_ms until): a press while awake
        self.led_frame = None  # what this app last wrote to the bar
        self.led_at = 0
        global _APP
        _APP = self

    # ---- the loop the switcher calls while Photos is active

    async def arun(self):
        try:
            await self._step()
        except Exception as ex:
            print("Photos hit an exception", ex)
            sys.print_exception(ex)
            gc.collect()
        await aio.sleep_ms(self.sleep_ms)

    async def _step(self):
        if self.launched:
            self._on_launch()
            self._leds()
            return
        press = self._press()
        busy = self.task is not None and not self.task.done()
        if press:
            self._flash(press[0])
        self._leds()
        if press:
            self._extend_window()
            if busy:
                self.pending = press
                return
            self._start(*press)
            return
        if busy:
            return
        if self.pending:
            p, self.pending = self.pending, None
            self._start(*p)
            return
        if self.window_until is not None:
            if time.ticks_diff(self.window_until, time.ticks_ms()) > 0:
                return
            self.window_until = None
            self._leds()
        if self.settings.get("stay_awake"):
            if self.timer_at is None:
                self.timer_at = time.ticks_add(time.ticks_ms(), self._sleep_s() * 1000)
            elif time.ticks_diff(self.timer_at, time.ticks_ms()) <= 0:
                self.timer_at = None
                self._start("timer", "next")
            return
        await self._deep_sleep()

    def _on_launch(self):
        wake = self.boot_wake or "menu"
        self.boot_wake = None
        # A button still held from the wake mustn't count as a second press
        for b in (UserA, UserB, Boot):
            b.pressed()
        self.local = load_settings()
        self.settings = remote_settings(self.local)
        self._apply_settings()
        self.pending = None
        self.timer_at = None
        self.wake_at = None
        self.progress = self.flash = self.led_frame = None
        print("Photos: launched, wake", wake)
        if core.ACTIONS[wake] == "switcher":
            self._open_switcher()
            return
        self.window_until = None
        if wake in core.INTERACTIVE:
            self._extend_window()
        self._flash(wake)  # boot.py lit the bar already; keep it up a moment
        self._start(wake, core.ACTIONS[wake])

    def _press(self):
        if UserA.pressed():
            return ("a", "prev")
        if UserB.pressed():
            return ("b", "next")
        if Boot.pressed():
            return ("boot", "report")
        return None

    def _apply_settings(self):
        write_led_level(self.settings.get("led_brightness", core.LED_LEVEL))

    def _level(self):
        return self.settings.get("led_brightness", core.LED_LEVEL)

    def _extend_window(self):
        self.window_until = time.ticks_add(time.ticks_ms(), int(self.settings["awake_s"]) * 1000)

    # ---- the LED bar

    def _flash(self, kind):
        color = core.scale(core.press_color(kind), self._level())
        if color:
            self.flash = (color, time.ticks_add(time.ticks_ms(), core.FLASH_MS))

    def _progress(self, step):
        """Move the progress bar on (only for a cycle a button started)."""
        if self.progress is not None:
            self.progress[1] = step
            self.progress[2] = time.ticks_ms()

    def _led_frame(self):
        now = time.ticks_ms()
        if self.flash is not None:
            color, until = self.flash
            if time.ticks_diff(until, now) > 0:
                return [color] * NUM_LEDS
            self.flash = None
        if self.progress is not None:
            color, step, t = self.progress
            lit = core.progress_lit(step, time.ticks_diff(now, t))
            return core.progress_frame(color, lit, (now // core.BLINK_MS) % 2 == 0)
        frame = list(DARK)
        busy = self.task is not None and not self.task.done()
        awake = core.scale(AWAKE_LED_COLOR, self._level())
        if self.window_until is not None and not busy and awake:
            frame[AWAKE_LED] = awake
        return frame

    def _leds(self):
        """Write the bar when it changes. A lit bar is rewritten every second
        too, because the display driver clears it at a refresh's start and end.
        Once this app has left it dark it leaves it alone, so the failure blink
        and the driver's own refresh blink aren't overwritten."""
        if self.progress is None and self.flash is None and self.led_frame is None \
                and self.window_until is None:
            return
        frame = self._led_frame()
        dark = frame == DARK
        if dark and self.led_frame is None:
            return
        now = time.ticks_ms()
        if frame == self.led_frame and time.ticks_diff(now, self.led_at) < LED_REWRITE_MS:
            return
        leds.set(frame)
        self.led_frame = None if dark else frame
        self.led_at = now

    # ---- the switcher's menu (M1)

    def on_menu_idle(self):
        """The switcher's menu, opened from Photos, sat untouched for
        lib/app_switcher.MENU_IDLE_MS: take the screen back. The launch that
        follows redraws the photo (a fresh label) and sleeps, with no awake
        window, so a menu nobody uses can't drain the battery."""
        print("Photos: the menu sat idle, back to Photos")
        self.boot_wake = "menu_idle"
        return True

    def on_menu_open(self, button, held_ms):
        """A menu button opened the switcher while Photos ran: log it (the
        09:02 case in docs/handoffs/M1.md left no trace of what opened it)."""
        pin = {"Menu +": 15, "Menu -": 40}.get(button)
        row = {"time": core.fmt_iso(now_tm(rtc_state().get("utc_off"))), "wake": "menu_press",
               "action": "switcher", "uptime_ms": time.ticks_ms(),
               "result": "menu GPIO%s down %d ms" % (pin, held_ms)}
        busy = self.task is not None and not self.task.done()
        if busy:
            row["result"] += " mid-cycle"
        log_row(row)

    def _open_switcher(self):
        """Menu - woke it: hand over to the switcher's menu, as Menu +/- does."""
        import lib.app_switcher as sw

        s = sw.switcher
        s.selection_idx = s.active_idx
        try:
            s._menu_opened()  # M1: the menu's idle time counts from now
        except AttributeError:
            s.selecting_mode = True
        MenuMinus._pressed_state = PRESSED_READ
        MenuPlus._pressed_state = PRESSED_READ
        row = {"time": core.fmt_iso(now_tm(rtc_state().get("utc_off"))), "wake": "menu_minus",
               "action": "switcher", "result": "menu", "uptime_ms": time.ticks_ms(),
               "led_ms": self.boot_led_ms}
        self.boot_led_ms = None
        batt = read_battery()
        if batt:
            row.update(mv=batt["mv"], pct=batt["pct"], usb=batt["usb"])
        row["fw"] = self._confirm(row)
        log_row(row)
        print("Photos: Menu - wake, opening the app switcher")

    def _start(self, wake, action):
        color = core.scale(core.press_color(wake), self._level())
        self.progress = [color, "start", time.ticks_ms()] if color else None
        self.task = aio.create_task(self._cycle(wake, action))

    # ---- one fetch-and-show

    async def _cycle(self, wake, action):
        try:
            await self._fetch_and_show(wake, action)
        finally:
            self.progress = None  # picture up (or failed): the bar goes dark
            # The awake window runs from when the picture is up (or the
            # failure is shown), not from the press
            if wake in core.INTERACTIVE and not self.no_timer:
                self._extend_window()

    async def _fetch_and_show(self, wake, action):
        t_start = time.ticks_ms()
        st = rtc_state()
        off = st.get("utc_off")
        row = {"wake": wake, "action": action, "start_ms": t_start, "fails": st.get("fails", 0)}
        wifi_off()  # the battery sense needs the radio off
        batt = read_battery()
        if batt:
            row.update(mv=batt["mv"], pct=batt["pct"], usb=batt["usb"])
        if self.boot_led_ms is not None:
            row["led_ms"], self.boot_led_ms = self.boot_led_ms, None
        if core.is_low(batt, st.get("low", False), self._low_pct()):
            self.progress = None
            row["result"] = "low_battery"
            if not st.get("low_shown"):
                await display_idle()
                draw_charge_me(batt)
                t = time.ticks_ms()
                await refresh(False)
                row["refresh_ms"] = time.ticks_diff(time.ticks_ms(), t)
                st["low_shown"] = True
            st["low"] = True
            self.no_timer = True
            self.window_until = None
            self.wake_at = None
            self._finish(row, st, t_start, off)
            return
        st["low"] = False
        st["low_shown"] = False
        self.no_timer = False

        await display_idle()
        url = self.settings.get("url")
        token = self.settings.get("token", "")
        panel = "b1" if gray_allowed(self.settings) else "84"
        badge = self.settings.get("badge")
        if action == "report" and not st.get("id"):
            print("Photos: no photo id to report, asking for the current one")
            action = row["action"] = "current"
        if action == "report":
            path = core.report_path(st["id"], panel, badge, wake)
        else:
            path = core.frame_path(action, panel, badge, wake)
        method = "POST" if action == "report" else "GET"
        res = None
        try:
            if not url:
                raise core.BridgeError("config", "no url in " + SETTINGS_FILE)
            t = time.ticks_ms()
            self._progress("wifi")
            row["rssi"] = await wifi_on()
            row["wifi_ms"] = time.ticks_diff(time.ticks_ms(), t)
            # O1: remote/badge.json (and an update, which restarts the badge)
            # before the frame, so its settings apply to this wake
            self._remote_step(wake, st, batt, row, t_start, off)
            self._progress("download")
            self._leds()  # the download blocks for ~0.4 s: show it first
            t = time.ticks_ms()
            res = core.request(url, token, method, path, display._framebuffer_black,
                               display._framebuffer_red, int(self.settings["timeout_s"]))
            row["dl_ms"] = time.ticks_diff(time.ticks_ms(), t)
        except core.BridgeError as ex:
            row["result"] = str(ex)
        except Exception as ex:
            row["result"] = "error: %r" % (ex,)
        finally:
            wifi_off()

        if res is not None:
            if set_clock(res["date"]):
                st["clock_at"] = time.time()  # O1: no NTP needed while the bridge answers
                if res["utc_offset"] is not None:
                    st["utc_off"] = off = res["utc_offset"]
            mixed = res["mixed"] and panel == "b1"
            st["corner"] = res["corner"]
            clean = self._refresh_due()
            if clean:
                self._progress("refresh")
                await self._clean_pass(row, True)
            label = self._draw_label(wake, batt, off, res["corner"], row)
            self._progress("refresh")
            t = time.ticks_ms()
            shown = await refresh(mixed)
            row["refresh_ms"] = time.ticks_diff(time.ticks_ms(), t)
            self.progress = None  # the picture is up: dark now, not after the cache write
            self._leds()
            row["uptime_ms"] = time.ticks_ms()
            row.update(result="ok", photo=res["id"], mixed=mixed)
            if res.get("reported"):
                row["result"] = "ok reported=" + res["reported"]
            if not shown:
                row["result"] = "refresh_failed"
                if mixed:
                    # The plain pass runs first, so the picture is up without
                    # its gray. Don't send this panel gray again.
                    row["result"] = "refresh_failed: gray off from now"
                    try:
                        with open(NOGRAY_FILE, "w") as f:
                            f.write("gray refresh timed out\n")
                    except OSError:
                        pass
                    mixed = False
            st.update(id=res["id"], mixed=mixed, fails=0, fail_since=None, status_shown=False)
            try:
                self._save_cache(label)
            except Exception as ex:
                print("Photos: cache:", ex)
            row["fails"] = 0
            if clean:
                self._refreshed(row)
        else:
            fails = st.get("fails", 0) + 1
            st["fails"] = row["fails"] = fails
            if fails == 1:
                tm = now_tm(off)
                st["fail_since"] = core.fmt_since(tm) if core.clock_ok(tm) else None
            self.progress = self.flash = self.led_frame = None
            await blink_fail(self._level())
            if self._refresh_due() and await self._clean_pass(row, False):
                # O1: a forced redraw even without the bridge: the last picture
                if fails >= core.FAILS_FOR_STATUS:
                    draw_status_line(core.status_line(st.get("fail_since")))
                    st["status_shown"] = True
                bottom = core.STATUS_LINE_H if fails >= core.FAILS_FOR_STATUS else 0
                self._draw_label(wake, batt, off, st.get("corner"), row, bottom)
                await refresh(bool(st.get("mixed")))
                row["result"] += " +redrawn"
                self._refreshed(row)
            elif fails >= core.FAILS_FOR_STATUS and not st.get("status_shown"):
                if load_cache():
                    draw_status_line(core.status_line(st.get("fail_since")))
                    self._draw_label(wake, batt, off, st.get("corner"), row, core.STATUS_LINE_H)
                    t = time.ticks_ms()
                    await refresh(bool(st.get("mixed")))
                    row["refresh_ms"] = time.ticks_diff(time.ticks_ms(), t)
                    row["result"] += " +status"
                    st["status_shown"] = True
                else:
                    print("Photos: no cached frame for the status line")
        self._finish(row, st, t_start, off)

    # ---- remote settings and updates (O1)

    def _low_pct(self):
        try:
            return int(self.settings.get("low_battery", core.LOW_PCT))
        except (TypeError, ValueError):
            return core.LOW_PCT

    def _note(self, row, text):
        print("Photos: remote:", text)
        row["rm_note"] = (row["rm_note"] + "; " if row.get("rm_note") else "") + text

    def _remote_step(self, wake, st, batt, row, t_start, off):
        """Read remote/badge.json if this wake should (check_every, button
        wakes always), with the clock set first (TLS checks dates), then
        install a build if its firmware line asks for one: stage it and
        restart; fwguard.py swaps it in and this same wake carries on in the
        new version. Never fails the wake: a GitHub that can't be reached
        keeps the last good file."""
        R = _remote()
        if R is None:
            row["remote"] = "none"
            return
        since = st.get("rm_n", 0)
        if not R.check_due(wake, since, self.settings.get("check_every", CHECK_EVERY)):
            st["rm_n"] = since + 1
            row["remote"] = "skip"
            return
        t0 = time.ticks_ms()
        try:
            if R.clock_needs_ntp(core.clock_ok(time.localtime()), time.time(), st.get("clock_at")):
                try:
                    set_rtc(R.utc_tuple(R.ntp_time()))
                    st["clock_at"] = time.time()
                    self._note(row, "clock from NTP")
                except Exception as ex:
                    self._note(row, "NTP failed: %r" % (ex,))
            r = R.check(self.local)
            st["rm_n"] = 0
            row["remote"] = r["did"]
            for n in r["notes"]:
                self._note(row, n)
            self.settings = R.effective(self.local, r["ov"])
            self._apply_settings()
            self._leds()
            staged, why, notes = R.firmware_step(
                r["ov"], time.time(), button=wake in core.INTERACTIVE, bat=batt,
                feed=self._leds, carry={"wake": wake}, online=r["did"] not in ("failed", "off"))
            for n in notes:
                self._note(row, n)
            if staged:
                row["rm_ms"] = time.ticks_diff(time.ticks_ms(), t0)
                row["result"] = "update " + staged
                row["fw"] = R.installed_ref()
                rtc_save(st)
                row["cycle_ms"] = time.ticks_diff(time.ticks_ms(), t_start)
                row["uptime_ms"] = time.ticks_ms()
                row["time"] = core.fmt_iso(now_tm(off))
                log_row(row)
                wifi_off()
                print("Photos: restarting to install", staged)
                time.sleep_ms(100)
                machine.reset()
        except Exception as ex:
            row["remote"] = "error"
            self._note(row, repr(ex))
        row["rm_ms"] = time.ticks_diff(time.ticks_ms(), t0)

    def _refresh_due(self):
        R = _remote()
        try:
            return bool(R and R.refresh_due())
        except Exception as ex:
            print("Photos: refresh:", ex)
            return False

    def _refreshed(self, row):
        R = _remote()
        try:
            if R and R.mark_refreshed():
                self._note(row, "clean redraw done")
        except Exception as ex:
            print("Photos: refresh:", ex)

    async def _clean_pass(self, row, have_frame):
        """remote/badge.json's "refresh": the panel goes white with a full
        refresh first (against ghosting), then the picture is drawn as usual.
        The frame waits in the cache file meanwhile. True if the frame is back
        in the planes."""
        try:
            if have_frame:
                save_cache()
            display.clear()
            await refresh(False)
            return load_cache()
        except Exception as ex:
            self._note(row, "clean redraw: %r" % (ex,))
            return False

    def _fw_ref(self):
        R = _remote()
        try:
            return R.installed_ref() if R else None
        except Exception:
            return None

    def _confirm(self, row):
        """This wake finished: a new version in its trial is kept (fwguard).
        Returns the installed ref for the log."""
        try:
            import fwguard

            ref = fwguard.confirm()
            if ref:
                self._note(row, "fw %s kept: it finished a wake" % ref)
            if fwguard.WDT is not None and not self.feeding:
                # The trial's watchdog can't be stopped: feed it until the
                # next deep sleep (which ends it), whichever app is on screen
                self.feeding = True
                aio.create_task(_feed_watchdog())
        except Exception as ex:
            print("Photos: confirm:", ex)
        return self._fw_ref()

    # ---- the status label (S1)

    def _planes(self):
        return (display._framebuffer_black, display._framebuffer_red)

    def _save_cache(self, label):
        """The cache keeps the photo without the label (a status line redraws
        it with a fresh one); the framebuffers keep what the panel shows."""
        if not label:
            save_cache()
            return
        planes = self._planes()
        rect, under = label
        shown = core.grab(planes, rect)
        core.put(planes, rect, under)
        try:
            save_cache()
        finally:
            core.put(planes, rect, shown)

    def _sleep_s(self):
        interval = int(self.settings.get("interval_s", 3600))
        return core.sleep_for_s(self.wake_at, time.time(), interval)

    def _draw_label(self, wake, batt, off, corner, row, bottom=0):
        """Draw "87% · next 3:05 PM" into the planes, just before a refresh.
        Sets wake_at (the deep sleep aims for it). Returns (rect, what was
        under it) for core.put(), or None if it couldn't be drawn."""
        if not self.settings.get("status_label", True):
            self.wake_at = None  # no time on the panel to aim for: sleep interval_s
            return None
        try:
            interval = int(self.settings.get("interval_s", 3600))
            awake = int(self.settings.get("awake_s", 60)) if wake in core.INTERACTIVE else 0
            now = time.time()
            if core.clock_ok(time.localtime(now)):
                self.wake_at = core.predict_wake(now, interval, awake)
                tm = time.localtime(self.wake_at + (off or 0))
                text = core.status_text(batt, tm)
                row["next"] = core.fmt_iso(tm)
            else:
                self.wake_at = None
                text = core.status_text(batt, None, core.REFRESH_S + awake + interval)
            planes = self._planes()
            w, h = core.label_size(text)
            rect = core.label_rect(corner, w, h, bottom)
            under = core.grab(planes, rect)
            core.draw_label(planes[0], planes[1], text, corner, bottom)
            print("Photos: label %r at %s" % (text, rect))
            return rect, under
        except Exception as ex:
            print("Photos: label:", ex)
            return None

    def _finish(self, row, st, t_start, off):
        if not str(row.get("result", "")).startswith("error"):
            row["fw"] = self._confirm(row)  # O1: this version finished a wake
        else:
            row["fw"] = self._fw_ref()
        rtc_save(st)
        row["cycle_ms"] = time.ticks_diff(time.ticks_ms(), t_start)
        row.setdefault("uptime_ms", time.ticks_ms())
        tm = now_tm(off)
        row["time"] = core.fmt_iso(tm)
        row["photo"] = row.get("photo") or st.get("id")
        log_row(row)
        gc.collect()

    # ---- sleep

    async def _deep_sleep(self):
        """Only reached from arun(), i.e. while Photos is the active app and
        the switcher isn't showing its menu."""
        import lib.app_switcher as sw

        s = sw.switcher
        if s.selecting_mode or s.apps[s.active_idx] is not self:
            return
        await display_idle()
        # A held wake button would wake it again at once: wait for release
        pins = [Pin(n, Pin.IN, Pin.PULL_UP) for n in core.WAKE_PINS]
        t0 = time.ticks_ms()
        while any(p.value() == 0 for p in pins) and time.ticks_diff(time.ticks_ms(), t0) < 5000:
            await aio.sleep_ms(50)
        interval = self._sleep_s()
        print("Photos: deep sleep, timer", "off" if self.no_timer else "%d s" % interval)
        wifi_off()
        # The bar must be dark: lit WS2812s would drain the battery all night
        self.progress = self.flash = self.led_frame = None
        leds.fill((0, 0, 0))
        # Off, and held there through sleep so nothing floats
        Pin(STATUS_LED_PIN, Pin.OUT, value=1, hold=True)
        Pin(LED_DATA_PIN, Pin.OUT, value=0, hold=True)
        Pin(EPD_PWR_PIN, Pin.OUT, value=0, hold=True)
        # ext1 any-low on GPIO0, 15, 16. On the ESP32-S3, WAKEUP_ALL_LOW (0)
        # is ESP-IDF's ESP_EXT1_WAKEUP_ANY_LOW (checked on this badge).
        esp32.wake_on_ext1(pins=pins, level=esp32.WAKEUP_ALL_LOW)
        # The RTC pads have their own pulls, off by default: turn the pull-ups on
        for reg in core.PAD_REGS.values():
            mem32[reg] = (mem32[reg] | core.PAD_RUE) & ~core.PAD_RDE
        esp32.gpio_deep_sleep_hold(True)
        time.sleep_ms(20)
        if self.no_timer:
            machine.deepsleep()
        machine.deepsleep(interval * 1000)
