"""tensortape: record, replay, audit and rescore Bittensor miner traffic.

Bittensor SDK v11 removed Axon/Dendrite/Synapse; validators now talk to miners
over plain HTTP signed with ``bt.http_auth``. tensortape captures that traffic
into a portable "tape" (JSON Lines) so you can:

* replay it in tests with no network, no chain and no TAO,
* serve it back as a fake miner fleet for validators written in any language,
* audit it for copied answers, errors, latency and schema drift,
* rescore it with a new reward function and see who would win or lose
  *before* you ship the change.
"""

from .cassette import Interaction, Tape, redact_headers, DEFAULT_REDACT_HEADERS
from .matching import Matcher
from .rescore import rescore, RescoreReport, to_weights, quantize_u16
from .audit import audit, AuditReport, Finding

__all__ = [
    "Interaction",
    "Tape",
    "redact_headers",
    "DEFAULT_REDACT_HEADERS",
    "Matcher",
    "rescore",
    "RescoreReport",
    "to_weights",
    "quantize_u16",
    "audit",
    "AuditReport",
    "Finding",
]

__version__ = "0.1.0"
