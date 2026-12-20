# A1: Photos app on the badge

**Wave 1, in parallel with B1 · needs the badge · branch `cjoshmartin/photo-a1`**

The badge side: wake, fetch a frame, show it, sleep. Plan: [`../photo-frame-plan.md`](../photo-frame-plan.md) (D-7, D-8, D-10, D-12 to D-14, D-19).

B1 is built at the same time, so work against a **stub frame server**: add `bridge/stub_server.py`, which serves the B1 API (`/frame`, `/report`, `/health`, with the token) from a few synthetic test frames (gradients, text, a checker), so A1 never waits on Immich.

## Do

1. **App** in `my_apps/photos/badge/photos.py`: a `BaseApp` subclass named "Photos", added to `my_apps/apps.txt`. Its settings come from `/data/photos.json` (bridge URL and token), installed from the gitignored `secrets/photos.json`. Commit `secrets/photos.example.json` with placeholders only.
2. **Each wake:** join Wi-Fi (the pattern in `user_apps/http_poller`, with `/data/wlan_credentials.json`), make the request for the wake reason, copy the 161 280 bytes into `display._framebuffer_black` and `display._framebuffer_red` (as `user_apps/photo_upload` does), call `display.update(mixed=…)` from the `X-Mixed` header, wait for `display.is_done_updating()`, turn Wi-Fi off, then deep-sleep.
3. **Wake reasons (D-8, D-12):**
   | Wake | Does |
   |---|---|
   | Timer (every 3600 s, D-7) | `dir=next` |
   | User B (GPIO16) | `dir=next` |
   | BOOT (GPIO0) | `POST /report` with the current photo id, which shows the next one |
   | Menu − (GPIO15) | Don't sleep; open the app switcher's selection mode |
   | Power-on or reset | `dir=current` |

   After a button wake, stay awake for 60 s (D-19) with one dim LED lit, so User A (GPIO39, which can't wake the chip) can go back with `dir=prev`. Any button press restarts the 60 s.
   Check in MicroPython 1.27 which `esp32.wake_on_ext1` levels the ESP32-S3 supports for active-low buttons. If any-low isn't available, use ext0 for one pin plus ext1, or another way. Record what works in the handoff.
4. **Leaving the app.** Only sleep while Photos is the active app. Menu ± while awake hands control back to the switcher as usual. With PR #18 (P0), a wake resumes straight into Photos.
5. **Failures.** If Wi-Fi or the bridge fails, keep the picture that's on the panel, blink the LED bar red, and try again at the next wake. After 3 failed wakes in a row, draw a small status line at the bottom on the next successful refresh ("Bridge unreachable since <time>"). Never leave the panel blank.
6. **Battery.** Log the battery voltage, wake reason and the time each step took to `/data/photos_log.csv` (keep the last 500 lines). Below 10 %, show a "Charge me" screen and sleep without the timer (buttons still wake it).
7. **Panel power.** Make sure the display is powered down before deep sleep, as the stock driver does after a refresh.
8. **README:** add Photos to the app list, with its buttons.

## Acceptance

- [ ] Against the stub server: timer wake (short test interval), B, BOOT, Menu − and A (in the awake window) each do what the table says, checked on the panel and in the log *(A1: verified in the log with simulated presses; real presses and a look at the panel are in Josh's touchpoint, see the handoff)*
- [x] Bridge stopped: the picture stays and the log shows retries; after 3 failures the status line appears
- [x] After `machine.reset()` and after a deep-sleep wake, the badge comes back into Photos
- [x] Other apps still work, and Photos never sleeps while another app is active
- [x] Log lines show the voltage on every wake
