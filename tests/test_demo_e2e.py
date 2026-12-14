"""End-to-end: real btauth/1 signing (if bittensor is installed), real HTTP,
record -> kill miners -> replay offline -> audit -> rescore."""

import json

import pytest

import fleet as demo_fleet
import validator as demo_validator
from rewards import reward_v1, reward_v2
from tensortape import Tape, audit, rescore


def test_demo_end_to_end(tmp_path):
    tape_path = tmp_path / "run.jsonl"
    mg = tmp_path / "mg.json"
    with demo_fleet.Fleet() as f:
        mg.write_text(json.dumps(f.metagraph))
        live = demo_validator.main(["--metagraph", str(mg), "--rounds", "6", "--record", str(tape_path)])
    names = {n["hotkey"]: n["name"] for n in f.metagraph}

    # miners are gone; the replay must reproduce the live scores exactly
    replayed = demo_validator.main(["--metagraph", str(mg), "--rounds", "6", "--replay", str(tape_path)])
    assert replayed == live

    t = Tape.load(tape_path)
    assert len(t) == 6 * 7
    if demo_fleet.HAVE_BT:
        # requests really were signed, and the signature never reached disk
        assert all(i.ok or i.error or i.status != 401 for i in t)
        assert "x-bittensor-signature" in t.interactions[0].request_headers
        assert t.interactions[0].request_headers["x-bittensor-signature"] == "<redacted>"

    rep = audit(t)
    by_code = {}
    for fnd in rep.findings:
        by_code.setdefault(fnd.code, set()).update(names.get(m, m) for m in fnd.miners)
    assert by_code["TT001"] == {"copycat", "honest-a"}
    assert "flaky" in by_code["TT002"] and "slow" in by_code["TT002"]
    assert "flaky" in by_code["TT004"]

    rs = rescore(t, reward_v1, reward_v2)
    rows = {names[r.miner]: r for r in rs.rows}
    assert rows["lazy"].new_weight == 0 and rows["flaky"].new_weight == 0
    assert rows["slow"].delta < 0 and rows["honest-a"].delta > 0


def test_bundled_sample_tape_replays_offline():
    """Works with or without the bittensor SDK: no network, no keys."""
    from pathlib import Path

    tapes = Path(__file__).resolve().parents[1] / "examples" / "demo" / "tapes"
    scores = demo_validator.main(["--metagraph", str(tapes / "sample_metagraph.json"), "--rounds", "12",
                                  "--replay", str(tapes / "sample.jsonl")])
    names = {n["hotkey"]: n["name"] for n in json.loads((tapes / "sample_metagraph.json").read_text())}
    by_name = {names[k]: v for k, v in scores.items()}
    assert by_name["honest-a"] == 1.0 and by_name["lazy"] == 0.0
    assert abs(by_name["slow"] - 8 / 12) < 1e-9
