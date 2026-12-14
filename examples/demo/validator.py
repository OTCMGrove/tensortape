"""A v11-style validator: httpx + bt.http_auth, recorded with tensortape.

    python examples/demo/validator.py --metagraph /tmp/metagraph.json --record tapes/run.jsonl
    python examples/demo/validator.py --metagraph /tmp/metagraph.json --replay tapes/run.jsonl

The ONLY tensortape-specific line is the choice of httpx transport.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import sys
from pathlib import Path
from typing import Any, Optional

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
from rewards import reward_v1  # noqa: E402

from tensortape.httpx_transport import AsyncRecordingTransport, AsyncReplayTransport  # noqa: E402

try:
    import bittensor as bt
    from bittensor.sp_core import Keypair

    WALLET: Any = Keypair.create_from_uri("//Alice")  # public dev key, test only
except ImportError:
    bt = None
    WALLET = None

TIMEOUT_S = 1.0


def make_task(task_id: int) -> dict:
    rng = random.Random(task_id)  # deterministic queries -> exact replay matching
    return {"task_id": task_id, "numbers": [rng.randint(-50, 99) for _ in range(rng.randint(4, 9))]}


async def query(client: httpx.AsyncClient, neuron: dict, task: dict) -> Optional[dict]:
    body = json.dumps(task, separators=(",", ":")).encode()
    headers = {"content-type": "application/json"}
    if bt is not None:
        headers.update(bt.http_auth.sign(WALLET, method="POST", path="/forward", body=body,
                                         receiver_ss58=neuron["hotkey"]))
    else:
        headers["x-bittensor-receiver"] = neuron["hotkey"]
    req = client.build_request("POST", f"http://{neuron['axon']}/forward", content=body, headers=headers,
                               extensions={"tensortape.uid": neuron["uid"]})
    try:
        resp = await client.send(req)
    except httpx.HTTPError:
        return None
    if resp.status_code != 200:
        return None
    try:
        return resp.json()
    except ValueError:
        return None


async def run(metagraph: list[dict], transport: httpx.AsyncBaseTransport, rounds: int) -> dict[str, float]:
    scores = {n["hotkey"]: 0.0 for n in metagraph}
    async with httpx.AsyncClient(transport=transport, timeout=TIMEOUT_S) as client:
        for r in range(rounds):
            task = make_task(r)
            answers = await asyncio.gather(*(query(client, n, task) for n in metagraph))
            for n, ans in zip(metagraph, answers):
                scores[n["hotkey"]] += reward_v1(task, ans, None) / rounds
    return scores


def main(argv: Optional[list[str]] = None) -> dict[str, float]:
    p = argparse.ArgumentParser()
    p.add_argument("--metagraph", required=True)
    p.add_argument("--rounds", type=int, default=12)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--record")
    g.add_argument("--replay")
    a = p.parse_args(argv)
    mg = json.loads(Path(a.metagraph).read_text())
    if a.record:
        transport: httpx.AsyncBaseTransport = AsyncRecordingTransport(
            a.record, overwrite=True, meta={"subnet": "demo", "task": "sum", "labels": {n["hotkey"]: n["name"] for n in mg}})
    else:
        transport = AsyncReplayTransport(a.replay)
    scores = asyncio.run(run(mg, transport, a.rounds))
    names = {n["hotkey"]: n["name"] for n in mg}
    for hk, s in sorted(scores.items(), key=lambda kv: -kv[1]):
        print(f"  {names[hk]:<9} score {s:.3f}")
    return scores


if __name__ == "__main__":
    main()
