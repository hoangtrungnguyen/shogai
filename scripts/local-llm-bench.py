#!/usr/bin/env python3
"""Test the local llama-server (TSK-002.1): behavior, RAM and tokens/sec, against the 1 GB budget.

    python3 scripts/local-llm-bench.py                         # against the server already running on :8095
    python3 scripts/local-llm-bench.py --ctx 4096,8192,16384   # start a fresh server per context size
    python3 scripts/local-llm-bench.py --ctx 8192 --server-args "--n-gpu-layers 0"
    python3 scripts/local-llm-bench.py --only note_json,tool_call

Each case passes, fails, or (marked "info") only reports. Prints Markdown; exits 1 if a case fails or the
process goes over 1 GB. Standard library only; nothing leaves localhost.

RAM on macOS: Activity Monitor's "Memory" (phys_footprint) leaves out the model weights, which are
memory-mapped from the GGUF file and wired by Metal. The budget therefore counts
peak footprint + the whole model file, an upper bound for what the process holds.
On Linux, peak RSS (VmHWM) already includes the mapped weights.
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import os
import platform
import re
import shlex
import socket
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

BUDGET_MB = 1024
ROOT = Path(__file__).resolve().parent.parent
IS_MAC = platform.system() == "Darwin"

# Notes with the name the extraction should find. Accuracy is only reported here (TSK-002.2 scores it).
NOTES = [
    ("Lan", "Gặp Lan ở quán cà phê Trung Nguyên, Đà Nẵng, ngày 3/11. Lan là kỹ sư phần mềm ở FPT, thích cà phê "
     "sữa đá và chạy bộ buổi sáng ven sông Hàn. Cô ấy sắp chuyển vào Sài Gòn tháng 2 năm sau và hứa sẽ giới thiệu "
     "mình với anh Minh bên team AI. Mình hứa gửi cho Lan cuốn 'Atomic Habits' trước Tết."),
    ("Daniel", "Coffee with Daniel Okafor at Blue Bottle, Tokyo, 12 Oct. He's a product designer at Mercari, into "
     "bouldering and jazz vinyl. Moving to Berlin next spring. I promised to send him my list of Figma plugins; "
     "he'll introduce me to his friend Aiko, who runs a ceramics studio."),
    ("Hạnh", "Chị Hạnh (bác sĩ nhi ở Bệnh viện Nhi Trung ương, Hà Nội) gọi điện tối qua. Chị đang học tiếng Nhật "
     "để đi hội thảo ở Osaka tháng 4. Thích trà sen, không ăn đồ ngọt. Mình hứa gửi chị tài liệu JLPT N4."),
    ("Tuấn", "Tuấn — gặp ở đám cưới Nam. Hay đùa."),
]

SCHEMA = {
    "type": "object",
    "properties": {
        "name": {"type": "string"},
        "job": {"type": "string"},
        "city": {"type": "string"},
        "likes": {"type": "array", "items": {"type": "string"}},
        "promises": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["name", "job", "city", "likes", "promises"],
}

LOOKUP_TOOL = {
    "type": "function",
    "function": {
        "name": "lookup_person",
        "description": "Find a person in the user's circle by name and return their profile.",
        "parameters": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]},
    },
}

FILLER = (
    "Ghi chú họp nhóm: chúng tôi bàn về kế hoạch quý tới, ngân sách marketing, tuyển thêm hai kỹ sư "
    "backend và lịch ra mắt bản beta. The team also discussed onboarding, code review rules and the "
    "release checklist for the macOS app. "
)

# The advisor's tools (backend/shogai/advisor.py), in OpenAI format. TSK-002.6 converts them for real.
def _fn(name: str, description: str, props: dict | None = None) -> dict:
    params = {"type": "object", "properties": props or {}, "required": list(props or {})}
    return {"type": "function", "function": {"name": name, "description": description, "parameters": params}}


ADVISOR_TOOLS = [
    _fn("list_people", "List everyone in the knowledge base with id, relationship, tags and one-line summary."),
    _fn("get_person_profile", "Read the full Markdown profile of one person (includes their Source Log).",
        {"person": {"type": "string", "description": "Person id (e.g. 'jane-doe') or name."}}),
    _fn("search_notes", "Keyword search across every profile and source analysis. Use it for questions spanning several "
        "people or for specific details (e.g. 'birthday', 'allergic', 'hiking').",
        {"query": {"type": "string", "description": "A few keywords."}}),
    _fn("get_source", "Open the detailed analysis behind a citation such as [s3]: observations with evidence, quotes, "
        "visible text, fact-check verdicts and web sources.",
        {"person": {"type": "string", "description": "Person id or name."},
         "source_id": {"type": "string", "description": "Source id such as 's3'."}}),
]

ADVISOR_INDEX = """\
- Lan Nguyen (id: lan-nguyen) — friend — Software engineer in Da Nang, moving to Saigon [follow up]
- Daniel Okafor (id: daniel-okafor) — former colleague — Product designer in Tokyo
- Hạnh Trần (id: hanh-tran) — cousin — Paediatrician in Hanoi, learning Japanese [priority 1]"""

# (question, expected tool, word expected in the arguments)
ADVISOR_QUESTIONS = [
    ("Lan thích gì? Mình nên tặng gì cho cô ấy?", "get_person_profile", "lan"),
    ("What should I get Daniel for his birthday?", "get_person_profile", "daniel"),
    ("Ai trong danh sách của mình thích chạy bộ?", "search_notes", ""),
    ("Who in my circle is allergic to peanuts?", "search_notes", ""),
    ("Chị Hạnh dạo này thế nào? Mình nên nhắn gì cho chị?", "get_person_profile", "h"),
    ("Show me where the note [s2] about Daniel came from.", "get_source", "s2"),
]


def advisor_system() -> str:
    sys.path.insert(0, str(ROOT / "backend"))
    from shogai.prompts import ADVISOR_SYSTEM  # plain strings, no dependencies

    return ADVISOR_SYSTEM.format(today=time.strftime("%Y-%m-%d"), count=3, index=ADVISOR_INDEX, focus="",
                                 default_priority=3)




# ---------------------------------------------------------------- HTTP + process helpers


def request(base: str, path: str, body: dict | None = None, timeout: float = 900) -> tuple[int, dict]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"{base}{path}", data=data, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.load(resp)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.load(e)
        except json.JSONDecodeError:
            return e.code, {}


def chat(base: str, body: dict, timeout: float = 900) -> tuple[int, dict]:
    return request(base, "/v1/chat/completions", body, timeout)


def ok_chat(base: str, body: dict) -> dict:
    status, r = chat(base, body)
    if status != 200:
        raise RuntimeError(f"HTTP {status}: {r.get('error', r)}")
    return r


def content(r: dict) -> str:
    return r["choices"][0]["message"].get("content") or ""


def count_tokens(base: str, text: str) -> int:
    return len(request(base, "/tokenize", {"content": text})[1].get("tokens", []))


def server_pid(port: int) -> int | None:
    out = subprocess.run(["lsof", "-tnP", f"-iTCP:{port}", "-sTCP:LISTEN"], capture_output=True, text=True).stdout
    return int(out.split()[0]) if out.split() else None


def _mb(text: str) -> float:
    m = re.match(r"([\d.]+)\s*([KMG])", text.strip())
    return float(m.group(1)) * {"K": 1 / 1024, "M": 1, "G": 1024}[m.group(2)] if m else float("nan")


def memory(pid: int) -> dict:
    """Current and peak memory of the process in MB (footprint on macOS, RSS on Linux)."""
    if IS_MAC:
        out = subprocess.run(["vmmap", "--summary", str(pid)], capture_output=True, text=True).stdout
        now = re.search(r"Physical footprint:\s+(\S+)", out)
        peak = re.search(r"Physical footprint \(peak\):\s+(\S+)", out)
        return {"now": _mb(now.group(1)) if now else float("nan"), "peak": _mb(peak.group(1)) if peak else float("nan")}
    status = Path(f"/proc/{pid}/status").read_text()
    rss = re.search(r"VmRSS:\s+(\d+) kB", status)
    hwm = re.search(r"VmHWM:\s+(\d+) kB", status)
    return {"now": int(rss.group(1)) / 1024 if rss else float("nan"), "peak": int(hwm.group(1)) / 1024 if hwm else float("nan")}


def model_file(pid: int) -> str | None:
    out = subprocess.run(["lsof", "-p", str(pid)], capture_output=True, text=True).stdout
    for line in out.splitlines():
        if line.rstrip().endswith(".gguf"):
            return line.split(None, 8)[-1]
    return None


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_healthy(base: str, proc: subprocess.Popen | None, timeout: float = 180) -> float:
    start = time.monotonic()
    while time.monotonic() - start < timeout:
        if proc is not None and proc.poll() is not None:
            raise RuntimeError(f"server exited with code {proc.returncode}")
        try:
            if request(base, "/health", timeout=2)[0] == 200:
                return time.monotonic() - start
        except (urllib.error.URLError, ConnectionError, TimeoutError):
            pass
        time.sleep(0.2)
    raise RuntimeError("server did not become healthy")


# ---------------------------------------------------------------- cases


@dataclass
class Case:
    name: str
    ok: bool | None  # None = info only
    detail: str


@dataclass
class Run:
    label: str
    base: str
    pid: int
    n_ctx: int
    cold_start: float | None = None
    cases: list[Case] = field(default_factory=list)
    mem: dict = field(default_factory=dict)
    weights_mb: float = float("nan")
    gen_speeds: list[float] = field(default_factory=list)


def case_short_chat(run: Run) -> Case:
    r = ok_chat(run.base, {"messages": [{"role": "user", "content": "Viết một đoạn văn 150 từ về Hội An."}],
                           "max_tokens": 250, "temperature": 0.7})
    t = r["timings"]
    run.gen_speeds.append(t["predicted_per_second"])
    return Case("short_chat", bool(content(r).strip()),
                f"{t['predicted_n']} tokens at {t['predicted_per_second']:.0f} tok/s, prompt {t['prompt_per_second']:.0f} tok/s")


def case_note_json(run: Run) -> Case:
    valid, named, speeds, secs = 0, 0, [], []
    for expected, note in NOTES:
        r = ok_chat(run.base, {
            "messages": [
                {"role": "system", "content": "Extract facts about the person the note is about (not the writer). "
                                              "Answer in the note's language. Use empty strings or lists when unknown."},
                {"role": "user", "content": note},
            ],
            "response_format": {"type": "json_schema", "json_schema": {"name": "person", "schema": SCHEMA}},
            "max_tokens": 400, "temperature": 0,
        })
        t = r["timings"]
        speeds.append(t["predicted_per_second"])
        secs.append((t["prompt_ms"] + t["predicted_ms"]) / 1000)
        try:
            data = json.loads(content(r))
            valid += set(SCHEMA["required"]) <= data.keys()
            named += expected.lower() in str(data.get("name", "")).lower()
        except json.JSONDecodeError:
            pass
    return Case("note_json", valid == len(NOTES),
                f"valid {valid}/{len(NOTES)}, right person {named}/{len(NOTES)} (VI+EN), "
                f"{statistics.median(speeds):.0f} tok/s, {statistics.median(secs):.1f} s per note")


def case_json_object(run: Run) -> Case:
    r = ok_chat(run.base, {"messages": [{"role": "user", "content": "Trả về JSON với name và city: Minh sống ở Huế."}],
                           "response_format": {"type": "json_object"}, "max_tokens": 100, "temperature": 0})
    try:
        data = json.loads(content(r))
        return Case("json_object", isinstance(data, dict), f"`{json.dumps(data, ensure_ascii=False)}`")
    except json.JSONDecodeError:
        return Case("json_object", False, f"not JSON: {content(r)[:80]!r}")


def case_tool_call(run: Run) -> Case:
    """Runtime support: the server parses a tool call and takes the tool result back (two rounds)."""
    question = "What does Lan like? Look up her profile."
    r = ok_chat(run.base, {"messages": [{"role": "user", "content": question}],
                           "tools": [LOOKUP_TOOL], "max_tokens": 200, "temperature": 0})
    calls = r["choices"][0]["message"].get("tool_calls") or []
    if not calls:
        return Case("tool_call", False, f"no tool call; said {content(r)[:80]!r}")
    fn = calls[0]["function"]
    try:
        args = json.loads(fn["arguments"])
    except json.JSONDecodeError:
        return Case("tool_call", False, f"arguments not JSON: {fn['arguments']!r}")
    ok = fn["name"] == "lookup_person" and "lan" in str(args.get("name", "")).lower()
    msgs = [{"role": "user", "content": question}, r["choices"][0]["message"],
            {"role": "tool", "tool_call_id": calls[0].get("id", "0"),
             "content": json.dumps({"name": "Lan", "likes": ["iced milk coffee", "morning runs"]})}]
    r2 = ok_chat(run.base, {"messages": msgs, "tools": [LOOKUP_TOOL], "max_tokens": 120, "temperature": 0})
    answer = content(r2)
    ok = ok and ("coffee" in answer.lower() or "run" in answer.lower())
    return Case("tool_call", ok, f"`{fn['name']}({fn['arguments']})`, then answered {answer.strip()[:70]!r}")


def case_advisor_tools(run: Run) -> Case:
    """Model quality, reported only: does it pick the right advisor tool with the app's real system prompt?"""
    system = advisor_system()
    hits, misses = 0, []
    for question, tool, word in ADVISOR_QUESTIONS:
        r = ok_chat(run.base, {"messages": [{"role": "system", "content": system}, {"role": "user", "content": question}],
                               "tools": ADVISOR_TOOLS, "max_tokens": 300, "temperature": 0})
        calls = r["choices"][0]["message"].get("tool_calls") or []
        got = calls[0]["function"] if calls else None
        if got and got["name"] == tool and word in got["arguments"].lower():
            hits += 1
        else:
            misses.append(f"{question[:28]!r} → {got['name'] + got['arguments'] if got else 'no call'}")
    detail = f"right tool {hits}/{len(ADVISOR_QUESTIONS)} (VI+EN, app's advisor prompt)"
    return Case("advisor_tools", None, detail + (f"; misses: {'; '.join(misses)}" if misses else ""))


