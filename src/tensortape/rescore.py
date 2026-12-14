"""Rescore a tape with two reward functions and compare the resulting weights.

A reward function has the signature::

    def reward(request, response, interaction) -> float

*request*/*response* are the decoded bodies (dict for JSON). *response* is
None when the call failed (timeout, connection error, non-2xx). The full
:class:`~tensortape.cassette.Interaction` is passed for latency, status, miner
hotkey, etc.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import math
from itertools import accumulate
import os
import sys
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Mapping, Optional

from .cassette import Interaction, Tape

RewardFn = Callable[[Any, Any, Interaction], float]
U16_MAX = 65535

try:  # use the SDK's own clip when available (bittensor >= 11)
    from bittensor.intents.weights import clip_to_max_weight as _sdk_clip
except Exception:  # pragma: no cover - depends on the environment
    _sdk_clip = None


def load_reward(spec: str) -> RewardFn:
    """Load ``"package.module:function"`` or ``"path/to/file.py:function"``."""
    if ":" not in spec:
        raise ValueError(f"reward spec must look like 'module:function' or 'file.py:function', got {spec!r}")
    target, _, name = spec.rpartition(":")
    if target.endswith(".py") or os.sep in target or "/" in target:
        path = os.path.abspath(target)
        if not os.path.exists(path):
            raise FileNotFoundError(path)
        mod_name = f"_tensortape_reward_{abs(hash(path))}"
        s = importlib.util.spec_from_file_location(mod_name, path)
        if s is None or s.loader is None:
            raise ImportError(f"cannot import {path}")
        module = importlib.util.module_from_spec(s)
        sys.modules[mod_name] = module
        s.loader.exec_module(module)
    else:
        if os.getcwd() not in sys.path:
            sys.path.insert(0, os.getcwd())
        module = importlib.import_module(target)
    fn = getattr(module, name, None)
    if not callable(fn):
        raise AttributeError(f"{spec}: {name!r} is not a callable in {target}")
    return fn


def to_weights(scores: Mapping[str, float], max_weight: Optional[float] = None) -> dict[str, float]:
    """Normalise scores to weights that sum to 1 (negatives and NaN become 0).

    With *max_weight* (the subnet's ``max_weight_limit`` as a fraction), no
    miner gets more than that share. This is exactly the SDK's
    ``bittensor.intents.weights.clip_to_max_weight`` (verified in
    tests/test_sdk_parity.py), including its uniform fallback when the cap is
    impossible to satisfy. The SDK function is used when installed; otherwise
    an identical pure-Python port.
    """
    clean = {k: (v if isinstance(v, (int, float)) and math.isfinite(v) and v > 0 else 0.0) for k, v in scores.items()}
    total = sum(clean.values())
    if total <= 0:
        return {k: 0.0 for k in clean}
    w = {k: v / total for k, v in clean.items()}
    if max_weight is None or max_weight >= 1:
        return w
    if max_weight <= 0:
        raise ValueError("max_weight must be in (0, 1]")
    if _sdk_clip is not None:
        # Exact parity with what the SDK will put on chain.
        keys = list(w)
        return dict(zip(keys, (float(x) for x in _sdk_clip([w[k] for k in keys], max_weight))))
    return _clip_fallback(w, max_weight)


def _clip_fallback(w: dict[str, float], max_weight: float) -> dict[str, float]:
    """Pure-Python port of the SDK's max-weight clip (bittensor v11
    intents.weights.clip_to_max_weight, MIT) so results are identical even
    when the SDK is not installed."""
    keys = list(w)
    weights = [w[k] for k in keys]
    n = len(weights)
    total = float(sum(weights))
    if n * max_weight <= 1:
        return {k: 1.0 / n for k in keys}
    estimation = sorted(x / total for x in weights)
    if estimation[-1] <= max_weight:
        return {k: x / total for k, x in zip(keys, weights)}
    epsilon = 1e-7
    cumsum = list(accumulate(estimation))
    n_values = sum(
        1 for i, e in enumerate(estimation) if e / ((n - i - 1) * e + cumsum[i] + epsilon) < max_weight
    )
    cutoff = (max_weight * cumsum[n_values - 1] - epsilon) / (1 - max_weight * (n - n_values)) * total
    clipped = [min(float(x), cutoff) for x in weights]
    ct = sum(clipped)
    return {k: x / ct for k, x in zip(keys, clipped)}


def quantize_u16(weights: Mapping[str, float]) -> dict[str, int]:
    """Scale so the largest weight is 65535 and round - the u16 encoding
    validators put on chain (same as SDK v11
    ``intents.weights.normalize``, which also drops zero entries)."""
    top = max(weights.values(), default=0.0)
    if top <= 0:
        return {k: 0 for k in weights}
    return {k: int(round(v / top * U16_MAX)) for k, v in weights.items()}


def _ranks(values: list[float]) -> list[float]:
    order = sorted(range(len(values)), key=lambda i: -values[i])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        avg = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[order[k]] = avg
        i = j + 1
    return ranks


def competition_ranks(values: list[float]) -> list[int]:
    """1 + number of strictly larger values ("1224" ranking), for display."""
    return [1 + sum(1 for w in values if w > v + 1e-12) for v in values]


def spearman(a: list[float], b: list[float]) -> Optional[float]:
    if len(a) != len(b) or len(a) < 2:
        return None
    ra, rb = _ranks(a), _ranks(b)
    ma, mb = sum(ra) / len(ra), sum(rb) / len(rb)
    cov = sum((x - ma) * (y - mb) for x, y in zip(ra, rb))
    va = math.sqrt(sum((x - ma) ** 2 for x in ra))
    vb = math.sqrt(sum((y - mb) ** 2 for y in rb))
    if va == 0 or vb == 0:
        return None
    return cov / (va * vb)


@dataclass
class MinerRow:
    miner: str
    uid: Optional[int]
    calls: int
    old_score: float
    new_score: float
    old_weight: float
    new_weight: float
    old_rank: int
    new_rank: int
    old_u16: int = 0
    new_u16: int = 0

    @property
    def delta(self) -> float:
        return self.new_weight - self.old_weight


@dataclass
class RescoreReport:
    rows: list[MinerRow]
    old_name: str
    new_name: str
    aggregate: str
    interactions: int
    l1_shift: float
    spearman: Optional[float]
    reward_errors: dict[str, int] = field(default_factory=dict)
    #: optional hotkey -> human label (from the tape header's "labels")
    labels: dict[str, str] = field(default_factory=dict)

    def name(self, miner: str) -> str:
        return self.labels.get(miner) or _short(miner)

    @property
    def gainers(self) -> list[MinerRow]:
        return sorted([r for r in self.rows if r.delta > 1e-9], key=lambda r: -r.delta)

    @property
    def losers(self) -> list[MinerRow]:
        return sorted([r for r in self.rows if r.delta < -1e-9], key=lambda r: r.delta)

    @property
    def zeroed(self) -> list[MinerRow]:
        return [r for r in self.rows if r.old_weight > 0 and r.new_weight == 0]

    def to_dict(self) -> dict[str, Any]:
        return {
            "old": self.old_name,
            "new": self.new_name,
            "aggregate": self.aggregate,
            "interactions": self.interactions,
            "l1_shift": round(self.l1_shift, 6),
            "emission_moved_pct": round(self.l1_shift * 50, 3),
            "spearman": None if self.spearman is None else round(self.spearman, 6),
            "reward_errors": self.reward_errors,
            "miners": [
                {
                    "miner": r.miner,
                    "label": self.labels.get(r.miner),
                    "uid": r.uid,
                    "calls": r.calls,
                    "old_score": round(r.old_score, 6),
                    "new_score": round(r.new_score, 6),
                    "old_weight": round(r.old_weight, 6),
                    "new_weight": round(r.new_weight, 6),
                    "delta": round(r.delta, 6),
                    "old_rank": r.old_rank,
                    "new_rank": r.new_rank,
                    "old_u16": r.old_u16,
                    "new_u16": r.new_u16,
                }
                for r in self.rows
            ],
        }

    def render(self, fmt: str = "text") -> str:
        if fmt == "json":
            return json.dumps(self.to_dict(), indent=2)
        md = fmt == "md"
        out: list[str] = []
        head = f"Rescore: {self.old_name}  ->  {self.new_name}   ({self.interactions} interactions, aggregate={self.aggregate})"
        out.append(f"## {head}" if md else head)
        out.append("")
        cols = ["miner", "calls", "old w", "new w", "delta", "rank"]
        if md:
            out.append("| " + " | ".join(cols) + " |")
            out.append("|" + "---|" * len(cols))
        else:
            out.append(f"{'miner':<20} {'calls':>5} {'old w':>8} {'new w':>8} {'delta':>8}  rank")
        for r in self.rows:
            name = self.name(r.miner)
            rank = f"{r.old_rank} -> {r.new_rank}"
            if md:
                out.append(f"| {name} | {r.calls} | {r.old_weight:.4f} | {r.new_weight:.4f} | {r.delta:+.4f} | {rank} |")
            else:
                out.append(f"{name:<20} {r.calls:>5} {r.old_weight:>8.4f} {r.new_weight:>8.4f} {r.delta:>+8.4f}  {rank}")
        out.append("")
        sp = "n/a" if self.spearman is None else f"{self.spearman:.3f}"
        out.append(f"Emission share that moves: {self.l1_shift * 50:.1f}%   rank correlation (Spearman): {sp}")
        if self.gainers:
            g = self.gainers[0]
            out.append(f"Biggest winner: {self.name(g.miner)} ({g.delta:+.4f})")
        if self.losers:
            lo = self.losers[0]
            out.append(f"Biggest loser:  {self.name(lo.miner)} ({lo.delta:+.4f})")
        if self.zeroed:
            out.append("Drop to zero weight: " + ", ".join(self.name(r.miner) for r in self.zeroed))
        if any(self.reward_errors.values()):
            out.append(f"Reward function exceptions (scored as 0): {self.reward_errors}")
        return "\n".join(out)


def _short(hk: str, n: int = 20) -> str:
    return hk if len(hk) <= n else hk[:8] + "..." + hk[-8:]


def score_tape(
    tape: Tape,
    fn: RewardFn,
    aggregate: str = "mean",
    alpha: float = 0.1,
) -> tuple[dict[str, float], dict[str, int], int]:
    """Per-miner aggregate score, call counts, and number of reward exceptions."""
    if aggregate not in ("mean", "sum", "ema"):
        raise ValueError("aggregate must be one of: mean, sum, ema")
    sums: dict[str, float] = {}
    counts: dict[str, int] = {}
    ema: dict[str, float] = {}
    errors = 0
    for it in tape:
        try:
            r = float(fn(it.request, it.response if it.ok else None, it))
            if not math.isfinite(r):
                raise ValueError("non-finite reward")
        except Exception:
            errors += 1
            r = 0.0
        sums[it.miner] = sums.get(it.miner, 0.0) + r
        counts[it.miner] = counts.get(it.miner, 0) + 1
        # Same update rule as the subnet template's moving average.
        ema[it.miner] = alpha * r + (1 - alpha) * ema.get(it.miner, 0.0)
    if aggregate == "sum":
        scores = sums
    elif aggregate == "ema":
        scores = ema
    else:
        scores = {k: sums[k] / counts[k] for k in sums}
    return scores, counts, errors


def rescore(
    tape: Tape,
    old: RewardFn,
    new: RewardFn,
    aggregate: str = "mean",
    alpha: float = 0.1,
    max_weight: Optional[float] = None,
    old_name: str = "old",
    new_name: str = "new",
    labels: Optional[Mapping[str, str]] = None,
) -> RescoreReport:
    so, counts, eo = score_tape(tape, old, aggregate, alpha)
    sn, _, en = score_tape(tape, new, aggregate, alpha)
    wo, wn = to_weights(so, max_weight), to_weights(sn, max_weight)
    qo, qn = quantize_u16(wo), quantize_u16(wn)
    miners = list(counts)
    ro = dict(zip(miners, competition_ranks([wo[m] for m in miners])))
    rn = dict(zip(miners, competition_ranks([wn[m] for m in miners])))
    uids: dict[str, Optional[int]] = {}
    for it in tape:
        if it.uid is not None:
            uids.setdefault(it.miner, it.uid)
    rows = [
        MinerRow(m, uids.get(m), counts[m], so[m], sn[m], wo[m], wn[m], int(ro[m]), int(rn[m]), qo[m], qn[m])
        for m in miners
    ]
    rows.sort(key=lambda r: (-r.new_weight, r.miner))
    return RescoreReport(
        rows=rows,
        old_name=old_name,
        new_name=new_name,
        aggregate=aggregate,
        interactions=len(tape),
        l1_shift=sum(abs(wn[m] - wo[m]) for m in miners),
        spearman=spearman([wo[m] for m in miners], [wn[m] for m in miners]),
        reward_errors={"old": eo, "new": en},
        labels=dict(labels if labels is not None else tape.meta.get("labels") or {}),
    )
