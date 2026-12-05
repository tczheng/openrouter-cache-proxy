#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
OpenRouter Cache Proxy
======================

A tiny local HTTP proxy (Python 3.8+, standard library only) that sits between an
OpenAI-compatible client (e.g. Tencent WorkBuddy, Open WebUI) and OpenRouter, and
adds what Anthropic prompt caching on OpenRouter needs:

  * top-level  "cache_control": {"type": "ephemeral"}  (Anthropic "automatic caching";
    the breakpoint auto-advances as the conversation grows), only for anthropic/ models
    and only if the client did not already put cache_control anywhere in the body;
  * a stable "session_id" per conversation (sticky provider routing on OpenRouter),
    unless the client already sent session_id / x-session-id / prompt_cache_key.

Everything else is passed through unchanged (status codes, error bodies, SSE streams
chunk-by-chunk).  Upstream traffic can go through an HTTP proxy such as Clash.

Docs: https://openrouter.ai/docs/guides/best-practices/prompt-caching

Configuration: environment variables, or KEY=VALUE lines in config.env next to this
script (real environment variables win; CLI flags override both where available):
  LISTEN_HOST          default 127.0.0.1   (--host)   use 0.0.0.0 only if needed (e.g. Docker)
  PORT                 default 8787        (--port)
  UPSTREAM_BASE        default https://openrouter.ai/api/v1   (alias: UPSTREAM_URL; a value
                       ending in /chat/completions is accepted and trimmed)
  UPSTREAM_PROXY       e.g. http://127.0.0.1:7890  (Clash mixed port).  "none"/"direct" = never
                       use a proxy.  Unset = use system proxy settings (env HTTPS_PROXY,
                       Windows registry, macOS System Settings).  (--upstream-proxy)
  USE_SYSTEM_PROXY     default 1; set 0 to ignore system proxy settings when UPSTREAM_PROXY unset
  OPENROUTER_API_KEY   used only when the client sends no Authorization header
  FORCE_ENV_KEY        1 = always replace the client's Authorization with OPENROUTER_API_KEY
  CACHE_TTL            unset (=5 min) or "1h"
  CACHE_MODEL_PREFIXES default "anthropic/,~anthropic/"
  FORCE_CACHE_CONTROL  1 = inject cache_control for every model
  DISABLE_CACHE_CONTROL 1 = never inject cache_control
  SESSION_ID_MODE      "auto" (default: only when cache_control is injected), "all", "off"
  UPSTREAM_TIMEOUT     seconds, default 600 (read timeout; connect timeout is 30)
  LOG_FILE             also append log lines to this file
  ALLOW_BROWSER_ORIGIN 1 = allow requests carrying an Origin header to use OPENROUTER_API_KEY
