#!/usr/bin/env python3
"""Compare the local model's photo analysis with the cloud analysis already stored (TSK-002.8).

Each argument is an image source note (data/people/<slug>/sources/sNNN-image-….md) whose photo is still in the
person's media folder. The photo goes through the app's own image analyzer (`analyze_image`: same prompts, photo
details, HEIC conversion and ImageAnalysis schema) on a local server started here with ./scripts/local-llm.sh
(vision on). The reference is the analysis stored in the note, written by the cloud model when the photo was added,
so no photo is sent anywhere. Needs the backend environment:

    cd backend && uv run python ../scripts/local-vision-compare.py ../data/people/<slug>/sources/s003-image-….md ...

Both sides start from what was known at the time: the local run gets the person's name, relationship and nicknames
but not today's profile, which already holds what the cloud model found in the same photo.

The photos and notes are personal: each local answer, the stored reference and the photo's metadata go under
data/logs/bench/vision-<time>/ (gitignored). Standard output is a table of counts and timings only, safe to paste
into the task docs.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from shogai.analyzers.base import Item, SubjectContext  # noqa: E402
from shogai.analyzers.image import analyze_image  # noqa: E402
from shogai.config import load_settings  # noqa: E402
from shogai.store import Store, split_frontmatter  # noqa: E402

_spec = importlib.util.spec_from_file_location("bench", ROOT / "scripts" / "local-llm-bench.py")
bench = importlib.util.module_from_spec(_spec)
sys.modules["bench"] = bench  # dataclasses look the module up while it loads
_spec.loader.exec_module(bench)

UNRELATED_MARK = "does not appear to concern"


def section(markdown: str, heading: str) -> str:
    m = re.search(rf"^## {re.escape(heading)}\s*$(.*?)(?=^## |\Z)", markdown, re.M | re.S)
    return m.group(1) if m else ""


def counts(markdown: str) -> dict:
    """What a rendered source note holds: observations, people, visible-text lines, questions."""
    obs = [line for line in section(markdown, "Observations").splitlines() if line.startswith("- **")]
    return {
        "observations": len(obs),
        "people": sum(1 for line in section(markdown, "Other people").splitlines() if line.startswith("- ")),
        "visible_text": sum(1 for line in section(markdown, "Visible text").splitlines() if line.strip()),
        "questions": sum(1 for line in section(markdown, "Open questions").splitlines() if line.startswith("- ")),
        "about_subject": UNRELATED_MARK not in markdown,
    }


def load_case(store: Store, note: Path) -> tuple[Item, SubjectContext, dict, str]:
    raw = note.read_text(encoding="utf-8")
    meta, body = split_frontmatter(raw)
    slug = note.parent.parent.name
    photo = note.parent.parent / meta["media"]
    if not photo.is_file():
        raise SystemExit(f"{note}: the photo {meta['media']} is no longer in the media folder")
    person = store.get(slug)
    mime = mimetypes.guess_type(photo.name)[0] or ("image/heic" if photo.suffix.lower() in (".heic", ".heif") else "")
    item = Item(id="bench", kind="image", label=meta.get("original") or photo.name, note=meta.get("note") or "",
                path=photo, mime_type=mime, original=meta.get("original"), media=meta["media"])
    ctx = SubjectContext(slug=slug, name=person.name, relationship=person.relationship, aliases=person.aliases,
                         known="")
    return item, ctx, meta, body


async def nothing(_message: str) -> None:
    return None


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("notes", nargs="+", type=Path, help="image source notes")
    ap.add_argument("--ctx", type=int, default=8192, help="context window of the local server (default 8192)")
    args = ap.parse_args()

    settings = load_settings()
    store = Store(settings.data_dir)
    cases = [(n, *load_case(store, n.resolve())) for n in args.notes]
    out_dir = settings.data_dir / "logs" / "bench" / f"vision-{datetime.now():%Y%m%d-%H%M%S}"
    out_dir.mkdir(parents=True)

    port = bench.free_port()
    env = {**os.environ, "SHOGAI_LOCAL_LLM_PORT": str(port), "SHOGAI_LOCAL_LLM_CTX": str(args.ctx),
           "SHOGAI_LOCAL_LLM_VISION": "on"}
    log = tempfile.NamedTemporaryFile("w", prefix="vision-", suffix=".log", delete=False)
    proc = subprocess.Popen([str(ROOT / "scripts" / "local-llm.sh"), "serve"], env=env, stdout=log,
                            stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{port}"
    local = settings.with_overrides(provider_overrides=(("image", "local"),), local_llm_url=f"{base}/v1",
                                    local_ctx=args.ctx)
    rows = []
    try:
        cold = bench.wait_healthy(base, proc)
        gguf = bench.model_file(proc.pid)
        for i, (note, item, ctx, meta, reference) in enumerate(cases, 1):
            folder = out_dir / f"{i:02d}-{ctx.slug}-{meta['id']}"
            folder.mkdir()
            shutil.copy(note, folder / "reference.md")
            row = {"n": i, "type": meta.get("image_type", "?"), "format": item.path.suffix.lstrip(".").lower(),
                   "reference_model": meta.get("model", "?"), "ref": counts(reference)}
            start = time.monotonic()
            try:
                result = asyncio.run(analyze_image(None, local, ctx, item, nothing))
            except Exception as exc:  # noqa: BLE001 - one failed photo is a result, not the end of the run
                row.update(seconds=time.monotonic() - start, error=f"{type(exc).__name__}: {exc}"[:200])
            else:
                row.update(seconds=time.monotonic() - start, local=counts(result.markdown),
                           local_type=result.analysis.image_type, local_portrait=result.is_portrait)
                (folder / "local.md").write_text(result.markdown, encoding="utf-8")
                (folder / "local.json").write_text(result.analysis.model_dump_json(indent=2), encoding="utf-8")
            (folder / "row.json").write_text(json.dumps(row, indent=2), encoding="utf-8")
            rows.append(row)
            print(f"  photo {i}: {row.get('error') or 'ok'} in {row['seconds']:.0f}s", file=sys.stderr)
        # Counted as local-llm-bench.py does: on macOS peak footprint + the mapped model file. The vision projector
        # is read into Metal buffers, already in the footprint.
        mem = bench.memory(proc.pid)
        peak = mem["peak"] + (os.path.getsize(gguf) / 1024 / 1024 if bench.IS_MAC and gguf else 0)
    finally:
        proc.terminate()
        proc.wait(timeout=30)

    (out_dir / "summary.json").write_text(json.dumps({"rows": rows, "peak_mb": peak, "cold_start_s": cold,
                                                       "ctx": args.ctx}, indent=2), encoding="utf-8")
    print(f"Local model: {Path(gguf).name if gguf else '?'} + vision projector, context {args.ctx}, "
          f"cold start {cold:.0f} s, peak RAM {peak:.0f} MB. Raw answers: {out_dir}\n")
    print("| Photo | Type (cloud → local) | Format | Valid | Observations (cloud / local) | People | "
          "Visible text lines | Same about-subject | Time |")
    print("|---|---|---|---|---|---|---|---|---|")
    for r in rows:
        if "error" in r:
            print(f"| {r['n']} | {r['type']} | {r['format']} | no: {r['error'][:60]} | {r['ref']['observations']} / – "
                  f"| – | – | – | {r['seconds']:.0f} s |")
            continue
        ref, loc = r["ref"], r["local"]
        same_type = "" if r["local_type"] == r["type"] else f" → {r['local_type']}"
        print(f"| {r['n']} | {r['type']}{same_type} | {r['format']} | yes | {ref['observations']} / "
              f"{loc['observations']} | {ref['people']} / {loc['people']} | {ref['visible_text']} / "
              f"{loc['visible_text']} | {'yes' if ref['about_subject'] == loc['about_subject'] else 'no'} | "
              f"{r['seconds']:.0f} s |")


if __name__ == "__main__":
    main()
