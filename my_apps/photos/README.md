# Photos

A photo frame. The badge wakes every hour, joins Wi-Fi, gets the next frame from the bridge on the Mac mini, shows it, and goes back to deep sleep. Plan: [`docs/photo-frame-plan.md`](../../docs/photo-frame-plan.md).

## Buttons

| Button | Asleep | Awake (60 s after a button wake, one dim LED lit) | LED bar |
|---|---|---|---|
| **User B** (GPIO16) | Wakes it: next photo | Next photo | Green |
| **BOOT** (GPIO0) | Wakes it: reports this photo (tagged `Screensaver/Badge`, never shown again) and shows the next | Same | Red |
| **User A** (GPIO39) | Can't wake the chip | Previous photo | Blue |
| **Menu −** (GPIO15) | Wakes it into the app menu; it stays awake there, and after 3 minutes untouched goes back to Photos and sleeps | The app menu, as in any app | White, then the menu's LEDs |
| **Menu +** (GPIO40) | Can't wake the chip | The app menu | The menu's LEDs |
| RESET, or power on | Shows the current photo again, then 60 s awake | | None of its own |

Every press restarts the 60 s. When the 60 s run out it sleeps until the next hour. A timer wake shows the next photo and sleeps straight away.

### What the LEDs show

A press gets an answer on the 8-LED bar at once, long before the picture changes (the e-paper refresh alone takes ~35 s):

1. **The press.** From deep sleep, `firmware/badge/boot.py` lights the whole bar in the button's colour about 0.7 s after the press (measured: 685 to 693 ms after boot, before `main.py`'s ~5 s of imports; the firmware's own start-up takes most of that, `boot.py` is the first code that runs). While awake, the app flashes the whole bar in the button's colour for 0.4 s. A press while it's still busy flashes too; its own progress follows once the current picture is up.
2. **Progress, in the same colour,** left to right, the rightmost lit LED blinking so you can tell it's working: 1 LED while it starts, 2 while it joins Wi-Fi, 3 while it downloads, then 4 to all 8 across the refresh (all 8 from 32 s, a few seconds before it ends).
3. **Done:** the bar goes dark when the picture is up. Then the rightmost LED glows dim blue for the 60 s it stays awake.
4. **Failed:** three red blinks of the whole bar, then dark (the picture stays).

The timer wake lights nothing of its own (battery): the only light is the display driver's red blink on the leftmost LED during the refresh, as before. The bar is always dark before deep sleep. Brightness is low (at most 8 of 255 per colour), and the `led_brightness` setting scales it (local or from `remote/badge.json`; 0 turns the bar off).

It only sleeps while Photos is the app on screen. Leave it with Menu + or Menu −, and the other apps work as usual. A menu opened from Photos (or by a Menu − wake) that nobody touches for 3 minutes hands the screen back: Photos redraws the current photo, with a fresh label, and sleeps straight away (no 60 s window). A menu opened from another app stays up, and Photos never sleeps behind another app. A menu button opens the menu only once it's been down 30 ms (M1), and every menu press while Photos runs is a line in the log. After a deep-sleep wake or a reset the badge starts in Photos again (the app switcher resumes the last app launched from the menu).

The silkscreen's "Menu −" is GPIO15, which `lib/button.py` calls `MenuPlus` (its comment says the silkscreen is swapped). The table uses the silkscreen.

## The status label

