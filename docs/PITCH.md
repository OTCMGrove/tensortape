# tensortape: pitch and go-to-market

**One line:** tensortape is a VCR for Bittensor subnets. It records real validator↔miner traffic, replays it in tests, audits it for gaming, and shows what a reward change does to every miner's emissions before it ships.

## Problem
SDK v11 removed Axon, Dendrite, Synapse and MockSubtensor. Every subnet team is rebuilding its validator networking on raw HTTP plus `bt.http_auth`, and is doing it without:
- a way to test validator code offline against *real* miner behaviour,
- a way to preview how a reward-function change moves emissions (today teams ship and watch taostats),
- a quick answer to "who is copying, timing out, or running an old schema?"

Reward changes are the riskiest thing a subnet ships. A bad one moves real TAO to the wrong miners, invites gaming, and costs the trust of honest miners.

## Product
- `Async/ReplayTransport` and `RecordingTransport`: one line in an httpx validator.
- `tensortape rescore`: weight deltas, rank changes, % of emissions moved, u16 encoding, and a `--max-shift` CI gate.
- `tensortape audit`: 7 checks (copying, failures, latency, schema drift, empty answers, leaked secrets, sampling bias) with CI exit codes.
- `tensortape serve`: the tape as a fake miner fleet over HTTP for validators in any language.
- A pytest plugin, MIT license, zero-dependency core, no wallet, no TAO.

## Who uses it
1. **Subnet owners and core devs** (every active subnet): regression-test validators, gate reward PRs in CI.
2. **Validators**: check a validator upgrade before it goes live, and audit miner behaviour.
3. **Miners**: reproduce a validator's scoring locally from a shared tape.
4. **Incubators and auditors** (e.g. Bitstarter): a standard artifact for reviewing a subnet's incentive behaviour before mainnet.

## Distribution
- Open source on GitHub, then publish to PyPI as `tensortape`.
- PRs adding a tensortape test to the official subnet template and the v11 migration guide's validator recipe.
- Short write-ups in the Bittensor Discord dev channels, and offering to record a tape for 3 to 5 active subnets for free (miners' answers stay on their side; tapes are redacted by default).
- A GitHub Action (`tensortape audit --fail-on error`, `rescore --max-shift`) for reward-function PRs.

## Making money (after the hackathon)
The open-source core stays free. Paid options:
- **Hosted tape store and dashboard**: continuous recording from a validator, plus a per-epoch audit and alerts (copying, schema drift, timeouts).
- **Reward-change review service** for subnets and incubators: a signed report of the emission impact on real traffic before launch.
- Grants from ecosystem funds for a public-good testing standard.

## Roadmap
1. v0.2: streaming responses with chunk timing; aiohttp recording adapter; a legacy v10 Synapse importer.
2. v0.3: export rescored weights into Yuma Consensus simulators (bonds and dividends); validator-to-validator tape diff.
3. v0.4: `tensortape watch`, a sidecar for live validators with a Prometheus exporter; a hosted dashboard beta.
