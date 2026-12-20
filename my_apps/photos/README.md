# Photos

A photo frame. The badge wakes every hour, joins Wi-Fi, gets the next frame from the bridge on the Mac mini, shows it, and goes back to deep sleep. Plan: [`docs/photo-frame-plan.md`](../../docs/photo-frame-plan.md).

## Buttons

| Button | Asleep | Awake (60 s after a button wake, one dim LED lit) |
|---|---|---|
| **User B** (GPIO16) | Wakes it: next photo | Next photo |
| **BOOT** (GPIO0) | Wakes it: reports this photo (tagged `Screensaver/Badge`, never shown again) and shows the next | Same |
| **User A** (GPIO39) | Can't wake the chip | Previous photo |
| **Menu −** (GPIO15) | Wakes it into the app menu; it stays awake there | The app menu, as in any app |
| **Menu +** (GPIO40) | Can't wake the chip | The app menu |
| RESET, or power on | Shows the current photo again, then 60 s awake | |

Every press restarts the 60 s. When the 60 s run out it sleeps until the next hour. A timer wake shows the next photo and sleeps straight away.

It only sleeps while Photos is the app on screen. Leave it with Menu + or Menu −, and the other apps work as usual. After a deep-sleep wake or a reset the badge starts in Photos again (the app switcher resumes the last app launched from the menu).

The silkscreen's "Menu −" is GPIO15, which `lib/button.py` calls `MenuPlus` (its comment says the silkscreen is swapped). The table uses the silkscreen.

## When something fails

* **Wi-Fi or the bridge down (or the bridge has nothing to serve, a 503):** the picture stays, the LED bar blinks red three times, and it tries again at the next wake.
* **Three failed wakes in a row:** the last picture is redrawn from `/data/photos_frame.bin` with a line along the bottom, "Bridge unreachable since Dec 20 18:05". The next good frame clears it.
* **Battery under 10 %:** a "Charge me" screen, and it sleeps without the timer (the buttons still wake it). It goes back to normal at 15 % or on USB. On USB the sense pin reads USB, not the cell, so it never says "Charge me" on USB (also with no battery fitted).
* **A gray refresh that never finishes:** the plain colour pass has already drawn the picture, so it stays up without its gray. The app writes `/data/photos_nogray` and asks for frames without gray (`panel=84`) from then on. Delete the file to try gray again.

## Settings

`/data/photos.json`, installed from the gitignored `secrets/photos.json` (copy [`secrets/photos.example.json`](../../secrets/photos.example.json)):

| Key | Default | What |
|---|---|---|
| `url` | | The bridge, `http://<mac-lan-ip>:8765` |
| `token` | | The bridge's token |
| `interval_s` | 3600 | Timer wake (D-7). Use 60 to 120 for testing |
| `awake_s` | 60 | The awake window after a button wake (D-19) |
| `gray` | true | Ask for gray frames (`panel=b1`) when the panel says it can |
| `badge` | none | A name: the bridge keeps a history per badge for "previous" |
| `stay_awake` | false | Development: never deep-sleep; the timer runs in the app instead |
| `timeout_s` | 20 | Socket timeout for one bridge call |

Wi-Fi comes from `/data/wlan_credentials.json` (the `http_poller` format, see [`secrets/`](../../secrets/README.md)).

## The log

`/data/photos_log.csv`, one line per fetch (each wake or press), the last ~500 kept:

`time, wake, action, result, photo, mixed, mv, pct, usb, start_ms, wifi_ms, dl_ms, refresh_ms, cycle_ms, uptime_ms, fails, rssi`

* `time` is the Mac mini's local time: the badge sets its RTC from each response's `Date` and the bridge's `X-Utc-Offset`. Lines before the first good fetch after a power loss read 2000-01-01.
* `wake`: `timer`, `b`, `a`, `boot`, `menu_minus`, `reset`, `power_on`, `menu` (launched from the app menu). `mv` is the regulator input, read before Wi-Fi (GPIO14 is on ADC2); `usb` is 1 on USB power, and then `pct` is empty.
* `start_ms` is how long after the wake the app started; `uptime_ms` is when the picture was done.

