#!/usr/bin/env python3
"""End-to-end tests for openrouter_cache_proxy.py against a local mock upstream.
Run:  python3 tests/run_tests.py            (add --online to also hit https://openrouter.ai)
"""
import http.client, json, os, socket, subprocess, sys, threading, time, concurrent.futures

HERE = os.path.dirname(os.path.abspath(__file__))
PROXY = os.path.join(HERE, "..", "openrouter_cache_proxy.py")
REC = "/tmp/ocp_mock_records.jsonl"
CPLOG = "/tmp/ocp_connect_proxy.log"
ONLINE = "--online" in sys.argv
results = []
procs = []


def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


def wait_port(p, t=10):
    end = time.time() + t
    while time.time() < end:
        try:
            socket.create_connection(("127.0.0.1", p), 0.3).close(); return
        except OSError:
            time.sleep(0.05)
    raise RuntimeError("port %d not up" % p)


def start(cmd, env=None, logfile=None):
    e = dict(os.environ); e.update(env or {})
    out = open(logfile, "w") if logfile else subprocess.DEVNULL
    p = subprocess.Popen(cmd, env=e, stdout=out, stderr=subprocess.STDOUT)
    procs.append(p); return p


def start_proxy(env, name):
    port = free_port()
    env = dict(env); env["PORT"] = str(port)
    log = "/tmp/ocp_%s.log" % name
    start([sys.executable, PROXY, "--config", env.pop("_CONFIG", os.devnull)], env, log)
    wait_port(port)
    return port, log


def check(name, cond, detail=""):
    results.append((name, bool(cond)))
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  -- " + str(detail)), flush=True)


def records():
    with open(REC) as f:
        return [json.loads(l) for l in f if l.strip()]


def last_record():
    return records()[-1]


def req(port, method, path, body=None, headers=None, timeout=60):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    h = {"Content-Type": "application/json"}
    h.update(headers or {})
    data = json.dumps(body).encode() if isinstance(body, (dict, list)) else body
    c.request(method, path, body=data, headers=h)
    r = c.getresponse()
    return r, c


def chat(port, body, path="/v1/chat/completions", headers=None):
    hh = {"Authorization": "Bearer sk-or-test-KEY123"}
    hh.update(headers or {})
    r, c = req(port, "POST", path, body, hh)
    data = r.read(); c.close()
    return r, data


SYS = {"role": "system", "content": "You are WorkBuddy. " + "rules " * 50}
U1 = {"role": "user", "content": "Please read /tmp/a.txt"}


