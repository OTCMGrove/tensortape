import json

import pytest

from tensortape import Tape, redact_headers
from tensortape.cassette import REDACTED, decode_body, encode_body, miner_from_headers

from helpers import it, tape


def test_body_roundtrip_json_text_binary():
    assert encode_body(b'{"a": 1}') == {"kind": "json", "data": {"a": 1}}
    assert decode_body(encode_body(b'{"a": 1}')) == b'{"a":1}'
    assert encode_body(b"hello") == {"kind": "text", "data": "hello"}
    raw = bytes(range(256))
    assert encode_body(raw)["kind"] == "b64"
    assert decode_body(encode_body(raw)) == raw
    assert encode_body(None) == {"kind": "none"} == encode_body(b"") and decode_body({"kind": "none"}) == b""


def test_body_truncation_is_flagged():
    enc = encode_body(b'{"big": "' + b"x" * 100 + b'"}', max_bytes=10)
    assert enc["truncated"] is True and enc["kind"] == "text"


def test_redaction_is_case_insensitive():
    h = redact_headers({"X-Bittensor-Signature": "0xabc", "X-Bittensor-Nonce": "1", "Authorization": "Bearer t",
                        "X-Bittensor-Hotkey": "5Abc"})
    assert h["x-bittensor-signature"] == REDACTED
    assert h["x-bittensor-nonce"] == REDACTED
    assert h["authorization"] == REDACTED
    assert h["x-bittensor-hotkey"] == "5Abc"


def test_save_load_roundtrip(tmp_path):
    t = tape(it("m1", {"q": 1}, {"a": 2}), it("m2", {"q": 1}, None, error="timeout"))
    t.meta["subnet"] = 7
    p = tmp_path / "t.jsonl"
    t.save(p)
    back = Tape.load(p)
    assert len(back) == 2 and back.meta == {"subnet": 7}
    assert back.interactions[0].response == {"a": 2}
    assert back.interactions[1].ok is False and back.miners == ["m1", "m2"]


def test_load_errors_are_readable(tmp_path):
    with pytest.raises(ValueError, match="line 2"):
        Tape.loads('{"tensortape": 1}\nnot json\n')
    with pytest.raises(ValueError, match="missing fields"):
        Tape.loads('{"tensortape": 1}\n{"miner": "x"}\n')
    with pytest.raises(ValueError, match="newer"):
        Tape.loads('{"tensortape": 99}\n')


def test_redacted_copy_scrubs_foreign_tapes():
    t = tape(it("m", {}, {"a": 1}, headers={"x-bittensor-signature": "0xdead"}))
    assert t.redacted().interactions[0].request_headers["x-bittensor-signature"] == REDACTED


def test_miner_from_headers():
    assert miner_from_headers({"X-Bittensor-Receiver": "5Miner"}, "fb") == "5Miner"
    assert miner_from_headers({"X-Bittensor-Receiver": "-"}, "fb") == "fb"
    assert miner_from_headers({}, "fb") == "fb"
