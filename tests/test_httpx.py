import asyncio
import gzip
import json

import httpx
import pytest

from tensortape import Tape
from tensortape.cassette import REDACTED
from tensortape.httpx_transport import (
    AsyncRecordingTransport,
    AsyncReplayTransport,
    RecordingTransport,
    ReplayTransport,
)
from tensortape.matching import NoRecording

SIGNED = {"X-Bittensor-Hotkey": "5Validator", "X-Bittensor-Receiver": "5MinerA",
          "X-Bittensor-Signature": "0xsecret", "X-Bittensor-Nonce": "123"}


def fake_miner(request: httpx.Request) -> httpx.Response:
    body = json.loads(request.content)
    if body.get("boom"):
        raise httpx.ReadTimeout("slow", request=request)
    return httpx.Response(200, json={"answer": sum(body["numbers"])})


def test_record_then_replay_sync(tmp_path):
    p = tmp_path / "t.jsonl"
    with httpx.Client(transport=RecordingTransport(p, inner=httpx.MockTransport(fake_miner))) as c:
        r = c.post("http://10.0.0.1:8091/forward", json={"numbers": [1, 2, 3]}, headers=SIGNED)
        assert r.json() == {"answer": 6}
        with pytest.raises(httpx.ReadTimeout):
            c.post("http://10.0.0.1:8091/forward", json={"numbers": [1], "boom": True}, headers=SIGNED)

    raw = p.read_text()
    assert "0xsecret" not in raw and REDACTED in raw  # signatures never hit disk
    t = Tape.load(p)
    assert [i.miner for i in t] == ["5MinerA", "5MinerA"]
    assert t.interactions[0].sender == "5Validator"
    assert t.interactions[1].error == "timeout"

    with httpx.Client(transport=ReplayTransport(p)) as c:
        r = c.post("http://10.0.0.1:8091/forward", json={"numbers": [1, 2, 3]}, headers=SIGNED)
        assert r.status_code == 200 and r.json() == {"answer": 6}
        with pytest.raises(httpx.ReadTimeout):
            c.post("http://10.0.0.1:8091/forward", json={"numbers": [1], "boom": True}, headers=SIGNED)


def test_replay_strict_miss_and_lenient_miss(tmp_path):
    p = tmp_path / "t.jsonl"
    with httpx.Client(transport=RecordingTransport(p, inner=httpx.MockTransport(fake_miner))) as c:
        c.post("http://h:1/forward", json={"numbers": [1]}, headers=SIGNED)
    with httpx.Client(transport=ReplayTransport(p)) as c:
        with pytest.raises(NoRecording, match="no recorded interaction"):
            c.post("http://h:1/forward", json={"numbers": [2]}, headers=SIGNED)
    lenient = ReplayTransport(p, strict=False)
    with httpx.Client(transport=lenient) as c:
        assert c.post("http://h:1/forward", json={"numbers": [2]}, headers=SIGNED).status_code == 599
    assert lenient.misses


def test_gzip_responses_are_stored_decoded(tmp_path):
    def gz(request):
        return httpx.Response(200, headers={"content-encoding": "gzip", "content-type": "application/json"},
                              content=gzip.compress(b'{"ok": true}'))

    p = tmp_path / "t.jsonl"
    with httpx.Client(transport=RecordingTransport(p, inner=httpx.MockTransport(gz))) as c:
        assert c.get("http://h:1/x").json() == {"ok": True}
    assert Tape.load(p).interactions[0].response == {"ok": True}
    with httpx.Client(transport=ReplayTransport(p)) as c:
        assert c.get("http://h:1/x").json() == {"ok": True}


def test_async_record_replay_and_uid_extension(tmp_path):
    p = tmp_path / "t.jsonl"

    async def go():
        rec = AsyncRecordingTransport(p, inner=httpx.MockTransport(fake_miner))
        async with httpx.AsyncClient(transport=rec) as c:
            req = c.build_request("POST", "http://h:1/forward", json={"numbers": [4, 5]}, headers=SIGNED,
                                  extensions={"tensortape.uid": 42})
            assert (await c.send(req)).json() == {"answer": 9}
        async with httpx.AsyncClient(transport=AsyncReplayTransport(p, simulate_latency=True)) as c:
            r = await c.post("http://h:1/forward", json={"numbers": [4, 5]}, headers=SIGNED)
            return r.json()

    assert asyncio.run(go()) == {"answer": 9}
    assert Tape.load(p).interactions[0].uid == 42


def test_append_vs_overwrite(tmp_path):
    p = tmp_path / "t.jsonl"
    for _ in range(2):
        with httpx.Client(transport=RecordingTransport(p, inner=httpx.MockTransport(fake_miner))) as c:
            c.post("http://h:1/forward", json={"numbers": [1]})
    assert len(Tape.load(p)) == 2
    with httpx.Client(transport=RecordingTransport(p, inner=httpx.MockTransport(fake_miner), overwrite=True)) as c:
        c.post("http://h:1/forward", json={"numbers": [1]})
    assert len(Tape.load(p)) == 1


def test_connect_error_recorded_and_replayed(tmp_path):
    def down(request):
        raise httpx.ConnectError("refused", request=request)

    p = tmp_path / "t.jsonl"
    with httpx.Client(transport=RecordingTransport(p, inner=httpx.MockTransport(down))) as c:
        with pytest.raises(httpx.ConnectError):
            c.post("http://h:1/forward", json={"numbers": [1]})
    assert Tape.load(p).interactions[0].error == "connect"
    with httpx.Client(transport=ReplayTransport(p)) as c:
        with pytest.raises(httpx.ConnectError):
            c.post("http://h:1/forward", json={"numbers": [1]})
