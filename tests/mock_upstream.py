#!/usr/bin/env python3
"""Mock OpenRouter upstream for tests. Records every request to RECORD_FILE (jsonl)."""
import json, os, sys, time, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

RECORD = os.environ.get("RECORD_FILE", "/tmp/mock_records.jsonl")
lock = threading.Lock()

USAGE = {"prompt_tokens": 5000, "completion_tokens": 12, "total_tokens": 5012, "cost": 0.0021,
         "prompt_tokens_details": {"cached_tokens": 4800, "cache_write_tokens": 150}}


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def record(self, body):
        with lock, open(RECORD, "a") as f:
            f.write(json.dumps({"method": self.command, "path": self.path,
                                "headers": {k.lower(): v for k, v in self.headers.items()},
                                "body": body.decode("utf-8", "replace") if body else None}) + "\n")

    def send_json(self, status, obj, extra=None):
        data = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.record(b"")
        if self.path.startswith("/api/v1/models"):
            return self.send_json(200, {"data": [{"id": "anthropic/claude-sonnet-5"}], "q": self.path})
        self.send_json(404, {"error": {"code": 404, "message": "nope"}})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n)
        self.record(body)
        try:
            req = json.loads(body)
        except Exception:
            return self.send_json(400, {"error": {"code": 400, "message": "bad json"}})
        model = req.get("model", "")
        if "ratelimit" in model:
            return self.send_json(429, {"error": {"code": 429, "message": "Rate limited (mock)"}},
                                  {"Retry-After": "7", "X-Mock": "yes"})
        if "badrequest" in model:
            return self.send_json(400, {"error": {"code": 400, "message": "Provider returned error (mock)"}})
        delay = float(req.get("mock_delay", 0.4))
        if not req.get("stream"):
            time.sleep(delay)
            return self.send_json(200, {"id": "gen-1", "object": "chat.completion", "model": model,
                                        "provider": "Anthropic",
                                        "choices": [{"index": 0, "message": {"role": "assistant", "content": "hi"},
                                                     "finish_reason": "stop"}], "usage": USAGE})
        # SSE stream with tool_calls deltas, comment keep-alive and final usage chunk
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()

        def ev(raw):
            data = raw.encode()
            self.wfile.write(b"%x\r\n" % len(data) + data + b"\r\n")
            self.wfile.flush()

        base = {"id": "gen-2", "object": "chat.completion.chunk", "model": model, "provider": "Anthropic"}

        def chunk(delta, finish=None, usage=None):
            o = dict(base)
            o["choices"] = [{"index": 0, "delta": delta, "finish_reason": finish}]
            if usage:
                o["usage"] = usage
            return "data: " + json.dumps(o) + "\n\n"

        ev(": OPENROUTER PROCESSING\n\n")
        ev(chunk({"role": "assistant", "content": ""}))
        steps = [
            {"tool_calls": [{"index": 0, "id": "call_1", "type": "function",
                             "function": {"name": "read_file", "arguments": ""}}]},
            {"tool_calls": [{"index": 0, "function": {"arguments": "{\"path\": "}}]},
            {"tool_calls": [{"index": 0, "function": {"arguments": "\"/tmp/a.txt\"}"}}]},
        ]
        for st in steps:
            time.sleep(delay)
            ev(chunk(st))
        time.sleep(delay)
        ev(chunk({}, finish="tool_calls"))
        # final usage chunk: OpenRouter sends usage in last SSE message (choices empty)
        o = dict(base); o["choices"] = []; o["usage"] = USAGE
        # split one event across two TCP writes to test line reassembly in the sniffer
        s = "data: " + json.dumps(o) + "\n\n"
        ev(s[:25]); ev(s[25:])
        ev("data: [DONE]\n\n")
        self.wfile.write(b"0\r\n\r\n")
        self.wfile.flush()


if __name__ == "__main__":
    port = int(sys.argv[1])
    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    srv.daemon_threads = True
    print("mock on", port, flush=True)
    srv.serve_forever()
