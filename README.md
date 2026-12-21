# Billboard Badge apps

Josh's copy of the [Hackaday Supercon 2026 Billboard Badge](https://github.com/Hack-a-Day/2026-Billboard_Badge). It keeps the **stock firmware and app switcher** (Menu +/− to pick, User A/B to launch) and adds Josh's own apps, so the badge can switch between them.

* Josh's apps live in `my_apps/<app>/`. `user_apps/` and `firmware/badge/apps/` stay as upstream has them, so upstream changes merge cleanly (`git fetch upstream`).
* **Installed apps:** the stock ones (Sat Talks, Sun Talks, Workshops, Gallery, Nametag), [Hello](my_apps/hello/) (the starter app) and [Photos](my_apps/photos/) (the photo frame, below). See [`my_apps/`](my_apps/README.md) to make a new one.
* **In progress: Photos**, a photo frame that shows a vetted photo from Immich every hour, ported from [photo-screensaver](https://github.com/cjoshmartin/photo-screensaver). A bridge on a Mac picks and converts the photos, and the badge sleeps on battery between them. See the [plan](docs/photo-frame-plan.md) and its [phases](docs/phases/README.md).

## Putting it on the badge

The badge runs upstream's stock MicroPython image (`firmware/bin/supercon26_factory.bin`, flashed once). After that, everything goes over USB from a Mac:

```bash
python3 -m venv .venv && .venv/bin/pip install -r tools/requirements.txt
.venv/bin/python tools/install.py --record     # once, with the badge plugged in: remember this badge
.venv/bin/python tools/install.py --dry-run    # what would change
.venv/bin/python tools/install.py              # copy changed files, then reset the badge
```

`install.py` copies `firmware/badge/` and the apps listed in [`my_apps/apps.txt`](my_apps/apps.txt), plus any gitignored files in [`secrets/`](secrets/README.md) (for example Wi-Fi). It only writes files that changed, and it refuses any badge but the recorded one. `tools/badge.py` gives a REPL-level toolbox (`ls`, `run -c`, `put`, `reset --follow`) and shares a lock with other tools using the same USB port. With `BADGE_WHO=<name>` set, `install.py` installs under that lock name and leaves a lock you already hold in place.

`firmware/badge/main.py` has one change from upstream's: a wake from deep sleep isn't counted as a boot, so it doesn't bump `/data/panel_config.json`'s `load_counter` (a flash write each hourly wake) and never shows the counter's splash screens. A reset or power-on still counts.

`firmware/badge/boot.py` has two additions. Its first lines are the update guard (below), which costs one `os.stat()` when no update is pending. Then, when a button (User B, BOOT or Menu −) wakes the badge from deep sleep, it lights the LED bar in that button's colour straight away, before `main.py`'s ~5 s of imports (Photos' press feedback, below). Timer wakes and resets don't touch the LEDs.

`install.py` also writes `/version.json`, a semver from `git describe` (`1.2.0` on a clean checkout of the tag `v1.2.0`, `1.2.0+3.gabc1234` three commits after it, `0.0.0+N.g<sha>` before the first release), and clears `/upd/`, so a USB install ends any update the badge was in the middle of.

## Remote settings and updates (from GitHub)

Josh changes the badge from his phone by editing [`remote/badge.json`](remote/README.md) on `main`, as on the calendar badge. The Photos app reads it after Wi-Fi joins, on every button wake and every `check_every`-th hourly wake (every wake by default; about 0.6 s a read, plus about as much for `latest.json` while it follows the latest release), over HTTPS with GitHub's certificate checked against pinned roots.

* **Settings:** `interval_s`, `awake_s`, `led_brightness`, `low_battery`, `status_label`, `check_every`. A key in the file wins over the badge's own `/data/photos.json`; take it out and the badge's value is back. The Wi-Fi and the bridge's address and token never come from this public file.
* **`"refresh"`:** a new value gives one clean redraw (white, then the picture).
* **Releases are automatic** (D-30). Every merge to `main` that changes what goes on the badge makes a release `vX.Y.Z`, numbered from the PR titles (`fix:` patch, `feat:` minor, `feat!:` or `BREAKING CHANGE` major; see [`CONTRIBUTING.md`](CONTRIBUTING.md)). The [`release`](.github/workflows/release.yml) workflow ([`tools/release.py`](tools/release.py)) builds it onto the `badge-builds` branch ([`tools/make_manifest.py`](tools/make_manifest.py)), tags it with a GitHub Release, and last points `badge-builds/latest.json` at it. Docs-, bridge- or tooling-only merges make none.
* **`"firmware"`: which release.** Left out (or `"latest"`), the badge installs the newest release when it's newer than what it runs (semver). `"1.2.0"` pins it to exactly that release, older too. The badge downloads it, checks every file's sha256, and [`fwguard.py`](firmware/badge/fwguard.py) swaps it in at the next boot. If the new version doesn't finish two wakes, the third boot puts the old one back by itself, and the badge doesn't try that version again unless it's pinned. Steps: [`remote/RELEASING.md`](remote/RELEASING.md).

An update replaces `/lib`, `/apps`, the fonts and certificates, `main.py`, `boot.py` and two data files, never the settings, Wi-Fi, logs, stock art or `fwguard.py` (USB only). The phase brief is [`docs/phases/O1-ota-updates.md`](docs/phases/O1-ota-updates.md).

The badge starts again in the last app launched from the menu (upstream PR #18). Hold Menu + or Menu − while it boots to get the menu (it has to read held for 50 ms, so one stray read isn't enough; the menu then starts on the last app).

`firmware/badge/lib/app_switcher.py` has two more changes from upstream's (M1, [handoff](docs/handoffs/M1.md)). While an app runs, a menu button opens the menu only once it has been down 30 ms: a press does, a glitch on the pin doesn't. And when the menu came from an app that asks for it back (`on_menu_idle()`; only Photos does) and nobody touches it for 3 minutes, the switcher returns to that app, which redraws its photo and sleeps. The menu keeps the badge awake, so before this a menu nobody used drained the battery.

## Photos app

[`my_apps/photos/`](my_apps/photos/README.md) wakes every hour, fetches the next frame from the bridge on the Mac mini, shows it and goes back to deep sleep. It sleeps only while it's the app on screen.

| Button | What it does | LED bar |
|---|---|---|
| User B | Wakes it; next photo | Green |
| BOOT | Wakes it; reports this photo (never shown again) and shows the next | Red |
| User A | Previous photo, in the 60 s it stays awake after a button wake (it can't wake the chip) | Blue |
| Menu − | Wakes it into the app menu; left alone there for 3 minutes, it goes back to Photos and sleeps | White, then the menu's own LEDs |

**LED bar:** about 0.7 s after a press wakes it (measured), the whole bar lights in the button's colour. It then becomes a progress bar in that colour: one LED while it starts, two while it joins Wi-Fi, three while it downloads, then four to all eight across the ~35 s e-paper refresh, the last lit LED blinking. When the picture is up the bar goes dark. A press while it's awake flashes the whole bar in its colour first, then shows the same progress; a press while it's still busy flashes, and its own progress follows once the current picture is up. The hourly timer wake lights nothing of its own (only the display driver's blink during the refresh).

**Status label:** every picture has a small black-on-white label in a corner, for example **`87% · next 3:05 PM`**: the battery and when the next hourly wake comes (12-hour clock, the Mac mini's local time). On USB, or with no battery fitted, it says `USB · next 3:05 PM`. The bridge picks the corner, clear of faces and of the names label (top right if it doesn't say), and the badge sleeps until exactly that minute, so the time on the panel is when it next wakes (a button wake restarts the hour). It's drawn into the picture before the refresh, so it costs no extra refresh, and it's never red.

After a button wake it stays awake 60 s with one dim blue LED lit (the rightmost); every press restarts that. If Wi-Fi or the bridge fails it keeps the picture and blinks the LED bar red; after three failed wakes in a row it adds "Bridge unreachable since …" along the bottom (a status label in a bottom corner moves up above it). Under 10 % battery it shows "Charge me" and only the buttons wake it. Settings go in the gitignored `secrets/photos.json` ([example](secrets/photos.example.json)); each wake is logged to `/data/photos_log.csv`, in the Mac mini's local time (the bridge sends its UTC offset). `tools/photos_log.py` reads that log off the badge and sums it up, with a battery estimate. For testing without the bridge, `bridge/stub_server.py` serves synthetic frames.

**Battery (1800 mAh 505060 LiPo on J1), estimated, not yet measured.** A timer wake is awake about 46 s (measured: Wi-Fi ~3.5 s, download under 2 s, a 34.5 s refresh). From the datasheets (no current meter, as for the calendar), that's about 40 mAh a day, so **about 41 days a charge (31 to 53)**. If the 8 WS2812B LEDs idle at 2 to 8 mA in deep sleep, as such parts often do, it's **7 to 19 days**, and that unknown is the biggest one. Each button press from sleep adds about 3 mAh. A day on battery, read with `tools/photos_log.py`, turns this into a real figure from the voltage drop.

## Photo frame bridge

[`bridge/`](bridge/README.md) runs on the Mac mini as a launchd LaunchAgent (port 8765). It reuses photo-screensaver's checks unchanged (a pinned submodule in `bridge/vendor/photo-screensaver`), with the Ollama on the Mac mini and its own pool of cleared photos, and serves each photo as a ready-to-show 960×672 frame, dithered the way this README's "Displaying Images" section describes (remapped to `firmware/scripts/palette.gif`; `style` in [`bridge/README.md`](bridge/README.md) switches to the bridge's own dither). Before serving one it asks Immich again, so people hidden and photos reported anywhere are left out.

```bash
brew install tesseract
git submodule update --init bridge/vendor/photo-screensaver
bridge/install.sh                                              # install or update, and start it
security add-generic-password -s immich-screensaver -a "$USER" -w   # asks for the Immich API key
# then set "immich_url": "http://<immich-host>:2283" in ~/.config/badge-photo-bridge/config.json
curl http://127.0.0.1:8765/health
```

The Immich key needs `asset.read`, `asset.view`, `person.read`, `face.read`, `tag.read`, `tag.create`, `tag.update` and `tag.asset`. The badge asks for `GET /frame?dir=next|prev|current&panel=b1|84` with the token from the config file (the answer's `X-Status-Corner` header says where the badge's status label goes), and reports a photo with `POST /report?id=<asset>`, which tags it `Screensaver/Badge` in Immich. The frame format, the API and the settings are in [`bridge/README.md`](bridge/README.md).

The rest of this README is upstream's.

---

![Billboard_Badge](assets/frame_graphic_demo.png "2026 Hackaday Supercon Billboard Badge")

# Badge Hardware
The badge uses a 9.7 inch Pervasive Displays E2969JS0B1 electronic paper panel that was recycled from price tags which were destined for a now bankrupt German department store chain, coupled with an ESP32-S3 microcontroller.

A printable snap-on back cover is in [hardware/back_cover](hardware/back_cover).

## Pins

The board only has two truly free GPIOs

* GPIO9
* GPIO41

The SAO ports, however, have many possibilities

* SAO1: GPIO2 and GPIO42
* SAO2: GPIO4 and GPIO5
* SAO3: GPIO7 and GPIO6
* I2C bus: SDA on GPIO17 and SCL on GPIO18

The row of WS2812-compatible LEDs is on GPIO38

## Buttons

* Menu +/-: GPIO40 / GPIO15
* User A/B: GPIO39 / GPIO16

# Applications
In its out of the box configuration the badge can show the 2026 Supercon schedule, act as a digital name tag, and cycle through a built-in collection of art from Hackaday's incredible Art Director Joe Kim. If you come up with additional apps that you'd like to share, feel free to make a pull request. Please add new apps into the `user_apps/` directory, not in `firmware/badge/apps/` so everyone can choose which new apps they want to take on their badge.

## Badge presence (Bluetooth LE, off by default)

`lib/presence.py` lets a badge announce itself so apps can count and list badges nearby. It is **off by default**: until you turn it on, Bluetooth is not even started. Turn it on by adding `"broadcast": true` to `/data/owner.json`, or from code with `presence.set_broadcast(True)` (saved to `owner.json`, other keys kept). `set_broadcast(False)` stops it.

Only two things are broadcast: your `maker_handle` from `owner.json` (printable ASCII, at most 16 characters, may be empty) and a random 3-byte id kept in `/data/presence.json`. The id is not derived from the MAC address. The advert is non-connectable and repeats every 400 ms:

```
02 01 06                        flags
LL FF  FF FF  'S' 'C' '2' '6'  01  ID ID ID  handle...
       company 0xFFFF  magic   ver  random id  0-16 ASCII
```

Apps do their own scanning with `bluetooth.BLE().gap_scan(...)`; `presence.parse(adv_data)` returns `(id_hex, handle)` for a badge advert and `None` for anything else. `presence.badge_id()` gives your own id, so you can skip your own advert. If your app shares the radio, only call `ble.active(True)` when `ble.active()` is `False`: on this firmware, re-activating a radio that's already on silently stops the presence advert. `presence` re-sends the advert every 30 s as a safety net.

Press Menu +/- to open the app menu, Menu +/- to pick an app, and User A or B to launch it. The badge remembers the last app launched from the menu (in `/data/last_app.json`) and starts it again at the next boot. Hold Menu + or Menu - while the badge boots to get the menu instead. To always boot into the menu, create `/data/boot.json` containing `{"resume": false}`.

# Displaying Images

The badge's display only supports three colors: white, black, red. Shading between those needs to be implemented by dithering pixels of those colors together. Unlike LCD, CRT, or other displays you may be used to, you cannot set multiple colors within a single pixel, each pixel is only one of the three colors.

The badge firmware picks a color for each pixel based on this logic:
- If the red value is >50% and blue and green are both <50%, then the pixel will be red.
- If the red, green, and blue values of the pixel are all <50%, then the pixel will be black.
- Otherwise the pixel will be white.

Additionally, since the display is so large, loading large images can easily run out of memory. Therefore, it is best to compress each image down to a limited color space before placing on the badge. This is easily done with [ImageMagick](https://imagemagick.org/), namely with the command `magick oldfile.png -remap scripts/palette.gif newfile.png`. This reduces the image down to a colorspace that only supports 3 colors, which are white, black, and red.

Based on the above pixel logic, where each pixel is already one of the three supported colors, it's easy to see how the image will be displayed. Luckily, but converting the image on your computer, you can see what it will look like before rendering it on the badge.


# Contributing

We are looking at PRs over the weekend, but we're also busy with the conference so it may take a while to look at them. Please put user apps and infrastructure changes into separate PRs so they are easier to review. We want to take apps more quickly, and infrastructure updates a little more carefully.