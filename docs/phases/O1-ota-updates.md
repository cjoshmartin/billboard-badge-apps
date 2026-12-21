# O1 Over-the-air updates and remote settings

*Phase brief, written with the work (Josh's decisions D-22 to D-28 in the [plan](../photo-frame-plan.md), 2026-12-21). Read [`README.md`](README.md) first.*

> **Since R1 (D-29):** releases are no longer tagged by hand as `badge-N`. A merge to `main` that changes the badge's files makes a `vX.Y.Z` release by itself (`.github/workflows/release.yml`, which replaced `badge-build.yml`), and the badge follows the latest unless `"firmware"` pins a version. The rest of this brief (the file, the swap, the rollback) is unchanged. See [`remote/RELEASING.md`](../../remote/RELEASING.md) and the [R1 handoff](../handoffs/R1.md).

## Goal

Josh changes the photo badge from his phone by editing **`remote/badge.json`** on `main`, and ships new badge software the same way. It's the calendar badge's remote control (its phase C1, https://github.com/cjoshmartin/E-paper-TickTick-calendar) ported as closely as fits: same file, same release steps, same rollback.

He can set (D-23):

* **Settings:** `interval_s`, `awake_s`, `led_brightness`, `low_battery`, `status_label` (S1's label on or off), and `check_every` (how often the hourly wake reads the file).
* **Refresh:** a value (`"refresh"`) the badge remembers; a new one forces **one clean redraw** (the panel white, then the picture) at the next wake that reads the file.
* **Firmware:** `"firmware": "<tag or sha>"`. The badge downloads and installs that build when it differs from what it runs, and rolls back by itself if it fails (D-24, D-25).

Secrets (Wi-Fi, the bridge's URL and token) never travel this way and never appear in the public file. No status goes back to GitHub; each remote read and its result go in the badge's own log.

## Design

| Part | Where | What |
|---|---|---|
| The file | `remote/badge.json` on `main`; `remote/README.md` (phone-readable keys and examples); `remote/RELEASING.md` | `{"v": 1, "interval_s", "awake_s", "led_brightness", "low_battery", "status_label", "check_every", "refresh", "firmware"}`, all but `v` optional. Public: never secrets. Committed as `{"v": 1}` (no release exists yet) |
| Fetching | `my_apps/photos/badge/_remote.py` `check()` | `GET https://raw.githubusercontent.com/cjoshmartin/billboard-badge-apps/refs/heads/main/remote/badge.json`, HTTP/1.0, **verified TLS** with pinned roots in `/data/certs/` (ISRG Root X1 first: the chain is Let's Encrypt YR2 → ISRG Root YR, cross-signed by X1; then DigiCert Global Root G2 and USERTrust RSA in case GitHub changes CA). 4 KB cap. Unknown keys ignored (the badge's own keys such as `url` and `token` too); a bad value ignored with a log note (as if absent); a missing, unreachable or non-v1 file changes nothing: the last good overrides stay (`/data/remote.json`) |
| Precedence | `_remote.effective()` | **A key in the file wins; remove it and the local setting is back.** `/data/photos.json` (from the gitignored `secrets/photos.json`) is never written; overrides apply in memory, per wake |
| When | `_remote.check_due()`, D-26 | Every button wake (User B, BOOT, Menu − into the app, RESET, a launch from the menu) and every `check_every`-th timer wake. The default comes from the measured cost (handoff) |
| The clock | `_remote.clock_needs_ntp()`, D-27 | TLS checks dates. The RTC is set from every bridge frame's `Date`; before a read, NTP (pool.ntp.org, time.google.com, time.cloudflare.com) when the RTC was never set (power loss, RESET) or nothing set it for 6 h (away from home, no bridge) |
| Order in the wake | `photos.py` `_remote_step()` | After Wi-Fi joins, before the frame download, so its settings apply to this wake's picture and label. The LED progress stays at its Wi-Fi step meanwhile. Never fails the wake |
| Build | `tools/make_manifest.py`, `.github/workflows/badge-build.yml` | Every pushed tag (or a manual run with a ref, once the workflow is on `main`) → `builds/<ref>/manifest.json` + `bundle.bin` on the **`badge-builds`** branch: `tools/install.py`'s file set from git, plus `/version.json`, without `fwguard.py`, the stock art (`/data/gallery`, `/data/graphics`) or the files the firmware keeps state in. Manifest: paths, sizes, sha256. No precompiling (`install.py` copies source too) |
| Install | `_remote.stage()` | Only when `firmware` differs from `/version.json` (pinned). Wipes `/upd/{new,prev,bad}`, fetches the manifest, checks paths against fwguard's units, free flash, streams the bundle into `/upd/new/` checking **every sha256**, checks the new `boot.py` starts with the guard block and that `boot.py`/`main.py` compile, needs `/apps/photos.py` and `/apps/_remote.py` in it, then writes `/upd/state.json` `staged` and resets |
| Swap, trial, rollback | `firmware/badge/fwguard.py` (root; **never updated remotely**, only by USB) | `boot.py`'s first block imports it only if `/upd/state.json` exists. Swap by units (`/lib`, `/apps`, `/data/fonts`, `/data/certs` directories; `/main.py`, `/boot.py`, `/version.json`, `/data/rendered_luts.py`, `/data/schedule.csv`): live → `/upd/prev/`, new → live, one rename each, each step idempotent. Then reset. Trial: each boot counts a try and arms a 300 s watchdog; Photos' `_finish()` calls `fwguard.confirm()` (not after an `error:` result, which is a code bug, not the network) and then feeds the watchdog until deep sleep. **2 boots in a row without finishing a wake → the 3rd boot puts `/upd/prev/` back**, and that ref isn't tried again until the line changes. The wake that started the update carries across the restarts (`_fw` in `boot.py`) |
| Version | `tools/install.py` | Writes `/version.json` (`ref` = the `badge-N` tag at HEAD if the installed files are clean, else the short sha) and clears `/upd` (a USB install ends any remote update) |
| boot.py | `firmware/badge/boot.py` | `fwguard.GUARD_BLOCK` first (one `os.stat` when nothing is pending), then F1's LED code, now at the `led_brightness` level from `/data/photos_led` |
| Log | `/data/photos_log.csv`, `tools/photos_log.py` | New columns `remote` (`same`, `changed`, `skip`, `missing`, `failed`, …), `rm_ms`, `fw` (the installed ref), `rm_note` (changes, ignored values, firmware events). `photos_log.py` sums them up |

Never: the MicroPython/LVGL binary, `/data/*.json` settings and secrets, the log and cache, `/data/panel_config.json`, `fwguard.py`, eFuses.

## Acceptance checks

Host (`pytest my_apps/photos/tests -k o1`):
- [x] Parsing and validation, unknown and local-only keys, every bad value, a bad file, an unreachable file
- [x] Precedence: remote wins while present, local back when removed; secrets can't be overridden
- [x] When it reads the file (button wakes always, timer wakes every Nth)
- [x] The clock: NTP parsing, UTC conversion, when NTP is asked
- [x] Forced refresh: once per new value
- [x] Update: manifest checks, a real build staged, corrupt/short/long/missing downloads refused with nothing live touched, guard-less `boot.py` and a non-compiling `main.py` refused, the staged swap, rollback after 2 failed wakes, a **power cut before every filesystem step** of swap and rollback (old or new, never a mix)
- [x] `boot.py`: the guard first, the LED feedback still working with it and at every brightness; `install.py`'s version; `photos_log.py`'s summary

On the badge: see the [handoff](../handoffs/O1.md).
