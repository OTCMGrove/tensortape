"""The tape format: one JSON object per line.

Line 1 is a header (``{"tensortape": 1, ...}``); every other line is an
:class:`Interaction` - one validator -> miner request and what came back.
The format is plain JSON on purpose so tapes can be diffed, grepped, shared in
bug reports and produced by validators written in other languages.
"""

from __future__ import annotations

import base64
import json
import os
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Iterable, Iterator, Mapping, Optional

FORMAT_VERSION = 1

#: Headers removed before anything is written to disk. Signatures and nonces
#: are useless after the freshness window and should never be shared; auth and
#: cookies are generic secrets. Matching is case-insensitive.
DEFAULT_REDACT_HEADERS = frozenset(
    {
        "x-bittensor-signature",
        "x-bittensor-nonce",
        "authorization",
        "proxy-authorization",
        "cookie",
        "set-cookie",
        "x-api-key",
        "api-key",
        # legacy v10 dendrite/axon header names
        "bt_header_dendrite_signature",
        "bt_header_dendrite_nonce",
        "bt_header_axon_signature",
        "bt_header_axon_nonce",
    }
)

REDACTED = "<redacted>"

HEADER_RECEIVER = "x-bittensor-receiver"
HEADER_SENDER = "x-bittensor-hotkey"


def redact_headers(
    headers: Mapping[str, str] | Iterable[tuple[str, str]],
    redact: Iterable[str] = DEFAULT_REDACT_HEADERS,
) -> dict[str, str]:
    """Return a lower-cased copy of *headers* with sensitive values replaced."""
    redact_set = {h.lower() for h in redact}
    items = headers.items() if isinstance(headers, Mapping) else headers
    out: dict[str, str] = {}
    for k, v in items:
        lk = str(k).lower()
        out[lk] = REDACTED if lk in redact_set else str(v)
    return out


def encode_body(raw: bytes | None, max_bytes: int | None = None) -> dict[str, Any]:
    """Encode a body as JSON if possible, else text, else base64."""
    if not raw:
        return {"kind": "none"}
    truncated = False
    if max_bytes is not None and len(raw) > max_bytes:
        raw = raw[:max_bytes]
        truncated = True
    out: dict[str, Any]
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        out = {"kind": "b64", "data": base64.b64encode(raw).decode("ascii")}
    else:
        if not truncated and text.strip():
            try:
                out = {"kind": "json", "data": json.loads(text)}
            except ValueError:
                out = {"kind": "text", "data": text}
        else:
            out = {"kind": "text", "data": text}
    if truncated:
        out["truncated"] = True
    return out


