import json
import urllib.error
import urllib.request

from tensortape.server import ReplayServer

from helpers import it, tape


def post(url, body, headers=None, timeout=5):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"content-type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


def test_single_port_routes_by_receiver_header():
    t = tape(it("5A", {"q": 1}, {"a": "from A"}), it("5B", {"q": 1}, {"a": "from B"}))
    with ReplayServer(t) as srv:
        base = "http://" + srv.endpoints["*"]
        assert post(base + "/forward", {"q": 1}, {"X-Bittensor-Receiver": "5B"}) == (200, {"a": "from B"})
        assert post(base + "/forward?miner=5A", {"q": 1}) == (200, {"a": "from A"})
        assert post(base + "/forward", {"q": 2}, {"X-Bittensor-Receiver": "5B"})[0] == 599


def test_one_port_per_miner_and_timeouts():
    t = tape(it("5A", {"q": 1}, {"a": 1}), it("5B", {"q": 1}, None, error="timeout"))
    with ReplayServer(t, ports_from=0, timeout_sleep=0.05) as srv:
        assert set(srv.endpoints) == {"5A", "5B"}
        assert post(f"http://{srv.endpoints['5A']}/forward", {"q": 1}) == (200, {"a": 1})
        assert post(f"http://{srv.endpoints['5B']}/forward", {"q": 1})[0] == 504
