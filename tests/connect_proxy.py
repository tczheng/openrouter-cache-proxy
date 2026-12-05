#!/usr/bin/env python3
"""Minimal HTTP CONNECT proxy (like Clash's mixed port, CONNECT only). Logs each CONNECT target."""
import socket, sys, threading, select

LOG = sys.argv[2] if len(sys.argv) > 2 else "/tmp/connect_proxy.log"


def pipe(a, b):
    try:
        while True:
            r, _, _ = select.select([a, b], [], [], 120)
            if not r:
                break
            for s in r:
                d = s.recv(65536)
                if not d:
                    return
                (b if s is a else a).sendall(d)
    except OSError:
        pass
    finally:
        a.close(); b.close()


def handle(c):
    data = b""
    while b"\r\n\r\n" not in data:
        d = c.recv(4096)
        if not d:
            c.close(); return
        data += d
    line = data.split(b"\r\n", 1)[0].decode()
    method, target, _ = line.split(" ", 2)
    with open(LOG, "a") as f:
        f.write(line + "\n")
    if method != "CONNECT":
        c.sendall(b"HTTP/1.1 405 Method Not Allowed\r\nContent-Length: 0\r\n\r\n"); c.close(); return
    host, port = target.rsplit(":", 1)
    try:
        u = socket.create_connection((host, int(port)), timeout=20)
    except OSError:
        c.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n"); c.close(); return
    c.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
    pipe(c, u)


if __name__ == "__main__":
    port = int(sys.argv[1])
    s = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("127.0.0.1", port)); s.listen(64)
    print("connect proxy on", port, flush=True)
    while True:
        c, _ = s.accept()
        threading.Thread(target=handle, args=(c,), daemon=True).start()
