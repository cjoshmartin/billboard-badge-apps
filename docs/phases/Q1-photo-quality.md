# Q1 Photo quality score and rating page

*Phase brief, written with the work (Josh approved the plan on 2026-12-21; decisions D-31 and D-32 in the [plan](../photo-frame-plan.md)). Read [`README.md`](README.md) first.*

## Goal

About 1000 photos are cleared for the frame, by safety checks only. Nothing judges whether a photo **looks** good on a white/black/red panel, and many are dull or mostly gray there. Q1 gives every cleared photo a "good photo" score, lets Josh rate photos on his phone to calibrate it, and lets the frame show only the photos above a cut-off once he picks one.

This phase is steps 1 to 3 of the approved plan: deterministic e-paper features, Immich's signals and the badge's feedback. **No AI quality model yet.**

## Design

| Part | Where | What |
|---|---|---|
| E-paper features | `bridge/badge_bridge/quality.py` | Measured on `frame.render_steps()`: the frame's own crop, `prepare()` and dither, for the configured `style` and `panel=84`, without the names label. `ink_sd` (how far the frame goes from light to dark), `mid_gray` (flat 30-70 % dither), `texture`, `solid_ink`/`solid_white`, `dark` (solid ink past 40 %), `spread`, `sharpness` (Laplacian variance), `structure` (blurred dither vs blurred photo), `faces`/`face_area`/`face_kept`, `red`/`red_solid`. Pillow only, ~40 ms a photo |
| Immich signals | `bridge/badge_bridge/scorer.py` | Read only: `isFavorite`, `exifInfo.rating` (1-5, -1 rejected), albums (`GET /albums?assetId=`, needs `album.read`; left out on a 401/403), named people (faces and `people` with a name). Refreshed every 3 days |
| Badge feedback | `bridge/badge_bridge/qstore.py`, `server.py`, `my_apps/photos/badge/` | The badge sends `why=<wake>` with every `/frame` and `/report` (optional for the bridge). Each badge request is an event in `quality.db`: kind, why, the photo served, the one it replaced, and how long that one had been up. Derived: **quick skips** (`next` by User B, or with no `why`, within 10 minutes), **returns** (`prev` back to a photo), **reports** (BOOT, plus earlier `badge` blocks in `photos.db`) |
| Store | `~/.local/state/badge-photo-bridge/quality.db` | `features` (per photo, keyed by a version from `FEATURE_REV`, `frame.py` and the render settings, plus the thumbhash), `signals`, `labels`, `events`. Never in git. `photos.db` (the submodule's schema) is unchanged |
| Background job | `server.py` `Job`, `python -m badge_bridge score` | Like the check: a subprocess at `nice 15`, 2 min after start, then `score_every_minutes` (10) after each run. One run at a time (a lock file). The whole pool takes ~3 min |
| Score | `bridge/badge_bridge/scoring.py` | Logistic, 0-100: **e-paper** (features) and **combined** (features + signals + feedback). Terms are weight × standardised feature, clipped to ±3. Hand-set defaults with anchors at the pool's median and spread; `quality_model.json` once fitted |
| Calibration | `python -m badge_bridge calibrate [--no-save]` | AUC of each signal and of both scores against the ratings, agreement at 50, 5-fold cross-validated AUC of the fit, and a cut-off table (kept %, good kept, bad dropped, agreement). Fits (L2 logistic regression) once there are 30 ratings with 8 good and 8 bad |
| Selection | `photos.py` `candidates()`, config `min_score` / `keep_top_pct` / `min_keep` | **Off by default.** On: `dir=next` tries passing photos first (pool order), then the rest if all fail the re-check; fewer than `min_keep` (50) passing → ignored |
| Rating page | `bridge/badge_bridge/rate.py`, `/rate` | One e-paper render at a time, 👎 / Skip / 👍, Back, "Show the photo" (Immich thumbnail). Three photos loaded ahead. Sampled from ten equal-sized bands of the e-paper score, the band with the fewest ratings first. Re-checked with Immich like the frame. Its own random `rating_key`, given once in a link, then a year-long `HttpOnly`, `SameSite=Strict` cookie; never logged |
| Health and scores | `/health` (`quality`: counts only), `/scores[?list=1]` (token or rating cookie) | |

## Acceptance checks

Host (`.venv/bin/python -m pytest bridge/tests my_apps/photos/tests`):
- [x] Each feature on images with a known answer (`bridge/tests/test_quality.py`), and `render_steps()` matches `render()`
- [x] Scores move the right way; clipping; signals; saving and loading weights; selection off, `min_score`, `keep_top_pct`, the fallback; AUC, the fit, `calibrate` with and without enough ratings, the cut-off table; the rating sample covers every band; the key and cookie; feedback (quick skips with and without `why`, a reset in between, returns, reports, separate badges); labels (`test_scoring.py`)
- [x] Through the HTTP API against the fake Immich: `why=` recorded and optional, a bad `why` refused, reports recorded, previews not counted; the scorer (signals, a deleted photo, an edited photo, no album permission, read only, one run at a time); selection on, off, too few passing, and the re-check refusing the good ones; `/scores` and `/health`; the rating page's key, cookie, round trip and a hidden person never offered; the key never logged; `calibrate` (`test_quality_api.py`)
- [x] The badge sends `why=` for every wake, through `photos.py`'s real fetch (`my_apps/photos/tests/test_q1_why.py`)

Live: see the [handoff](../handoffs/Q1.md).
