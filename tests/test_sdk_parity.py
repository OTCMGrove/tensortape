"""tensortape's weight math must match what the bittensor SDK puts on chain."""

import random

import pytest

sdk = pytest.importorskip("bittensor.intents.weights")

from tensortape import quantize_u16, to_weights  # noqa: E402
from tensortape.rescore import _clip_fallback  # noqa: E402


@pytest.mark.parametrize("seed", range(200))
def test_clip_and_quantize_match_sdk(seed):
    rng = random.Random(seed)
    n = rng.randint(2, 40)
    vals = [rng.choice([0.0, rng.random(), rng.random() ** 4 * 100]) for _ in range(n)]
    if sum(vals) == 0:
        vals[0] = 1.0
    limit = rng.choice([0.05, 0.1, 0.2, 0.5, 0.9, 1.0])
    keys = [str(i) for i in range(n)]
    ours = to_weights(dict(zip(keys, vals)), max_weight=limit)
    theirs = sdk.clip_to_max_weight(vals, limit) if limit < 1 else [v / sum(vals) for v in vals]
    for k, t in zip(keys, theirs):
        assert ours[k] == pytest.approx(t, abs=1e-12)  # SDK path: exact
    if limit < 1:  # the pure-Python port is identical
        total = sum(vals)
        fb = _clip_fallback({k: v / total for k, v in zip(keys, vals)}, limit)
        for k, t in zip(keys, theirs):
            assert fb[k] == pytest.approx(t, abs=1e-12)
    q = quantize_u16(ours)
    uids, u16 = sdk.normalize(list(range(n)), [ours[k] for k in keys])
    assert {str(u): v for u, v in zip(uids, u16)} == {k: v for k, v in q.items() if v}
