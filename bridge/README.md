# Photo frame bridge

Runs on the Mac mini. It picks vetted photos from Immich with [photo-screensaver](https://github.com/cjoshmartin/photo-screensaver)'s safety checks and serves them to the badge as ready-to-show e-paper frames. Design and decisions: [`../docs/photo-frame-plan.md`](../docs/photo-frame-plan.md).

* photo-screensaver is a pinned git submodule in `vendor/photo-screensaver`, used **unchanged**. The bridge imports its `core.py` and `screen.py`. At runtime it changes three things:
  * `api_key()` reads the macOS Keychain (`security find-generic-password -s immich-screensaver -w`) instead of Linux's `secret-tool`.
  * `"badge": "Badge"` is added to `core.LABELS`, so a report on the badge tags the photo `Screensaver/Badge`.
  * The pool target defaults to 1000.
* The config is `~/.config/badge-photo-bridge/config.json` and the pool is `~/.local/state/badge-photo-bridge` (set through `PHOTO_SAVER_CONFIG` and `PHOTO_SAVER_STATE`), so this pool is separate from the PC's.
* Every 10 minutes after the last run finished, `screen.run()` checks more photos (Immich rules, text check, `qwen3.5:4b` in the local Ollama), as the PC's systemd timer does.
* Before serving a photo, the bridge asks Immich about it again, exactly as `saver.py`'s `check()` does: thumbhash unchanged, `why_not()` (hidden people, `Screensaver/` tags, unmatched faces), not blocked here, and no private words in Immich's OCR. A person hidden in Immich, or a photo reported on the PC, is never served.
* No photos are written to disk. Rendered frames are kept in memory for the last 8.

## Set it up

1. Install tesseract and check out the submodule:
   ```bash
   brew install tesseract
   git submodule update --init bridge/vendor/photo-screensaver
   ```
2. Install the service. It copies the bridge to `~/.local/share/badge-photo-bridge`, makes a virtualenv there, creates the config with a random token (mode 600), and starts the LaunchAgent `com.cjoshmartin.badge-photo-bridge`:
   ```bash
   bridge/install.sh
   ```
   Run it again after pulling changes. `bridge/install.sh --uninstall` stops and removes it.
3. In Immich, go to Account Settings > API Keys and make a key with these permissions: `asset.read`, `asset.view`, `person.read`, `face.read`, `tag.read`, `tag.create`, `tag.update` and `tag.asset`.
4. Store the key in the login Keychain. It asks for the key, so it never appears in a command line or your shell history:
   ```bash
   security add-generic-password -s immich-screensaver -a "$USER" -w
   ```
   To replace a key, add `-U`.
5. In `~/.config/badge-photo-bridge/config.json`, set `immich_url` to your server, for example `http://<immich-host>:2283`.
6. Within a minute `/health` should show photos being cleared:
   ```bash
   curl http://127.0.0.1:8765/health
   ```

The badge needs the token: `~/.local/share/badge-photo-bridge/.venv/bin/python -m badge_bridge token`, run from `~/.local/share/badge-photo-bridge`.

## Settings

In `config.json`, next to photo-screensaver's own settings (`vision_model`, `hold_unmatched_faces`, `show_names` and the rest, see its README):

| Setting | Default | Does |
|---|---|---|
| `immich_url` | (empty) | Your Immich server, `http://<immich-host>:2283` |
| `token` | random | What the badge sends as `Authorization: Bearer <token>` |
| `port`, `bind` | `8765`, `0.0.0.0` | Where it listens |
| `style` | `"guide"` | How photos are dithered. `guide`: the upstream README's method ("Displaying Images"), a remap to `firmware/scripts/palette.gif`. `bridge`: the two-axis dither below, which keeps red to clearly red areas and can use B1 gray |
| `red` | `0.5` | Style `bridge` only. 0 to 1: how readily warm tones turn red. 0 never uses red ink |
| `gray_level` | `150` | Style `bridge` only. How light the B1 panel's gray is, 0 to 255 |
| `pool_target` | `1000` | Checking stops once this many photos are cleared |
| `check_every_minutes` | `10` | The pause between background checks |
| `history` | `50` | Photos remembered per badge, for "previous" |

Changes are picked up on the next request, without a restart.

## API

Everything except `/health` needs `Authorization: Bearer <token>`; without it the answer is `401`.

| Request | Answer |
|---|---|
| `GET /frame?dir=next\|prev\|current&panel=b1\|84` | The frame: `application/octet-stream`, exactly 161 280 bytes. Headers `X-Photo-Id: <asset id>`, `X-Mixed: 1\|0`, `X-Utc-Offset: <seconds east of UTC>` (this Mac's time zone, so the badge can log local times; optional for the badge) and `X-Status-Corner: tl\|tr\|bl\|br` (where the badge should draw its battery and next-refresh label; optional, the badge uses `tr` without it) |
| `POST /report?id=<asset>&panel=b1\|84` | Tags the photo `Screensaver/Badge` in Immich and blocks it here, then answers like `dir=next` (with the same headers). If Immich can't be reached, the tag is queued and sent later, and the photo is blocked here anyway. Header `X-Reported: tagged\|queued` |
| `GET /preview.png?id=<asset>&panel=b1\|84[&red=0.5]` | The dithered frame as a PNG, for checking on the Mac. Without `id`, the badge's current photo. `404` if the photo isn't cleared or may not be shown now |
| `GET /health` | No token needed. `ok`, `problem`, the cleared count, queued labels and the last check run. No photo data |

* `dir=next` goes forward through the history, then picks a new photo from the pool. `prev` goes back (it stays on the oldest). `current` is the last one served. Every photo is re-checked with Immich just before it's served; one that fails is dropped from the history and skipped.
* An optional `badge=<name>` keeps a separate history per badge (default `badge`).
* `503` with a JSON `error` means nothing can be shown right now: no photos cleared yet, Immich down, or no key or address set. The badge should keep what it shows.
* `400` is a bad argument.

### Frame format

Verified against `firmware/badge/lib/epd.py` (`mask = 1 << (7 - (idx & 7))` in its LVGL flush) and `user_apps/photo_upload` (`0x80 >> (i & 7)` in `photo_upload.html`'s `pack()`), and checked by `tests/test_frame.py`:

* The black plane (80 640 bytes), then the red plane (80 640 bytes).
* Each plane is 960×672, MONO_HLSB: 120 bytes per row, top row first, and in each byte the **most significant bit is the leftmost pixel**.
* Bit 1 = ink. White is neither bit, black is the black bit, red is the red bit.
* On a B1 panel, gray is **both bits set**, which needs a mixed-mode refresh (`display.update(mixed=True)`, see `firmware/README.md`). `X-Mixed: 1` says the frame has gray in it. `panel=84` frames never have both bits set.

The badge can copy the two halves straight into `display._framebuffer_black` and `display._framebuffer_red`, as photo_upload does.

### The image

Immich's `preview` JPEG, EXIF rotation applied, is scaled to cover 960×672 and cropped, centred on the bounding box of the faces Immich found, otherwise on the centre. The contrast is stretched a little and it's sharpened. Then it's dithered in one of two styles (setting `style`):

* **`guide`, the default** (Josh's pick, 2026-12-20): the upstream README's method, `magick in.png -remap scripts/palette.gif out.png`. Every pixel goes to the nearest of white, pure red and black with Floyd–Steinberg. Red dots appear wherever a pixel is nearer red than black or white, so warm and light tones get a sprinkling of red. No gray.
* **`bridge`**: Floyd–Steinberg to white, black and red, plus gray on a B1 panel. Redness (red minus the larger of green and blue) starts past photo_upload's bar for the `red` setting, `150 - 120 × red`, and the error is spread in brightness and redness together, so warm areas get red dots in proportion to how red they are and neutral and skin tones stay out of red. A frame takes about 0.3 s on the Mac mini.

If anyone in the photo has a name in Immich, the names go in a small black-on-white label in the corner with the fewest faces (bottom left on a tie), written as `saver.py`'s `who_is_in()` writes them ("Ana, Ben and 1 other"). The function is read from `saver.py` itself, which can't be imported here because it needs GTK.

The badge draws its own status label ("87% · next 3:05 PM", [`my_apps/photos`](../my_apps/photos/README.md)) on top of the frame. `X-Status-Corner` names the corner for it, chosen the same way as the names label's, for a 400×44 box (the badge's widest label is 361×37) 12 px from the edges: never over the names label, then the fewest faces, then the least face area, and on a tie top right, top left, bottom right, bottom left. The frame itself is unchanged.

## Commands

From `~/.local/share/badge-photo-bridge` (or `bridge/` with its own virtualenv):

| Command | Does |
|---|---|
| `.venv/bin/python -m badge_bridge serve` | What launchd runs |
| `.venv/bin/python -m badge_bridge check 20` | Checks up to 20 more photos now |
| `.venv/bin/python -m badge_bridge status` | What `/health` would say |
| `.venv/bin/python -m badge_bridge token` | Prints the token |
| `.venv/bin/python -m badge_bridge render in.jpg out.png --panel b1 [--style guide\|bridge] [--red 0.5]` | Dithers a local image, to try settings. No Immich needed |

Logs: `~/Library/Logs/badge-photo-bridge.log`.

## Tests

No network: Immich and Ollama are faked on 127.0.0.1.

```bash
python3 -m venv bridge/.venv
bridge/.venv/bin/pip install -r bridge/requirements.txt pytest
bridge/.venv/bin/python -m pytest bridge
```
