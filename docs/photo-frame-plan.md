# Photo frame plan

The first of Josh's own apps for this repo: a port of [photo-screensaver](https://github.com/cjoshmartin/photo-screensaver) to the Billboard Badge. It shows a vetted photo from Josh's Immich server on the 9.7" e-paper and changes it every hour. The badge runs on battery and sleeps in between.

This repo keeps the **stock firmware and app switcher** (unlike the calendar fork, which replaced them). The photo frame is one app in the switcher, next to the stock apps and the ones that come later.

Phase briefs are in [`phases/`](phases/README.md), and handoffs go in [`handoffs/`](handoffs/TEMPLATE.md).

## How it fits together

```mermaid
flowchart LR
  I[(Immich)] -- random photos, faces, tags, OCR --> B
  O[Ollama qwen3.5:4b<br/>on the Mac mini] -- vision check --> B
  B[Bridge on the Mac mini<br/>photo-screensaver core + HTTP] -- "frame: 960×672 planes" --> G[Badge: Photos app]
  G -- "report (BOOT)" --> B -- Screensaver/Badge tag --> I
  P[Josh's phone<br/>rating page] -- "👍 / 👎" --> B
```

* **Bridge** (`bridge/`, runs on the Mac mini). It reuses photo-screensaver's `core.py` and `screen.py` unchanged, pulled in as a pinned git submodule. It runs the same safety pipeline as the PC screensaver (Immich rules, text check, vision model), with the Ollama on the Mac mini, and keeps its **own** cleared pool in `~/.local/state/badge-photo-bridge`. Before serving a photo it asks Immich again (as `saver.py` does), so people hidden and photos reported on the PC are left out on the badge too. It crops and dithers the photo for the panel and serves it on a LAN port.
* **Quality score** (Q1, in the bridge). A background job measures how each cleared photo looks on the e-paper, adds Immich's favourites, stars and named people and the badge's skips, returns and reports, and scores it 0 to 100. Josh rates photos on a phone page to calibrate it, then may set a cut-off so the frame only picks good photos (D-31, D-32). Q2 adds what the vision model already on the Mac mini sees in each photo: pets (from the check), people posing, faces, throwaway shots and a 1-10 "frame-worthy" rating (D-33).
* **Badge app** (`my_apps/photos/`). It wakes every hour, joins Wi-Fi, gets the next frame, copies it into the framebuffers, refreshes the panel, and goes back to deep sleep.

### Why the bridge has its own pool

The PC screensaver's record lives in SQLite on the Omarchy PC. Sharing it would mean the PC must be on. The Mac mini is always on and already runs Ollama, so it does its own checks. The cost is that it checks some photos the PC has already checked, plus a second `photos.db`. Reports from either side are tags in Immich, so both honour them.

## Decisions

