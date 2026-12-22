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
* **Quality score (Q1, Q2):** a background job measures how well each cleared photo suits the e-paper, on the frame the badge would really get, and adds what Immich and the badge say about it and (Q2) what the local vision model sees in it: pets, people posing, a frame-worthy moment or a throwaway shot. Josh rates photos on his phone to calibrate it. The frame can then pick only the good ones, from the cut-off he chooses. See [Quality score](#quality-score-q1-q2).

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
| `rating_key` | random | The rating page's key (Q1): open `/rate?key=<rating_key>` once on the phone |
| `score_every_minutes` | `10` | The pause between background scoring runs (Q1) |
| `min_score` | `null` (off) | Q1 selection: `dir=next` only picks photos whose combined score is at least this (0 to 100) |
| `keep_top_pct` | `null` (off) | Q1 selection, the other way: only the best this % of the scored photos. `min_score` wins if both are set |
| `min_keep` | `50` | With selection on, if fewer photos than this pass, selection is ignored so the frame never runs dry |
| `content_score` | `true` | Q2: ask the vision model what is in each cleared photo, for the score |
| `content_every_minutes` | `5` | Q2: the pause between content runs (each up to an hour, always giving way to the check) |
| `content_model` | `null` | Q2: the Ollama model to ask; `null` uses the check's `vision_model` |

From photo-screensaver's own settings, two matter here too: **`favor_pets`** (default 3) makes photos the check counted pets in come up that many times as often in the pool's weighted order, like `favor_people` for faces; it changes how often a photo is picked, not whether it passes selection. **`offline_photos`** is 0 here: the screensaver's copies for when Immich is down aren't used, and the bridge keeps no photos on disk.

Changes are picked up on the next request, without a restart.

## API

Everything except `/health` and the rating page needs `Authorization: Bearer <token>`; without it the answer is `401`. The rating page (`/rate…`) needs the rating key instead, and `/scores` takes either.

| Request | Answer |
|---|---|
| `GET /frame?dir=next\|prev\|current&panel=b1\|84` | The frame: `application/octet-stream`, exactly 161 280 bytes. Headers `X-Photo-Id: <asset id>`, `X-Mixed: 1\|0`, `X-Utc-Offset: <seconds east of UTC>` (this Mac's time zone, so the badge can log local times; optional for the badge) and `X-Status-Corner: tl\|tr\|bl\|br` (where the badge should draw its battery and next-refresh label; optional, the badge uses `tr` without it) |
| `POST /report?id=<asset>&panel=b1\|84` | Tags the photo `Screensaver/Badge` in Immich and blocks it here, then answers like `dir=next` (with the same headers). If Immich can't be reached, the tag is queued and sent later, and the photo is blocked here anyway. Header `X-Reported: tagged\|queued` |
| `GET /preview.png?id=<asset>&panel=b1\|84[&red=0.5]` | The dithered frame as a PNG, for checking on the Mac. Without `id`, the badge's current photo. `404` if the photo isn't cleared or may not be shown now |
| `GET /health` | No token needed. `ok`, `problem`, the cleared count, queued labels and the last check run, and under `quality` the photos scored and rated, the weights in use (`default` or `fitted`), the selection and the last scoring run, and (Q2) how many photos the vision model has described and its last content run. No photo data |
| `GET /scores[?list=1]` | Q1. The token or the rating cookie. How the scores spread (counts per band of 10, e-paper and combined), the selection and how many pass it. `list=1` adds every photo's id, scores and features |
| `GET /rate` and `/rate/…` | Q1's rating page, below. The rating key, not the token |

* `dir=next` goes forward through the history, then picks a new photo from the pool. `prev` goes back (it stays on the oldest). `current` is the last one served. Every photo is re-checked with Immich just before it's served; one that fails is dropped from the history and skipped.
* An optional `badge=<name>` keeps a separate history per badge (default `badge`).
* An optional `why=<reason>` on `/frame` and `/report` says what made the badge ask: its wake (`timer`, `b`, `a`, `boot`, `reset`, `power_on`, `menu`, `menu_idle`, …). The bridge keeps it as feedback for the quality score, so it can tell User B skipping a photo from the hourly wake. Requests without it work as before. `400` if it isn't 1 to 32 letters, digits, `-` or `_`.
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
| `.venv/bin/python -m badge_bridge rating-key` | Prints the rating page's key |
| `.venv/bin/python -m badge_bridge score [N]` | Measures up to N more photos for the quality score now (the service does this by itself; needs the Keychain, so run it from a GUI session) |
| `.venv/bin/python -m badge_bridge content [N] [--minutes M]` | Asks the vision model about up to N more photos now (Q2; the service does this by itself; needs the Keychain) |
| `.venv/bin/python -m badge_bridge calibrate [--no-save]` | How each signal and the scores agree with Josh's ratings, and the cut-off table. With enough ratings it fits the weights and saves them (`--no-save`: report only). No Immich needed |

Logs: `~/Library/Logs/badge-photo-bridge.log`.

## Quality score (Q1, Q2)

Many cleared photos are safe but dull on a three-colour panel, or simply not ones anyone would frame. The score finds the ones that are worth showing: Q1 measured how each photo looks on the panel, and Q2 adds what is in it, from the vision model the check already uses.

### What's measured

`badge_bridge/quality.py`, on `frame.render_steps()`: the same crop, tone and dither as the frame, for the configured `style` and `panel=84` (what the badge asks for), without the names label. Each feature takes a few milliseconds (Pillow only):

| Feature | What |
|---|---|
| `ink_sd` | How far the dithered frame goes from light to dark: the standard deviation of the local ink density in ~12 px blocks. Dull and all-gray frames are low |
| `mid_gray` | The share of the frame at 30 to 70 % ink: flat "gray" dither |
| `texture` | The share that's dither of any density (12 to 88 % ink), with `solid_ink` and `solid_white` the rest |
| `dark` | How far solid ink goes past 40 % of the frame: a mostly black photo |
| `spread` | 5th to 95th percentile of brightness after `prepare()` |
| `sharpness` | log10 of the variance of the Laplacian of the cropped photo |
| `structure` | The correlation of the blurred dither with the blurred photo, at a quarter of the size. Floyd–Steinberg keeps local averages, so it's near 1 for nearly every photo; only the worst few differ |
| `faces`, `face_area`, `face_kept` | Immich's faces in the frame, their share of it, and how much of them the crop kept |
| `red`, `red_solid` | The share of red ink, and of solid red areas (usable red rather than a sprinkle of red dots) |

From Immich, read only, every 3 days: favourite, star rating (`-1`, rejected, counts against), album membership (needs `album.read` on the API key; without it albums are left out), and how many named people are in it. From the badge: **BOOT reports**, **quick skips** (a `next` by User B within 10 minutes of the photo going up; from a badge that sends no `why`, any `next` that soon) and **returns** (User A going back to a photo).

### What's in the photo (Q2)

Josh's ratings turned out to be about content (who or what is in the photo) far more than about how it dithers, so the score also uses what the local vision model (`vision_model`, `qwen3.5:4b` in Ollama) sees:

* **From the check, not asked again.** photo-screensaver's check asks every photo whether it's a screenshot (those aren't cleared) and how many pets are in it, and keeps the answers in `photos.db`. The score reads the pet count from there (`pets`, up to 3).
* **One more question per photo** (`badge_bridge/content.py`), with Ollama's `format` JSON schema: a one-line caption, the main subject, how many people, posed or not, faces clear, blurry, well exposed or not, an accidental or throwaway shot, and 1 to 10 for "how much would a family want this on a picture frame". Features: `people_n`, `posed`, `faces_clear`, `blurry`, `bad_exposure`, `accidental`, `frame`. The subject (`is_person`, `is_landscape`, ...) is kept but not weighed, and the caption isn't a feature (neither helped in cross-validation; the caption comes first so the model says what it sees before judging). A missing or nonsensical field is left out (`None`), and the score treats it as typical. The photo goes at 768 px on its long side; about 6 to 8 s a photo on the Mac mini's M4 when nothing else is using Ollama.

The answers are kept per photo in `quality.db` (`content` table), keyed by the model and the prompt (`content.version()`): change either and every photo is asked again. Captions and answers stay there, on the Mac. The service runs `python -m badge_bridge content` at `nice 15` (`content_every_minutes` after each run, an hour at most each), and it **gives way to the check**: no question starts while the check holds its lock or is due to start within 90 s, so the two never use the model at once. A model error (Ollama down, or its MLX runner failing) stops the run without keeping anything; an answer that isn't JSON is kept as unreadable, so it isn't asked again and again.

### The score

Two logistic scores, 0 to 100, in `badge_bridge/scoring.py`: **e-paper** (the features only) and **combined** (those plus Immich's signals, the badge's feedback and, from Q2, the pet count and the vision model's answers; selection uses this one). Each term is a weight times the feature standardised against an anchor, clipped to ±3. Until Josh has rated enough photos the weights are hand-set (`DEFAULT_EPAPER`, `DEFAULT_SIGNALS`), with anchors at the median and spread of the cleared photos, so 50 is a typical photo. `calibrate` fits them to his ratings (L2-regularised logistic regression, `L2 = 10`, by Newton's method, once there are 30 ratings with 8 of each kind) and saves them to `quality_model.json`; delete that file to go back to the defaults. The Q2 features have no default weights: only a fit gives them any, so until `calibrate` runs they change nothing.

Scores are worked out when needed from what's stored, so new weights apply at once. The measurements are kept per photo in `~/.local/state/badge-photo-bridge/quality.db` (with the signals, ratings and badge events), keyed by a version that changes with the features, `frame.py` and the render settings; a change means every photo is measured again (about 3 minutes for 1000). The service runs `python -m badge_bridge score` at `nice 15` two minutes after it starts and then `score_every_minutes` after each run finishes, like the background check, so `/frame` never waits on it.

### Selection

Off by default. Set `min_score` (or `keep_top_pct`) in `config.json` once a cut-off is chosen; it applies on the next request. Then `dir=next` tries the photos that pass first, in the pool's usual weighted order, and the rest only if every passing photo fails the re-check. If fewer than `min_keep` cleared photos pass, selection is ignored. Photos not scored yet don't pass. `prev`, `current` and the history are unchanged. `/health` shows the selection and how many pass.

### The rating page

`http://<mac-lan-ip>:8765/rate`, on the LAN. One photo at a time, as the e-paper render (the PNG `/preview.png` makes), with big 👎 / Skip / 👍 buttons (or ←, ↓, →), "Show the photo" for Immich's small thumbnail, and Back to change the last few. It loads the next three ahead. The photos come from ten equal-sized bands of the e-paper score, each from the band with the fewest ratings so far, so 60 ratings cover the whole range. Every photo is re-checked with Immich like the frame's. Ratings go in `quality.db`, never in git; rating a photo again replaces the old one.

**Access:** the badge's bearer token can't go on a phone, so the page has its own random key, `rating_key` in `config.json` (made on the first start; `python -m badge_bridge rating-key` prints it). Open `http://<mac-lan-ip>:8765/rate?key=<rating_key>` once: the bridge sets an `HttpOnly`, `SameSite=Strict` cookie for a year and drops the key from the address bar. The key is never written to the log. It's plain HTTP on the LAN, like the badge's token: anyone on the network who sees the traffic can see it. To revoke it, delete `rating_key` from `config.json` and restart the service; a new one is made.

### Calibrating

```bash
cd ~/.local/share/badge-photo-bridge && .venv/bin/python -m badge_bridge calibrate
```

It prints how each signal agrees with the ratings (AUC: 1 = always ranks good above bad, 0.5 = chance, below 0.5 = higher is worse), the e-paper and combined scores' AUC and agreement at 50, how many rated photos have the vision model's answers, the 5-fold cross-validated AUC of the e-paper, Q1 (e-paper, Immich, badge), content (vision model, pets) and combined fits, and a table: for each `min_score`, how many photos it keeps and how many of the rated good ones it keeps and bad ones it drops. Pick a cut-off from the table and put it in `config.json`.

## Tests

No network: Immich and Ollama are faked on 127.0.0.1.

```bash
python3 -m venv bridge/.venv
bridge/.venv/bin/pip install -r bridge/requirements.txt pytest
bridge/.venv/bin/python -m pytest bridge
```
