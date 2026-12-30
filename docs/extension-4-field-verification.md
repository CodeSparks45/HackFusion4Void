# Extension 4: field verification and anti-spoofing

When an officer reports a repair, the system compares the complaint, the before and after photos, and any
location or time data. It shows what matched, what looks suspicious and what is still uncertain. Doubtful
evidence goes to a senior officer. The AI never proves a repair and never rejects one.

## Checks

| Check | Match | Uncertain (asks for more evidence) | Suspicious (held for review) |
|---|---|---|---|
| Location | after photo GPS within 150 m of the complaint | 150-500 m, no GPS, or complaint has no map point | more than 500 m away |
| Time | photo taken within 72 h and after the complaint | no timestamp, or older than 72 h | in the future, or before the complaint |
| Before and after place | same place | | different place |
| Reused photo | no match | | same file, near-duplicate, or crop of a photo on any complaint |
| Image authenticity | no sign of editing | metadata inconsistency | looks AI-generated (confidence 0.7 or more) |
| AI scene comparison | same place, repair visible | repair not visible, or AI unavailable | AI says different place |

Status: any suspicious check gives **NEEDS_REVIEW**. Otherwise any blocking uncertain check gives
**NEEDS_MORE_EVIDENCE**. Otherwise **CONSISTENT**. A missing timestamp or unclear image is only ever
"uncertain", never an accusation.

Reuse detection uses a 64-bit perceptual hash plus window hashes (catches re-saves, resizes and typical
crops). Flat images are never matched.

## Human review

A held check blocks `RESOLVED` (HTTP 409) until a senior officer or admin, different from the officer who ran the
check, records **Accept** or **Ask for more evidence** with a note of at least 5 characters. Asking for more evidence
keeps the hold. One review per check.

Set `FIELD_VERIFICATION_REQUIRED=true` to also require a check before any case can be resolved (default off).

## Audit

`REPAIR_VERIFICATION_RUN`, `REPAIR_VERIFICATION_REVIEWED`, `REPAIR_CLOSE_BLOCKED` (officer actors) and
`REPAIR_AI_COMPARISON` (`AI_SYSTEM` actor with model name and confidence).

## API (prefix `/api/v1/officer`)

- `POST /grievances/{id}/repair-verification` run a check (uses the officer's latest tagged AFTER photo)
- `GET /grievances/{id}/repair-verification` latest result or null
- `GET /repair-reviews` senior/admin queue
- `POST /repair-verifications/{id}/review` body `{decision, note}`

Upload photos with the existing `POST /grievances/{id}/evidence` and `evidence_stage=BEFORE|AFTER`.

## Demo

```
cd backend
python scripts/make_demo_repair_photos.py <complaint_lat> <complaint_lon>
```

Upload `before.jpg` as BEFORE and `after_plausible.jpg` as AFTER, then press **Check repair**: location, time and
reuse match. Repeat on another complaint with `after_reused.jpg` (a resized copy of the before photo) or
`after_elsewhere.jpg` (about 2 km away): the case is held with the reason shown. The synthetic photos are stand-ins.
Use your own real photos for the evaluation.

## Limits

An AI scene comparison needs a Gemini key and is skipped without one. Crop detection catches typical centre and
corner crops, not heavy edits. Reuse is checked against the 400 most recent stored photos.