[`tools/photos_log.py`](../../tools/photos_log.py) reads it off the badge and sums it up: the wakes, the failures, and for the latest stint on battery (the lines since it last logged USB power) any missed hourly wake and the % drop per day; then the awake time per wake and how long a charge lasts (from that voltage drop, once there's half a day and a 1 % drop, and from the datasheets). The badge must be on USB; it waits for the next wake (press User B to wake it now), stops that wake before its refresh, reads the file, keeps a copy in `~/.cache/badge-photos/logs/`, and resets the badge, which shows the current photo again and sleeps a minute later.

```bash
BADGE_WHO=me .venv/bin/python tools/photos_log.py               # from the badge
.venv/bin/python tools/photos_log.py --file photos_log.csv      # a saved copy
.venv/bin/python tools/badge.py --who me get /data/photos_log.csv -   # just the raw file
```

## Battery

An estimate from the datasheets, not yet a measurement (no current meter). Measured on the badge: a timer wake is awake about 46 s (median of 9, on USB against the real bridge: ~5 s to start, Wi-Fi ~3.5 s, download 0.4 to 2 s, refresh 34.5 s). At about 110 mA awake (80 to 150) and about 255 µA asleep (the calendar plan's figures for this board: the 10 k/10 k battery divider ~185 µA, the LDO ~55 µA, the ESP32-S3 ~10 µA), that's about 40 mAh a day: **about 41 days (31 to 53)** on the 1800 mAh cell down to 10 %. The 8 WS2812B LEDs sit on the unswitched 3.3 V rail; if they idle at 2 to 8 mA in sleep, it's **7 to 19 days**. Each button press from sleep adds ~106 s awake (~3 mAh). `tools/photos_log.py` prints the real figure from the voltage once the badge has spent a day on battery.

## Testing without the bridge

[`bridge/stub_server.py`](../../bridge/stub_server.py) serves the bridge's API from four synthetic frames (gradients, a checker, text, an orientation chart), on port 8766 so it can run next to the real bridge. Point `url` at it, with the same token.

```bash
.venv/bin/python bridge/stub_server.py                 # token from secrets/photos.json
.venv/bin/python bridge/stub_server.py --unavailable   # answers 503, like a bridge with nothing to serve
.venv/bin/python -m pytest bridge/tests my_apps/photos/tests
```

## How it works

`badge/photos.py` is the app; `badge/_photos_core.py` holds the parts that don't need the badge (wake decisions, battery, the HTTP client, the log), tested on the Mac. The underscore keeps it out of the app menu.

* **Wake reason.** `machine.reset_cause()` and `machine.wake_reason()`, plus the ESP32-S3's ext1 status register (`RTC_CNTL_EXT_WAKEUP1_STATUS_REG`, 0x600080E4), which says which pin woke it.
* **Wake pins.** `esp32.wake_on_ext1([GPIO0, 15, 16], esp32.WAKEUP_ALL_LOW)`. On the ESP32-S3 that level is ESP-IDF's `ESP_EXT1_WAKEUP_ANY_LOW` (the S3 has no all-low mode), so any one button wakes it. None of the three has an external pull-up, and the RTC pads' own pulls are off, so the app turns the RTC pull-ups on by register before sleeping (the calendar badge's fix for GPIO15).
* **Frames** are the panel's two 1-bit planes (D-14), read from the socket straight into `display._framebuffer_black` and `_framebuffer_red`; `display.update(mixed=…)` follows the `X-Mixed` header.
* **Before sleeping** Wi-Fi is off, the LEDs are off, and the status LED, LED data line and panel power enable (GPIO48) are held low through sleep. The display driver has already powered the panel's DC/DC down at the end of the refresh.