| ID | Decision | Source |
|---|---|---|
| D-1 | New public repo `cjoshmartin/billboard-badge-apps`, seeded from upstream with its full history. `upstream` is a fetch-only remote. Not a GitHub fork, because the account already has one. | Josh, 2026-12-20 |
| D-2 | Keep the stock firmware and app switcher. Josh's apps live in `my_apps/<app>/`. `user_apps/` and `firmware/badge/apps/` stay as upstream has them, so upstream merges stay clean. | Josh; folder name by the planner |
| D-3 | Installed on the badge: the stock apps (schedule, nametag, gallery) plus Josh's apps. No community apps from `user_apps/`. | Josh |
| D-4 | The TickTick calendar isn't ported yet. It stays on the first badge and in the old fork. | Josh |
| D-5 | It runs on a **second badge**. User B works on it. The calendar badge isn't touched. | Josh |
| D-6 | The bridge runs on the **Mac mini** (always on, Ollama with `qwen3.5:4b` already there). | Josh |
| D-7 | The photo changes **every hour**. | Josh |
| D-8 | Buttons: **User A = previous**, **User B = next**, **BOOT = report**. Reporting tags the photo `Screensaver/Badge` in Immich (left out everywhere) and moves to the next one. Undo stays on the PC. | Josh |
| D-9 | Colour: **stock first, then tones**. v1 dithers to white/black/red, plus gray on a B1 panel. A later phase moves to the multi-tone palette from upstream PR #48 (`tone_grid.py`): about 48 grays, reds, maroons and pinks, B1 only. True full colour isn't possible on this panel, which has no green or blue ink. | Josh |
| D-10 | **Battery with deep sleep**, waking hourly like the calendar. Buttons wake it (see D-12). | Josh |
| D-11 | Pre-approved: install tesseract (Homebrew) and esptool/mpremote/pytest in virtualenvs on the Mac mini; run the bridge as a launchd LaunchAgent on a LAN port; flash and copy files to the second badge over `/dev/cu.usbmodem*`. **Not** pre-approved: merging PRs to `main` (Josh merges). | Josh |
| D-12 | Wake buttons: deep-sleep wake needs RTC GPIOs (0–21 on the ESP32-S3). **User B (GPIO16), Menu − (GPIO15) and BOOT (GPIO0) can wake it. User A (GPIO39) and Menu + (GPIO40) can't.** So B wakes it and shows the next photo, BOOT wakes it and reports, and Menu − wakes it into the app switcher (it stays awake there). User A = previous works while it's awake: after any wake, the app stays up for 60 s (D-19). | Planner, from the pins |
| D-13 | The badge boots straight back into the photo app after a deep-sleep wake. This uses upstream PR #18 ("Resume the last launched app at boot"), cherry-picked, so the infrastructure change matches upstream's. | Planner |
| D-14 | Frames go over the wire as the panel's native two 1-bit planes (black, red; 2 × 80 640 bytes), as upstream's photo_upload app does. No PNG decode on the badge, which is slow and memory-hungry at 960×672. | Planner |
| D-15 | A new case with User A and B reachable comes later, as its own phase. | Josh |
| D-16 | Privacy (the repo is public): no Immich URL, API key, LAN IPs, Wi-Fi names or real photos in git. Use placeholders (`http://<immich-host>:2283`, `192.168.1.x`, `[Wi-Fi name]`). Config and credentials live outside the repo or in gitignored files. | Standing rule |
| D-17 | The README stays in sync with every feature change, in the same PR. | Standing rule |
| D-18 | The second badge has the same 505060 LiPo as the calendar badge, not plugged in yet. Build deep sleep now; USB until Josh connects it (OQ-1). | Josh, 2026-12-20 |
| D-19 | After a B or BOOT wake it stays awake **60 s** so User A (previous) works. Every press restarts the 60 s (OQ-2). | Josh |
| D-20 | **Show names** of the people in the photo (from Immich) in a small corner label, as `show_names` does on the PC (OQ-3). The bridge draws it into the frame. | Josh |
| D-21 | **Crop to fill** 960×672, centred on the faces' bounding boxes when Immich has them, otherwise the centre. Portrait photos lose top and bottom (OQ-4). | Josh |
| D-22 | **Remote control through a file on GitHub**, copied from the calendar badge's C1 as closely as fits: `remote/badge.json` on `main` (public, read over verified HTTPS from raw.githubusercontent.com). **A key in the file wins; remove it and the local setting is back.** Nothing is reported back to GitHub. | Josh, 2026-12-21 |
| D-23 | The file may set `interval_s`, `awake_s`, the LED brightness (`led_brightness`), the low-battery % (`low_battery`), S1's status label on or off (`status_label`), and a `"refresh"` value that forces one redraw (here a clean one: white, then the picture). **Secrets (Wi-Fi, the bridge's URL and token) never travel this way** and never appear in the public file; the badge ignores them there. | Josh, 2026-12-21 |
| D-24 | **Updates come from GitHub the calendar's way:** tag a release `badge-N`, a GitHub Action builds it onto the `badge-builds` branch, and Josh points `remote/badge.json`'s `"firmware"` line at the tag. A merge to `main` alone never changes the badge. **Superseded by D-30** (the builds on `badge-builds` stay; the manual tag, the `badge-N` names and "a merge never changes the badge" are gone). | Josh, 2026-12-21 |
| D-25 | **Automatic rollback after 2 wakes that don't finish.** The guard (`fwguard.py`) is only ever updated over USB. | Josh, 2026-12-21 |
| D-26 | **When the badge reads the file:** on every button wake, and on every `check_every`-th hourly wake (a setting, local and remote). Default **1** (every wake) for now: the calendar badge measured a verified-TLS read of the same kind at 0.73 to 3.63 s, median 1.3 s, on the same board and firmware, under Josh's rule of thumb "more than ~2 s a wake → check every N wakes". This badge measured 0.54 to 1.06 s, median 0.58 s (handoff O1), so the default stays 1. | Agent (O1), from the measurement, by Josh's rule |
| D-27 | **The clock for TLS:** the RTC is set from every bridge frame's `Date` (as before). Away from home there's no bridge, so before a read the badge asks NTP when the RTC was never set or nothing set it for 6 h, as the calendar's `clock.sync()` does. | Agent (O1), from Josh's brief |
| D-28 | **What an update may replace:** `/lib`, `/apps` (stock apps and Josh's), `/data/fonts`, `/data/certs`, `/main.py`, `/boot.py`, `/version.json`, `/data/rendered_luts.py`, `/data/schedule.csv`. Never `/data`'s settings, secrets, log, cache or `panel_config.json`, the stock art (`/data/gallery`, `/data/graphics`: 2.3 MB, USB only), `fwguard.py`, or the MicroPython image. `tools/install.py` records the version (`/version.json`) and clears any staged update. | Josh (the set), agent (the stock art and the units) |
| D-29 | **The app menu can't keep the badge awake for long.** If the switcher's menu came from Photos (a press while it runs, a Menu − wake, or a menu button held at boot) and nobody touches it for **3 minutes**, the switcher goes back to Photos, which redraws the current photo and sleeps with no awake window. A menu opened from another app stays. And a menu button opens the menu only once it has been down 30 ms (handoff M1). | Josh's request, 2026-12-21; timings by the agent (M1) |
| D-30 | **Automatic, semantically versioned releases, and the badge follows the latest** (replaces D-24's manual release). (1) Every push to `main` that changes what goes on the badge (`tools/make_manifest.py`'s file set, or `my_apps/apps.txt`) makes a release; docs-, bridge- and tooling-only merges don't. (2) The version comes from the PR titles (Conventional Commits): `fix:` patch, `feat:` minor, `feat!:`/`fix!:` (any `type!:`) or a body line starting `BREAKING CHANGE` major, anything else patch; the PR is found through the API for merge commits, else the commit's own subject; several PRs: the biggest bump. The first release is `1.0.0`. Tags are `vX.Y.Z`, each with a GitHub Release listing the PRs. Counted from the last tag (not only the push), so a run GitHub cancels or that fails is caught up by the next. (3) With no `"firmware"` key in `remote/badge.json` (or `"latest"`), the badge installs the newest release when it's newer (semver precedence, so a USB dev install `1.2.0+3.gabc1234` stays until a newer release); `"1.2.0"` or `"v1.2.0"` pins exactly that version, older too. A value that's neither holds the badge where it is. (4) A release that rolled back is remembered: while following `latest` it's never tried again, only a newer one; a pin to it tries it again only if the line said something else since. Built, published and only then announced (`badge-builds/latest.json`, written last) by one workflow, `release.yml`. | Josh (1 to 3, the bad-release rule), 2026-12-21; agent (R1: counting from the last tag, the hold on a bad line) |
| D-31 | **A "good photo" score, and selection only once Josh picks a cut-off.** Every cleared photo gets two scores, 0 to 100: **e-paper** (deterministic features of the frame the badge would really get: the same crop, tone, dither, style and `panel=84`; above all how far it goes from light to dark and how much is flat mid-gray dither) and **combined** (plus Immich's favourite, stars, albums and named people, read only, and the badge's BOOT reports, quick User B skips and User A returns). Hand-set weights until Josh has rated enough photos (30, with 8 of each kind), then `python -m badge_bridge calibrate` fits them to his ratings and reports how each signal agrees, with a table of cut-offs. **Selection (`min_score` or `keep_top_pct`) is off by default**; when on, `dir=next` picks from the photos that pass, and falls back to the whole pool if fewer than `min_keep` (50) pass or the re-check refuses every passing one. Scores, ratings and caches live only in the bridge's state dir. No AI quality model yet. | Josh (approved plan, steps 1 to 3), 2026-12-21; features, weights and thresholds by the agent (Q1) |
| D-32 | **Feedback and the rating page.** The badge adds `why=<wake>` to every request (optional for the bridge, which still serves requests without it), so a User B skip isn't confused with the hourly wake. The rating page is on the bridge (`/rate`, LAN), one e-paper render at a time with 👍 / 👎 / Skip, sampled evenly across the e-paper score range. It has its own random key (`rating_key` in the bridge's config), given once in a link and then kept in a year-long `HttpOnly`, `SameSite=Strict` cookie, because the badge's bearer token can't easily go on a phone. | Josh (approved plan, step 3 and the page), 2026-12-21; auth design by the agent (Q1) |
| D-33 | **What is in the photo counts too (Q2).** Josh's 840 ratings follow content, not dithering, so the score adds the local vision model's view, reusing what's there: photo-screensaver's check already asks every photo whether it's a screenshot and how many pets are in it (`photos.db`), and the score reads the **pet count** from there without asking again. The bridge asks one more structured question per cleared photo (Ollama `format` schema: caption, subject, people, posed, faces clear, blurry, exposure, accidental or throwaway, 1-10 frame-worthy), cached per photo in `quality.db` by model and prompt. Those features have no default weights; `calibrate` weighs them with the rest (L2 = 10, picked by cross-validation). The content job **never uses the model while the check does** (it waits on the check's lock and its timer). Tested and left out: the subject categories, a probe on caption embeddings, and Immich's CLIP neighbours (their gain came from near-duplicates of the same event). `favor_pets` (the screensaver's, default 3) only changes how often a passing photo comes up, not whether it passes. | Josh (Q2 brief), 2026-12-22; features, prompt and thresholds by the agent (Q2) |

## Open questions

| ID | Question | Default until answered |
|---|---|---|
| OQ-5 | Is the second badge's panel a B1 (gray and tones possible) or an '84? | P0 reads `display.supports_grayscale` |
| OQ-6 | What should the new case (E1) do besides making User A and B reachable? | Asked when wave 3 starts |

## Risks

* **Tone phase and panel health.** The PR #48 trick uses unbalanced "nudge" waveforms and balances DC in software. Wrong sequences could leave DC on the panel. T0 keeps the PR's balancing, adds a check that every sequence nets to zero, and never runs untested sequences on the panel.
* **Battery life.** An hourly wake with Wi-Fi plus a ~30 s full colour refresh costs far more than the calendar's four wakes a day. A1 logs the battery voltage on every wake, and I1 estimates days per charge from that and the datasheets (no current meter, like the calendar).
* **Missed photos.** The vision model is small (see photo-screensaver's README). The badge only ever shows photos that passed every check and were re-checked against Immich just before serving.
