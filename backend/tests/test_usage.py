"""Token-usage CSV: one row per model call, Gemini and the vision API alike (offline)."""

from __future__ import annotations

import csv
import json
from types import SimpleNamespace

import httpx
import openai
import pytest
from pydantic import BaseModel

from shogai import usage, vision
from shogai.gemini import GeminiService


def rows(path):
    with path.open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def gemini_usage(prompt=100, out=20, thoughts=30, total=150):
    return SimpleNamespace(
        prompt_token_count=prompt,
        tool_use_prompt_token_count=None,
        candidates_token_count=out,
        thoughts_token_count=thoughts,
        total_token_count=total,
    )


def test_record_writes_header_once(tmp_path):
    path = tmp_path / "logs" / "usage.csv"
    usage.record(path, provider="gemini", model="m", task="text", tokens={"input_tokens": 5}, duration_s=0.25)
    usage.record(path, provider="vision", model="q", task="image", error=RuntimeError("boom\nline2"))

    lines = path.read_text().splitlines()
    assert lines[0] == ",".join(usage.FIELDS)
    got = rows(path)
    assert [r["provider"] for r in got] == ["gemini", "vision"]
    assert got[0]["input_tokens"] == "5" and got[0]["duration_ms"] == "250" and got[0]["status"] == "ok"
    assert got[1]["status"] == "error" and got[1]["error"] == "boom line2" and got[1]["input_tokens"] == ""


def test_record_never_raises(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    usage.record(blocker / "usage.csv", provider="gemini", model="m", task="t")  # parent is a file


def test_gemini_output_includes_thinking():
    assert usage.gemini_tokens(gemini_usage()) == {
        "input_tokens": 100,
        "output_tokens": 50,
        "reasoning_tokens": 30,
        "total_tokens": 150,
    }


def test_openai_tokens():
    u = SimpleNamespace(prompt_tokens=2571, completion_tokens=2061, total_tokens=4632,
                        completion_tokens_details=SimpleNamespace(reasoning_tokens=1500))
    assert usage.openai_tokens(u) == {
        "input_tokens": 2571, "output_tokens": 2061, "reasoning_tokens": 1500, "total_tokens": 4632,
    }


class Out(BaseModel):
    answer: str


class FakeModels:
    def __init__(self, fail=False):
        self.fail = fail

    async def generate_content(self, **kw):
        if self.fail:
            raise RuntimeError("network down")
        return SimpleNamespace(parsed=Out(answer="hi"), text=None, usage_metadata=gemini_usage())

    async def generate_content_stream(self, **kw):
        async def gen():
            yield SimpleNamespace(usage_metadata=None)
            yield SimpleNamespace(usage_metadata=gemini_usage(prompt=10, out=4, thoughts=0, total=14))
        return gen()


def make_gem(settings, models):
    gem = GeminiService(settings)
    gem._client = SimpleNamespace(aio=SimpleNamespace(models=models))
    return gem


async def test_gemini_structured_call_is_logged(settings):
    gem = make_gem(settings, FakeModels())
    await gem.generate_structured(model="gemini-x", contents="q", schema=Out, task="synthesize")

    (row,) = rows(settings.usage_log_path)
    assert settings.usage_log_path == settings.data_dir / "logs" / "token_usage.csv"
    assert (row["provider"], row["model"], row["task"]) == ("gemini", "gemini-x", "synthesize")
    assert (row["input_tokens"], row["output_tokens"], row["reasoning_tokens"]) == ("100", "50", "30")


async def test_gemini_failure_is_logged(settings):
    gem = make_gem(settings, FakeModels(fail=True))
    with pytest.raises(RuntimeError):
        await gem.generate_text(model="gemini-x", contents="q", task="public_reply")

    (row,) = rows(settings.usage_log_path)
    assert row["status"] == "error" and "network down" in row["error"]


async def test_stream_logged_once_with_final_totals(settings):
    from google.genai import types

    gem = make_gem(settings, FakeModels())
    stream = await gem.stream(model="gemini-x", contents="q", config=types.GenerateContentConfig(), task="advisor")
    assert not settings.usage_log_path.exists()  # logged when the stream ends, not when it opens
    chunks = [c async for c in stream]

    assert len(chunks) == 2
    (row,) = rows(settings.usage_log_path)
    assert (row["task"], row["input_tokens"], row["output_tokens"], row["total_tokens"]) == ("advisor", "10", "4", "14")


async def test_vision_logs_every_attempt(settings, monkeypatch, tmp_path):
    settings = settings.with_overrides(vision_api_key="k", model_vision="qwen/x")
    good = {"answer": "ok"}
    calls = []

    async def create(**kw):
        calls.append(kw)
        if (kw.get("response_format") or {}).get("type") == "json_schema":
            req = httpx.Request("POST", "https://x/v1/chat/completions")
            raise openai.BadRequestError("no json_schema", response=httpx.Response(400, request=req), body=None)
        msg = SimpleNamespace(content=json.dumps(good))
        return SimpleNamespace(
            choices=[SimpleNamespace(message=msg, finish_reason="stop")],
            usage=SimpleNamespace(prompt_tokens=7, completion_tokens=3, total_tokens=10, completion_tokens_details=None),
        )

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    monkeypatch.setattr(vision, "_client", lambda s: client)

    await vision.analyze_structured(settings, image_url="data:,", prompt="p", system="s", schema=Out)

    got = rows(settings.usage_log_path)
    assert [(r["provider"], r["task"], r["status"]) for r in got] == [("vision", "image", "error"), ("vision", "image", "ok")]
    assert (got[1]["input_tokens"], got[1]["output_tokens"], got[1]["reasoning_tokens"]) == ("7", "3", "")


def test_summary_since_and_hourly(tmp_path):
    path = tmp_path / "u.csv"
    path.write_text(
        ",".join(usage.FIELDS) + "\n"
        "2026-12-05T09:10:00+07:00,gemini,g,text,10,5,,15,100,ok,\n"
        "2026-12-06T15:01:00+07:00,vision,q,image,100,50,40,150,2000,ok,\n"
        "2026-12-06T15:30:00+07:00,gemini,g,synthesize,20,10,4,30,500,ok,\n",
        encoding="utf-8",
    )
    from datetime import datetime

    everything = usage.summary(path)
    assert [h["key"] for h in everything["by_hour"]] == ["2026-12-06T15", "2026-12-05T09"]
    assert everything["by_hour"][0]["total_tokens"] == 180

    # 08:00 UTC is 15:00 at +07:00: the Dec 5 call drops out
    recent = usage.summary(path, since=datetime.fromisoformat("2026-12-06T08:00:00+00:00"))
    assert recent["overall"]["calls"] == 2
    assert [d["key"] for d in recent["by_day"]] == ["2026-12-06"]
