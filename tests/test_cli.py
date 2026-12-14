import json

import pytest

from tensortape import Tape
from tensortape.cli import main

from helpers import it, tape

REWARDS = """
def v1(req, resp, it):
    return 1.0 if resp else 0.0

def v2(req, resp, it):
    return (1.0 if resp else 0.0) * (1 - it.latency_ms / 1000)
"""


@pytest.fixture
def files(tmp_path):
    t = tape(it("a", {"q": 1}, {"r": 1}, latency=100), it("b", {"q": 1}, {"r": 1}, latency=800),
             it("c", {"q": 1}, None, error="timeout", headers={"authorization": "Bearer secret"}))
    p = tmp_path / "t.jsonl"
    t.save(p)
    r = tmp_path / "rewards.py"
    r.write_text(REWARDS)
    return p, r


def test_info_and_audit(files, capsys):
    p, _ = files
    assert main(["info", str(p)]) == 0
    assert "3 interactions, 3 miners" in capsys.readouterr().out
    assert main(["info", str(p), "-f", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] == 2
    assert main(["audit", str(p)]) == 0
    assert main(["audit", str(p), "--fail-on", "error"]) == 1  # leaked authorization header
    assert "TT006" in capsys.readouterr().out


def test_redact_then_audit_passes(files, tmp_path):
    p, _ = files
    out = tmp_path / "clean.jsonl"
    assert main(["redact", str(p), "-o", str(out)]) == 0
    assert "Bearer secret" not in out.read_text()
    assert main(["audit", str(out), "--fail-on", "error"]) == 0


def test_rescore_and_ci_gate(files, capsys):
    p, r = files
    assert main(["rescore", str(p), "--old", f"{r}:v1", "--new", f"{r}:v2"]) == 0
    out = capsys.readouterr().out
    assert "Emission share that moves" in out
    assert main(["rescore", str(p), "--old", f"{r}:v1", "--new", f"{r}:v2", "--max-shift", "1"]) == 1
    assert main(["rescore", str(p), "--old", f"{r}:v1", "--new", f"{r}:v2", "-f", "json"]) == 0


def test_errors_are_friendly(tmp_path, files):
    p, r = files
    with pytest.raises(SystemExit, match="no such tape"):
        main(["info", str(tmp_path / "missing.jsonl")])
    with pytest.raises(SystemExit, match="cannot load reward"):
        main(["rescore", str(p), "--old", f"{r}:nope", "--new", f"{r}:v2"])


def test_serve_runs_for_duration(files, capsys):
    p, _ = files
    assert main(["serve", str(p), "--port", "0", "--duration", "0.1"]) == 0
    assert "endpoints" in capsys.readouterr().out
