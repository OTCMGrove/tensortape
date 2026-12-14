"""httpx transports that record or replay validator -> miner traffic.

v11 validators build their own HTTP client (the migration guide recommends
httpx). Plug these in with one line::

    client = httpx.AsyncClient(transport=AsyncRecordingTransport("tapes/run.jsonl"))
    client = httpx.AsyncClient(transport=AsyncReplayTransport("tapes/run.jsonl"))

Everything else in your validator - signing with ``bt.http_auth.sign``,
fan-out, timeouts, scoring - stays exactly as it is.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from typing import Any, Callable, Iterable, Optional, Union

try:
    import httpx
except ImportError as e:  # pragma: no cover - exercised only without the extra
    raise ImportError("tensortape's httpx transports need httpx: pip install 'tensortape[httpx]'") from e

from .cassette import (
    DEFAULT_REDACT_HEADERS,
    FORMAT_VERSION,
    Interaction,
    Tape,
    decode_body,
    encode_body,
    miner_from_headers,
    redact_headers,
    sender_from_headers,
)
from .matching import Matcher, NoRecording

MinerResolver = Callable[["httpx.Request"], str]
TapeLike = Union[str, "os.PathLike[str]", Tape]

# Headers that describe the wire encoding of the original response; the
# replayed body is already decoded, so they must not be passed on.
_HOP_HEADERS = {"content-encoding", "content-length", "transfer-encoding", "connection"}


def default_miner(request: "httpx.Request") -> str:
    """Receiver hotkey from btauth/1 headers, else host:port."""
    fallback = f"{request.url.host}:{request.url.port}" if request.url.port else str(request.url.host)
    return miner_from_headers(request.headers, fallback)


def _parse(raw: bytes) -> Any:
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            return raw


class _Recorder:
    def __init__(
        self,
        tape: TapeLike,
        miner_resolver: Optional[MinerResolver] = None,
        redact: Iterable[str] = DEFAULT_REDACT_HEADERS,
        max_body_bytes: Optional[int] = 1_000_000,
        overwrite: bool = False,
        meta: Optional[dict[str, Any]] = None,
    ):
        self.redact = tuple(redact)
        self.max_body_bytes = max_body_bytes
        self.miner_resolver = miner_resolver or default_miner
        self._lock = threading.Lock()
        if isinstance(tape, Tape):
            self.tape, self.path = tape, None
        else:
            self.path = os.fspath(tape)
            self.tape = Tape(meta=meta)
            d = os.path.dirname(self.path)
            if d:
                os.makedirs(d, exist_ok=True)
            if overwrite or not os.path.exists(self.path) or os.path.getsize(self.path) == 0:
                with open(self.path, "w", encoding="utf-8") as fh:
                    fh.write(json.dumps({"tensortape": FORMAT_VERSION, "recorded_by": "tensortape.httpx", **(meta or {})}, sort_keys=True) + "\n")

    def _record(
        self,
        request: "httpx.Request",
        req_body: bytes,
        started: float,
        t0: float,
        response: Optional["httpx.Response"] = None,
        content: Optional[bytes] = None,
        error: Optional[str] = None,
        detail: Optional[str] = None,
    ) -> Interaction:
        it = Interaction(
            miner=self.miner_resolver(request),
            method=request.method,
            url=str(request.url.copy_with(query=None)),
            path=request.url.path,
            request_headers=redact_headers(request.headers.multi_items(), self.redact),
            request_body=encode_body(req_body, self.max_body_bytes),
            status=response.status_code if response is not None else None,
            response_headers=redact_headers(response.headers.multi_items(), self.redact) if response is not None else {},
            response_body=encode_body(content, self.max_body_bytes) if response is not None else {"kind": "none"},
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 3),
            error=error,
            error_detail=detail,
            started_at=started,
            sender=sender_from_headers(request.headers),
        )
        uid = request.extensions.get("tensortape.uid") if hasattr(request, "extensions") else None
        if isinstance(uid, int):
            it.uid = uid
        with self._lock:
            self.tape.append(it)
            if self.path:
                with open(self.path, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(it.to_dict(), sort_keys=True, ensure_ascii=False) + "\n")
        return it

    @staticmethod
    def _classify(exc: Exception) -> str:
        if isinstance(exc, httpx.TimeoutException):
            return "timeout"
        if isinstance(exc, httpx.ConnectError):
            return "connect"
        return "error"

    @staticmethod
    def _rebuild(response: "httpx.Response", content: bytes, request: "httpx.Request") -> "httpx.Response":
        headers = [(k, v) for k, v in response.headers.multi_items() if k.lower() not in _HOP_HEADERS]
        return httpx.Response(
            response.status_code,
            headers=headers,
            content=content,
            request=request,
            extensions={k: v for k, v in response.extensions.items() if k != "network_stream"},
        )


class RecordingTransport(_Recorder, httpx.BaseTransport):
    """Synchronous recording transport. Wraps *inner* (default: real HTTP)."""

    def __init__(self, tape: TapeLike, inner: Optional["httpx.BaseTransport"] = None, **kw: Any):
        _Recorder.__init__(self, tape, **kw)
        self.inner = inner or httpx.HTTPTransport()

    def handle_request(self, request: "httpx.Request") -> "httpx.Response":
        req_body = request.read()
        started, t0 = time.time(), time.perf_counter()
        try:
            response = self.inner.handle_request(request)
            content = response.read()
        except Exception as exc:
            self._record(request, req_body, started, t0, error=self._classify(exc), detail=type(exc).__name__)
            raise
        self._record(request, req_body, started, t0, response, content)
        response.close()
        return self._rebuild(response, content, request)

    def close(self) -> None:
        self.inner.close()


class AsyncRecordingTransport(_Recorder, httpx.AsyncBaseTransport):
    """Async recording transport. Wraps *inner* (default: real HTTP)."""

    def __init__(self, tape: TapeLike, inner: Optional["httpx.AsyncBaseTransport"] = None, **kw: Any):
        _Recorder.__init__(self, tape, **kw)
        self.inner = inner or httpx.AsyncHTTPTransport()

    async def handle_async_request(self, request: "httpx.Request") -> "httpx.Response":
        req_body = await request.aread()
        started, t0 = time.time(), time.perf_counter()
        try:
            response = await self.inner.handle_async_request(request)
            content = await response.aread()
        except Exception as exc:
            self._record(request, req_body, started, t0, error=self._classify(exc), detail=type(exc).__name__)
            raise
        self._record(request, req_body, started, t0, response, content)
        await response.aclose()
        return self._rebuild(response, content, request)

    async def aclose(self) -> None:
        await self.inner.aclose()


class _Replayer:
    def __init__(
        self,
        tape: TapeLike,
        match_on: Iterable[str] = ("method", "path", "miner", "body"),
        ignore_body_keys: Iterable[str] = (),
        allow_repeats: bool = False,
        strict: bool = True,
        simulate_latency: bool = False,
        latency_scale: float = 1.0,
        miner_resolver: Optional[MinerResolver] = None,
    ):
        self.tape = tape if isinstance(tape, Tape) else Tape.load(tape)
        self.matcher = Matcher(self.tape, match_on, ignore_body_keys, allow_repeats)
        self.strict = strict
        self.simulate_latency = simulate_latency
        self.latency_scale = latency_scale
        self.miner_resolver = miner_resolver or default_miner
        self.misses: list[tuple[str, str, str]] = []

    def _lookup(self, request: "httpx.Request", raw: bytes) -> Optional[Interaction]:
        miner = self.miner_resolver(request)
        it = self.matcher.find(request.method, request.url.path, miner, _parse(raw))
        if it is None:
            self.misses.append((request.method, str(request.url), miner))
            if self.strict:
                raise NoRecording(request.method, str(request.url), miner)
        return it

    def _delay(self, it: Interaction) -> float:
        if not self.simulate_latency or not it.latency_ms:
            return 0.0
        return max(0.0, it.latency_ms / 1000.0 * self.latency_scale)

    @staticmethod
    def _respond(it: Optional[Interaction], request: "httpx.Request") -> "httpx.Response":
        if it is None:
            return httpx.Response(599, json={"tensortape": "no recording"}, request=request)
        if it.error == "timeout":
            raise httpx.ReadTimeout("tensortape: replayed timeout", request=request)
        if it.error == "connect":
            raise httpx.ConnectError("tensortape: replayed connection failure", request=request)
        if it.error:
            raise httpx.RemoteProtocolError(f"tensortape: replayed transport error ({it.error_detail})", request=request)
        headers = [(k, v) for k, v in it.response_headers.items() if k.lower() not in _HOP_HEADERS]
        return httpx.Response(it.status or 200, headers=headers, content=decode_body(it.response_body), request=request)


class ReplayTransport(_Replayer, httpx.BaseTransport):
    """Synchronous replay: serves recorded responses, never touches the network."""

    def handle_request(self, request: "httpx.Request") -> "httpx.Response":
        it = self._lookup(request, request.read())
        if it is not None and (d := self._delay(it)):
            time.sleep(d)
        return self._respond(it, request)


class AsyncReplayTransport(_Replayer, httpx.AsyncBaseTransport):
    """Async replay: serves recorded responses, never touches the network."""

    async def handle_async_request(self, request: "httpx.Request") -> "httpx.Response":
        it = self._lookup(request, await request.aread())
        if it is not None and (d := self._delay(it)):
            await asyncio.sleep(d)
        return self._respond(it, request)