def main():
    if os.path.exists(REC): os.remove(REC)
    if os.path.exists(CPLOG): os.remove(CPLOG)
    mport = free_port()
    start([sys.executable, os.path.join(HERE, "mock_upstream.py"), str(mport)], {"RECORD_FILE": REC})
    wait_port(mport)
    cport = free_port()
    start([sys.executable, os.path.join(HERE, "connect_proxy.py"), str(cport), CPLOG])
    wait_port(cport)
    up = "http://127.0.0.1:%d/api/v1" % mport
    # system proxy env present but upstream is loopback -> must still go direct
    base_env = {"UPSTREAM_BASE": up, "HTTPS_PROXY": "http://127.0.0.1:%d" % cport,
                "HTTP_PROXY": "http://127.0.0.1:%d" % cport, "UPSTREAM_PROXY": ""}
    port, plog = start_proxy(base_env, "main")

    # 1 non-streaming anthropic: inject cache_control + session_id, auth passthrough
    body = {"model": "anthropic/claude-sonnet-5", "messages": [SYS, U1], "tools": [{"type": "function",
            "function": {"name": "read_file", "parameters": {"type": "object"}}}], "mock_delay": 0}
    r, data = chat(port, body)
    rec = last_record(); sent = json.loads(rec["body"])
    check("anthropic: top-level cache_control injected", sent.get("cache_control") == {"type": "ephemeral"}, sent.get("cache_control"))
    check("anthropic: session_id injected", str(sent.get("session_id", "")).startswith("ocp-"), sent.get("session_id"))
    check("anthropic: messages/tools unchanged", sent["messages"] == body["messages"] and sent["tools"] == body["tools"])
    check("auth header passed through", rec["headers"].get("authorization") == "Bearer sk-or-test-KEY123", rec["headers"].get("authorization"))
    check("upstream path is /api/v1/chat/completions", rec["path"] == "/api/v1/chat/completions", rec["path"])
    check("non-stream JSON response passthrough", r.status == 200 and json.loads(data)["usage"]["prompt_tokens_details"]["cached_tokens"] == 4800)
    check("X-Cache-Proxy response header", "injected" in (r.getheader("X-Cache-Proxy") or ""), r.getheader("X-Cache-Proxy"))
    sid1 = sent["session_id"]

    # 2 same conversation, later turn (more messages) -> same session_id
    body2 = dict(body); body2["messages"] = [SYS, U1, {"role": "assistant", "content": None, "tool_calls": [
        {"id": "call_1", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "call_1", "content": "file data"}, {"role": "user", "content": "thanks"}]
    chat(port, body2)
    sid2 = json.loads(last_record()["body"]).get("session_id")
    check("session_id stable across turns of same conversation", sid1 == sid2, (sid1, sid2))
    # different conversation -> different id
    body3 = dict(body); body3["messages"] = [SYS, {"role": "user", "content": "another task"}]
    chat(port, body3)
    sid3 = json.loads(last_record()["body"]).get("session_id")
    check("different conversation -> different session_id", sid3 and sid3 != sid1, sid3)

    # 3 non-anthropic model: nothing injected
    chat(port, {"model": "openai/gpt-5.5", "messages": [SYS, U1], "mock_delay": 0})
    sent = json.loads(last_record()["body"])
    check("non-anthropic: no cache_control", "cache_control" not in sent, sent.keys())
    check("non-anthropic: no session_id (SESSION_ID_MODE=auto)", "session_id" not in sent)

    # 4 client already set cache_control on a block: untouched, no top-level added
    blk = {"model": "anthropic/claude-sonnet-5", "mock_delay": 0, "messages": [
        {"role": "system", "content": [{"type": "text", "text": "big", "cache_control": {"type": "ephemeral", "ttl": "1h"}}]}, U1]}
    chat(port, blk)
    sent = json.loads(last_record()["body"])
    check("existing block cache_control untouched", sent["messages"] == blk["messages"] and "cache_control" not in sent)
    # client top-level cache_control kept as is
    tl = {"model": "anthropic/claude-sonnet-5", "mock_delay": 0, "messages": [SYS, U1], "cache_control": {"type": "ephemeral", "ttl": "1h"}}
    chat(port, tl)
    sent = json.loads(last_record()["body"])
    check("existing top-level cache_control untouched", sent["cache_control"] == {"type": "ephemeral", "ttl": "1h"})

    # 5 client-provided session ids respected
    chat(port, dict(body, session_id="my-sess"))
    check("client body session_id kept", json.loads(last_record()["body"])["session_id"] == "my-sess")
    chat(port, body, headers={"x-session-id": "hdr-sess"})
    rec = last_record()
    check("client x-session-id header kept, no body session_id", rec["headers"].get("x-session-id") == "hdr-sess" and "session_id" not in json.loads(rec["body"]))

    # 6 path variants
    for pth in ("/chat/completions", "/api/v1/chat/completions", "/v1/chat/completions/"):
        r, _ = chat(port, dict(body, mock_delay=0), path=pth)
        check("path variant %s -> 200 & upstream chat path" % pth, r.status == 200 and last_record()["path"] == "/api/v1/chat/completions")

    # 7 GET models passthrough with query
    r, c = req(port, "GET", "/v1/models?supported_parameters=tools")
    d = json.loads(r.read()); c.close()
    check("GET /v1/models passthrough (+query)", r.status == 200 and last_record()["path"] == "/api/v1/models?supported_parameters=tools")
    r, c = req(port, "GET", "/api/v1/models"); r.read(); c.close()
    check("GET /api/v1/models passthrough", r.status == 200)

    # 8 error passthrough
    r, data = chat(port, dict(body, model="anthropic/ratelimit"))
    check("429 status + body + headers passthrough", r.status == 429 and json.loads(data)["error"]["code"] == 429
          and r.getheader("Retry-After") == "7" and r.getheader("X-Mock") == "yes", (r.status, data))
    r, data = chat(port, dict(body, model="anthropic/badrequest", stream=True))
    check("400 on stream request passthrough", r.status == 400 and b"Provider returned error" in data)

    # 9 streaming: incremental arrival, byte-exact passthrough of SSE incl. tool_calls
    sbody = dict(body, stream=True, mock_delay=0.5)
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    t0 = time.time()
    c.request("POST", "/v1/chat/completions", json.dumps(sbody), {"Content-Type": "application/json", "Authorization": "Bearer sk-or-test-KEY123"})
    r = c.getresponse()
    arrivals, buf = [], b""
    while True:
        piece = r.read1(65536)
        if not piece: break
        arrivals.append((time.time() - t0, piece)); buf += piece
    c.close()
    tool_events = [a for a, p in arrivals if b"tool_calls" in p]
    total = arrivals[-1][0]
    check("stream: content-type text/event-stream", "text/event-stream" in (r.getheader("Content-Type") or ""))
    check("stream: first bytes arrive before stream ends (not buffered)", arrivals[0][0] < 0.3 and total > 2.0, (arrivals[0][0], total))
    check("stream: tool_call deltas arrive spread out (~0.5s apart)", len(tool_events) >= 3 and tool_events[2] - tool_events[0] > 0.8, tool_events)
    args = ""
    for line in buf.decode().split("\n"):
        if line.startswith("data: {"):
            o = json.loads(line[6:])
            for ch in o.get("choices", []):
                for tc in ch.get("delta", {}).get("tool_calls", []) or []:
                    args += tc.get("function", {}).get("arguments", "")
    check("stream: tool_call arguments reassemble", json.loads(args) == {"path": "/tmp/a.txt"}, args)
    check("stream: [DONE] + usage chunk delivered", b"data: [DONE]" in buf and b'"cache_write_tokens": 150' in buf)

    # 10 log lines
    time.sleep(0.3)
    logtxt = open(plog).read()
    last_stream = [l for l in logtxt.splitlines() if "stream=y" in l and "status=200" in l]
    check("log: streaming line has prompt/cached/cache_write", last_stream and "prompt=5000 cached=4800 cache_write=150" in last_stream[-1], last_stream[-1:] )
    check("log: non-stream line has usage", "stream=n prompt=5000 cached=4800 cache_write=150" in logtxt)
    check("log: never contains API key or message text", "KEY123" not in logtxt and "read /tmp/a.txt" not in logtxt and "WorkBuddy" not in logtxt)
    check("loopback upstream bypasses system proxy (via=direct, CONNECT proxy unused)", "via=direct" in logtxt and not os.path.exists(CPLOG))
    print("   sample log line:", last_stream[-1] if last_stream else None)

    # 11 concurrency: 8 parallel streams of ~2s each
    def one(i):
        rr, dd = chat(port, dict(body, stream=True, mock_delay=0.5, messages=[SYS, {"role": "user", "content": "c%d" % i}]))
        return rr.status == 200 and b"[DONE]" in dd
    t0 = time.time()
    with concurrent.futures.ThreadPoolExecutor(8) as ex:
        oks = list(ex.map(one, range(8)))
    el = time.time() - t0
    check("concurrency: 8 parallel 2s streams finish together (%.1fs)" % el, all(oks) and el < 4.5, (oks, el))

    # 12 chunked request body from client
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    payload = json.dumps(dict(body, mock_delay=0)).encode()
    c.putrequest("POST", "/v1/chat/completions"); c.putheader("Content-Type", "application/json")
    c.putheader("Transfer-Encoding", "chunked"); c.putheader("Authorization", "Bearer x"); c.endheaders()
    for i in range(0, len(payload), 100):
        part = payload[i:i + 100]; c.send(b"%x\r\n" % len(part) + part + b"\r\n")
    c.send(b"0\r\n\r\n"); r = c.getresponse(); r.read(); c.close()
    check("chunked request body accepted", r.status == 200 and json.loads(last_record()["body"]).get("cache_control"))

    # 13 HTTP/1.0 client streaming (no chunked framing back)
    s = socket.create_connection(("127.0.0.1", port), 30)
    pb = json.dumps(dict(body, stream=True, mock_delay=0)).encode()
    s.sendall(b"POST /v1/chat/completions HTTP/1.0\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n" % len(pb) + pb)
    raw = b""
    while True:
        d = s.recv(65536)
        if not d: break
        raw += d
    s.close()
    check("HTTP/1.0 client stream works (raw SSE, close-delimited)", b"data: [DONE]" in raw and b"Transfer-Encoding: chunked" not in raw)

    # 14 env-key fallback & TTL & browser-origin guard (second instance)
    port2, plog2 = start_proxy(dict(base_env, OPENROUTER_API_KEY="sk-or-ENVKEY", CACHE_TTL="1h"), "envkey")
    r, c = req(port2, "POST", "/v1/chat/completions", dict(body, mock_delay=0)); r.read(); c.close()
    rec = last_record(); sent = json.loads(rec["body"])
    check("OPENROUTER_API_KEY used when client sends no Authorization", rec["headers"].get("authorization") == "Bearer sk-or-ENVKEY")
    check("CACHE_TTL=1h -> cache_control.ttl=1h", sent.get("cache_control") == {"type": "ephemeral", "ttl": "1h"}, sent.get("cache_control"))
    chat(port2, dict(body, mock_delay=0))
    check("client Authorization wins over env key", last_record()["headers"].get("authorization") == "Bearer sk-or-test-KEY123")
    n_before = len(records())
    r, c = req(port2, "POST", "/v1/chat/completions", dict(body, mock_delay=0), {"Origin": "https://evil.example"}); r.read(); c.close()
    check("browser Origin request cannot use env key (403, not forwarded)", r.status == 403 and len(records()) == n_before)
    check("log2: env key never logged", "ENVKEY" not in open(plog2).read())

    # 15 FORCE_CACHE_CONTROL / SESSION_ID_MODE=off
    port3, _ = start_proxy(dict(base_env, FORCE_CACHE_CONTROL="1", SESSION_ID_MODE="off"), "force")
    chat(port3, {"model": "google/gemini-3-pro", "messages": [SYS, U1], "mock_delay": 0})
    sent = json.loads(last_record()["body"])
    check("FORCE_CACHE_CONTROL=1 injects for any model; SESSION_ID_MODE=off", sent.get("cache_control") == {"type": "ephemeral"} and "session_id" not in sent)

    # 15b config.env file is read (env vars still win)
    cfgp = "/tmp/ocp_test_config.env"
    with open(cfgp, "w", encoding="utf-8-sig") as f:
        f.write("# comment\nCACHE_TTL=\"1h\"\nexport SESSION_ID_MODE=off\nUPSTREAM_BASE=http://127.0.0.1:1/x\n")
    port9, plog9 = start_proxy(dict(base_env, _CONFIG=cfgp), "cfgfile")
    chat(port9, dict(body, mock_delay=0))
    sent = json.loads(last_record()["body"])
    check("config.env read (TTL=1h, SESSION_ID_MODE=off) and env UPSTREAM_BASE wins", sent.get("cache_control") == {"type": "ephemeral", "ttl": "1h"} and "session_id" not in sent, sent)

    # 16 upstream unreachable -> 502 JSON
    port4, _ = start_proxy({"UPSTREAM_BASE": "http://127.0.0.1:%d/api/v1" % free_port()}, "dead")
    r, data = chat(port4, dict(body, mock_delay=0))
    check("unreachable upstream -> 502 with JSON error", r.status == 502 and b"cannot reach upstream" in data)
    # unsupported proxy scheme -> clear 500
    port5, _ = start_proxy({"UPSTREAM_BASE": "https://openrouter.ai/api/v1", "UPSTREAM_PROXY": "socks5://127.0.0.1:7891"}, "socks")
    r, data = chat(port5, dict(body, mock_delay=0))
    check("socks5 UPSTREAM_PROXY -> clear 500 config error", r.status == 500 and b"only http:// proxies" in data)

    # 17 online checks via the CONNECT proxy (real openrouter.ai)
    if ONLINE:
        port6, plog6 = start_proxy({"UPSTREAM_PROXY": "http://127.0.0.1:%d" % cport}, "online_explicit")
        r, c = req(port6, "GET", "/v1/models"); d = r.read(); c.close()
        ok = r.status == 200 and len(json.loads(d).get("data", [])) > 50
        anth = [m["id"] for m in json.loads(d).get("data", []) if m["id"].startswith("anthropic/")] if ok else []
        check("ONLINE: GET /v1/models via UPSTREAM_PROXY CONNECT tunnel -> 200 (%d anthropic models)" % len(anth), ok)
        cp = open(CPLOG).read() if os.path.exists(CPLOG) else ""
        check("ONLINE: CONNECT proxy saw 'CONNECT openrouter.ai:443'", "CONNECT openrouter.ai:443" in cp, cp)
        r, data = chat(port6, {"model": "anthropic/claude-sonnet-5", "messages": [U1]}, headers={"Authorization": "Bearer sk-or-v1-invalid"})
        check("ONLINE: real 401 error passthrough with invalid key (status %s)" % r.status, r.status in (401, 403) and b"error" in data, data[:200])
        print("   real error body:", data[:200])
        os.remove(CPLOG)
        port7, plog7 = start_proxy({"HTTPS_PROXY": "http://127.0.0.1:%d" % cport, "UPSTREAM_PROXY": ""}, "online_system")
        r, c = req(port7, "GET", "/v1/models"); r.read(); c.close()
        cp = open(CPLOG).read() if os.path.exists(CPLOG) else ""
        check("ONLINE: system proxy (HTTPS_PROXY env) honored when UPSTREAM_PROXY unset", r.status == 200 and "CONNECT openrouter.ai:443" in cp)
        port8, plog8 = start_proxy({"UPSTREAM_PROXY": "none", "HTTPS_PROXY": "http://127.0.0.1:1"}, "online_direct")
        r, c = req(port8, "GET", "/v1/models"); r.read(); c.close()
        check("ONLINE: UPSTREAM_PROXY=none goes direct (ignores broken HTTPS_PROXY)", r.status == 200)
        r, c = req(port8, "GET", "/v1/models"); d = r.read(); c.close()
        ids = [m["id"] for m in json.loads(d)["data"]]
        print("   anthropic models on OpenRouter now:", [i for i in ids if i.startswith("anthropic/")][:15])
        print("   online log:", open(plog6).read().strip().splitlines()[-2:])


try:
    main()
finally:
    for p in procs:
        p.terminate()
    passed = sum(1 for _, ok in results if ok)
    print("\n%d/%d checks passed" % (passed, len(results)))
    sys.exit(0 if passed == len(results) else 1)
