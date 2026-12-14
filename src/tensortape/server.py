"""Serve a tape as a fake miner fleet over real HTTP (stdlib only).

Validators in any language - or legacy aiohttp code - can point at it.
Two routing modes:

* **single port** (default): one server, the miner is chosen by the
  btauth/1 ``X-Bittensor-Receiver`` header (or ``?miner=<hotkey>``).
* **one port per miner** (``ports_from=8100``): miner *i* listens on
  ``8100 + i``, exactly like a real metagraph of axons.

Recorded timeouts sleep ``timeout_sleep`` seconds and then answer 504, so
your client's own timeout fires first. Recorded connection failures close the
socket without a response.
"""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Iterable, Optional
from urllib.parse import parse_qs, urlsplit

from .cassette import Tape, decode_body, miner_from_headers
from .matching import Matcher

_SKIP = {"content-encoding", "content-length", "transfer-encoding", "connection", "date", "server"}


def _make_handler(matcher: Matcher, fixed_miner: Optional[str], timeout_sleep: float, simulate_latency: bool):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args: Any) -> None:  # keep test output quiet
            pass

        def _handle(self) -> None:
            n = int(self.headers.get("content-length") or 0)
            raw = self.rfile.read(n) if n else b""
            parts = urlsplit(self.path)
            q = parse_qs(parts.query)
            miner = fixed_miner or (q.get("miner") or [None])[0] or miner_from_headers(dict(self.headers), "")
            try:
                body: Any = json.loads(raw) if raw else None
            except ValueError:
                body = raw.decode("utf-8", "replace")
            it = matcher.find(self.command, parts.path, miner, body)
            if it is None:
                self._send(599, b'{"tensortape":"no recording"}', {"content-type": "application/json"})
                return
            if simulate_latency and it.latency_ms:
                time.sleep(it.latency_ms / 1000.0)
            if it.error == "timeout":
                time.sleep(timeout_sleep)
                self._send(504, b'{"tensortape":"replayed timeout"}', {"content-type": "application/json"})
                return
            if it.error:
                self.close_connection = True
                try:
                    self.connection.shutdown(2)
                except OSError:
                    pass
                return
            hdrs = {k: v for k, v in it.response_headers.items() if k.lower() not in _SKIP}
            self._send(it.status or 200, decode_body(it.response_body), hdrs)

        def _send(self, status: int, payload: bytes, headers: dict[str, str]) -> None:
            self.send_response(status)
            for k, v in headers.items():
                self.send_header(k, v)
            self.send_header("content-length", str(len(payload)))
            self.send_header("x-tensortape", "replay")
            self.end_headers()
            self.wfile.write(payload)

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _handle

    return Handler


class ReplayServer:
    """Context manager running the fake fleet in background threads."""

    def __init__(
        self,
        tape: Tape,
        host: str = "127.0.0.1",
        port: int = 0,
        ports_from: Optional[int] = None,
        match_on: Iterable[str] = ("method", "path", "miner", "body"),
        ignore_body_keys: Iterable[str] = (),
        allow_repeats: bool = False,
        timeout_sleep: float = 30.0,
        simulate_latency: bool = False,
    ):
        self.tape = tape
        self.matcher = Matcher(tape, match_on, ignore_body_keys, allow_repeats)
        self.host = host
        self._servers: list[ThreadingHTTPServer] = []
        self._threads: list[threading.Thread] = []
        #: miner -> "host:port" (per-miner mode) or {"*": "host:port"}
        self.endpoints: dict[str, str] = {}
        if ports_from is None:
            self._spawn(port, None, "*", timeout_sleep, simulate_latency)
        else:
            for i, m in enumerate(tape.miners):
                self._spawn(ports_from + i if ports_from else 0, m, m, timeout_sleep, simulate_latency)

    def _spawn(self, port: int, miner: Optional[str], label: str, timeout_sleep: float, sim: bool) -> None:
        srv = ThreadingHTTPServer((self.host, port), _make_handler(self.matcher, miner, timeout_sleep, sim))
        srv.daemon_threads = True
        self._servers.append(srv)
        self.endpoints[label] = f"{self.host}:{srv.server_address[1]}"

    def start(self) -> "ReplayServer":
        for srv in self._servers:
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            self._threads.append(t)
        return self

    def stop(self) -> None:
        for srv in self._servers:
            srv.shutdown()
            srv.server_close()

    def __enter__(self) -> "ReplayServer":
        return self.start()

    def __exit__(self, *exc: Any) -> None:
        self.stop()
