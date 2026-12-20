# T1: Tone photos

**Wave 3, after T0 · needs the badge · branch `cjoshmartin/photo-t1`**

Photos drawn in the measured tone palette instead of stock colours. Plan: [`../photo-frame-plan.md`](../photo-frame-plan.md) (D-9). Start only if T0's verdict says the tones are worth it.

## Do

1. **Bridge:** `panel=b1tones` dithers to T0's palette (error diffusion in CIELAB) and returns a tone-index map. The wire format is up to you (for example 4 bits per pixel, 322 560 bytes, or run-length encoded), documented in the bridge README and versioned with a header.
2. **Badge:** expand the index map into per-step planes on the fly (viper or a small loop per row), playing the sequences T0 proved. Reuse T0's DC check before playing anything. Keep `panel=b1` (stock colour) as the fallback when a tone render fails.
3. **Setting:** a `tones` on/off in `/data/photos.json`, so Josh can choose after comparing.
4. Measure the battery cost per refresh against stock colour, and update the README estimate.

## Acceptance

- [ ] Three photos drawn in tones on the panel; refresh time and battery cost in the handoff
- [ ] Turning `tones` off goes back to stock colour
- [ ] The DC check runs before every tone render

## Josh's touchpoint

Compare a few photos in stock colour and in tones, and say which to keep.
