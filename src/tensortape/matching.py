"""How a live request is matched to a recorded interaction during replay."""

from __future__ import annotations

import json
import threading
from typing import Any, Iterable, Optional, Sequence

from .cassette import Interaction, Tape

VALID_FIELDS = ("method", "path", "miner", "body")


def _drop_paths(value: Any, paths: Sequence[Sequence[str]]) -> Any:
    """Remove dotted paths (e.g. ``"meta.timestamp"``) from a JSON value."""
    if not paths or not isinstance(value, dict):
        return value
    value = json.loads(json.dumps(value))  # deep copy, JSON-safe
    for path in paths:
        cur = value
        for part in path[:-1]:
            cur = cur.get(part) if isinstance(cur, dict) else None
            if cur is None:
                break
        if isinstance(cur, dict):
            cur.pop(path[-1], None)
    return value


class Matcher:
    """Finds the recorded interaction for a live request.

    Parameters
    ----------
    tape:
        The recording to play back.
    match_on:
        Which request properties must be equal. Any subset of
        ``("method", "path", "miner", "body")``. Leave out ``"body"`` when your
        validator generates random queries: each request then gets the next
        unused recording for that miner and path, in recorded order.
    ignore_body_keys:
        Dotted JSON paths dropped from both bodies before comparing (for
        timestamps, nonces, request ids...).
    allow_repeats:
        When every matching recording has been used, reuse the last one
        instead of failing.
    """

    def __init__(
        self,
        tape: Tape,
        match_on: Iterable[str] = ("method", "path", "miner", "body"),
        ignore_body_keys: Iterable[str] = (),
        allow_repeats: bool = False,
    ):
        self.match_on = tuple(match_on)
        bad = set(self.match_on) - set(VALID_FIELDS)
        if bad:
            raise ValueError(f"unknown match field(s): {sorted(bad)}; valid: {VALID_FIELDS}")
        self.ignore = [tuple(k.split(".")) for k in ignore_body_keys]
        self.allow_repeats = allow_repeats
        self._pool = list(tape.interactions)
        self._used: set[int] = set()
        self._last: dict[tuple, int] = {}
        self._lock = threading.Lock()

    def key(self, method: str, path: str, miner: str, body: Any) -> tuple:
        parts: list[Any] = []
        for f in self.match_on:
            if f == "method":
                parts.append(method.upper())
            elif f == "path":
                parts.append(path)
            elif f == "miner":
                parts.append(miner)
            elif f == "body":
                parts.append(json.dumps(_drop_paths(body, self.ignore), sort_keys=True, default=str))
        return tuple(parts)

    def _key_of(self, it: Interaction) -> tuple:
        return self.key(it.method, it.path, it.miner, it.request)

    def find(self, method: str, path: str, miner: str, body: Any) -> Optional[Interaction]:
        want = self.key(method, path, miner, body)
        with self._lock:
            for idx, it in enumerate(self._pool):
                if idx in self._used:
                    continue
                if self._key_of(it) == want:
                    self._used.add(idx)
                    self._last[want] = idx
                    return it
            if self.allow_repeats and want in self._last:
                return self._pool[self._last[want]]
        return None

    @property
    def unused(self) -> list[Interaction]:
        """Recordings never played back (useful to assert full coverage)."""
        return [it for i, it in enumerate(self._pool) if i not in self._used]


class NoRecording(LookupError):
    """Raised in strict replay when a request has no recording."""

    def __init__(self, method: str, url: str, miner: str):
        super().__init__(
            f"tensortape: no recorded interaction for {method} {url} (miner {miner}). "
            "Re-record the tape, or relax matching (match_on=..., ignore_body_keys=...)."
        )
