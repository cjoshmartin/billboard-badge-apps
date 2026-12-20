# I1: Integration on battery

**Wave 2 · needs the badge · branch `cjoshmartin/photo-i1`**

The real bridge and the real app together, on battery. Plan: [`../photo-frame-plan.md`](../photo-frame-plan.md) (Risks).

## Do

1. Point the badge at the real bridge (B1) and run it on USB for a few hourly cycles with a short test interval, then put the interval back to 3600 s.
2. Check the whole path: a photo reported with BOOT gets the `Screensaver/Badge` tag in Immich and never comes back; a person hidden in Immich isn't shown at the next wake.
3. Josh unplugs it and leaves it on battery for a day. Read `/data/photos_log.csv`, and estimate days per charge from the voltage curve and the datasheets (no current meter).
4. Fix what turns up. If a fix belongs to B1 or A1, make it here and note it in the handoff.
5. README: the photo frame section describes what really happens, with the battery estimate.

## Acceptance

- [ ] 24 hourly wakes on battery with no missed photo and no blank panel
- [ ] Report and hide both verified live
- [ ] Battery estimate in the handoff and README

## Josh's touchpoint

Unplug the badge and leave it a day; press A, B and BOOT once each; glance at a few photos.