def case_streaming(run: Run) -> Case:
    body = json.dumps({"messages": [{"role": "user", "content": "Kể 5 món ăn Huế."}], "max_tokens": 150,
                       "stream": True}).encode()
    req = urllib.request.Request(f"{run.base}/v1/chat/completions", data=body, headers={"Content-Type": "application/json"})
    start, ttft, chunks, done = time.monotonic(), None, 0, False
    with urllib.request.urlopen(req, timeout=300) as resp:
        for raw in resp:
            line = raw.decode().strip()
            if line == "data: [DONE]":
                done = True
                break
            if line.startswith("data: "):
                event = json.loads(line[6:])
                delta = (event.get("choices") or [{}])[0].get("delta") or {}
                if delta.get("content"):
                    chunks += 1
                    ttft = ttft if ttft is not None else time.monotonic() - start
    return Case("streaming", done and chunks > 0, f"first token after {(ttft or 0) * 1000:.0f} ms, {chunks} chunks, [DONE]={done}")


def case_long_output(run: Run) -> Case:
    r = ok_chat(run.base, {"messages": [{"role": "user", "content": "Write a long, detailed story (at least 1500 words) "
                                                                       "about two old friends meeting again in Hanoi."}],
                           "max_tokens": 1500, "temperature": 0.7})
    t = r["timings"]
    run.gen_speeds.append(t["predicted_per_second"])
    return Case("long_output", t["predicted_n"] > 500,
                f"{t['predicted_n']} tokens at {t['predicted_per_second']:.0f} tok/s ({r['choices'][0]['finish_reason']})")


