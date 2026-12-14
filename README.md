# tensortape

**Record, replay, audit and rescore Bittensor validator → miner traffic.**
A VCR for subnets, built for the SDK v11 world (`bt.http_auth` / btauth/1 over plain HTTP).

License: MIT · Python ≥ 3.10 · core has **zero dependencies**

> Hackathon disclosure: tensortape was written from scratch for the **2026 Bittensor Global Hackathon** (HackQuest),
> Track 2 – Developer Tools & Infrastructure. First commit: 14 Dec 2026. No pre-existing code.

---

![tensortape demo: audit finds a copycat, rescore shows what a reward change does](docs/media/demo.gif)

*Real terminal output, recorded from `./demo.sh`. Full silent demo video: see the hackathon submission.*

## Why

Bittensor SDK v11 removed `Axon`, `Dendrite`, `Synapse` and `MockSubtensor`. Validators now talk to miners with
their own HTTP client (the migration guide recommends httpx) and sign requests with `bt.http_auth.sign`.
That leaves subnet teams with three everyday problems and no tool for them:

1. **Testing a validator needs live miners.** Unit tests either hit the network or use hand-written fakes that
   drift from what real miners send.
2. **Changing the reward function is a blind bet.** You find out who wins and who loses *after* the new code is
   setting weights on chain.
3. **Debugging miner behaviour is guesswork.** "Is someone copying answers? Who keeps timing out? Which miners
   still run the old response schema?" usually means grepping logs.

tensortape fixes all three with one artifact: a **tape**, a plain JSON-Lines recording of real validator ↔ miner
exchanges (request, response, status, latency, errors, miner hotkey), with signatures and nonces
**redacted before anything touches disk**.

| You want to… | tensortape gives you |
|---|---|
| test validator code offline | `ReplayTransport` / `AsyncReplayTransport` for httpx, and a pytest fixture (`--tape-mode=replay\|record\|live`) |
| test a validator written in Rust/Go/TS, or legacy aiohttp code | `tensortape serve`: the tape becomes a fake miner fleet over real HTTP (one port, or one port per miner like a real metagraph) |
| know what a reward change does before shipping it | `tensortape rescore --old v1 --new v2`: per-miner weight shift, rank changes, % of emissions that move, u16 on-chain encoding, and a CI gate (`--max-shift`) |
| find gaming and reliability problems | `tensortape audit`: copied answers, failure rates, slow miners, schema drift, empty answers, leaked secrets, uneven sampling, with CI exit codes |
| share a repro with another team safely | `tensortape redact` plus audit check TT006 that fails if a signature or auth header is still in the tape |

**Read-only and wallet-free by design.** tensortape never signs anything, never touches the chain, never needs TAO.
It sits *under* your HTTP client, so your signing, fan-out and scoring code stay exactly as they are.

## Install

```bash
git clone https://github.com/OTCMGrove/tensortape && cd tensortape
python -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'            # core + httpx + pytest
pip install -e '.[dev,bittensor]'  # optional: real btauth/1 signing in the demo
```

## 2-minute tour

```bash
./demo.sh
```

The demo starts a toy subnet of 7 local miners (three honest, a **copycat** that proxies honest-a, a **lazy** miner,
a **slow** one that sometimes misses the 1 s timeout, and a **flaky** one on an old schema). A v11-style validator
(httpx + `bt.http_auth`; every miner verifies the signature) queries them while tensortape records. Then the demo:

1. kills the miners and **replays the validator fully offline**, with identical scores,
2. **audits** the tape:

```
[ERROR] TT002 high failure rate
    flaky failed 6/12 calls (timeouts 0, connect 0, HTTP errors 6, other 0).
[WARN] TT001 identical answers from different miners
    honest-a and copycat returned byte-identical non-trivial responses on 12/12 shared requests while most
    other miners answered differently. Typical of answer copying, a proxy, or one operator running several hotkeys.
[WARN] TT003 slow miner
    slow median latency 636 ms is 11.7x the fleet median (54 ms).
[WARN] TT004 response schema drift
    POST /forward: 1 miner(s) return different JSON fields than the majority ['answer', 'explanation']: flaky
```