"""

from __future__ import print_function

import argparse
import hashlib
import http.client
import http.server
import ipaddress
import json
import os
import socket
import socketserver
import ssl
import sys
import threading
import time
import base64
import urllib.request
from urllib.parse import urlsplit, unquote

VERSION = "1.0.0"

DEFAULT_UPSTREAM = "https://openrouter.ai/api/v1"

HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailer", "trailers", "transfer-encoding", "upgrade", "proxy-connection",
}
# request headers we never forward upstream
DROP_REQ_HEADERS = HOP_BY_HOP | {"host", "content-length", "accept-encoding", "expect"}
# response headers we never forward back (we recompute framing)
DROP_RESP_HEADERS = HOP_BY_HOP | {"content-length", "date", "server"}


def load_config_file(path):
    """Load KEY=VALUE lines into os.environ (real environment variables win). Returns list of keys."""
    loaded = []
    if not path or not os.path.isfile(path):
        return loaded
    with open(path, "r", encoding="utf-8-sig") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            if line.lower().startswith("export "):
                line = line[7:].strip()
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                v = v[1:-1]
            if k and k not in os.environ:
                os.environ[k] = v
                loaded.append(k)
    return loaded


def env_bool(name, default=False):
    v = os.environ.get(name)
    if v is None or v.strip() == "":
        return default
    return v.strip().lower() in ("1", "true", "yes", "on", "y")


# --------------------------------------------------------------------------- config
class Config(object):
    def __init__(self, args):
        self.host = args.host or os.environ.get("LISTEN_HOST") or "127.0.0.1"
        self.port = int(args.port or os.environ.get("PORT") or 8787)
        up = (args.upstream or os.environ.get("UPSTREAM_BASE")
              or os.environ.get("UPSTREAM_URL") or DEFAULT_UPSTREAM).strip()
        up = up.rstrip("/")
        if up.endswith("/chat/completions"):
            up = up[: -len("/chat/completions")]
        self.upstream_base = up
        self.upstream_proxy = (args.upstream_proxy if args.upstream_proxy is not None
                               else os.environ.get("UPSTREAM_PROXY", "")).strip()
        self.use_system_proxy = env_bool("USE_SYSTEM_PROXY", True)
        self.env_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
        self.force_env_key = env_bool("FORCE_ENV_KEY", False)
        self.cache_ttl = os.environ.get("CACHE_TTL", "").strip()
        prefixes = os.environ.get("CACHE_MODEL_PREFIXES", "anthropic/,~anthropic/")
        self.cache_prefixes = tuple(p.strip().lower() for p in prefixes.split(",") if p.strip())
        self.force_cache = env_bool("FORCE_CACHE_CONTROL", False)
        self.disable_cache = env_bool("DISABLE_CACHE_CONTROL", False)
        self.session_mode = (os.environ.get("SESSION_ID_MODE", "auto").strip().lower() or "auto")
        self.timeout = float(os.environ.get("UPSTREAM_TIMEOUT", "600"))
        self.connect_timeout = 30.0
        self.log_file = os.environ.get("LOG_FILE", "").strip()
        self.allow_browser = env_bool("ALLOW_BROWSER_ORIGIN", False)


CFG = None
_log_lock = threading.Lock()


def log(msg):
    line = "%s %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
    with _log_lock:
        out = sys.stdout
        if out is not None:
            try:
                out.write(line + "\n")
                out.flush()
            except Exception:
                pass
        if CFG is not None and CFG.log_file:
            try:
                with open(CFG.log_file, "a", encoding="utf-8") as f:
                    f.write(line + "\n")
            except Exception:
                pass


# --------------------------------------------------------------------------- TLS
def make_ssl_context():
    ctx = ssl.create_default_context()
    # python.org builds on macOS ship without system CA certs ("Install Certificates.command").
    # If certifi happens to be installed, use it as an extra trust store.
    try:
        import certifi  # noqa
        ctx.load_verify_locations(certifi.where())
    except Exception:
        pass
    return ctx


SSL_CTX = None


# --------------------------------------------------------------------------- proxy resolution
def is_loopback_host(host):
    if not host:
        return False
    h = host.strip("[]").lower()
    if h == "localhost" or h.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


def resolve_upstream_proxy(scheme, host):
    """Return a proxy URL string or None (direct)."""
    if is_loopback_host(host):
        return None  # never send loopback traffic through Clash
    p = CFG.upstream_proxy
    if p:
        if p.lower() in ("none", "direct", "off", "0", "false", "no"):
            return None
        return p
    if not CFG.use_system_proxy:
        return None
    try:
        proxies = urllib.request.getproxies()
    except Exception:
        proxies = {}
    if not proxies:
        return None
    try:
        if urllib.request.proxy_bypass(host):
            return None
    except Exception:
        pass
    candidates = [proxies.get(k) for k in (scheme, "https", "http", "all") if proxies.get(k)]
    for c in candidates:  # prefer an http:// proxy (SOCKS is not supported by the stdlib)
        if "://" not in c or c.lower().startswith("http://"):
            return c
    return candidates[0] if candidates else None


class ProxyConfigError(Exception):
    pass


def parse_proxy_url(p):
    if "://" not in p:
        p = "http://" + p
    u = urlsplit(p)
    if u.scheme.lower() not in ("http",):
        raise ProxyConfigError(
            "unsupported upstream proxy scheme %r (only http:// proxies are supported; "
            "Clash's mixed/http port works, e.g. UPSTREAM_PROXY=http://127.0.0.1:7890)" % u.scheme)
    if not u.hostname:
        raise ProxyConfigError("bad upstream proxy URL")
    auth = None
    if u.username is not None:
        cred = "%s:%s" % (unquote(u.username), unquote(u.password or ""))
        auth = "Basic " + base64.b64encode(cred.encode("utf-8")).decode("ascii")
    return u.hostname, (u.port or 80), auth


def plan_route():
    """Return (via_string, proxy_tuple_or_None). Raises ProxyConfigError."""
    base = urlsplit(CFG.upstream_base)
    proxy = resolve_upstream_proxy(base.scheme.lower(), base.hostname)
    if not proxy:
        return "direct", None
    phost, pport, pauth = parse_proxy_url(proxy)
    return "%s:%s" % (phost, pport), (phost, pport, pauth)


def open_upstream(method, path_and_query, body, headers, route):
    """Send the request upstream, return (conn, response)."""
    base = urlsplit(CFG.upstream_base)
    scheme = base.scheme.lower()
    host = base.hostname
    port = base.port or (443 if scheme == "https" else 80)
    full_path = base.path.rstrip("/") + path_and_query
    hdrs = dict(headers)
    if route:
        phost, pport, pauth = route
        if scheme == "https":
            conn = http.client.HTTPSConnection(phost, pport, timeout=CFG.connect_timeout, context=SSL_CTX)
            tunnel_headers = {"Proxy-Authorization": pauth} if pauth else None
            conn.set_tunnel(host, port, headers=tunnel_headers)  # HTTPS via CONNECT tunnel
            target = full_path
        else:
            conn = http.client.HTTPConnection(phost, pport, timeout=CFG.connect_timeout)
            target = "%s://%s:%d%s" % (scheme, host, port, full_path)  # absolute-form
            if pauth:
                hdrs["Proxy-Authorization"] = pauth
    else:
        if scheme == "https":
            conn = http.client.HTTPSConnection(host, port, timeout=CFG.connect_timeout, context=SSL_CTX)
        else:
            conn = http.client.HTTPConnection(host, port, timeout=CFG.connect_timeout)
        target = full_path
    conn.connect()
    try:
        conn.sock.settimeout(CFG.timeout)
    except Exception:
        pass
    conn.request(method, target, body=body, headers=hdrs)
    resp = conn.getresponse()
    return conn, resp


# --------------------------------------------------------------------------- body rewriting
def contains_key(obj, key, depth=0):
    if depth > 64:
        return False
    if isinstance(obj, dict):
        if key in obj:
            return True
        return any(contains_key(v, key, depth + 1) for v in obj.values())
    if isinstance(obj, list):
        return any(contains_key(v, key, depth + 1) for v in obj)
    return False


def _strip_cache_markers(obj):
    if isinstance(obj, dict):
        return {k: _strip_cache_markers(v) for k, v in obj.items() if k != "cache_control"}
    if isinstance(obj, list):
        return [_strip_cache_markers(v) for v in obj]
    return obj


def derive_session_id(body):
    """Stable id from first system/developer message + first non-system message."""
    msgs = body.get("messages")
    if not isinstance(msgs, list) or not msgs:
        return None
    first_sys = None
    first_other = None
    for m in msgs:
        if not isinstance(m, dict):
            continue
        role = m.get("role")
        if role in ("system", "developer"):
            if first_sys is None:
                first_sys = m.get("content")
        elif first_other is None:
            first_other = {"role": role, "content": m.get("content")}
        if first_sys is not None and first_other is not None:
            break
    if first_sys is None and first_other is None:
        return None
    material = json.dumps([_strip_cache_markers(first_sys), _strip_cache_markers(first_other)],
                          sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return "ocp-" + hashlib.sha256(material.encode("utf-8")).hexdigest()[:40]


def rewrite_chat_body(body, req_headers):
    """Mutate the parsed request body. Returns info dict for logging."""
    info = {"cache": "-", "sid": "-"}
    model = str(body.get("model") or "")
    wants_cache = (CFG.force_cache or model.lower().startswith(CFG.cache_prefixes)) and not CFG.disable_cache
    injected = False
    if wants_cache:
        if contains_key(body, "cache_control"):
            info["cache"] = "client"
        else:
            cc = {"type": "ephemeral"}
            if CFG.cache_ttl:
                cc["ttl"] = CFG.cache_ttl
            body["cache_control"] = cc
            injected = True
            info["cache"] = "injected" + ("(%s)" % CFG.cache_ttl if CFG.cache_ttl else "")
    else:
        info["cache"] = "off"

    mode = CFG.session_mode
    if mode != "off" and (mode == "all" or (wants_cache and (injected or info["cache"] == "client"))):
        if body.get("session_id") or req_headers.get("x-session-id") or body.get("prompt_cache_key"):
            info["sid"] = "client"
        else:
            sid = derive_session_id(body)
            if sid:
                body["session_id"] = sid
                info["sid"] = sid[:12]
    return info


# --------------------------------------------------------------------------- usage parsing
def usage_summary(usage):
    if not isinstance(usage, dict):
        return "usage=none"
    d = usage.get("prompt_tokens_details") or {}
    parts = [
        "prompt=%s" % usage.get("prompt_tokens"),
        "cached=%s" % d.get("cached_tokens", 0),
        "cache_write=%s" % d.get("cache_write_tokens", 0),
        "completion=%s" % usage.get("completion_tokens"),
    ]
    if usage.get("cost") is not None:
        parts.append("cost=%s" % usage.get("cost"))
    return " ".join(parts)


class SSEUsageSniffer(object):
    """Watches an SSE byte stream (without altering it) and remembers the last usage object."""

    MAX_LINE = 4 * 1024 * 1024

    def __init__(self):
        self.buf = b""
        self.usage = None
        self.provider = None
        self.error = None

    def feed(self, data):
        self.buf += data
        while True:
            i = self.buf.find(b"\n")
            if i < 0:
                if len(self.buf) > self.MAX_LINE:
                    self.buf = b""
                return
            line, self.buf = self.buf[:i], self.buf[i + 1:]
            self._line(line.rstrip(b"\r"))

    def _line(self, line):
        if not line.startswith(b"data:"):
            return
        payload = line[5:].strip()
        if not payload or payload == b"[DONE]":
            return
        if b'"usage"' not in payload and b'"provider"' not in payload and b'"error"' not in payload:
            return
        try:
            obj = json.loads(payload.decode("utf-8"))
        except Exception:
            return
        if not isinstance(obj, dict):
            return
        if obj.get("usage"):
            self.usage = obj["usage"]
        if obj.get("provider"):
            self.provider = obj["provider"]
        if obj.get("error"):
            e = obj["error"]
            self.error = (e.get("code") if isinstance(e, dict) else None) or "stream-error"


# --------------------------------------------------------------------------- HTTP handler
class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "openrouter-cache-proxy/" + VERSION

    def log_message(self, fmt, *args):  # silence default access log (we log our own line)
        pass

    # ---- helpers
    def _read_body(self):
        te = (self.headers.get("Transfer-Encoding") or "").lower()
        if "chunked" in te:
            chunks = []
            while True:
                size_line = self.rfile.readline(65537)
                if not size_line:
                    break
                size = int(size_line.split(b";", 1)[0].strip() or b"0", 16)
                if size == 0:
                    # consume trailers
                    while True:
                        l = self.rfile.readline(65537)
                        if not l or l in (b"\r\n", b"\n"):
                            break
                    break
                chunks.append(self.rfile.read(size))
                self.rfile.readline(65537)  # CRLF after chunk
            return b"".join(chunks)
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n > 0 else b""

    def _send_json(self, status, obj):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _upstream_headers(self):
        h = {}
        for k, v in self.headers.items():
            if k.lower() in DROP_REQ_HEADERS:
                continue
            h[k] = v
        h["Accept-Encoding"] = "identity"  # so SSE is not compressed/buffered and usage can be read
        has_auth = any(k.lower() == "authorization" for k in h)
        if CFG.env_key and (CFG.force_env_key or not has_auth):
            if self.headers.get("Origin") and not CFG.allow_browser:
                raise PermissionError("browser-origin request may not use OPENROUTER_API_KEY "
                                      "(set ALLOW_BROWSER_ORIGIN=1 to allow)")
            for k in [k for k in h if k.lower() == "authorization"]:
                del h[k]
            h["Authorization"] = "Bearer " + CFG.env_key
        return h

    def _map_path(self):
        """Map client path -> upstream path (relative to UPSTREAM_BASE). None = unknown."""
        raw = self.path
        if raw.startswith("http://") or raw.startswith("https://"):
            u = urlsplit(raw)
            raw = u.path + ("?" + u.query if u.query else "")
        path, _, query = raw.partition("?")
        q = ("?" + query) if query else ""
        p = path.rstrip("/") or "/"
        if p.endswith("/chat/completions"):
            return "/chat/completions" + q, True
        for pre in ("/api/v1", "/v1"):
            if p == pre or p.startswith(pre + "/"):
                rest = p[len(pre):]
                return (rest or "/") + q, False
        if p in ("/models", "/embeddings", "/completions", "/responses", "/messages"):
            return p + q, False
        return None, False

    # ---- verbs
    def do_GET(self):
        if self.path.split("?")[0].rstrip("/") in ("", "/health"):
            return self._send_json(200, {
                "ok": True, "service": "openrouter-cache-proxy", "version": VERSION,
                "upstream": CFG.upstream_base,
                "upstream_proxy": CFG.upstream_proxy or ("system" if CFG.use_system_proxy else "none"),
                "cache_ttl": CFG.cache_ttl or "5m",
            })
        self._proxy(None)

    def do_HEAD(self):
        self._send_json(200, {})

    def do_POST(self):
        self._proxy(self._read_body())

    def do_PUT(self):
        self._proxy(self._read_body())

    def do_DELETE(self):
        self._proxy(self._read_body())

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Content-Length", "0")
        self.end_headers()

    # ---- core
    def _proxy(self, body):
        t0 = time.time()
        upstream_path, is_chat = self._map_path()
        if upstream_path is None:
            return self._send_json(404, {"error": {"code": 404, "message":
                                   "openrouter-cache-proxy: unknown path %s (use /v1/chat/completions)"
                                   % self.path.split("?")[0]}})
        try:
            headers = self._upstream_headers()
        except PermissionError as e:
            return self._send_json(403, {"error": {"code": 403, "message": str(e)}})

        model, stream, info = "-", False, {"cache": "-", "sid": "-"}
        if is_chat and body and self.command == "POST":
            try:
                parsed = json.loads(body.decode("utf-8"))
            except Exception:
                parsed = None
            if isinstance(parsed, dict):
                model = str(parsed.get("model") or "-")
                stream = bool(parsed.get("stream"))
                lower = {k.lower(): v for k, v in headers.items()}
                info = rewrite_chat_body(parsed, lower)
                body = json.dumps(parsed, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                if not any(k.lower() == "content-type" for k in headers):
                    headers["Content-Type"] = "application/json"

        conn = None
        status = 0
        usage_txt, provider, err = "usage=none", None, None
        via = "?"
        try:
            try:
                via, route = plan_route()
                conn, resp = open_upstream(self.command, upstream_path, body, headers, route)
            except ProxyConfigError as e:
                status = 500
                return self._send_json(500, {"error": {"code": 500, "message": "openrouter-cache-proxy: %s" % e}})
            except (OSError, http.client.HTTPException) as e:
                status = 502
                err = type(e).__name__
                return self._send_json(502, {"error": {"code": 502, "message":
                                       "openrouter-cache-proxy: cannot reach upstream %s via %s: %s"
                                       % (CFG.upstream_base, via, e)}})
            status = resp.status
            ctype = (resp.getheader("Content-Type") or "").lower()
            is_sse = "text/event-stream" in ctype
            length = resp.getheader("Content-Length")

            self.send_response(resp.status, resp.reason)
            for k, v in resp.getheaders():
                if k.lower() in DROP_RESP_HEADERS:
                    continue
                self.send_header(k, v)
            if is_chat:
                self.send_header("X-Cache-Proxy", "cache=%s; session=%s" % (info["cache"], info["sid"]))

            if not is_sse and length is not None and int(length) <= 64 * 1024 * 1024:
                data = resp.read()
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(data)
                    self.wfile.flush()
                if is_chat and "json" in ctype:
                    try:
                        obj = json.loads(data.decode("utf-8"))
                        usage_txt = usage_summary(obj.get("usage")) if obj.get("usage") else "usage=none"
                        provider = obj.get("provider")
                        if obj.get("error"):
                            e = obj["error"]
                            err = (e.get("code") if isinstance(e, dict) else None) or "error"
                    except Exception:
                        pass
                return

            # streaming / unknown length: forward chunk-by-chunk, no buffering
            chunked = self.request_version == "HTTP/1.1"
            if chunked:
                self.send_header("Transfer-Encoding", "chunked")
            else:
                self.send_header("Connection", "close")
                self.close_connection = True
            self.end_headers()
            self.wfile.flush()
            sniffer = SSEUsageSniffer() if is_chat else None
            reader = resp.read1 if hasattr(resp, "read1") else resp.read
            while True:
                piece = reader(65536)
                if not piece:
                    break
                if sniffer is not None:
                    sniffer.feed(piece)
                if chunked:
                    self.wfile.write(b"%x\r\n" % len(piece) + piece + b"\r\n")
                else:
                    self.wfile.write(piece)
                self.wfile.flush()
            if chunked:
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
            if sniffer is not None:
                sniffer.feed(b"\n")
                usage_txt = usage_summary(sniffer.usage) if sniffer.usage else "usage=none"
                provider = sniffer.provider
                err = sniffer.error
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            err = "client-disconnected"
            self.close_connection = True
        except socket.timeout:
            err = "upstream-timeout"
            self.close_connection = True
        except Exception as e:  # never crash the server thread
            err = "%s: %s" % (type(e).__name__, e)
            self.close_connection = True
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
            fields = [
                "%s %s" % (self.command, self.path.split("?")[0]),
                "status=%s" % status,
                "model=%s" % model,
                "stream=%s" % ("y" if stream else "n"),
            ]
            if is_chat:
                fields += [usage_txt, "cache_ctl=%s" % info["cache"], "sid=%s" % info["sid"]]
                if provider:
                    fields.append("provider=%s" % provider)
            fields.append("via=%s" % via)
            fields.append("%.2fs" % (time.time() - t0))
            if err:
                fields.append("err=%s" % err)
            log(" ".join(fields))


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    # On Windows SO_REUSEADDR would let a 2nd instance silently bind the same port.
    allow_reuse_address = os.name != "nt"

    def __init__(self, addr, handler):
        host = addr[0]
        if ":" in host:
            self.address_family = socket.AF_INET6
        http.server.ThreadingHTTPServer.__init__(self, addr, handler)


def main(argv=None):
    global CFG, SSL_CTX
    ap = argparse.ArgumentParser(description="Local proxy adding Anthropic prompt caching for OpenRouter")
    ap.add_argument("--host", help="listen host (default 127.0.0.1, env LISTEN_HOST)")
    ap.add_argument("--port", type=int, help="listen port (default 8787, env PORT)")
    ap.add_argument("--upstream", help="upstream base URL (default %s, env UPSTREAM_BASE)" % DEFAULT_UPSTREAM)
    ap.add_argument("--upstream-proxy", dest="upstream_proxy",
                    help="HTTP proxy for upstream, e.g. http://127.0.0.1:7890 ('none' = direct)")
    ap.add_argument("--config", help="KEY=VALUE config file (default: config.env next to this script)")
    args = ap.parse_args(argv)
    cfg_path = args.config or os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.env")
    loaded = load_config_file(cfg_path)
    CFG = Config(args)
    SSL_CTX = make_ssl_context()

    try:
        httpd = Server((CFG.host, CFG.port), Handler)
    except OSError as e:
        log("ERROR: cannot listen on %s:%s (%s). Is the proxy already running, or is the port used "
            "by another program? Set PORT=xxxx to change it." % (CFG.host, CFG.port, e))
        return 2

    base = urlsplit(CFG.upstream_base)
    try:
        eff = resolve_upstream_proxy(base.scheme, base.hostname)
    except Exception:
        eff = None
    log("openrouter-cache-proxy %s listening on http://%s:%s  ->  %s" % (VERSION, CFG.host, CFG.port, CFG.upstream_base))
    log("upstream proxy: %s | cache ttl: %s | env key: %s | session_id: %s" % (
        (eff or "direct") + ("" if CFG.upstream_proxy else " (system settings)"),
        CFG.cache_ttl or "5m(default)", "set" if CFG.env_key else "not set", CFG.session_mode))
    if not is_loopback_host(CFG.host):
        log("WARNING: listening on a non-loopback address; other machines on your network can reach this proxy."
            + (" OPENROUTER_API_KEY is set, so they could spend your credits!" if CFG.env_key else ""))
    if loaded:
        log("config file %s: %s" % (cfg_path, ", ".join(sorted(loaded))))
    log("client URL: http://127.0.0.1:%s/v1/chat/completions   (Ctrl+C to stop)" % CFG.port)
    try:
        httpd.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        log("stopping")
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
