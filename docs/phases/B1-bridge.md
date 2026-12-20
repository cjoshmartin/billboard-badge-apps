# B1: Bridge on the Mac mini

**Wave 1, in parallel with A1 · no badge needed · branch `cjoshmartin/photo-b1`**

A small always-on service on the Mac mini that picks vetted photos from Immich and serves them as e-paper frames. Plan: [`../photo-frame-plan.md`](../photo-frame-plan.md) ("How it fits together", D-6, D-8, D-9, D-14, D-16).

## Do

1. **Reuse photo-screensaver, unchanged.** Add `https://github.com/cjoshmartin/photo-screensaver` as a git submodule at `bridge/vendor/photo-screensaver`, pinned to a commit. Import `core` and `screen` from its `lib/`. If something truly can't work without a change there, stop and note it in the handoff instead of patching it.
2. **macOS differences.**
   * Key: `core.api_key()` calls `secret-tool` (Linux). Replace it at import time with a Keychain lookup: `security find-generic-password -s immich-screensaver -w`. Give Josh the matching `security add-generic-password -s immich-screensaver -a "$USER" -w` command (it prompts for the key, so the key never appears in a command line or shell history).
   * Config and state: set `PHOTO_SAVER_CONFIG=~/.config/badge-photo-bridge/config.json` and `PHOTO_SAVER_STATE=~/.local/state/badge-photo-bridge` before importing `core`, so this pool is separate from the PC's.
   * tesseract: `brew install tesseract` (pre-approved).
3. **Checking photos.** Run `screen.run()` in the background on a timer, as the PC's systemd timer does, against the Ollama on this Mac (`vision_url` `http://127.0.0.1:11434`, `vision_model` `qwen3.5:4b`). Default `pool_target` 1000.
4. **HTTP API** (stdlib `http.server` or similar, no framework needed). It binds to a LAN port (default 8765) and requires a shared token from the config in an `Authorization: Bearer` header on every request except `/health`.
   * `GET /frame?dir=next|prev|current&panel=b1|84` returns `application/octet-stream`, exactly 161 280 bytes: the black plane then the red plane, 960×672 MONO_HLSB, 1 = ink (the layout `user_apps/photo_upload` uses). For `panel=b1` gray pixels have both bits set (mixed mode, `firmware/README.md`). Response headers: `X-Photo-Id`, `X-Mixed: 1|0`.
   * Picking `next`: `Store.pick()`, then re-check exactly as `saver.py`'s `check()` does (thumbhash unchanged, `why_not`, `is_blocked`, `private_text` of Immich's OCR) before serving, then `Store.shown()`. Keep a per-badge history (last 50) in the state folder for `prev`.
   * `POST /report?id=<asset>` tags the photo `Screensaver/Badge` in Immich (add `"badge": "Badge"` to `core.LABELS` at runtime and use `Immich.add_tag`), blocks it locally, and answers with the next frame like `GET /frame?dir=next`. If Immich is unreachable, queue it with `Store.queue` as the PC does.
   * `GET /preview.png?id=<asset>&panel=…` returns the dithered frame as a PNG, for checking on the Mac. Token-protected like the rest.
   * `GET /health` reports the cleared count and the last check run (no photo data).
5. **Image.** Get Immich's `preview` JPEG, apply EXIF rotation, crop to fill 960×672 (D-21): centred on the faces' bounding boxes from `/faces` when there are any, otherwise the centre. Dither with Floyd–Steinberg to white/black/red, plus gray for `b1`. Add a `red` setting (0–1, default 0.5) that scales how readily warm tones go red, like photo_upload's slider. Tune it on public test images, never Josh's photos in git.
   * **Names (D-20):** draw the names of the people in the photo (named people only, from `/faces`) in a small black-on-white label in a corner of the frame, as `saver.py`'s `who_is_in()` builds them. Pick the corner with the fewest faces.
6. **Service.** `bridge/launchd/` holds a LaunchAgent plist template plus `bridge/install.sh` to install or update it (pre-approved). Logs go to `~/Library/Logs/badge-photo-bridge.log`. Note in the handoff whether the Mac mini is set never to sleep (`pmset -g`).
7. **Tests** (pytest, no network): plane packing (sizes, bit order, gray as both bits), cropping, and the API against a fake Immich (re-check refuses a newly hidden person, report tags and blocks, prev/next history, token required).
8. **README:** a "Photo frame bridge" section with setup steps, using placeholders only.

## Acceptance

- [ ] `pytest bridge` passes
- [ ] The service runs under launchd and survives a logout and login
- [ ] With Josh's key and URL in place: `/health` shows photos being cleared; `/preview.png` looks right for 3 photos (checked on the Mac, not committed)
- [ ] A person hidden in Immich after clearing is never served (test plus one live check)
- [ ] No Immich address, key, token or LAN IP in git

## Josh's touchpoint

Make an Immich API key with `asset.read`, `asset.view`, `person.read`, `face.read`, `tag.read`, `tag.create`, `tag.update` and `tag.asset`; store it with the `security` command; put the Immich address in `~/.config/badge-photo-bridge/config.json`.