3. **rescores** the same traffic with a proposed reward v2 that also pays for speed:

```
miner                calls    old w    new w    delta  rank
honest-a                12   0.2143   0.2232  +0.0089  1 -> 1
copycat                 12   0.2143   0.2227  +0.0084  1 -> 2
...
slow                    12   0.1429   0.1131  -0.0297  5 -> 5
Emission share that moves: 3.0%   rank correlation (Spearman): 0.905
```

   (Exact numbers vary a little between runs because the latency is real.) Note what that shows: rewarding speed *helps the copycat proxy*. The audit flagged that miner, so you learn
   it before mainnet does.

No time to run anything? A real recorded tape ships in `examples/demo/tapes/sample.jsonl`:

```bash
tensortape audit examples/demo/tapes/sample.jsonl
tensortape rescore examples/demo/tapes/sample.jsonl \
  --old examples/demo/rewards.py:reward_v1 --new examples/demo/rewards.py:reward_v2
```

## Use it in your validator (one line)

```python
import httpx
from tensortape.httpx_transport import AsyncRecordingTransport, AsyncReplayTransport

# record real traffic (e.g. one epoch on testnet or mainnet)
client = httpx.AsyncClient(transport=AsyncRecordingTransport("tapes/epoch-4211.jsonl"))

# ...later, in tests: same code, no network, no miners
client = httpx.AsyncClient(transport=AsyncReplayTransport("tapes/epoch-4211.jsonl"))
```

- The miner is identified by the btauth/1 `X-Bittensor-Receiver` header (falls back to `host:port`), or pass
  `miner_resolver=`.
- Tag requests with a UID: `client.build_request(..., extensions={"tensortape.uid": uid})`.
- Timeouts and connection failures are recorded and **replayed as the same httpx exceptions**, so your
  error handling is tested too.
- Redacted by default: `X-Bittensor-Signature`, `X-Bittensor-Nonce`, `Authorization`, cookies, API keys, legacy
  v10 dendrite/axon signature headers. Bodies over 1 MB are truncated and flagged (`max_body_bytes=`).

### Matching during replay

| option | meaning |
|---|---|
| `match_on=("method","path","miner","body")` | default: exact request match |
| `match_on=("method","path","miner")` | validators with random queries: each request gets the next recording for that miner, in order |
| `ignore_body_keys=["meta.timestamp"]` | drop volatile fields (dotted paths) before comparing |
| `allow_repeats=True` | reuse the last match when recordings run out |
| `strict=False` | unknown requests get HTTP 599 instead of raising `NoRecording` |
| `simulate_latency=True, latency_scale=0.1` | replay recorded latency (scaled) |

### pytest

The plugin registers automatically on install.

```python
def test_my_validator(tensortape):
    client = httpx.AsyncClient(transport=tensortape.async_transport("tests/tapes/round.jsonl"))
    ...
```

```bash
pytest                      # replay (offline, default)
pytest --tape-mode=record   # hit real miners and rewrite the tapes
pytest --tape-mode=live     # hit real miners, write nothing
```

### Reward functions for `rescore`

```python
def reward(request, response, interaction) -> float:
    # request/response: decoded JSON (response is None on timeout / error / non-2xx)
    # interaction: latency_ms, status, miner hotkey, uid, headers...
```

Point at them as `package.module:function` or `path/to/file.py:function`. Options: `--aggregate mean|sum|ema`
(EMA uses the subnet-template update rule, `--alpha 0.1`), `--max-weight 0.3` (the subnet's max-weight limit; clipping and u16 encoding are exactly the SDK's own `clip_to_max_weight` / `normalize`, checked by 200 parity tests),
`-f text|md|json`, and `--max-shift 5`, which exits 1 if more than 5 % of emissions would move. Put that in CI next
to your reward-function PRs.

