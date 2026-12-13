# Cloud vs local model: photo analysis

TSK-002.8 · run 2026-12-13 · Apple M4 (16 GB), llama.cpp `llama-server` 1.1.1 on Metal

**Verdict:** the local model can analyse photos offline within the 1 GB budget (920 MB peak, about 14 s a photo), but
it writes about a third as many observations as the cloud vision model, names none of the other people, and misses
most small text. It gets the visible scene right: clothes, food, setting, gestures, and clean text on a profile
screen. Use it where a photo must not leave the computer; keep the cloud model where detail matters. Three of its
habits are now corrected in the app (see [Fixes](#fixes)).

## What was tested

- **Photos:** 10 real photos and screenshots already in the notebook, chosen to vary: 2 portraits, a friend at a bar
  (HEIC), a work group dinner, two friends at a restaurant (JPEG), a ramen dish (HEIC), a dessert-shop table, and
  Instagram, dating-app and Slack profile screenshots. The photos stay private; only counts and kinds of mistakes are
  recorded here.
- **Reference:** the analysis stored in each photo's source note, written when the photo was added by the current
  cloud vision model, `qwen/qwen3.8-flash` (through `SHOGAI_VISION_API_KEY`). No photo was sent anywhere again.
- **Local model:** VisionPsy2-850M (Q4_K_M imatrix) with its q8 vision projector, as `./scripts/local-llm.sh` starts
  it: context 8192, at most 1,024 tokens per image, temperature 0, thinking off.
- **Task:** the app's own image analyzer (`analyze_image`: `ANALYZER_SYSTEM`, `IMAGE_TASK`, photo time and place from
  the metadata, HEIC converted with `heic2png`, the `ImageAnalysis` schema with grammar-constrained JSON).
- **Scoring:** every local observation was checked against the photo itself and counted as right, wrong, or empty
  (true of any photo, or only repeating the user's note). Peak RAM is counted as `local-llm-bench.py` does: peak
  footprint plus the mapped model file (the vision projector is read into Metal buffers, so it is in the footprint).

## Results

| | Cloud (`qwen3.8-flash`) | Local (VisionPsy2-850M) |
|---|---|---|
| Valid answers | 10 / 10 | 10 / 10 |
| Observations | 130 | 45 (35 %) |
| … right / wrong / empty | — | 28 / 4 / 13 |
| Other people named | 14 | 0 |
| Photos with their text read | 9 | 2 (an Instagram profile word for word, part of a shop's napkin packet) |
| Kind of image (photo, screenshot, …) | — | 3 of 10 the same as the cloud's |
| Time per photo | — | 11–18 s, 14 s on average |
| Peak RAM | — | 920 MB |

Per photo, cloud / local observations: portrait 9 / 5, full-body portrait 18 / 3, friend at a bar 13 / 4, group
dinner 4 / 5, two friends 17 / 5, ramen 12 / 4, dessert table 11 / 5, Instagram profile 18 / 5, dating profile 13 / 5,
Slack profile 15 / 4. The local model stops at 3–5 observations whatever the photo holds; the schema would allow 20.

## What went wrong

- **Wrong facts (4 of 45):** hand-holding at a bar that the photo doesn't show; a music tag on an Instagram profile
  read as another account; a Slack "Away" status taken for a relationship status, and the profile's local time for
  "recent activity".
- **Empty observations (13 of 45):** "no specific life events are depicted", "no explicit health information is
  visible", or the user's note said again as a finding.
- **Missed context:** screenshots were not recognised as a dating app or Slack, a T-shirt slogan was misread by one
  letter, shop names and the dating profile's name, age and bio were not read, and the people list stayed empty.
- **Flags:** it said "not about this person" for 4 photos that were (and described the person anyway), called
  9 of 10 photos a portrait fit for a profile picture (the ramen dish and the dessert table included; only the 2 real
  portraits were), and wrote `NONE` as the visible text of a photo without text.

## Fixes

In `analyzers/image.py`, for local answers only:

- Never a profile picture: a person's avatar is not taken from a locally analysed photo.
- "Not about this person" is kept only when the answer has no observations, as the prompt asks; otherwise the source
  note would carry a warning and the advisor would skip it.
- A placeholder visible text (`NONE`, `n/a`, …) is dropped instead of becoming a *Visible text* section.

## Fewer image tokens

The same 10 photos at 768 image tokens (`SHOGAI_LOCAL_LLM_IMAGE_TOKENS=768`): 889 MB peak, 12 s a photo,
47 observations. The detail stayed the same and the misses moved: it read the dating profile's text but lost the
Slack status, listed the subject and a nickname as "other people", and said "not about this person" for 6 photos.
1,024 tokens stays the default.

## Limits of this test

- 10 photos, one run each at temperature 0.
- The cloud analyses were written with the person's profile as it was then; the local run got the name, relationship
  and nicknames but no profile, because today's profile already holds what the cloud model found in the same photos.
  That favours the cloud on who-is-who, less on what is visible.
- The cloud answers were read but not checked line by line; the spot checks against the photos found no wrong facts.

## Reproduce

```bash
./scripts/local-llm.sh download
cd backend && uv run python ../scripts/local-vision-compare.py ../data/people/<slug>/sources/s003-image-….md ...
```

The script starts its own server on a free port (the one on :8095 keeps running), runs each photo through
`analyze_image`, prints the table of counts, and writes each local answer, the stored reference and the run's numbers
to `data/logs/bench/vision-<time>/`, which is gitignored because it holds your notes.