def decode_body(enc: Mapping[str, Any] | None) -> bytes:
    """Inverse of :func:`encode_body`. JSON is re-serialised compactly."""
    if not enc or enc.get("kind") == "none":
        return b""
    kind = enc.get("kind")
    data = enc.get("data")
    if kind == "json":
        return json.dumps(data, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if kind == "text":
        return str(data).encode("utf-8")
    if kind == "b64":
        return base64.b64decode(str(data))
    raise ValueError(f"unknown body kind: {kind!r}")


def body_value(enc: Mapping[str, Any] | None) -> Any:
    """The body as a Python value: parsed JSON, a string, bytes, or None."""
    if not enc or enc.get("kind") == "none":
        return None
    if enc.get("kind") in ("json", "text"):
        return enc.get("data")
    return decode_body(enc)


@dataclass
class Interaction:
    """One validator -> miner exchange."""

    miner: str
    method: str
    url: str
    path: str
    request_headers: dict[str, str] = field(default_factory=dict)
    request_body: dict[str, Any] = field(default_factory=lambda: {"kind": "none"})
    status: Optional[int] = None
    response_headers: dict[str, str] = field(default_factory=dict)
    response_body: dict[str, Any] = field(default_factory=lambda: {"kind": "none"})
    latency_ms: Optional[float] = None
    #: None on success, else one of "timeout", "connect", "error"
    error: Optional[str] = None
    error_detail: Optional[str] = None
    started_at: float = field(default_factory=time.time)
    sender: Optional[str] = None
    uid: Optional[int] = None
    meta: dict[str, Any] = field(default_factory=dict)

    # -- convenience views -------------------------------------------------
    @property
    def request(self) -> Any:
        return body_value(self.request_body)

    @property
    def response(self) -> Any:
        return body_value(self.response_body)

    @property
    def ok(self) -> bool:
        return self.error is None and self.status is not None and 200 <= self.status < 300

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "Interaction":
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        kwargs = {k: v for k, v in d.items() if k in known}
        missing = {"miner", "method", "url", "path"} - kwargs.keys()
        if missing:
            raise ValueError(f"interaction is missing fields: {sorted(missing)}")
        return cls(**kwargs)


class Tape:
    """An ordered list of interactions plus a small header."""

    def __init__(self, interactions: Iterable[Interaction] = (), meta: Optional[dict[str, Any]] = None):
        self.interactions: list[Interaction] = list(interactions)
        self.meta: dict[str, Any] = dict(meta or {})

    # -- container protocol --------------------------------------------------
    def __len__(self) -> int:
        return len(self.interactions)

    def __iter__(self) -> Iterator[Interaction]:
        return iter(self.interactions)

    def append(self, it: Interaction) -> None:
        self.interactions.append(it)

    @property
    def miners(self) -> list[str]:
        seen: dict[str, None] = {}
        for it in self.interactions:
            seen.setdefault(it.miner, None)
        return list(seen)

    def filter(self, pred: Callable[[Interaction], bool]) -> "Tape":
        return Tape([i for i in self.interactions if pred(i)], self.meta)

    # -- IO ------------------------------------------------------------------
    def header(self) -> dict[str, Any]:
        return {"tensortape": FORMAT_VERSION, **self.meta}

    def dumps(self) -> str:
        lines = [json.dumps(self.header(), sort_keys=True)]
        lines += [json.dumps(i.to_dict(), sort_keys=True, ensure_ascii=False) for i in self.interactions]
        return "\n".join(lines) + "\n"

    def save(self, path: str | os.PathLike[str]) -> None:
        tmp = f"{os.fspath(path)}.tmp"
        d = os.path.dirname(os.fspath(path))
        if d:
            os.makedirs(d, exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(self.dumps())
        os.replace(tmp, path)

    @classmethod
    def loads(cls, text: str) -> "Tape":
        meta: dict[str, Any] = {}
        items: list[Interaction] = []
        for n, line in enumerate(text.splitlines(), 1):
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except ValueError as e:
                raise ValueError(f"line {n}: not valid JSON ({e.msg})") from None
            if not isinstance(obj, dict):
                raise ValueError(f"line {n}: expected a JSON object")
            if "tensortape" in obj:
                if int(obj["tensortape"]) > FORMAT_VERSION:
                    raise ValueError(
                        f"tape format v{obj['tensortape']} is newer than this tensortape (v{FORMAT_VERSION})"
                    )
                meta = {k: v for k, v in obj.items() if k != "tensortape"}
                continue
            try:
                items.append(Interaction.from_dict(obj))
            except (TypeError, ValueError) as e:
                raise ValueError(f"line {n}: {e}") from None
        return cls(items, meta)

    @classmethod
    def load(cls, path: str | os.PathLike[str]) -> "Tape":
        with open(path, encoding="utf-8") as fh:
            return cls.loads(fh.read())

    def redacted(self, redact: Iterable[str] = DEFAULT_REDACT_HEADERS) -> "Tape":
        """A copy with sensitive headers scrubbed (for tapes from other tools)."""
        out = []
        for it in self.interactions:
            d = it.to_dict()
            d["request_headers"] = redact_headers(it.request_headers, redact)
            d["response_headers"] = redact_headers(it.response_headers, redact)
            out.append(Interaction.from_dict(d))
        return Tape(out, self.meta)


def miner_from_headers(headers: Mapping[str, str], fallback: str) -> str:
    """The receiving miner's hotkey from btauth/1 headers, else *fallback*."""
    for k, v in headers.items():
        if k.lower() == HEADER_RECEIVER and v and v != "-":
            return v
    return fallback


def sender_from_headers(headers: Mapping[str, str]) -> Optional[str]:
    for k, v in headers.items():
        if k.lower() == HEADER_SENDER:
            return v
    return None
