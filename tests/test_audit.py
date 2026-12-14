from tensortape import audit
from tensortape.cassette import REDACTED

from helpers import it, tape

LONG = "a long free-text explanation that should differ per miner"


def codes(rep):
    return {f.code for f in rep.findings}


def fleet(n_requests=4):
    items = []
    for q in range(n_requests):
        for m in ("h1", "h2", "h3", "h4"):
            items.append(it(m, {"q": q}, {"a": q, "text": f"{m} {LONG} {q}"}, latency=50))
        items.append(it("copy", {"q": q}, {"a": q, "text": f"h1 {LONG} {q}"}, latency=55))
    return items


def test_copy_detected_and_majority_not_flagged():
    rep = audit(tape(*fleet()))
    tt1 = [f for f in rep.findings if f.code == "TT001"]
    assert len(tt1) == 1 and set(tt1[0].miners) == {"copy", "h1"}
    # deterministic task: everybody agrees -> nothing flagged
    same = [it(m, {"q": q}, {"answer": q, "proof": LONG}) for q in range(4) for m in ("a", "b", "c", "d")]
    assert "TT001" not in codes(audit(tape(*same)))


def test_failures_slow_drift_empty():
    items = fleet()
    items += [it("flaky", {"q": q}, None, error="timeout") for q in range(3)] + [it("flaky", {"q": 9}, {"a": 1, "text": "x"})]
    items += [it("slow", {"q": q}, {"a": q, "text": "slow " + str(q)}, latency=900) for q in range(4)]
    items += [it("old", {"q": q}, {"result": q}) for q in range(4)]
    items += [it("empty", {"q": q}, {}) for q in range(4)]
    rep = audit(tape(*items))
    c = codes(rep)
    assert {"TT002", "TT003", "TT004", "TT005"} <= c
    assert rep.failed("warn") and rep.failed("error") and not rep.failed("never")
    stats = {s.miner: s for s in rep.stats}
    assert stats["flaky"].timeouts == 3 and stats["flaky"].ok == 1


def test_leaked_secret_header_is_an_error():
    bad = it("m", {"q": 1}, {"a": 1}, headers={"x-bittensor-signature": "0xabc"})
    good = it("m", {"q": 2}, {"a": 1}, headers={"x-bittensor-signature": REDACTED})
    rep = audit(tape(bad, good))
    f = [f for f in rep.findings if f.code == "TT006"]
    assert f and f[0].severity == "error" and f[0].data == {"x-bittensor-signature": 1}


def test_render_formats():
    rep = audit(tape(*fleet()))
    assert "TT001" in rep.render() and "| miner |" in rep.render("md")
    assert '"findings"' in rep.render("json")
    assert audit(tape()).render().endswith("No findings.")
