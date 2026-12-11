#!/usr/bin/env python3
"""Minimal development receiver for /api/ingest.

Accepts uploads from the hook or collector and appends a one-line summary to
stdout and the full payload to a JSONL file. For local testing only.

  python3 tools/dev_receiver.py --port 8765 --out /tmp/ingest.jsonl
"""

from __future__ import annotations

import argparse
import gzip
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def make_handler(out_path: str, token: str | None):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            if self.path != "/api/ingest":
                self.send_error(404)
                return
            if token and self.headers.get("Authorization") != f"Bearer {token}":
                self.send_error(401)
                return
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            if self.headers.get("Content-Encoding") == "gzip":
                body = gzip.decompress(body)
            payload = json.loads(body)
            with open(out_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(payload, ensure_ascii=False) + "\n")
            types = {}
            for line in payload.get("lines", []):
                t = line.get("type", "?")
                types[t] = types.get(t, 0) + 1
            print(
                f"ingest agent={payload.get('agent')} session={payload.get('session_id')} "
                f"event={payload.get('event')} offset={payload.get('offset')} "
                f"lines={len(payload.get('lines', []))} bytes={len(body)} types={types}",
                flush=True,
            )
            self.send_response(202)
            self.end_headers()

        def log_message(self, *args):  # silence default access log
            pass

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--out", default="ingest.jsonl")
    ap.add_argument("--token")
    args = ap.parse_args()
    ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(args.out, args.token)).serve_forever()


if __name__ == "__main__":
    main()
