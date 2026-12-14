import pytest

from tensortape import Matcher

from helpers import it, tape


def test_exact_body_match_and_single_use():
    m = Matcher(tape(it("a", {"q": 1}, {"r": 1}), it("a", {"q": 2}, {"r": 2})))
    assert m.find("POST", "/forward", "a", {"q": 2}).response == {"r": 2}
    assert m.find("post", "/forward", "a", {"q": 2}) is None  # used up
    assert len(m.unused) == 1


def test_ignore_keys_and_nested_paths():
    m = Matcher(tape(it("a", {"q": 1, "meta": {"ts": 1, "id": "x"}}, {"r": 1})), ignore_body_keys=["meta.ts"])
    assert m.find("POST", "/forward", "a", {"q": 1, "meta": {"ts": 999, "id": "x"}}) is not None


def test_ordered_playback_without_body():
    m = Matcher(tape(it("a", {"q": 1}, {"r": 1}), it("a", {"q": 2}, {"r": 2}), it("b", {"q": 1}, {"r": 9})),
                match_on=("method", "path", "miner"))
    assert m.find("POST", "/forward", "a", {"random": 1}).response == {"r": 1}
    assert m.find("POST", "/forward", "a", {"random": 2}).response == {"r": 2}
    assert m.find("POST", "/forward", "a", {"random": 3}) is None


def test_allow_repeats():
    m = Matcher(tape(it("a", {"q": 1}, {"r": 1})), allow_repeats=True)
    assert m.find("POST", "/forward", "a", {"q": 1}) is m.find("POST", "/forward", "a", {"q": 1})


def test_invalid_match_field():
    with pytest.raises(ValueError, match="unknown match field"):
        Matcher(tape(), match_on=("method", "headers"))
