# Gemini vs local models: note analysis

TSK-002.2 · run 2026-12-07 · Apple M4 (16 GB), llama.cpp `llama-server` 1.1.1 on Metal

**Verdict:** none of the sub-1 GB local models is good enough to replace Gemini for analysing notes. The best one,
VisionPsy2-850M, finds about a third of the facts Gemini finds and scores 2.2 out of 5. Keep Gemini for analysis;
use a local model only where a weaker offline answer beats none.

## What was tested

- **Notes:** 5 real notes from the notebook: Vietnamese prose, Vietnamese bullet points with embedded-media noise,
  Vietnamese with a YAML header, a mixed Vietnamese/English/Japanese profile, and a short English note with contact
  details. The notes themselves stay private; only scores are recorded here.
- **Task:** the app's own text analysis (`ANALYZER_SYSTEM`, `TEXT_TASK`, `SourceAnalysis` schema), output in English
  (`SHOGAI_LANGUAGE`), with no prior profile so every model starts equal.
- **Gemini:** `gemini-flash-latest` through the API key, thinking `low`, as the app runs it today. It is the reference.
- **Local models** (all Q4_K_M, context 8192, temperature 0, thinking off):
  - Qwen3.5-0.8B (`unsloth/Qwen3.5-0.8B-GGUF`), the runtime's default since TSK-002.1
  - Qwen3-0.6B (`unsloth/Qwen3-0.6B-GGUF`)
  - VisionPsy2-850M (`qvac/VisionPsy2-850M-GGUF`, imatrix), a fine-tune of Qwen3.5-0.8B
- **Output modes** for the local models:
  - **plain:** the JSON schema only in the prompt
  - **grammar:** `response_format` JSON schema, which forces valid JSON
  - **capped:** grammar, at most 15 observations, 8 people and 5 questions, plus `repeat_penalty` 1.1
- **Scoring:** Gemini judged every answer against the note and its own answer. It counted how many of Gemini's facts
  each model covered, how many observations were invented or misread, whether the output language was right, and gave
  a 1–5 score. Time, output tokens per second and peak RAM were measured on the machine.

## Gemini vs each local model (best mode)

| | Valid output | Observations / note | Covers Gemini's facts | Invented / note | Misread / note | Language OK | Score (1-5) | Time / note | Output tok/s | RAM on this Mac | Offline |
|---|---|---|---|---|---|---|---|---|---|---|---|
| **Gemini** `gemini-flash-latest` (API) | 5/5 | 13.0 | 100% (reference) | 0.0 | 0.0 | 5/5 | 5.0 | 13 s* | 85* | — (cloud) | no |
| **VisionPsy2-850M** (local, plain) | 5/5 | 4.6 | 31% | 0.2 | 0.2 | 4/5 | 2.2 | 11 s | 48 | 823 MB | yes |
| **Qwen3-0.6B** (local, capped) | 5/5 | 3.4 | 18% | 0.8 | 0.6 | 3/5 | 1.8 | 5 s | 57 | 1505 MB ⚠ | yes |
| **Qwen3.5-0.8B** (local, capped) | 5/5 | 6.8 | 18% | 1.0 | 0.8 | 5/5 | 1.4 | 11 s | 49 | 901 MB | yes |

\* Gemini was timed on a second call per note, because this run started before the script saved Gemini timings.
Its tokens per second include thinking tokens and network latency. Local times are end to end too.

Gemini is both the reference and the judge, so its own row is self-graded: read it as an upper bound, not a measurement.

## Every local model and mode

| Model | Mode | Valid JSON | Valid schema | Hit token limit | Observations | Covers Gemini's facts | Invented / note | Misread / note | Language OK | Score (1-5) | s / note | Output tok/s | Peak RAM |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Qwen3.5-0.8B | plain | 1/5 | 1/5 | 4/5 | 1.0 | 11% | 0.0 | 0.0 | 1/1 | 1.0 | 60 | 46 | 901 MB |
| Qwen3.5-0.8B | grammar | 1/5 | 1/5 | 4/5 | 1.0 | 11% | 0.0 | 0.0 | 1/1 | 1.0 | 62 | 48 | 901 MB |
| Qwen3.5-0.8B | capped | 5/5 | 5/5 | 0/5 | 6.8 | 18% | 1.0 | 0.8 | 5/5 | 1.4 | 11 | 49 | 901 MB |
| Qwen3-0.6B | plain | 5/5 | 3/5 | 0/5 | 4.3 | 22% | 0.2 | 0.6 | 3/5 | 1.6 | 8 | 49 | 1505 MB |
| Qwen3-0.6B | grammar | 5/5 | 5/5 | 0/5 | 3.8 | 20% | 0.8 | 0.4 | 3/5 | 1.4 | 6 | 57 | 1505 MB |
| Qwen3-0.6B | capped | 5/5 | 5/5 | 0/5 | 3.4 | 18% | 0.8 | 0.6 | 3/5 | 1.8 | 5 | 57 | 1505 MB |
| VisionPsy2-850M | plain | 5/5 | 5/5 | 0/5 | 4.6 | 31% | 0.2 | 0.2 | 4/5 | 2.2 | 11 | 48 | 823 MB |
| VisionPsy2-850M | grammar | 5/5 | 5/5 | 0/5 | 4.6 | 32% | 0.2 | 0.2 | 4/5 | 2.2 | 8 | 58 | 823 MB |
| VisionPsy2-850M | capped | 5/5 | 5/5 | 0/5 | 4.6 | 29% | 0.6 | 0.8 | 4/5 | 1.8 | 8 | 57 | 823 MB |

