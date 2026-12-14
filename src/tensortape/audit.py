"""Offline checks over a tape: copied answers, errors, latency, schema drift."""

from __future__ import annotations

import json
import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any, Optional

from .cassette import REDACTED, Interaction, Tape
from .rescore import _short
from .rescore import _short as _short_hk

SEVERITY_ORDER = {"info": 0, "warn": 1, "error": 2}

#: Headers that must never appear un-redacted in a tape you share.
SENSITIVE = ("x-bittensor-signature", "authorization", "cookie", "x-api-key", "bt_header_dendrite_signature")


@dataclass
class Finding:
    code: str
    severity: str
    title: str
    detail: str
    miners: list[str] = field(default_factory=list)
    data: dict[str, Any] = field(default_factory=dict)


@dataclass
class MinerStats:
    miner: str
    calls: int
    ok: int
    timeouts: int
    connect_errors: int
    http_errors: int
    other_errors: int
    p50_ms: Optional[float]
    p95_ms: Optional[float]

    @property
    def ok_rate(self) -> float:
        return self.ok / self.calls if self.calls else 0.0


@dataclass
class AuditReport:
    stats: list[MinerStats]
    findings: list[Finding]
    interactions: int
    labels: dict[str, str] = field(default_factory=dict)

    def worst(self) -> str:
        if not self.findings:
            return "none"
        return max(self.findings, key=lambda f: SEVERITY_ORDER[f.severity]).severity

    def failed(self, fail_on: str) -> bool:
        if fail_on == "never":
            return False
        return any(SEVERITY_ORDER[f.severity] >= SEVERITY_ORDER[fail_on] for f in self.findings)

    def to_dict(self) -> dict[str, Any]:
        return {
            "interactions": self.interactions,
            "miners": [
                {**s.__dict__, "ok_rate": round(s.ok_rate, 4)} for s in self.stats
            ],
            "findings": [f.__dict__ for f in self.findings],
        }

    def render(self, fmt: str = "text") -> str:
        if fmt == "json":
            return json.dumps(self.to_dict(), indent=2, default=str)
        md = fmt == "md"
        out = [("## " if md else "") + f"tensortape audit: {self.interactions} interactions, {len(self.stats)} miners", ""]
        if md:
            out += ["| miner | calls | ok | timeouts | p50 ms | p95 ms |", "|---|---|---|---|---|---|"]
        else:
            out.append(f"{'miner':<20} {'calls':>5} {'ok%':>6} {'t/o':>4} {'p50 ms':>8} {'p95 ms':>8}")
        for s in self.stats:
            p50 = "-" if s.p50_ms is None else f"{s.p50_ms:.0f}"
            p95 = "-" if s.p95_ms is None else f"{s.p95_ms:.0f}"
            nm = self.labels.get(s.miner) or _short(s.miner)
            if md:
                out.append(f"| {nm} | {s.calls} | {s.ok_rate:.0%} | {s.timeouts} | {p50} | {p95} |")
            else:
                out.append(f"{nm:<20} {s.calls:>5} {s.ok_rate:>6.0%} {s.timeouts:>4} {p50:>8} {p95:>8}")
        out.append("")
        if not self.findings:
            out.append("No findings.")
        for f in self.findings:
            tag = f"[{f.severity.upper()}] {f.code} {f.title}"
            out.append(("- **" + tag + "**: " if md else tag + "\n    ") + f.detail)
        return "\n".join(out)


def _pct(xs: list[float], q: float) -> Optional[float]:
    if not xs:
        return None
    xs = sorted(xs)
    k = (len(xs) - 1) * q
    lo, hi = math.floor(k), math.ceil(k)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def _canon(v: Any) -> str:
    return json.dumps(v, sort_keys=True, default=str, separators=(",", ":"))


def _request_key(it: Interaction) -> str:
    return f"{it.method} {it.path} {_canon(it.request)}"