def case_thinking(run: Run) -> Case:
    r = ok_chat(run.base, {"messages": [{"role": "user", "content": "Lan thích cà phê và chạy bộ. Gợi ý một món quà, một câu."}],
                           "chat_template_kwargs": {"enable_thinking": True}, "max_tokens": 1500, "temperature": 0.6})
    m = r["choices"][0]["message"]
    answer = (m.get("content") or "").strip()
    return Case("thinking", bool(answer),
                f"{r['usage']['completion_tokens']} tokens ({len(m.get('reasoning_content') or '')} chars of thinking), "
                f"answer {answer[:60]!r}")


def _filler(run: Run, tokens: int) -> str:
    per = count_tokens(run.base, FILLER) or 60
    return FILLER * max(1, tokens // per)


def case_full_context(run: Run) -> Case:
    prompt = _filler(run, int(run.n_ctx * 0.85) - 200) + "\n\nTóm tắt các ghi chú trên trong 3 câu."
    r = ok_chat(run.base, {"messages": [{"role": "user", "content": prompt}], "max_tokens": 128, "temperature": 0})
    t = r["timings"]
    run.mem["after_full_context"] = memory(run.pid)["now"]
    return Case("full_context", bool(content(r).strip()),
                f"{t['prompt_n']} prompt tokens at {t['prompt_per_second']:.0f} tok/s "
                f"({t['prompt_ms'] / 1000:.1f} s), then {t['predicted_per_second']:.0f} tok/s")


def case_over_context(run: Run) -> Case:
    # Repeated filler tokenizes a little shorter than one copy times n, so overshoot clearly.
    prompt = _filler(run, int(run.n_ctx * 1.25))
    start = time.monotonic()
    status, r = chat(run.base, {"messages": [{"role": "user", "content": prompt}], "max_tokens": 10})
    err = r.get("error", {})
    return Case("over_context", status == 400 and err.get("type") == "exceed_context_size_error",
                f"HTTP {status} `{err.get('type')}` in {(time.monotonic() - start) * 1000:.0f} ms")


def case_concurrent(run: Run) -> Case:
    def one(i: int) -> tuple[int, float]:
        s = time.monotonic()
        status, _ = chat(run.base, {"messages": [{"role": "user", "content": f"Đếm từ 1 đến {10 + i}."}], "max_tokens": 80})
        return status, time.monotonic() - s

    start = time.monotonic()
    with cf.ThreadPoolExecutor(4) as pool:
        results = list(pool.map(one, range(4)))
    wall = time.monotonic() - start
    statuses = [s for s, _ in results]
    return Case("concurrent", all(s == 200 for s in statuses),
                f"4 at once, statuses {statuses}, {wall:.1f} s wall, slowest {max(d for _, d in results):.1f} s (queued: 1 slot)")


def case_soak(run: Run, n: int = 30) -> Case:
    before = memory(run.pid)["now"]
    fails = 0
    for i in range(n):
        status, _ = chat(run.base, {"messages": [{"role": "user", "content": f"Ghi chú số {i}: {NOTES[i % len(NOTES)][1]}"
                                                                              " Tóm tắt một câu."}], "max_tokens": 60})
        fails += status != 200
    after = memory(run.pid)["now"]
    return Case("soak", fails == 0 and after - before < 50,
                f"{n} requests, {fails} failed, footprint {before:.0f} → {after:.0f} MB ({after - before:+.0f})")


def case_empty_input(run: Run) -> Case:
    status, r = chat(run.base, {"messages": [{"role": "user", "content": ""}], "max_tokens": 20})
    return Case("empty_input", status in (200, 400), f"HTTP {status} (no crash)")


def test_png(size: int = 256) -> str:
    """A base64 PNG, stdlib only: a red disc on the left, a yellow square on the right, on blue."""
    import base64
    import struct
    import zlib

    rows = []
    for y in range(size):
        row = bytearray([0])  # filter: none
        for x in range(size):
            if (x - size * 0.3) ** 2 + (y - size * 0.5) ** 2 < (size * 0.18) ** 2:
                row += bytes((220, 30, 30))
            elif size * 0.58 < x < size * 0.88 and size * 0.35 < y < size * 0.65:
                row += bytes((240, 210, 20))
            else:
                row += bytes((40, 80, 200))
        rows.append(bytes(row))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(b"".join(rows))) + chunk(b"IEND", b""))
    return base64.b64encode(png).decode()


