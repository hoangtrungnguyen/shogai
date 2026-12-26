#!/usr/bin/env python3
"""A stand-in for huggingface.co: to check the local model's download without fetching it (TSK-009.5), and to share the
model with other computers (scripts/share-model.sh).

Serves files already on disk at Hugging Face's paths, with Range requests (curl's resume), optionally slowly and with
one connection cut part-way, so a check can watch progress, an interrupted download and its resume. Point
./scripts/local-llm.sh (or the app) at it with SHOGAI_LOCAL_LLM_MIRROR=http://127.0.0.1:PORT; the files are still
checked against the pinned SHA256, so only the real files pass.

    python3 scripts/model-mirror.py [--host ADDRESS] [--port N] [--rate MB_PER_S] [--cut-after BYTES] NAME=PATH ...

NAME is the file's name in the Hugging Face repo (any repo and revision are accepted). Prints "port N" once it
listens (on 127.0.0.1 unless --host says otherwise), then one line per request: "GET NAME from BYTE" (and "cut NAME at
BYTE"). It hands out the files named and nothing else.
"""

from __future__ import annotations

import argparse
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

CHUNK = 1 << 20


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--host", default="127.0.0.1", help="the address to listen on (0.0.0.0: every network)")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--rate", type=float, default=0, help="MB per second per download (0: as fast as it goes)")
    parser.add_argument("--cut-after", type=int, default=0, help="cut the first download of the first file there")
    parser.add_argument("files", nargs="+", metavar="NAME=PATH")
    args = parser.parse_args()
    files = {name: Path(path) for name, _, path in (f.partition("=") for f in args.files)}
    cut = {"left": args.cut_after}
    lock = threading.Lock()

    def say(line: str) -> None:
        with lock:
            print(line, flush=True)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = 60  # seconds without a byte: the other side is gone

        def log_message(self, *_args) -> None:  # one line of our own per request instead
            pass

        def do_GET(self) -> None:  # noqa: N802 (http.server's name)
            name = self.path.rsplit("/", 1)[-1]
            path = files.get(name)
            if "/resolve/" not in self.path or path is None or not path.is_file():
                self.send_error(404)
                return
            size = path.stat().st_size
            start = 0
            header = self.headers.get("Range", "")
            if header.startswith("bytes=") and header.endswith("-"):
                start = int(header[6:-1] or 0)
            if start >= size:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            say(f"GET {name} from {start}")
            self.send_response(206 if start else 200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(size - start))
            self.send_header("Accept-Ranges", "bytes")
            if start:
                self.send_header("Content-Range", f"bytes {start}-{size - 1}/{size}")
            self.end_headers()
            with lock:
                stop_at = min(size, start + cut["left"]) if cut["left"] else size
                cut["left"] = 0
            sent = start
            with open(path, "rb") as f:
                f.seek(start)
                while sent < stop_at:
                    data = f.read(min(CHUNK, stop_at - sent))
                    if not data:
                        break
                    try:
                        self.wfile.write(data)
                    except (BrokenPipeError, ConnectionResetError, TimeoutError):
                        self.close_connection = True
                        return
                    sent += len(data)
                    if args.rate:
                        time.sleep(len(data) / (args.rate * 1e6))
            if sent < size:
                say(f"cut {name} at {sent}")
                self.close_connection = True
                self.connection.shutdown(2)

    try:
        server = ThreadingHTTPServer((args.host, args.port), Handler)
    except OSError as exc:
        sys.exit(f"Can't listen on {args.host}:{args.port}: {exc.strerror}.")
    say(f"port {server.server_address[1]}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    sys.exit(main())
