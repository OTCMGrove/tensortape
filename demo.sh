#!/usr/bin/env bash
# tensortape 2-minute tour. No wallet funds, no chain, no TAO: everything is local.
set -euo pipefail
cd "$(dirname "$0")"
TMP=$(mktemp -d)
trap 'kill $FLEET 2>/dev/null || true; rm -rf "$TMP"' EXIT

step() { printf '\n\033[1;36m== %s\033[0m\n' "$*"; }

step "1. Start a toy subnet: 7 local miners (honest, copycat, lazy, slow, flaky)"
python examples/demo/fleet.py --out "$TMP/metagraph.json" & FLEET=$!
for _ in $(seq 50); do [ -s "$TMP/metagraph.json" ] && break; sleep 0.1; done

step "2. Run a v11-style validator (httpx + bt.http_auth) and RECORD its traffic"
python examples/demo/validator.py --metagraph "$TMP/metagraph.json" --rounds 12 --record "$TMP/run.jsonl"
tensortape info "$TMP/run.jsonl"

step "3. Kill the miners. Replay the same validator fully offline"
kill $FLEET; wait $FLEET 2>/dev/null || true
python examples/demo/validator.py --metagraph "$TMP/metagraph.json" --rounds 12 --replay "$TMP/run.jsonl"

step "4. Audit the traffic"
tensortape audit "$TMP/run.jsonl" || true

step "5. What happens to emissions if we ship reward v2?"
tensortape rescore "$TMP/run.jsonl" --old examples/demo/rewards.py:reward_v1 --new examples/demo/rewards.py:reward_v2

step "6. Serve the tape as a fake miner fleet for any language / client"
tensortape serve "$TMP/run.jsonl" --ports-from 0 --duration 1
echo
echo "Done. Signatures and nonces were redacted on disk:"
grep -o '"x-bittensor-signature": "[^"]*"' "$TMP/run.jsonl" | sort | uniq -c