### Audit checks

| code | severity | what |
|---|---|---|
| TT001 | warn | a *minority* cluster of miners returns byte-identical, non-trivial answers on ≥ 50 % of shared requests (majority answers on deterministic tasks are never flagged) |
| TT002 | warn/error | failure rate above `--max-error-rate` (default 20 %), split into timeouts / connect / HTTP / other |
| TT003 | warn | median latency above `--slow-factor` × fleet median |
| TT004 | warn | response JSON fields differ from the majority on a route (old miner builds) |
| TT005 | warn | 2xx with an empty body |
| TT006 | error | un-redacted signature or auth header in the tape |
| TT007 | info | miners sampled less than half as often as average |

`--fail-on warn|error` gives CI exit codes; `-f md` writes reports for PR comments, `-f json` for dashboards.

### Serve a tape over HTTP

```bash
tensortape serve tape.jsonl --port 8091                  # route by X-Bittensor-Receiver or ?miner=
tensortape serve tape.jsonl --ports-from 8100            # one port per miner, like a metagraph
```

Recorded timeouts sleep `--timeout-sleep` seconds and then answer 504, so your client's own timeout fires first.
Recorded connection failures close the socket.

## Tape format

JSON Lines. Line 1 is a header `{"tensortape": 1, ...}` (optional `labels: {hotkey: name}` for readable reports);
each later line is one interaction:

```json
{"miner": "5FHn…", "uid": 1, "method": "POST", "path": "/forward", "url": "http://…/forward",
 "request_headers": {"x-bittensor-hotkey": "5Grw…", "x-bittensor-signature": "<redacted>", …},
 "request_body": {"kind": "json", "data": {"task_id": 3, "numbers": [4, 8]}},
 "status": 200, "response_body": {"kind": "json", "data": {"answer": 12}},
 "latency_ms": 38.2, "error": null, "started_at": 1797278559.9, "sender": "5Grw…"}
```

Bodies are `json`, `text`, `b64` (binary) or `none`. The format is language-neutral, so a validator in any
language can write tapes that `audit` and `rescore` understand.

## How it compares

| Existing tools | What they see | What they miss |
|---|---|---|
| Metagraph and emissions monitors | Chain state after weights are set | The validator↔miner HTTP exchanges that produced the scores |
| Yuma Consensus simulators | Synthetic miners and validators | Real recorded miner behaviour (timeouts, copies, odd replies) |
| Hand-written mock miners | Whatever the author imagined | Drift from what miners actually return |

tensortape works one layer below them: on the actual requests and responses. Its `rescore` output can feed a
Yuma simulator, and its tapes are plain JSON Lines, so other tools can read them.

## Pitch / roadmap

See [docs/PITCH.md](docs/PITCH.md) for the go-to-market summary and roadmap.

## Design notes and limits

- Works with any HTTP layer through the httpx transports (sync and async). aiohttp or other-language validators
  can use `tensortape serve`, or write tapes directly with the `Tape`/`Interaction` API.
- Streaming responses are recorded as their full body (no chunk timing).
- `rescore` treats each recorded call as one scoring sample. It answers "how would weights move", not a full Yuma
  Consensus simulation. Feed its weights to a Yuma simulator if you need dividends and bonds.
- Recording production traffic stores miner outputs on your disk. Tapes contain no keys, but review them before
  publishing.

## Development

```bash
pip install -e '.[dev]' && pytest -q      # 41 tests; 240 cases with the SDK installed (adds 200 SDK-parity cases + real btauth/1 signing in the e2e test)
```

A ready GitHub Actions workflow is in `docs/github-actions-ci.yml` (copy it to `.github/workflows/`). It runs the suite on Python 3.10/3.12/3.13 without the SDK, and once with `bittensor` 11 plus `demo.sh`.

## License

MIT © 2026 Perpetual Grove Software Engineering and Research (OTCMGrove)
