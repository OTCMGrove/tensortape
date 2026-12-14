from tensortape import Interaction, Tape


def it(miner, req, resp, status=200, latency=50.0, error=None, path="/forward", headers=None):
    from tensortape.cassette import encode_body
    import json

    return Interaction(
        miner=miner,
        method="POST",
        url=f"http://127.0.0.1:1{path}",
        path=path,
        request_headers=headers or {},
        request_body=encode_body(json.dumps(req).encode()),
        status=None if error else status,
        response_body=encode_body(None if (error or resp is None) else json.dumps(resp).encode()),
        latency_ms=latency,
        error=error,
    )


def tape(*items):
    return Tape(list(items))
