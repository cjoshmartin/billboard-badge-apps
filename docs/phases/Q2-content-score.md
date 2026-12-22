# Q2 Content-aware photo score

*Phase brief, written with the work (Josh's request on 2026-12-22, after Q1's ratings; decision D-33 in the [plan](../photo-frame-plan.md)). Read [`README.md`](README.md) and the [Q1 brief](Q1-photo-quality.md) first.*

## Goal

Q1's ratings settled what Josh wants from the frame: 840 photos rated at about 1.6 s each, and the e-paper features barely predict them (each near AUC 0.50, sharpness 0.56). The best single signals were faces and named people, and the fitted Q1 model reached a 5-fold cross-validated AUC of about 0.69. His taste is about **content**: who or what is in the photo.

Q2 adds content features from the AI model already running on the Mac mini (Ollama's `qwen3.5:4b`, which the check uses), refits, and raises the cross-validated AUC as far as it honestly goes. Bridge only: the badge isn't touched.

## Reuse first

photo-screensaver's core (the bridge's submodule, moved from `7bac863` to `ade6132`) now asks every photo two content questions of its own: **is it a screenshot** (those aren't cleared; files named like screenshots, and PNGs no camera made, are left out before the model is asked) and **how many pets** are in it, kept in `photos.db` (`checked.pets`, `checked.extras`). Photos cleared before get just those two questions, not a full re-check, so `check_version()` and every clearance stay as they were.

Q2 doesn't ask those again. It reads the pet count from `photos.db` and asks only what the check doesn't.

## Design

| Part | Where | What |
|---|---|---|
| Submodule | `bridge/vendor/photo-screensaver` → `ade6132` | Screenshots left out, the pet count, `favor_pets` (3 by default: photos with pets come up 3 times as often in the pool's weighted order, which the bridge's `candidates()` uses through `Store.pick()`). Its offline copies (`offline_photos`) are set to 0 by the bridge: it keeps no photos on disk. `PHOTO_SAVER_CACHE` points at a bridge path all the same |
| Pet count | `content.check_pets()` | `checked.pets` for photos whose `extras` matches the core's `extra_version()`; others are missing until the check has asked them |
| The question | `bridge/badge_bridge/content.py` | One `/api/chat` per photo with a `format` JSON schema, `think: false`, temperature 0, the preview shrunk to 768 px (the same answers as 1440 px, a little sooner). Asks: caption, subject (11 kinds, no pets or screenshots), people, posed, faces clear, blurry, exposure, accidental or throwaway, and 1-10 "how much would a family want this on a picture frame". `parse()` checks every field and keeps what makes sense, so a partial or odd answer still gives what it can |
| Features | `content.features()`, `scoring.CHECK`, `scoring.CONTENT` | Weighed: `pets` (up to 3), `people_n` (up to 5), `posed`, `faces_clear`, `blurry`, `bad_exposure`, `accidental`, `frame`. Kept, not weighed: the subject one-hots. Not a feature: the caption. A missing value counts as typical (`z = 0`) |
| Cache | `quality.db` table `content(id, version, thumbhash, answer, secs, at)` | Per photo and per `content.version()` (model, prompt, schema and size); a photo edited in Immich is asked again. An answer that isn't JSON is kept as unreadable; a model error isn't kept |
| Background job | `server.py` `Describer`, `python -m badge_bridge content [N] [--minutes M]` | Like the check and the scorer: a subprocess at `nice 15`, 5 minutes after start, then `content_every_minutes` (5) after each run, an hour at most each, one at a time (a lock file). Photos in a fixed shuffled order, so any part is a fair sample. **Never at the same time as the check:** no question starts while the check holds `screen.lock` or is due to start within 90 s (its timer, from `last_check.json`) |
| Score and fit | `scoring.py` | `ALL` = e-paper + Immich and badge signals + pets + content. No default weights for the new ones, so nothing changes until a fit. The fit is now Newton's method (the same L2 logistic loss; a few dozen features fit in well under a second, where gradient descent would take minutes) with `L2 = 10` |
| Calibrate | `python -m badge_bridge calibrate` | Also prints how many rated photos have answers, and the cross-validated AUC of four fits: e-paper, Q1 (e-paper, Immich, badge), content (vision model, pets), combined |
| Health | `/health` `quality.described`, `describing`, `last_content` | Counts only, as before. `/scores?list=1` lists the features, never the caption |
| Settings | `content_score` (`true`), `content_every_minutes` (5), `content_model` (`null`: the check's `vision_model`) | |

### Candidates tried

Each against Josh's labels, 5-fold cross-validated (repeated with different splits), alone and with Q1's features. The numbers are in the [handoff](../handoffs/Q2.md).

1. **The structured question** (kept): the 1-10 frame rating is the strongest single signal found so far, then posed, faces clear and "accidental" (against).
2. **Caption embeddings** (dropped): `nomic-embed-text` on the captions, with a regularised linear probe, nested inside the cross-validation. It predicts the ratings about as well as Q1's features alone, but adds nothing once the structured answers are in. The model was removed again.
3. **Immich's CLIP** (dropped). Text smart search fails on the server (HTTP 500), but search by a reference photo works with the API key, so each photo's 100 nearest neighbours gave a "how did Josh rate the photos like this one" feature. Strong in plain cross-validation, but the gain came from near-duplicates of the same event: with neighbours from the same day left out it was little better than chance, so it wouldn't hold for new photos. Nothing in Immich was changed.
4. **The subject categories** (asked, not weighed): no category helped beyond the other answers.

### `favor_pets` and the score

Two different things, so pets aren't counted twice for the same decision. The **score** decides *whether* a photo may be picked (selection, `min_score`); its pet weight is fitted to Josh's ratings, which were collected from a sample spread across the score range, not from the frame's weighted order, so `favor_pets` doesn't feed back into the fit. **`favor_pets`** decides *how often* a photo that passes comes up among the others, the same way `favor_people` does for faces. Set `"favor_pets": 1` in the bridge's config to let the score alone decide about pets.

## Acceptance checks

Host (`.venv/bin/python -m pytest bridge/tests my_apps/photos/tests`), no Ollama:
- [x] Parsing good, partial, empty, odd and nonsensical answers; the features; nothing the core asks is asked again; the version follows the model and the prompt; shrinking (`test_content.py`)
- [x] `ask()` against the fake Ollama: the schema, the model, a shrunk photo; a reply with no answer, a model error and an unreachable Ollama
- [x] The cache: nothing asked twice, a new model asks again, an edited photo is asked again, an unreadable answer is kept and not asked again, a model error keeps nothing and stops the run
- [x] Giving way to the check: waits on its lock and its timer, asks nothing if the check outlasts the run; `check_running()` on a real lock; `check_due()`; one run at a time; the off switch
- [x] Pets from the check's answers in `photos.db`; a missing feature counts as typical; `calibrate` learns content weights; `/health` counts only, no captions anywhere on the API
- [x] The submodule update: the fake Ollama answers the two new questions; every earlier test passes

Live: see the [handoff](../handoffs/Q2.md).
