# T0: Tone spike

**Wave 3 · needs the badge (B1 panel only) · branch `cjoshmartin/photo-t0`**

Find out whether photos can use the multi-tone trick from upstream PR #48, and measure the tones. Plan: [`../photo-frame-plan.md`](../photo-frame-plan.md) (D-9, Risks). If P0 found an '84 panel, stop: write the handoff saying so and skip T0 and T1.

## Background

`tone_grid.py` (PR #48, by Ben Hencke: `git fetch upstream pull/48/head`) loads a custom waveform table (`0xB0`) whose four pixel codes mean *hold*, *nudge toward white*, *nudge toward black* and *pull toward red*. Each update sends new planes, so **every pixel can follow its own sequence**: one pass of the erase sequence, then the longest tone's steps, with each pixel taking its own tone's step or *hold*. Sequences are DC-balanced in software with a prefix. The grid shows 48 tones: grays, reds, maroons and pinks.

## Do

1. Bring `tone_grid.py` in as `my_apps/tone_grid/` with its credit intact, and check it's licensed so it can be (ask upstream on the PR if it's unclear). Run it on the panel.
2. **Safety first.** Add a test that every sequence the code can play nets to zero DC (`net()` of prefix + pattern), and that the erase does too. Never play a sequence on the panel that fails it.
3. **Measure.** Josh photographs the grid (touchpoint). Using each cell's stock black/white/red reference strip to correct white balance, measure each tone's colour in CIELAB. Save it as `my_apps/tone_grid/tones.json` (pattern, prefix, Lab, sRGB). The photo itself stays out of git.
4. **Prototype one image.** On the badge, draw a test gradient with about 16 tones at once (per-pixel sequences, as above). Time it end to end (stock clear, erase, tone steps) and check for ghosting from the previous image.
5. **Verdict** in the handoff: tones worth using, total refresh time, how stable the tones were across two runs, and a recommended palette size for T1.

## Acceptance

- [ ] DC-balance test passes for every sequence
- [ ] `tones.json` has the measured tones
- [ ] The prototype gradient was drawn and timed; result in the handoff

## Josh's touchpoint

One phone photo of the grid, straight on, in daylight, dropped in the folder the agent names (outside git).