The coverage, invented, misread, language and score columns only count answers that were valid JSON. That's why
Qwen3.5-0.8B in plain and grammar mode shows "1/1": four of its five answers never finished.

## What went wrong

- **Too little coverage.** Gemini wrote 13 observations per note and the best local model about 5. Long, detailed notes
  suffered most: on the richest note (27 facts from Gemini) every local model covered 5 or fewer.
- **Qwen3.5-0.8B loops on the app's prompt.** Without a cap it repeats near-identical observations until it runs out
  of tokens (4 of 5 notes hit the 3,000-token limit after about a minute). Capping the lists stops the loop, but it
  still repeats and invents more than the others.
- **Vietnamese gets misread.** Examples, described without personal details: a school level read as a book title, an
  age at which a habit started read as a duration, a who-manages-whom relationship reversed, and an untranslated
  Vietnamese word kept as if it were a name.
- **Wrong output language.** The app asks for English. Qwen3-0.6B wrote Vietnamese for 2 of the 5 notes, and
  VisionPsy2-850M for 1.
- **Wrong point of view.** Qwen3-0.6B sometimes wrote observations in the first person instead of about the subject.
- **Grammar mode doesn't make answers better.** It guarantees valid JSON and is a little faster, but it doesn't raise
  coverage. Capping the lists only helps a model that loops.

## Memory

- Qwen3.5-0.8B and VisionPsy2-850M stay under 1 GB at an 8k context. Their architecture uses full attention in only a
  few layers, so the context cache stays small.
- **Qwen3-0.6B goes over the budget (1,505 MB)** although its file is the smallest (379 MB). It uses full attention in
  all 28 layers, so at 8k context its cache alone is about 900 MB. It would need a 4k context or a quantised cache to
  fit.

## Recommendation

1. **Keep Gemini for note analysis and profile merging.** No local model is close enough: about a third of the facts
   at best, and a small but real rate of invented or misread facts about people.
2. **If a local model is used, make it VisionPsy2-850M rather than Qwen3.5-0.8B.** It has the best coverage, the
   fewest invented or misread facts, and the lowest RAM (823 MB). It also reads images with its vision projector
   (114 MB), which matters for TSK-002.8. *Done: it is now the default in `scripts/local-llm.sh`, and the backend
   uses it for the jobs set to `SHOGAI_PROVIDER=local` (README, "Local AI model").*
3. **Use it for small, checkable jobs, not whole-note analysis.** Good fits are quick offline answers in chat, short
   summaries, and tagging. When a local result reaches a profile, label it as coming from the local model.
4. **When analysing with a local model (TSK-002.3), cap the lists and use grammar mode.** That prevents loops and
   guarantees valid JSON.
5. **Re-run this benchmark when better small models appear.** The script is reusable (see below).

## Limits of this test

- Only 5 notes, one run each at temperature 0. The differences between local models are small and could move with a
  bigger sample. The gap to Gemini is large and won't.
- The judge is the same Gemini model as the reference, so the scores lean towards Gemini's way of reading a note.
- Only the analysis task was tested. Profile merging, the advisor chat and image analysis weren't.

## Reproduce

```bash
./scripts/local-llm.sh download   # plus the other GGUF files in ~/.cache/shogai/models
cd backend && uv run python ../scripts/local-llm-compare.py \
  --models ~/.cache/shogai/models/Qwen3.5-0.8B-Q4_K_M.gguf,~/.cache/shogai/models/Qwen3-0.6B-Q4_K_M.gguf,~/.cache/shogai/models/VisionPsy2-850M-q4_k_m-imat.gguf \
  ../data/people/<slug>/media/<note>.md ...
uv run python ../scripts/local-llm-compare.py --report ../data/logs/bench/<run>   # rebuild the tables
```

Raw answers, the reference and the per-note judge comments are written to `data/logs/bench/<run>/`. That folder is
gitignored because it contains your notes.
