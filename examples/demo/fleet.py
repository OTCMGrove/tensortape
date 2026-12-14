"""A toy subnet: a fleet of 7 local miners with different behaviours.

Task: the validator POSTs {"task_id", "numbers"} to /forward; the miner answers
{"answer": sum(numbers), "explanation": "..."}.

If the bittensor SDK (v11) is installed, every miner verifies the validator's
btauth/1 signature with bt.http_auth.verify, exactly like a production miner.
All keys are the public Substrate dev keys (//Alice, //Bob, ...) - test-only,
never funded, no secrets.

    python examples/demo/fleet.py --out /tmp/metagraph.json   # runs until Ctrl-C
"""

from __future__ import annotations

import argparse
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Optional

try:
    import bittensor as bt
    from bittensor.sp_core import Keypair

    HAVE_BT = True
except ImportError:  # the demo still runs, just without signatures
    HAVE_BT = False

VALIDATOR_URI = "//Alice"

# name, dev key URI, behaviour
MINERS = [
    ("honest-a", "//Bob", "honest_a"),
    ("honest-b", "//Charlie", "honest_b"),
    ("honest-c", "//Dave", "honest_c"),
    ("copycat", "//Eve", "copycat"),
    ("lazy", "//Ferdie", "lazy"),
    ("slow", "//Grace", "slow"),
    ("flaky", "//Heidi", "flaky"),
]


def hotkey_for(uri: str, name: str) -> str:
    return Keypair.create_from_uri(uri).ss58_address if HAVE_BT else name


def validator_hotkey() -> str:
    return hotkey_for(VALIDATOR_URI, "validator")


def _honest(style: str, delay: float) -> Callable[[dict], tuple[int, dict, float]]:
    def run(req: dict) -> tuple[int, dict, float]:
        nums = req["numbers"]
        total = sum(nums)
        text = {
            "a": f"Adding the {len(nums)} values gives {total}.",
            "b": f"Sum = {total} (computed over {len(nums)} inputs, largest {max(nums)}).",
            "c": f"I summed {', '.join(map(str, nums[:3]))}... and got {total}.",
        }[style]
        return 200, {"answer": total, "explanation": text}, delay

    return run


BEHAVIOURS: dict[str, Callable[[dict], tuple[int, Any, float]]] = {
    "honest_a": _honest("a", 0.03),
    "honest_b": _honest("b", 0.05),
    "honest_c": _honest("c", 0.07),
}


def _copycat(req: dict) -> tuple[int, Any, float]:
    # Proxies honest-a and returns its answer byte for byte.
    status, body, _ = BEHAVIOURS["honest_a"](req)
    return status, body, 0.035


def _lazy(req: dict) -> tuple[int, Any, float]:
    return 200, {"answer": 0, "explanation": "ok"}, 0.002


def _slow(req: dict) -> tuple[int, Any, float]:
    status, body, _ = _honest("b", 0)(req)
    body = {"answer": body["answer"], "explanation": f"After careful thought: {body['answer']}."}
    # every third task takes longer than the validator's 1 s timeout
    return status, body, 1.6 if req["task_id"] % 3 == 2 else 0.6


def _flaky(req: dict) -> tuple[int, Any, float]:
    # half of all tasks crash the model
    if req["task_id"] % 2 == 0:
        return 500, {"error": "CUDA out of memory"}, 0.01
    # older miner build: different field name
    return 200, {"result": sum(req["numbers"]), "explanation": "v0 miner"}, 0.04


BEHAVIOURS.update(copycat=_copycat, lazy=_lazy, slow=_slow, flaky=_flaky)


def make_handler(name: str, hotkey: str, behaviour: str, verify: bool):
    run = BEHAVIOURS[behaviour]

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a: Any) -> None:
            pass

        def do_POST(self) -> None:
            raw = self.rfile.read(int(self.headers.get("content-length") or 0))
            if verify and HAVE_BT:
                try:
                    caller = bt.http_auth.verify(dict(self.headers), raw, method="POST", path=self.path,
                                                 self_hotkey_ss58=hotkey)
                except bt.http_auth.AuthError as e:
                    return self._send(401, {"error": type(e).__name__})
                if caller.hotkey_ss58 != validator_hotkey():
                    return self._send(403, {"error": "not a validator"})
            try:
                req = json.loads(raw)
            except ValueError:
                return self._send(400, {"error": "bad json"})
            status, body, delay = run(req)
            time.sleep(delay)
            self._send(status, body)

        def _send(self, status: int, body: Any) -> None:
            data = json.dumps(body).encode()
            try:
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(data)))
                self.send_header("x-miner-version", "0.3.1")
                self.end_headers()
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass  # validator gave up (timeout)

    return H


class Fleet:
    def __init__(self, host: str = "127.0.0.1", verify: bool = True):
        self.servers: list[ThreadingHTTPServer] = []
        self.metagraph: list[dict] = []
        if HAVE_BT and verify:
            vk = Keypair.create_from_uri(VALIDATOR_URI)
        for uid, (name, uri, behaviour) in enumerate(MINERS, start=1):
            hk = hotkey_for(uri, name)
            if HAVE_BT and verify:
                bt.http_auth.configure_verifier(hk, trusted_sender_schemes={vk.ss58_address: vk.crypto_type})
            srv = ThreadingHTTPServer((host, 0), make_handler(name, hk, behaviour, verify))
            srv.daemon_threads = True
            self.servers.append(srv)
            self.metagraph.append({"uid": uid, "name": name, "hotkey": hk, "axon": f"{host}:{srv.server_address[1]}"})

    def __enter__(self) -> "Fleet":
        for s in self.servers:
            threading.Thread(target=s.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *a: Any) -> None:
        for s in self.servers:
            s.shutdown()
            s.server_close()


def main(argv: Optional[list[str]] = None) -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--out", required=True, help="write the toy metagraph (uid, hotkey, axon) here")
    p.add_argument("--duration", type=float, default=None)
    a = p.parse_args(argv)
    with Fleet() as fleet:
        with open(a.out, "w") as fh:
            json.dump(fleet.metagraph, fh, indent=2)
        print(f"fleet up: {len(fleet.metagraph)} miners (signatures verified: {HAVE_BT})", flush=True)
        try:
            time.sleep(a.duration) if a.duration else threading.Event().wait()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
