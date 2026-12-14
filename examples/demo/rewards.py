"""Two versions of the demo subnet's reward function.

v1 pays for correctness only. v2 also pays for speed and an explanation.
`tensortape rescore` shows what switching from v1 to v2 does to every miner's
weight, using real recorded answers instead of guesses.
"""

from __future__ import annotations

from typing import Any


def _correct(request: Any, response: Any) -> bool:
    return isinstance(response, dict) and response.get("answer") == sum(request["numbers"])


def reward_v1(request: Any, response: Any, interaction: Any) -> float:
    return 1.0 if _correct(request, response) else 0.0


def reward_v2(request: Any, response: Any, interaction: Any) -> float:
    if not _correct(request, response):
        return 0.0
    latency = (interaction.latency_ms or 1000.0) if interaction is not None else 1000.0
    speed = max(0.0, 1.0 - latency / 1000.0)
    has_explanation = bool(str(response.get("explanation", "")).strip())
    return (0.6 + 0.4 * speed) * (1.0 if has_explanation else 0.5)