def audit(
    tape: Tape,
    min_dup_chars: int = 24,
    max_cluster_share: float = 0.5,
    max_error_rate: float = 0.2,
    slow_factor: float = 3.0,
    labels: Optional[dict[str, str]] = None,
) -> AuditReport:
    """Run every check. Thresholds are deliberately conservative.

    * Duplicate answers are only flagged when a *minority* cluster of miners
      (at most *max_cluster_share* of responders) returns byte-identical,
      non-trivial responses. On deterministic tasks honest miners agree, so a
      majority answer is never flagged.
    """
    labels = dict(labels if labels is not None else tape.meta.get("labels") or {})

    def _short(m: str) -> str:  # noqa: F811 - label-aware display name
        return labels.get(m) or _short_hk(m)

    findings: list[Finding] = []
    by_miner: dict[str, list[Interaction]] = defaultdict(list)
    for it in tape:
        by_miner[it.miner].append(it)

    # ---- per-miner stats ------------------------------------------------
    stats: list[MinerStats] = []
    for m, its in by_miner.items():
        lat = [i.latency_ms for i in its if i.ok and i.latency_ms is not None]
        stats.append(
            MinerStats(
                miner=m,
                calls=len(its),
                ok=sum(i.ok for i in its),
                timeouts=sum(i.error == "timeout" for i in its),
                connect_errors=sum(i.error == "connect" for i in its),
                http_errors=sum(i.error is None and not i.ok for i in its),
                other_errors=sum(i.error == "error" for i in its),
                p50_ms=_pct(lat, 0.5),
                p95_ms=_pct(lat, 0.95),
            )
        )
    stats.sort(key=lambda s: _short(s.miner))

    # ---- TT001 copied / duplicated answers --------------------------------
    pair_hits: Counter[tuple[str, str]] = Counter()
    pair_shared: Counter[tuple[str, str]] = Counter()
    by_req: dict[str, list[Interaction]] = defaultdict(list)
    for it in tape:
        by_req[_request_key(it)].append(it)
    for _, its in by_req.items():
        ok = [i for i in its if i.ok and i.response not in (None, "", {}, [])]
        miners = sorted({i.miner for i in ok})
        for a_i, a in enumerate(miners):
            for b in miners[a_i + 1 :]:
                pair_shared[(a, b)] += 1
        clusters: dict[str, set[str]] = defaultdict(set)
        for i in ok:
            c = _canon(i.response)
            if len(c) >= min_dup_chars:
                clusters[c].add(i.miner)
        for c, ms in clusters.items():
            if len(ms) < 2 or len(ms) > max_cluster_share * len(miners):
                continue
            ms_sorted = sorted(ms)
            for a_i, a in enumerate(ms_sorted):
                for b in ms_sorted[a_i + 1 :]:
                    pair_hits[(a, b)] += 1
    for (a, b), hits in sorted(pair_hits.items(), key=lambda kv: -kv[1]):
        shared = pair_shared[(a, b)]
        if hits >= 2 and hits / shared >= 0.5:
            findings.append(
                Finding(
                    "TT001",
                    "warn",
                    "identical answers from different miners",
                    f"{_short(a)} and {_short(b)} returned byte-identical non-trivial responses on "
                    f"{hits}/{shared} shared requests while most other miners answered differently. "
                    "Typical of answer copying, a proxy, or one operator running several hotkeys.",
                    [a, b],
                    {"identical": hits, "shared_requests": shared},
                )
            )

    # ---- TT002 error rate ------------------------------------------------
    for s in stats:
        err = 1 - s.ok_rate
        if s.calls >= 3 and err > max_error_rate:
            findings.append(
                Finding(
                    "TT002",
                    "error" if err >= 0.5 else "warn",
                    "high failure rate",
                    f"{_short(s.miner)} failed {s.calls - s.ok}/{s.calls} calls "
                    f"(timeouts {s.timeouts}, connect {s.connect_errors}, HTTP errors {s.http_errors}, other {s.other_errors}).",
                    [s.miner],
                    {"error_rate": round(err, 4)},
                )
            )

    # ---- TT003 slow miners ----------------------------------------------
    p50s = [s.p50_ms for s in stats if s.p50_ms is not None]
    fleet = _pct(p50s, 0.5) if p50s else None
    if fleet and len(p50s) >= 3:
        for s in stats:
            if s.p50_ms is not None and s.p50_ms > slow_factor * fleet:
                findings.append(
                    Finding(
                        "TT003",
                        "warn",
                        "slow miner",
                        f"{_short(s.miner)} median latency {s.p50_ms:.0f} ms is {s.p50_ms / fleet:.1f}x the fleet median ({fleet:.0f} ms).",
                        [s.miner],
                        {"p50_ms": s.p50_ms, "fleet_p50_ms": fleet},
                    )
                )

    # ---- TT004 schema drift ---------------------------------------------
    by_path: dict[str, list[Interaction]] = defaultdict(list)
    for it in tape:
        if it.ok and isinstance(it.response, dict):
            by_path[f"{it.method} {it.path}"].append(it)
    for route, its in by_path.items():
        shapes = Counter(tuple(sorted(i.response.keys())) for i in its)
        if len(shapes) < 2:
            continue
        majority, _ = shapes.most_common(1)[0]
        odd = sorted({i.miner for i in its if tuple(sorted(i.response.keys())) != majority})
        findings.append(
            Finding(
                "TT004",
                "warn",
                "response schema drift",
                f"{route}: {len(odd)} miner(s) return different JSON fields than the majority {list(majority)}: "
                + ", ".join(_short(m) for m in odd[:5])
                + (" ..." if len(odd) > 5 else ""),
                odd,
                {"shapes": {",".join(k): v for k, v in shapes.items()}},
            )
        )

    # ---- TT005 empty successes -----------------------------------------
    for m, its in by_miner.items():
        empty = sum(1 for i in its if i.ok and i.response in (None, "", {}, []))
        if empty and empty >= max(1, len(its) // 4):
            findings.append(
                Finding("TT005", "warn", "empty successful responses",
                        f"{_short(m)} returned 2xx with an empty body on {empty}/{len(its)} calls.", [m], {"empty": empty})
            )

    # ---- TT006 secrets in tape ------------------------------------------
    leaked: Counter[str] = Counter()
    for it in tape:
        for hdrs in (it.request_headers, it.response_headers):
            for k, v in hdrs.items():
                if k.lower() in SENSITIVE and v != REDACTED:
                    leaked[k.lower()] += 1
    if leaked:
        findings.append(
            Finding("TT006", "error", "sensitive headers not redacted",
                    "Tape contains un-redacted " + ", ".join(f"{k} (x{n})" for k, n in leaked.items())
                    + ". Run 'tensortape redact' before sharing it.", [], dict(leaked))
        )

    # ---- TT007 uneven sampling -----------------------------------------
    if len(stats) >= 3:
        mean_calls = sum(s.calls for s in stats) / len(stats)
        rare = [s for s in stats if s.calls < 0.5 * mean_calls]
        if rare:
            findings.append(
                Finding("TT007", "info", "uneven miner sampling",
                        f"{len(rare)} miner(s) were queried less than half as often as average ({mean_calls:.1f} calls); "
                        "their scores are noisier.", [s.miner for s in rare], {"mean_calls": mean_calls})
            )

    findings.sort(key=lambda f: (-SEVERITY_ORDER[f.severity], f.code))
    return AuditReport(stats, findings, len(tape), labels)
