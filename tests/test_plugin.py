pytest_plugins = ["pytester"]


def test_fixture_replays_offline(pytester, tmp_path):
    from helpers import it, tape

    p = tmp_path / "t.jsonl"
    tape(it("5A", {"q": 1}, {"a": 2})).save(p)
    pytester.makepyfile(
        f"""
        import httpx

        def test_validator(tensortape):
            client = httpx.Client(transport=tensortape.transport(r"{p}"))
            r = client.post("http://anything:1/forward", json={{"q": 1}}, headers={{"X-Bittensor-Receiver": "5A"}})
            assert r.json() == {{"a": 2}}
        """
    )
    res = pytester.runpytest()
    res.assert_outcomes(passed=1)
