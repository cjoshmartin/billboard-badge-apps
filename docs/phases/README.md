# Photo frame phases: hand-off guide

The photo frame is built in phases by separate agents, some at the same time. Each phase has a self-contained brief in this folder. Hand an agent **one brief** and tell it:

> Read `docs/phases/README.md` (the rules), then `docs/phases/<ID>-*.md`, and carry it out.

The design and decisions are in [`../photo-frame-plan.md`](../photo-frame-plan.md).

**This plan is meant to be hands-off for Josh.** Agents do everything a person doesn't have to, batch what's left into the touchpoints below, and use the pre-approvals instead of stopping to ask.

## Order, and what runs in parallel

```mermaid
flowchart LR
  P0[P0 Foundations] --> B1[B1 Bridge]
  P0 --> A1[A1 Badge app<br/>against a stub frame server]
  B1 & A1 --> I1[I1 Integration<br/>on battery]
  I1 --> T0[T0 Tone spike] --> T1[T1 Tone photos]
  I1 --> E1[E1 Case with A and B reachable]
```

| Wave | Start when | Phases | Needs the badge? |
|---|---|---|---|
| 0 | Now | **P0** | Yes |
| 1 | P0 merged | **B1** and **A1** (two agents) | B1: no. A1: yes |
| 2 | B1 and A1 merged | **I1** | Yes |
| 3 | I1 merged | **T0 → T1**, and **E1** (two agents) | T0, T1: yes. E1: the badge in hand for fit checks |
| later | F1 and S1 | **O1** remote settings and updates from GitHub ([brief](O1-ota-updates.md)) | Yes |
| later | O1 | **R1** automatic semver releases, the badge follows the latest (D-30; [handoff](../handoffs/R1.md)) | Yes |
| later | R1 | **Q1** photo quality score and rating page (D-31, D-32; [brief](Q1-photo-quality.md), [handoff](../handoffs/Q1.md)) | No (the `why=` change reaches it by the automatic release) |
| later | Q1 | **Q2** content-aware score from the local vision model (D-33; [brief](Q2-content-score.md), [handoff](../handoffs/Q2.md)) | No (bridge only) |

E1's brief is written when wave 3 starts, after Josh says what he wants from the case.

## Josh's touchpoints

| When | What | Time |
|---|---|---|
| P0 | Plug the second badge into the Mac mini over USB. Put your Wi-Fi name and password in the gitignored file the agent names | ~5 min |
| B1 | Make an Immich API key with the permissions listed in B1, store it in the Mac mini's Keychain with the command the agent gives, and put your Immich address in the bridge's config file (outside the repo) | ~5 min |
| I1 | Unplug the badge and leave it on battery for a day; glance at a few photos; press A, B and BOOT once each | ~5 min + waiting |
| T0 | Take one phone photo of the tone test grid on the panel, in daylight, straight on, and drop it in the folder the agent names | ~5 min |
| T1 | Compare a few photos in stock colour against tones and say which to keep | ~5 min |
| O1, R1 | Merge the R1 PR with its title as it is (`feat: …`): that merge makes release `1.0.0`, and the badge installs it by itself. After that, give every PR a conventional title ([`CONTRIBUTING.md`](../../CONTRIBUTING.md)) | ~1 min |
| Q1 | Open the rating link on your phone (the agent gives it to you privately), rate about 60 photos (~5 min), then run `calibrate` (or ask an agent to) and pick a cut-off from its table: put `min_score` in the bridge's config. Optionally add `album.read` to the Immich API key so albums count | ~10 min |
| Q2 | Nothing required. Optionally look at the new cut-off table in the [handoff](../handoffs/Q2.md) and say whether `min_score` should move; set `favor_pets` to 1 in the bridge's config if pet photos should come up only as often as their score says | ~2 min |

## Pre-approved (Josh, 2026-12-20)

* Install tesseract (Homebrew), and esptool, mpremote, pytest and similar in project virtualenvs, on the Mac mini.
* Run the bridge as a launchd LaunchAgent on the Mac mini, listening on a LAN port.
* Flash the second badge and copy files to it over `/dev/cu.usbmodem*` whenever it's plugged in. **Check it's the second badge** (P0 records how to tell) before writing to it. Never touch the calendar badge.

**Not pre-approved:** merging to `main`. Open a PR and leave it for Josh.

## Rules for every phase

1. Work on a branch `cjoshmartin/photo-<id>` from `main`, and open one PR per phase into `main`.
2. Privacy (D-16): no Immich address, API key, LAN IPs, Wi-Fi names or real photos in git. Use the placeholders in the plan. Real-panel photos and framebuffer dumps stay out of git.
3. Don't change `firmware/badge/apps/`, `user_apps/` or core `firmware/badge/lib/` unless the brief says so. Upstream changes are cherry-picked from upstream PRs where one exists (D-13).
4. The README stays in sync with any feature change, in the same PR (D-17).
5. Tick an acceptance box only once you've verified it yourself. Say how you verified it in the handoff.
6. End with a handoff in `docs/handoffs/<ID>.md` from [`TEMPLATE.md`](../handoffs/TEMPLATE.md), listing what's left for Josh's next touchpoint.
