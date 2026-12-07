#!/usr/bin/env python3
"""Compare sub-1 GB local models with Gemini on real notes (TSK-002.2).

Runs the app's text analysis (same system prompt, task prompt and SourceAnalysis schema) on each note with
Gemini (the reference) and with each local GGUF model served by ./scripts/local-llm.sh, then asks Gemini to
judge every local answer against the note and the reference. Needs the backend environment:

    cd backend && uv run python ../scripts/local-llm-compare.py \\
        --models ~/.cache/shogai/models/Qwen3.5-0.8B-Q4_K_M.gguf,~/.cache/shogai/models/Qwen3-0.6B-Q4_K_M.gguf \\
        ../data/people/<slug>/media/<note>.md ...

The notes are personal: raw answers and judgements are written under data/logs/bench/ (gitignored). Standard
output is a Markdown summary with scores only, no note content, safe to paste into the task docs.
Local models get no context about what is already known, and neither does Gemini, so all start equal.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import os
import re
import statistics
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from pydantic import BaseModel, Field, ValidationError

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from shogai.analyzers.base import SubjectContext  # noqa: E402
from shogai.config import load_settings  # noqa: E402
from shogai.gemini import GeminiService, _strip_fences  # noqa: E402
from shogai.prompts import ANALYZER_SYSTEM, TEXT_TASK  # noqa: E402
from shogai.schemas import SourceAnalysis  # noqa: E402
from shogai.store import Store  # noqa: E402

_spec = importlib.util.spec_from_file_location("bench", ROOT / "scripts" / "local-llm-bench.py")
bench = importlib.util.module_from_spec(_spec)
sys.modules["bench"] = bench  # dataclasses look the module up while it loads
_spec.loader.exec_module(bench)

MAX_TOKENS = 3000  # Gemini's answers are well under this; a looping model stops here

MODES = {
    "plain": "schema in the prompt only",
    "grammar": "response_format json_schema (grammar-constrained)",
    "capped": "grammar with at most 15 observations, 8 people, 5 questions, plus repeat_penalty 1.1",
}


def capped_schema() -> dict:
    schema = SourceAnalysis.model_json_schema()
    for key, most in (("observations", 15), ("people", 8), ("open_questions", 5)):
        schema["properties"][key]["maxItems"] = most
    return schema


class Judgement(BaseModel):
    reference_facts: int = Field(description="Number of distinct facts about the subject in the REFERENCE analysis.")
    covered: int = Field(description="How many of those reference facts the CANDIDATE also captures (same meaning).")
    unsupported: int = Field(description="Candidate observations NOT supported by the source note (invented or wrong).")
    misread: int = Field(description="Candidate observations that misunderstand the source: wrong person, mistranslated "
                                     "or misread words (e.g. Vietnamese), wrong dates or numbers.")
    language_ok: bool = Field(description="True if the candidate's text fields are fluent, correct {language}.")
    score: int = Field(description="Overall usefulness for the user's relationship notebook, 1 (useless) to 5 (as good "
                                   "as the reference).")
    comment: str = Field(description="One or two sentences on the main problems, without quoting personal details.")


JUDGE_SYSTEM = """\
You grade a small local model's analysis of a personal note against a reference analysis made by a strong model.
The source note is the ground truth: a candidate fact counts as supported only if the note states or clearly
implies it. Be strict and count carefully. Do not quote personal details in the comment."""


@dataclass
class Attempt:
    model: str
    note: str
    mode: str  # a key of MODES
    seconds: float = 0
    prompt_tokens: int = 0
    output_tokens: int = 0
    gen_tps: float = 0
    finish: str = ""
    json_ok: bool = False
    schema_ok: bool = False
    observations: int = 0
    error: str = ""
    raw: str = ""
    judgement: dict | None = None


@dataclass
class ModelResult:
    model: str
    attempts: list[Attempt] = field(default_factory=list)
    peak_mb: float = float("nan")
    cold_start: float = float("nan")


def note_prompt(store: Store, path: Path, language: str) -> tuple[str, str]:
    slug = path.parent.parent.name
    person = store.get(slug)
    ctx = SubjectContext(slug=slug, name=person.name, relationship=person.relationship, aliases=person.aliases, known="")
    label = "Personal thoughts" if path.stem.endswith("thoughts") else path.name
    text = path.read_text(encoding="utf-8").strip()
    user = ctx.render() + "\n" + TEXT_TASK.format(label=label, note="(none)", content=f"<source>\n{text}\n</source>")
    return ANALYZER_SYSTEM.format(language=language), user


def schema_instruction() -> str:
    return ("\n\nReply with ONE JSON object only — no prose, no code fences — that matches this JSON Schema:\n"
            + json.dumps(SourceAnalysis.model_json_schema(), ensure_ascii=False))


def parse(raw: str) -> tuple[bool, bool, int, str]:
    """(valid JSON, valid SourceAnalysis, observation count, error)."""
    try:
        json.loads(_strip_fences(raw))
    except json.JSONDecodeError as e:
        return False, False, 0, f"JSON: {e.msg}"
    try:
        a = SourceAnalysis.model_validate_json(_strip_fences(raw))
        return True, True, len(a.observations), ""
    except ValidationError as e:
        return True, False, 0, f"schema: {e.error_count()} errors"


def run_local(gguf: Path, notes: list[tuple[str, str, str]], ctx: int, modes: list[str]) -> ModelResult:
    result = ModelResult(gguf.stem)
    port = bench.free_port()
    env = {**os.environ, "SHOGAI_LOCAL_LLM_MODEL": str(gguf), "SHOGAI_LOCAL_LLM_PORT": str(port),
           "SHOGAI_LOCAL_LLM_CTX": str(ctx)}
    log = tempfile.NamedTemporaryFile("w", prefix=f"{gguf.stem}-", suffix=".log", delete=False)
    proc = subprocess.Popen([str(ROOT / "scripts" / "local-llm.sh"), "serve"], env=env, stdout=log,
                            stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{port}"
    try:
        result.cold_start = bench.wait_healthy(base, proc)
        bench.ok_chat(base, {"messages": [{"role": "user", "content": "Hi"}], "max_tokens": 8})
        for name, system, user in notes:
            for mode in modes:
                body = {"messages": [{"role": "system", "content": system + schema_instruction()},
                                     {"role": "user", "content": user}],
                        "max_tokens": MAX_TOKENS, "temperature": 0}
                if mode in ("grammar", "capped"):
                    schema = capped_schema() if mode == "capped" else SourceAnalysis.model_json_schema()
                    body["response_format"] = {"type": "json_schema", "json_schema": {"name": "SourceAnalysis",
                                                                                      "schema": schema}}
                if mode == "capped":
                    body["repeat_penalty"] = 1.1
                a = Attempt(gguf.stem, name, mode)
                start = time.monotonic()
                status, r = bench.chat(base, body)
                a.seconds = time.monotonic() - start
                if status != 200:
                    a.error = f"HTTP {status}: {str(r.get('error', r))[:120]}"
                else:
                    t = r["timings"]
                    a.prompt_tokens, a.output_tokens, a.gen_tps = t["prompt_n"], t["predicted_n"], t["predicted_per_second"]
                    a.finish = r["choices"][0]["finish_reason"]
                    a.raw = bench.content(r)
                    a.json_ok, a.schema_ok, a.observations, a.error = parse(a.raw)
                result.attempts.append(a)
                print(f"  {gguf.stem} {mode:7} {name[:28]:28} json={a.json_ok} schema={a.schema_ok} "
                      f"obs={a.observations} {a.seconds:.1f}s {a.finish} {a.error}", file=sys.stderr)
        mem = bench.memory(proc.pid)
        result.peak_mb = mem["peak"] + (os.path.getsize(gguf) / 1024 / 1024 if bench.IS_MAC else 0)
    finally:
        proc.terminate()
        proc.wait(timeout=30)
    return result


def observations_text(raw: str) -> str:
    try:
        a = SourceAnalysis.model_validate_json(_strip_fences(raw))
    except ValidationError:
        return raw[:6000]
    return "\n".join(f"- [{o.category}, {o.certainty}] {o.statement}" for o in a.observations) or "(no observations)"


async def gemini_reference(gem, settings, notes) -> tuple[dict[str, SourceAnalysis], dict[str, dict]]:
    """Gemini, as the app runs it today: analyses plus time and token counts per note."""
    reference, meta = {}, {}
    for name, system, user in notes:
        start = time.monotonic()
        analysis, resp = await gem.generate_structured(model=settings.model_analyze, contents=[user], schema=SourceAnalysis,
                                                       system=system, thinking=settings.analyze_thinking, task="bench")
        usage = resp.usage_metadata
        meta[name] = {"seconds": time.monotonic() - start, "prompt_tokens": usage.prompt_token_count or 0,
                      "output_tokens": usage.candidates_token_count or 0, "thinking_tokens": usage.thoughts_token_count or 0}
        reference[name] = analysis
        print(f"  gemini {name}: {len(analysis.observations)} observations, {meta[name]['seconds']:.1f}s", file=sys.stderr)
    return reference, meta


async def judge(gem, settings, source: str, reference: SourceAnalysis, candidate: str) -> dict:
    prompt = (f"SOURCE NOTE (with the task given to both models):\n{source}\n\n"
              "REFERENCE ANALYSIS observations:\n" + "\n".join(f"- {o.statement}" for o in reference.observations)
              + f"\n\nCANDIDATE ANALYSIS observations:\n{candidate}")
    j, _ = await gem.generate_structured(
        model=settings.model_analyze, contents=[prompt], schema=Judgement, task="bench-judge",
        system=JUDGE_SYSTEM + f"\nThe analyses should be written in {settings.language}.",
        thinking=settings.analyze_thinking, temperature=0)
    return j.model_dump()


async def main_async() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("notes", nargs="*", type=Path, help="note files: data/people/<slug>/media/<note>.md")
    ap.add_argument("--models", help="comma-separated GGUF paths")
    ap.add_argument("--ctx", type=int, default=8192)
    ap.add_argument("--modes", default=",".join(MODES), help=f"comma-separated: {', '.join(MODES)}")
    ap.add_argument("--no-judge", action="store_true")
    ap.add_argument("--report", type=Path, help="rebuild the tables from an earlier run's folder (data/logs/bench/...)")
    args = ap.parse_args()

    settings = load_settings()
    store = Store(settings.data_dir)
    gem = GeminiService(settings)

    if args.report:
        out_dir = args.report.resolve()
        paths = [Path(p) for p in json.loads((out_dir / "notes.json").read_text()).values()]
    else:
        if not args.notes or not args.models:
            ap.error("give note files and --models (or --report DIR)")
        out_dir = settings.data_dir / "logs" / "bench" / time.strftime("%Y%m%d-%H%M%S")
        out_dir.mkdir(parents=True, exist_ok=True)
        paths = args.notes
        (out_dir / "notes.json").write_text(json.dumps({f"note{i}": str(p) for i, p in enumerate(paths, 1)}, indent=2))
    notes = []
    for i, path in enumerate(paths, 1):
        system, user = note_prompt(store, path.resolve(), settings.language)
        notes.append((f"note{i}", system, user))
    sources = {name: user for name, _, user in notes}

    if args.report:
        reference = {k: SourceAnalysis.model_validate(v)
                     for k, v in json.loads((out_dir / "reference.json").read_text()).items()}
        results = [ModelResult(r["model"], [Attempt(**a) for a in r["attempts"]], r["peak_mb"], r["cold_start"])
                   for r in json.loads((out_dir / "results.json").read_text())]
        modes = list(dict.fromkeys(a.mode for r in results for a in r.attempts))
    else:
        reference, meta = await gemini_reference(gem, settings, notes)
        (out_dir / "reference.json").write_text(json.dumps({k: v.model_dump() for k, v in reference.items()},
                                                           ensure_ascii=False, indent=2))
        (out_dir / "reference_meta.json").write_text(json.dumps(meta, indent=2))
        modes = args.modes.split(",")
        results = [run_local(Path(m).expanduser(), notes, args.ctx, modes) for m in args.models.split(",")]
        if not args.no_judge:
            for res in results:
                for a in res.attempts:
                    if a.json_ok:
                        a.judgement = await judge(gem, settings, sources[a.note], reference[a.note], observations_text(a.raw))
                        print(f"  judged {a.model} {a.mode} {a.note}: {a.judgement['covered']}/"
                              f"{a.judgement['reference_facts']} score {a.judgement['score']}", file=sys.stderr)
        (out_dir / "results.json").write_text(json.dumps([asdict(r) for r in results], ensure_ascii=False, indent=2))

    # Gemini's own row: time it if the run did not (older runs), and judge it against the note.
    meta_file = out_dir / "reference_meta.json"
    if meta_file.exists():
        meta = json.loads(meta_file.read_text())
    else:
        print("  timing Gemini (this run saved no timings)", file=sys.stderr)
        _, meta = await gemini_reference(gem, settings, notes)
        for m in meta.values():
            m["retimed"] = True
        meta_file.write_text(json.dumps(meta, indent=2))
    ref_judge_file = out_dir / "reference_judgements.json"
    if ref_judge_file.exists():
        ref_judgements = json.loads(ref_judge_file.read_text())
    else:
        ref_judgements = {}
        if not args.no_judge:
            for name in reference:
                ref_judgements[name] = await judge(gem, settings, sources[name], reference[name],
                                                   "\n".join(f"- [{o.category}, {o.certainty}] {o.statement}"
                                                             for o in reference[name].observations))
            ref_judge_file.write_text(json.dumps(ref_judgements, ensure_ascii=False, indent=2))

    report(results, reference, meta, ref_judgements, modes, args.ctx, settings.model_analyze, out_dir)


def _mean(xs) -> float:
    xs = list(xs)
    return statistics.mean(xs) if xs else float("nan")


def _row(res: ModelResult, att: list[Attempt]) -> dict:
    judged = [a.judgement for a in att if a.judgement]
    facts = sum(j["reference_facts"] for j in judged)
    return {
        "valid": f"{sum(a.schema_ok for a in att)}/{len(att)}",
        "json": f"{sum(a.json_ok for a in att)}/{len(att)}",
        "limit": f"{sum(a.finish == 'length' for a in att)}/{len(att)}",
        "obs": _mean(a.observations for a in att if a.schema_ok),
        "coverage": (sum(j["covered"] for j in judged) / facts) if facts else None,
        "unsupported": _mean(j["unsupported"] for j in judged),
        "misread": _mean(j["misread"] for j in judged),
        "language": f"{sum(j['language_ok'] for j in judged)}/{len(judged)}",
        "score": _mean(j["score"] for j in judged),
        "seconds": statistics.median(a.seconds for a in att),
        "tps": _mean(a.output_tokens / a.seconds for a in att if a.seconds),
        "ram": f"{res.peak_mb:.0f} MB",
    }


def _fmt(x: float, spec: str = ".1f") -> str:
    return "—" if x is None or x != x else format(x, spec)


def report(results, reference, meta, ref_judgements, modes, ctx, gemini_model, out_dir) -> None:
    n = len(reference)
    retimed = any(m.get("retimed") for m in meta.values())
    print(f"## Gemini vs local models on real notes — {time.strftime('%Y-%m-%d %H:%M')}\n")
    print(f"{n} real notes (Vietnamese, mixed and English), each analysed with the app's text-analysis prompt and "
          f"SourceAnalysis schema, no prior profile. Local models: llama-server on an Apple M4 (Metal), context {ctx}, "
          f"temperature 0, thinking off. Gemini: `{gemini_model}` through the API key, thinking "
          f"`{load_settings().analyze_thinking}`. Judge: `{gemini_model}`, grading every answer against the note and "
          f"Gemini's answer. Raw output (personal, gitignored): `{out_dir.relative_to(ROOT)}`.\n")

    # Headline table: Gemini against each local model in its best mode (highest score).
    gj = [ref_judgements[k] for k in reference if k in ref_judgements]
    g_secs = [m["seconds"] for m in meta.values()]
    g_tps = [(m["output_tokens"] + m["thinking_tokens"]) / m["seconds"] for m in meta.values() if m["seconds"]]
    print("| | Valid output | Observations / note | Covers Gemini's facts | Invented / note | Misread / note "
          "| Language OK | Score (1-5) | Time / note | Output tok/s | RAM on this Mac | Offline |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|")
    print(f"| **Gemini** `{gemini_model}` (API) | {n}/{n} | {_mean(len(r.observations) for r in reference.values()):.1f} "
          f"| 100% (reference) | {_fmt(_mean(j['unsupported'] for j in gj))} | {_fmt(_mean(j['misread'] for j in gj))} "
          f"| {sum(j['language_ok'] for j in gj)}/{len(gj)} | {_fmt(_mean(j['score'] for j in gj))} "
          f"| {statistics.median(g_secs):.0f} s{'*' if retimed else ''} | {_mean(g_tps):.0f}"
          f"{'*' if retimed else ''} | — (cloud) | no |")
    for res in results:
        rows = {m: _row(res, [a for a in res.attempts if a.mode == m]) for m in modes
                if any(a.mode == m for a in res.attempts)}
        score = lambda m: rows[m]["score"] if rows[m]["score"] == rows[m]["score"] else -1  # noqa: E731 (nan → -1)
        best_mode = max(rows, key=score)
        best = rows[best_mode]
        cov = "—" if best["coverage"] is None else f"{best['coverage']:.0%}"
        print(f"| **{res.model}** (local, {best_mode}) | {best['valid']} | {_fmt(best['obs'])} | {cov} "
              f"| {_fmt(best['unsupported'])} | {_fmt(best['misread'])} | {best['language']} | {_fmt(best['score'])} "
              f"| {best['seconds']:.0f} s | {_fmt(best['tps'], '.0f')} | {best['ram']} | yes |")
    if retimed:
        print("\n\\* Gemini timed on a second call per note; this run predates saving timings.")
    print("\nGemini is both the reference and the judge, so its own row is self-graded: read it as an upper bound. "
          "Gemini's output tok/s counts thinking tokens and includes network latency; local tok/s is end to end too.\n")

    print("### Every local model and mode\n")
    print("Modes: " + "; ".join(f"**{k}** = {v}" for k, v in MODES.items() if k in modes) + ".\n")
    print("| Model | Mode | Valid JSON | Valid schema | Hit token limit | Observations | Covers Gemini's facts "
          "| Invented / note | Misread / note | Language OK | Score (1-5) | s / note | Output tok/s | Peak RAM |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for res in results:
        for mode in modes:
            att = [a for a in res.attempts if a.mode == mode]
            if not att:
                continue
            r = _row(res, att)
            cov = "—" if r["coverage"] is None else f"{r['coverage']:.0%}"
            print(f"| {res.model} | {mode} | {r['json']} | {r['valid']} | {r['limit']} | {_fmt(r['obs'])} | {cov} "
                  f"| {_fmt(r['unsupported'])} | {_fmt(r['misread'])} | {r['language']} | {_fmt(r['score'])} "
                  f"| {r['seconds']:.0f} | {_fmt(r['tps'], '.0f')} | {r['ram']} |")

    print("\nJudge comments (no personal details):\n")
    for name, j in ref_judgements.items():
        print(f"- Gemini / {name}: {j['comment']}")
    for res in results:
        for a in res.attempts:
            if a.judgement:
                print(f"- {res.model} / {a.mode} / {a.note}: {a.judgement['comment']}")
    print()


if __name__ == "__main__":
    asyncio.run(main_async())
