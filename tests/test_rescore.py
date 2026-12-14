import math

import pytest

from tensortape import quantize_u16, rescore, to_weights
from tensortape.rescore import load_reward, score_tape, spearman

from helpers import it, tape


def test_to_weights_normalises_and_cleans():
    w = to_weights({"a": 3, "b": 1, "c": -5, "d": float("nan")})
    assert w == {"a": 0.75, "b": 0.25, "c": 0.0, "d": 0.0}
    assert to_weights({"a": 0, "b": 0}) == {"a": 0.0, "b": 0.0}


def test_max_weight_cap_redistributes():
    w = to_weights({"a": 90, "b": 5, "c": 5}, max_weight=0.5)
    assert w["a"] == pytest.approx(0.5, abs=1e-5) and w["b"] == pytest.approx(0.25, abs=1e-5)
    assert sum(w.values()) == pytest.approx(1) and w["a"] <= 0.5
    # impossible cap -> uniform (same fallback as the SDK)
    assert to_weights({"a": 9, "b": 1, "c": 0}, max_weight=0.3) == {"a": 1 / 3, "b": 1 / 3, "c": 1 / 3}
    with pytest.raises(ValueError):
        to_weights({"a": 1}, max_weight=0)


def test_quantize_u16_max_upscale():
    assert quantize_u16({"a": 0.5, "b": 0.25, "c": 0}) == {"a": 65535, "b": 32768, "c": 0}
    assert quantize_u16({"a": 0.0}) == {"a": 0}


def test_spearman():
    assert spearman([1, 2, 3], [1, 2, 3]) == pytest.approx(1)
    assert spearman([1, 2, 3], [3, 2, 1]) == pytest.approx(-1)
    assert spearman([1, 1, 1], [1, 2, 3]) is None


def correct(req, resp, inter):
    return 1.0 if resp and resp.get("a") == req["q"] * 2 else 0.0


def fast(req, resp, inter):
    return correct(req, resp, inter) * (1 - inter.latency_ms / 1000)


def test_rescore_report():
    t = tape(it("fast", {"q": 1}, {"a": 2}, latency=100), it("slow", {"q": 1}, {"a": 2}, latency=900),
             it("bad", {"q": 1}, {"a": 3}, latency=10), it("dead", {"q": 1}, None, error="timeout"))
    rep = rescore(t, correct, fast)
    rows = {r.miner: r for r in rep.rows}
    assert rows["fast"].old_weight == pytest.approx(0.5) and rows["fast"].new_weight == pytest.approx(0.9)
    assert rows["slow"].new_weight == pytest.approx(0.1)
    assert rep.l1_shift == pytest.approx(0.8)
    assert rep.gainers[0].miner == "fast" and rep.losers[0].miner == "slow"
    assert rows["fast"].new_u16 == 65535
    text = rep.render()
    assert "Emission share that moves: 40.0%" in text
    assert '"l1_shift": 0.8' in rep.render("json")
    assert "| miner |" in rep.render("md")


def test_reward_exceptions_count_as_zero_and_ema():
    def broken(req, resp, inter):
        raise RuntimeError("bug")

    t = tape(it("a", {"q": 1}, {"a": 2}), it("a", {"q": 1}, {"a": 2}))
    scores, counts, errors = score_tape(t, broken)
    assert scores == {"a": 0.0} and errors == 2
    ema, _, _ = score_tape(t, correct, aggregate="ema", alpha=0.5)
    assert ema["a"] == pytest.approx(0.75)
    with pytest.raises(ValueError):
        score_tape(t, correct, aggregate="median")


def test_load_reward_from_file_and_module(tmp_path):
    f = tmp_path / "r.py"
    f.write_text("def r(req, resp, it):\n    return 1.0\n")
    assert load_reward(f"{f}:r")(None, None, None) == 1.0
    assert load_reward("math:sqrt")(4) == 2
    with pytest.raises(ValueError):
        load_reward("nocolon")
    with pytest.raises(AttributeError):
        load_reward(f"{f}:missing")


def test_labels_and_competition_ranks():
    from tensortape.rescore import competition_ranks

    assert competition_ranks([0.4, 0.4, 0.2]) == [1, 1, 3]
    t = tape(it("5Long", {"q": 1}, {"a": 2}, latency=100), it("5Other", {"q": 1}, {"a": 2}, latency=500))
    t.meta["labels"] = {"5Long": "alpha"}
    rep = rescore(t, correct, fast)
    text = rep.render()
    assert "alpha" in text and "5Other" in text and "1 -> 1" in text
