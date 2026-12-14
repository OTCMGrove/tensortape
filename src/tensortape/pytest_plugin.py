"""pytest integration.

    pytest                      # replay tapes (default, offline)
    pytest --tape-mode=record   # hit real miners and (re)write tapes
    pytest --tape-mode=live     # hit real miners, write nothing

In a test::

    def test_validator(tensortape):
        transport = tensortape.async_transport("tests/tapes/round1.jsonl", match_on=("method", "path", "miner"))
        client = httpx.AsyncClient(transport=transport)
        ...
"""

from __future__ import annotations

from typing import Any

import pytest


def pytest_addoption(parser: Any) -> None:
    group = parser.getgroup("tensortape")
    group.addoption("--tape-mode", choices=["replay", "record", "live"], default="replay",
                    help="tensortape: replay recorded miner traffic (default), record it, or go live")


class TapeFactory:
    def __init__(self, mode: str):
        self.mode = mode

    def transport(self, path: str, **replay_kw: Any) -> Any:
        from . import httpx_transport as h
        import httpx

        if self.mode == "record":
            return h.RecordingTransport(path, overwrite=True)
        if self.mode == "live":
            return httpx.HTTPTransport()
        return h.ReplayTransport(path, **replay_kw)

    def async_transport(self, path: str, **replay_kw: Any) -> Any:
        from . import httpx_transport as h
        import httpx

        if self.mode == "record":
            return h.AsyncRecordingTransport(path, overwrite=True)
        if self.mode == "live":
            return httpx.AsyncHTTPTransport()
        return h.AsyncReplayTransport(path, **replay_kw)


@pytest.fixture
def tensortape(request: Any) -> TapeFactory:
    return TapeFactory(request.config.getoption("--tape-mode"))
