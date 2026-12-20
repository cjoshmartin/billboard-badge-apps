# P0: Foundations

**Wave 0 · needs the second badge · branch `cjoshmartin/photo-p0`**

Get the second badge running stock firmware with a repeatable way to put Josh's apps on it. Plan: [`../photo-frame-plan.md`](../photo-frame-plan.md) (D-1 to D-5, D-11, D-13, D-16, D-17).

## Do

1. **Find the right badge.** Only the second badge may be written to (D-5, D-11). With it plugged in, read `machine.unique_id()` and the files on it. Record the id in `tools/badges.local.json` (gitignored), along with how to tell the two badges apart. Every tool that writes to a badge checks this id first and refuses on a mismatch.
2. **Flash stock firmware** from `firmware/bin/` as `firmware/README.md` describes, if the badge isn't already on it. Confirm the stock apps come up in the switcher.
3. **Read the panel and battery.** Record `display.supports_grayscale` (B1 or '84, OQ-5) and the battery-sense voltage (the LiPo is not connected yet, D-18) in the handoff.
4. **Dev loop.** Add `tools/install.py`, run from a project virtualenv with mpremote:
   * copy `firmware/badge/` (main.py, boot.py, lib/, data/, stock apps) to the badge, skipping unchanged files;
   * copy each app listed in `my_apps/apps.txt` from `my_apps/<app>/badge/` into `/apps/` (plus any `/data/` files the app declares);
   * copy gitignored secrets from `secrets/` (for example `secrets/wlan_credentials.json`, in the format of `user_apps/http_poller/wlan_credentials.sample.json`) to `/data/`;
   * `--dry-run` lists what would change.
5. **Resume at boot (D-13).** Cherry-pick upstream PR #18 (`git fetch upstream pull/18/head`) so the badge restarts into the last launched app. Check it survives a reset.
6. **Starter app.** Add `my_apps/hello/` from `firmware/badge/apps/template.py`: it draws "hello" and the button names as they're pressed. This proves the dev loop end to end.
7. **Gitignore** `secrets/`, `*.local.json` and `.venv/`. Add `secrets/README.md` (committed) listing which files go there, with placeholder examples only.
8. **README.** Add a top section saying what this repo is (stock firmware plus Josh's apps, D-1 to D-3), how to install apps (`tools/install.py`), and a link to the photo frame plan. Leave upstream's README below it.

## Acceptance

- [ ] `tools/install.py` refuses a badge whose id isn't the recorded second badge
- [ ] Stock firmware runs; schedule, nametag, gallery and Hello are in the switcher
- [ ] After a reset the badge resumes the last launched app
- [ ] `tools/install.py --dry-run` on an up-to-date badge lists nothing
- [ ] Panel type and battery reading are in the handoff
- [ ] `git grep` finds no Wi-Fi names, IPs or keys

## Josh's touchpoint

Plug the second badge in (done 2026-12-20; it has the same LiPo, not yet connected, D-18); fill `secrets/wlan_credentials.json` (the agent makes it from the sample).