def case_image(run: Run) -> Case:
    """A synthetic picture: with the vision projector the model should name the red circle and yellow square."""
    t = time.monotonic()
    status, r = chat(run.base, {"messages": [{"role": "user", "content": [
        {"type": "text", "text": "Describe the shapes and their colors in this picture in one sentence."},
        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{test_png()}"}}]}],
        "max_tokens": 80, "temperature": 0})
    secs = time.monotonic() - t
    alive = request(run.base, "/health")[0] == 200
    if status != 200:  # no projector loaded: the server refuses images, which is fine as long as it survives
        return Case("image_input", None if alive else False,
                    f"HTTP {status} (no vision projector?): {str(r.get('error', {}).get('message', ''))[:70]}"
                    f" — server alive: {alive}")
    text = content(r).lower()
    seen = [w for w in ("red", "yellow", "circle", "square") if w in text]
    return Case("image_input", len(seen) >= 3,
                f"{secs:.1f} s, saw {'/'.join(seen) or 'nothing'}: {content(r).strip()[:90]!r}")


CASES = {
    "short_chat": case_short_chat,
    "note_json": case_note_json,
    "json_object": case_json_object,
    "tool_call": case_tool_call,
    "advisor_tools": case_advisor_tools,
    "streaming": case_streaming,
    "long_output": case_long_output,
    "thinking": case_thinking,
    "full_context": case_full_context,
    "over_context": case_over_context,
    "concurrent": case_concurrent,
    "soak": case_soak,
    "empty_input": case_empty_input,
    "image_input": case_image,
}


# ---------------------------------------------------------------- runner


def run_suite(run: Run, only: list[str]) -> None:
    gguf = model_file(run.pid)
    run.weights_mb = os.path.getsize(gguf) / 1024 / 1024 if gguf else float("nan")
    ok_chat(run.base, {"messages": [{"role": "user", "content": "Hi"}], "max_tokens": 8})  # warm-up (Metal kernels)
    run.mem["idle"] = memory(run.pid)["now"]
    for name in only:
        try:
            case = CASES[name](run)
        except Exception as e:  # noqa: BLE001 — a crashed case is a failed case
            case = Case(name, False, f"error: {e}")
        run.cases.append(case)
        print(f"  {'PASS' if case.ok else 'info' if case.ok is None else 'FAIL'}  {name}: {case.detail}", file=sys.stderr)
    run.mem["peak"] = memory(run.pid)["peak"]
    run.mem["total"] = run.mem["peak"] + (run.weights_mb if IS_MAC else 0)


def report(run: Run) -> None:
    print(f"### {run.label}\n")
    if run.cold_start is not None:
        print(f"Cold start to healthy: {run.cold_start:.1f} s. ", end="")
    total = run.mem["total"]
    print(f"Memory: idle footprint {run.mem['idle']:.0f} MB, peak {run.mem['peak']:.0f} MB"
          + (f" + {run.weights_mb:.0f} MB mapped weights" if IS_MAC else "")
          + f" = **{total:.0f} MB {'(under 1 GB)' if total < BUDGET_MB else '(OVER 1 GB)'}**.\n")
    print("| Case | Result | Detail |")
    print("|---|---|---|")
    for c in run.cases:
        mark = "info" if c.ok is None else ("pass" if c.ok else "**FAIL**")
        print(f"| {c.name} | {mark} | {c.detail.replace('|', '/')} |")
    print()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=int(os.environ.get("SHOGAI_LOCAL_LLM_PORT", 8095)),
                    help="port of a running server (ignored with --ctx)")
    ap.add_argument("--ctx", help="comma-separated context sizes; starts a fresh server for each")
    ap.add_argument("--server-args", default="", help="extra llama-server flags for servers started with --ctx")
    ap.add_argument("--only", help=f"comma-separated cases (default all): {','.join(CASES)}")
    args = ap.parse_args()
    only = args.only.split(",") if args.only else list(CASES)
    unknown = [c for c in only if c not in CASES]
    if unknown:
        sys.exit(f"Unknown case(s): {', '.join(unknown)}")

    print(f"## Local runtime test — {time.strftime('%Y-%m-%d %H:%M')}, {platform.machine()} "
          f"{platform.system()} {platform.release()}" + (f", server args `{args.server_args}`" if args.server_args else "") + "\n")
    runs: list[Run] = []
    if not args.ctx:
        base = f"http://127.0.0.1:{args.port}"
        pid = server_pid(args.port)
        if pid is None:
            sys.exit(f"No server on port {args.port}. Start one with ./scripts/local-llm.sh, or pass --ctx.")
        props = request(base, "/props")[1]
        n_ctx = props.get("default_generation_settings", {}).get("n_ctx") or props.get("n_ctx") or 8192
        run = Run(f"Running server, context {n_ctx}", base, pid, n_ctx)
        run_suite(run, only)
        report(run)
        runs.append(run)
    else:
        for ctx in [int(c) for c in args.ctx.split(",")]:
            port = free_port()
            env = {**os.environ, "SHOGAI_LOCAL_LLM_CTX": str(ctx), "SHOGAI_LOCAL_LLM_PORT": str(port)}
            log = tempfile.NamedTemporaryFile("w", prefix=f"llama-{ctx}-", suffix=".log", delete=False)
            cmd = [str(ROOT / "scripts" / "local-llm.sh"), "serve", *shlex.split(args.server_args)]
            print(f"Starting server: context {ctx}, port {port} (log {log.name})", file=sys.stderr)
            proc = subprocess.Popen(cmd, env=env, stdout=log, stderr=subprocess.STDOUT)
            try:
                base = f"http://127.0.0.1:{port}"
                cold = wait_healthy(base, proc)
                run = Run(f"Context {ctx}", base, proc.pid, ctx, cold_start=cold)
                run_suite(run, only)
                report(run)
                runs.append(run)
            finally:
                proc.terminate()
                proc.wait(timeout=30)

    if len(runs) > 1:
        print("### Summary\n")
        print("| Context | Cold start | Peak RAM (with weights) | Generation tok/s | Cases passed |")
        print("|---|---|---|---|---|")
        for r in runs:
            judged = [c for c in r.cases if c.ok is not None]
            gen = f"{statistics.median(r.gen_speeds):.0f}" if r.gen_speeds else "—"
            print(f"| {r.n_ctx} | {r.cold_start:.1f} s | {r.mem['total']:.0f} MB | {gen} | "
                  f"{sum(c.ok for c in judged)}/{len(judged)} |")
        print()

    failed = any(c.ok is False for r in runs for c in r.cases) or any(r.mem["total"] >= BUDGET_MB for r in runs)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
