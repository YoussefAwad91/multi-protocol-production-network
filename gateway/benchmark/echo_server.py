"""Loopback echo responder used to test the harness on one PC.

Behaves like the minimal ESP32 echo responder: returns every received ATR frame
unchanged (TCP: byte stream of ATR records; UDP: one record per datagram).
It contains no benchmark logic, so all validation stays on the PC.

Run:  python -m benchmark.echo_server --proto tcp --port 7001
"""

from __future__ import annotations

import argparse
import socketserver
import threading


class _TcpEcho(socketserver.BaseRequestHandler):
    def handle(self):
        while True:
            data = self.request.recv(4096)
            if not data:
                return
            self.request.sendall(data)


class _UdpEcho(socketserver.BaseRequestHandler):
    def handle(self):
        data, sock = self.request
        sock.sendto(data, self.client_address)


def start(proto: str, host: str = "127.0.0.1", port: int = 0):
    """Start in a background thread. Returns (server, bound_port)."""
    if proto == "tcp":
        server = socketserver.ThreadingTCPServer((host, port), _TcpEcho)
    elif proto == "udp":
        server = socketserver.ThreadingUDPServer((host, port), _UdpEcho)
    else:
        raise ValueError(proto)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, server.server_address[1]


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--proto", choices=["tcp", "udp"], required=True)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=7001)
    a = ap.parse_args()
    _, port = start(a.proto, a.host, a.port)
    print(f"echo {a.proto} listening on {a.host}:{port}", flush=True)
    threading.Event().wait()