Every picture gets a label in one corner, black text on a white box, about 4 mm tall (the badge's 8 px font at 3×, 37 px high, up to ~360 px wide):

* **`87% · next 3:05 PM`** on battery: the charge, and when the next timer wake comes.
* **`USB · next 3:05 PM`** on USB power, also with no battery fitted (the sense pin then reads USB, not the cell: ≥ 4.27 V at the regulator).
* `next 3:05 PM` alone if the battery can't be read; `next in 61 min` if the clock was never set (it's set from every frame's `Date`, so this needs a bridge that sends none).

**The time** is a 12-hour clock in the Mac mini's local time (the badge's RTC is set from the bridge's `Date` header, plus `X-Utc-Offset`). It's the minute of the next timer wake: from when the label is drawn, the refresh (35 s), ~2 s for the cache write and log, the 60 s awake window after a button wake (none after a timer wake), then `interval_s`, rounded to the nearest minute. The app then **sleeps until exactly that minute** (rather than a flat `interval_s` from whenever it got to sleep), so the panel is right to within the sleep timer's drift, whatever the refresh really took. Every press makes a new picture and so a new label: a button wake restarts the hour. If a label's time is implausible when it goes to sleep (under half an interval away, e.g. after a while in the app menu), it sleeps the plain `interval_s`. After a failed wake the picture, and its label, stay as they were.

**The battery %** is the same mapping as the 10 % "Charge me" rule: the resting-voltage curve of a single-cell LiPo from the calendar's `cal/power.py` (`CURVE` in `_photos_core.py`: 4.20 V = 100 %, 3.87 V = 60 %, 3.69 V = 10 %, 3.30 V = 0 %), read at the start of each wake before Wi-Fi.

**The corner** comes from the bridge's `X-Status-Corner` header (`tl`, `tr`, `bl`, `br`): the corner whose box would cover no part of the names label and the fewest faces, top right on a tie. Without the header, top right. When the "Bridge unreachable since …" line is drawn along the bottom, a label in a bottom corner moves up above it.

**Costs nothing extra:** it's drawn into the framebuffers just before `display.update()`, so it rides on the refresh the picture needs anyway, and it's never red. The cached frame (`/data/photos_frame.bin`) is saved without it, and the status-line redraw adds a fresh one.

## When something fails

* **Wi-Fi or the bridge down (or the bridge has nothing to serve, a 503):** the picture stays, the LED bar blinks red three times, and it tries again at the next wake.
* **Three failed wakes in a row:** the last picture is redrawn from `/data/photos_frame.bin` with a line along the bottom, "Bridge unreachable since Dec 20 18:05", and a fresh status label. The next good frame clears it.
* **Battery under 10 %:** a "Charge me" screen, and it sleeps without the timer (the buttons still wake it). It goes back to normal at 15 % or on USB. On USB the sense pin reads USB, not the cell, so it never says "Charge me" on USB (also with no battery fitted).
* **A gray refresh that never finishes:** the plain colour pass has already drawn the picture, so it stays up without its gray. The app writes `/data/photos_nogray` and asks for frames without gray (`panel=84`) from then on. Delete the file to try gray again.

## Settings

`/data/photos.json`, installed from the gitignored `secrets/photos.json` (copy [`secrets/photos.example.json`](../../secrets/photos.example.json)):

| Key | Default | What |
|---|---|---|
| `url` | | The bridge, `http://<mac-lan-ip>:8765` |
| `token` | | The bridge's token |
| `interval_s` | 3600 | Timer wake (D-7), counted from when it goes to sleep (to the minute: see the status label). Use 60 to 120 for testing |
| `awake_s` | 60 | The awake window after a button wake (D-19) |
| `gray` | true | Ask for gray frames (`panel=b1`) when the panel says it can |
| `badge` | none | A name: the bridge keeps a history per badge for "previous" |
| `stay_awake` | false | Development: never deep-sleep; the timer runs in the app instead |
| `timeout_s` | 20 | Socket timeout for one bridge call |
| `led_brightness` | 8 | The LED bar's brightness, 0 to 64 (8 = the colours below as they are; 0 = never lit) |
| `low_battery` | 10 | The "Charge me" level, %; back to normal 5 % above it |
| `status_label` | true | The `87% · next 3:05 PM` label |
| `check_every` | 1 | Read `remote/badge.json` on every Nth timer wake (button wakes always read it) |
| `remote_branch` | `main` | Development: read `remote/badge.json` from this branch instead |
| `remote_off` | false | Development: don't read `remote/badge.json` at all |

Wi-Fi comes from `/data/wlan_credentials.json` (the `http_poller` format, see [`secrets/`](../../secrets/README.md)).

**[`remote/badge.json`](../../remote/README.md) on GitHub overrides** `interval_s`, `awake_s`, `led_brightness`, `low_battery`, `status_label` and `check_every` while it has the key (take the key out and the value here is back), and never the others. See below.

## Remote settings and updates (from GitHub)

Josh edits [`remote/badge.json`](../../remote/README.md) on `main` from his phone. The app reads it right after Wi-Fi joins and before it downloads the frame, on every button wake and on every `check_every`-th timer wake, so a change applies to that wake's photo. Reading it costs about 0.6 s (median, measured in the O1 handoff), plus about as much again for `latest.json` when the badge follows the latest release (R1 handoff). It's a small HTTPS GET from raw.githubusercontent.com, with GitHub's certificate checked against roots pinned in `/data/certs/`. TLS needs the date: the clock comes from the bridge's `Date` as before, and from NTP when it was never set or the bridge hasn't set it for 6 h (away from home). A file that's missing, broken or out of reach changes nothing: the last good one (`/data/remote.json`) stays in force, and the wake carries on.

* **Settings:** the keys above. Applied in memory for each wake; `/data/photos.json` is never written.
* **`"refresh"`:** a new value makes that wake redraw cleanly: the panel goes white with a full refresh, then the picture (the frame waits in the cache file meanwhile). Without the bridge it redraws the last picture. Once per value; it costs one extra refresh (~35 s).
* **`"firmware"`:** which release to run (R1, see [`remote/RELEASING.md`](../../remote/RELEASING.md)). Releases are made by themselves when a PR that changes the badge's files is merged, and numbered `1.2.0`-style from the PR titles. Without the key (or with `"latest"`), the app reads `latest.json` from the `badge-builds` branch and installs that release when it's newer (semver) than `/version.json`; `"1.2.0"` pins exactly that version, older too. Then the app downloads the build from the `badge-builds` branch into `/upd/new/`, checks every file's sha256, writes `/upd/state.json` and restarts. `/fwguard.py`, run by the first lines of `boot.py`, swaps the new files in and restarts again; this same wake then carries on in the new version (a timer wake stays a timer wake, a User B press still gets its next photo). The new version is on trial: a 5-minute watchdog runs, and the app's `_finish()` keeps it once a wake finishes. If two boots in a row don't get there, the third puts the old version back, and that version is remembered as bad: while following the latest it's never tried again (only a newer release is), and under a pin only once the line has said something else since. An install needs the battery over 20 % (or USB); a failed download is retried a day later, or at the next button wake.

`tools/install.py` (USB) records what it installed in `/version.json` (a semver from `git describe`: `1.2.0` on a clean release tag, `1.2.0+3.gabc1234` three commits after it, `0.0.0+N.g<sha>` before the first release) and clears `/upd/`. Semver ignores everything after `+`, so a badge following the latest keeps a dev install until a newer release comes out. The log's last columns say what happened on each wake: `remote`, `rm_ms`, `fw`, `rm_note`.

## The log

`/data/photos_log.csv`, one line per fetch (each wake or press), the last ~500 kept:

`time, wake, action, result, photo, mixed, mv, pct, usb, start_ms, wifi_ms, dl_ms, refresh_ms, cycle_ms, uptime_ms, fails, rssi, led_ms, next, remote, rm_ms, fw, rm_note`

(`led_ms` came with F1, `next` with S1, the last four with O1. The first line logged after such an update rewrites the header; older lines just lack the column.)

* `time` is the Mac mini's local time: the badge sets its RTC from each response's `Date` and the bridge's `X-Utc-Offset`. Lines before the first good fetch after a power loss read 2000-01-01.
* `wake`: `timer`, `b`, `a`, `boot`, `menu_minus`, `reset`, `power_on`, `menu` (launched from the app menu), `menu_idle` (back from a menu left alone for 3 minutes), and `menu_press` (a menu button opened the menu while Photos ran: `result` says which pin and for how long, for example `menu GPIO15 down 140 ms`, plus ` mid-cycle` if a picture was still on its way). `mv` is the regulator input, read before Wi-Fi (GPIO14 is on ADC2); `usb` is 1 on USB power, and then `pct` is empty.
* `next` is the timer wake the status label drawn in that cycle shows (local time, to the minute); empty when no label was drawn.
* `remote` is what reading `remote/badge.json` did: `same`, `changed`, `skip` (not this wake: `check_every`), `missing` (404), `failed` (no network, TLS), `bad_json`, `ignored` (not v1), `off`. `rm_ms` is how long that took (with NTP and an update download when there was one). `fw` is the version installed (`/version.json`'s semver; its `ref` for an O1-era install). `rm_note` lists the changes (`interval_s None->7200`), ignored values and firmware events (`fw 1.2.0 staged (latest)`, `fw ok …`, `fw rolled_back …`, `fw not installing: 1.2.0 rolled back: waiting for a newer release`). A wake that installed an update logs `result` `update <version>`, and the new version logs the rest of the wake on the next line.
* `start_ms` is how long after the wake the app started; `uptime_ms` is when the picture was done; `led_ms` is when `boot.py` lit the LED bar after a button wake (all in ms since boot, which leaves out the ROM bootloader's part).

[`tools/photos_log.py`](../../tools/photos_log.py) reads it off the badge and sums it up: the wakes, the failures, and for the latest stint on battery (the lines since it last logged USB power) any missed hourly wake and the % drop per day; then the awake time per wake and how long a charge lasts (from that voltage drop, once there's half a day and a 1 % drop, and from the datasheets). The badge must be on USB; it waits for the next wake (press User B to wake it now), stops that wake before its refresh, reads the file, keeps a copy in `~/.cache/badge-photos/logs/`, and resets the badge, which shows the current photo again and sleeps a minute later.

```bash
BADGE_WHO=me .venv/bin/python tools/photos_log.py               # from the badge
.venv/bin/python tools/photos_log.py --file photos_log.csv      # a saved copy
.venv/bin/python tools/badge.py --who me get /data/photos_log.csv -   # just the raw file
```

## Battery

An estimate from the datasheets, not yet a measurement (no current meter). Measured on the badge: a timer wake is awake about 46 s (median of 9, on USB against the real bridge: ~5 s to start, Wi-Fi ~3.5 s, download 0.4 to 2 s, refresh 34.5 s). At about 110 mA awake (80 to 150) and about 255 µA asleep (the calendar plan's figures for this board: the 10 k/10 k battery divider ~185 µA, the LDO ~55 µA, the ESP32-S3 ~10 µA), that's about 40 mAh a day: **about 41 days (31 to 53)** on the 1800 mAh cell down to 10 %. The 8 WS2812B LEDs sit on the unswitched 3.3 V rail; if they idle at 2 to 8 mA in sleep, it's **7 to 19 days**. Each button press from sleep adds ~106 s awake (~3 mAh). `tools/photos_log.py` prints the real figure from the voltage once the badge has spent a day on battery.

## Testing without the bridge

[`bridge/stub_server.py`](../../bridge/stub_server.py) serves the bridge's API from four synthetic frames (gradients, a checker, text, an orientation chart; each names a different `X-Status-Corner`), on port 8766 so it can run next to the real bridge. Point `url` at it, with the same token.

```bash
.venv/bin/python bridge/stub_server.py                 # token from secrets/photos.json
.venv/bin/python bridge/stub_server.py --unavailable   # answers 503, like a bridge with nothing to serve
.venv/bin/python -m pytest bridge/tests my_apps/photos/tests
```

## How it works

`badge/photos.py` is the app; `badge/_photos_core.py` holds the parts that don't need the badge (wake decisions, battery, the HTTP client, the log), tested on the Mac. The underscore keeps it out of the app menu.

* **Wake reason.** `machine.reset_cause()` and `machine.wake_reason()`, plus the ESP32-S3's ext1 status register (`RTC_CNTL_EXT_WAKEUP1_STATUS_REG`, 0x600080E4), which says which pin woke it.
* **Wake pins.** `esp32.wake_on_ext1([GPIO0, 15, 16], esp32.WAKEUP_ALL_LOW)`. On the ESP32-S3 that level is ESP-IDF's `ESP_EXT1_WAKEUP_ANY_LOW` (the S3 has no all-low mode), so any one button wakes it. None of the three has an external pull-up, and the RTC pads' own pulls are off, so the app turns the RTC pull-ups on by register before sleeping (the calendar badge's fix for GPIO15).
* **Status label** (`_photos_core.py`: `predict_wake`, `sleep_for_s`, `status_text`, `draw_label`): the glyphs are MicroPython's own 8×8 font (the one `framebuf.text()` uses), copied for just the characters the label needs and drawn proportionally (each letter trimmed to its ink) straight into the bytearrays, so the Mac tests draw exactly what the badge draws.
* **Frames** are the panel's two 1-bit planes (D-14), read from the socket straight into `display._framebuffer_black` and `_framebuffer_red`; `display.update(mixed=…)` follows the `X-Mixed` header.
* **Why it asks** (Q1, D-32): every request carries `why=<wake>`, the same word as the log's `wake` column (`timer`, `b`, `a`, `boot`, `reset`, `power_on`, `menu`, `menu_idle`, `button`), for example `/frame?dir=next&panel=84&badge=photo-frame&why=b` or `/report?id=…&why=boot`. The bridge uses it for its photo quality score: a User B press soon after a photo came up counts against that photo, User A going back to one counts for it, and the hourly `timer` wake counts for neither. The bridge works without it (and the stub ignores it), so an older build and a newer bridge get on fine.
* **LED feedback.** `boot.py` reads the same ext1 status register and lights the bar with `neopixel` on GPIO38 (releasing the hold Photos put on that pin), and leaves `BOOT_LED = (ticks_ms, colour)` in `__main__` for the log. It scales the colour by `/data/photos_led` (the `led_brightness` setting, which the app writes there when it isn't 8), the same way as `_photos_core.scale()`.
* **Remote and updates.** `badge/_remote.py` (to `/apps/_remote.py`) reads the file, decides and stages updates; `firmware/badge/fwguard.py` (to `/fwguard.py`, USB only) swaps and rolls back. Ported from the calendar badge's C1; tested on the Mac (`tests/test_o1_*.py`, `tests/test_r1_*.py`), including a power cut before every filesystem step. The app draws the progress bar itself; while it does, it stands in for the display driver's refresh blink (an instance attribute on `display`, so `lib/` is unchanged). The colours and steps are in `_photos_core.py` (`PRESS_COLORS`, `progress_lit`), tested on the Mac.
* **Before sleeping** Wi-Fi is off, the LEDs are off, and the status LED, LED data line and panel power enable (GPIO48) are held low through sleep. The display driver has already powered the panel's DC/DC down at the end of the refresh.
