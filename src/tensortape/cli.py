"""Command line: tensortape {info,audit,rescore,serve,redact}."""

from __future__ import annotations

import argparse
import json
import sys
import time
from typing import Optional, Sequence

from . import __version__
from .audit import audit
from .cassette import Tape
from .rescore import load_reward, rescore


def _load(path: str) -> Tape:
    try:
        return Tape.load(path)
    except FileNotFoundError:
        raise SystemExit(f"tensortape: no such tape: {path}")
    except ValueError as e:
        raise SystemExit(f"tensortape: {path}: {e}")


def cmd_info(a: argparse.Namespace) -> int:
    t = _load(a.tape)
    ok = sum(i.ok for i in t)
    routes = sorted({f"{i.method} {i.path}" for i in t})
    span = (max(i.started_at for i in t) - min(i.started_at for i in t)) if len(t) else 0.0
    info = {"interactions": len(t), "miners": len(t.miners), "ok": ok, "routes": routes,
            "duration_s": round(span, 3), "meta": t.meta}
    if a.format == "json":
        print(json.dumps(info, indent=2))
    else:
        print(f"{a.tape}: {len(t)} interactions, {len(t.miners)} miners, {ok} ok, over {span:.1f}s")
        print("routes: " + ", ".join(routes))
    return 0


def cmd_audit(a: argparse.Namespace) -> int:
    rep = audit(_load(a.tape), max_error_rate=a.max_error_rate, slow_factor=a.slow_factor)
    print(rep.render(a.format))
    return 1 if rep.failed(a.fail_on) else 0


def cmd_rescore(a: argparse.Namespace) -> int:
    t = _load(a.tape)
    try:
        old, new = load_reward(a.old), load_reward(a.new)
    except (ImportError, AttributeError, ValueError, FileNotFoundError) as e:
        raise SystemExit(f"tensortape: cannot load reward function: {e}")
    rep = rescore(t, old, new, aggregate=a.aggregate, alpha=a.alpha, max_weight=a.max_weight,
                  old_name=a.old, new_name=a.new)
    print(rep.render(a.format))
    if a.max_shift is not None and rep.l1_shift * 50 > a.max_shift:
        print(f"\nFAIL: {rep.l1_shift * 50:.1f}% of emissions would move (limit {a.max_shift}%).", file=sys.stderr)
        return 1
    return 0


def cmd_serve(a: argparse.Namespace) -> int:
    from .server import ReplayServer

    t = _load(a.tape)
    match_on = [s for s in a.match_on.split(",") if s]
    srv = ReplayServer(t, host=a.host, port=a.port, ports_from=a.ports_from, match_on=match_on,
                       ignore_body_keys=a.ignore or [], allow_repeats=a.repeat,
                       timeout_sleep=a.timeout_sleep, simulate_latency=a.latency)
    with srv:
        print(json.dumps({"serving": a.tape, "endpoints": srv.endpoints}), flush=True)
        try:
            if a.duration:
                time.sleep(a.duration)
            else:
                while True:
                    time.sleep(3600)
        except KeyboardInterrupt:
            pass
    return 0


def cmd_redact(a: argparse.Namespace) -> int:
    t = _load(a.tape)
    extra = [h.strip() for h in (a.header or []) if h.strip()]
    from .cassette import DEFAULT_REDACT_HEADERS

    out = t.redacted(set(DEFAULT_REDACT_HEADERS) | set(extra))
    out.save(a.output or a.tape)
    print(f"wrote {a.output or a.tape} ({len(out)} interactions)")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="tensortape", description="Record, replay, audit and rescore Bittensor miner traffic.")
    p.add_argument("--version", action="version", version=f"tensortape {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("info", help="summarise a tape")
    s.add_argument("tape")
    s.add_argument("-f", "--format", choices=["text", "json"], default="text")
    s.set_defaults(fn=cmd_info)

    s = sub.add_parser("audit", help="find copied answers, failures, slow miners, schema drift, leaked secrets")
    s.add_argument("tape")
    s.add_argument("-f", "--format", choices=["text", "md", "json"], default="text")
    s.add_argument("--fail-on", choices=["info", "warn", "error", "never"], default="never",
                   help="exit 1 if any finding is at least this severe (for CI)")
    s.add_argument("--max-error-rate", type=float, default=0.2)
    s.add_argument("--slow-factor", type=float, default=3.0)
    s.set_defaults(fn=cmd_audit)

    s = sub.add_parser("rescore", help="compare weights under two reward functions")
    s.add_argument("tape")
    s.add_argument("--old", required=True, help="module:function or file.py:function")
    s.add_argument("--new", required=True, help="module:function or file.py:function")
    s.add_argument("--aggregate", choices=["mean", "sum", "ema"], default="mean")
    s.add_argument("--alpha", type=float, default=0.1, help="EMA factor when --aggregate ema")
    s.add_argument("--max-weight", type=float, default=None, help="subnet max_weight_limit as a fraction, e.g. 0.3")
    s.add_argument("--max-shift", type=float, default=None,
                   help="exit 1 if more than this %% of emissions would move (CI gate for reward changes)")
    s.add_argument("-f", "--format", choices=["text", "md", "json"], default="text")
    s.set_defaults(fn=cmd_rescore)

    s = sub.add_parser("serve", help="serve a tape as a fake miner fleet over HTTP")
    s.add_argument("tape")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8091)
    s.add_argument("--ports-from", type=int, default=None, help="one port per miner starting here")
    s.add_argument("--match-on", default="method,path,miner,body")
    s.add_argument("--ignore", action="append", help="dotted JSON key to ignore when matching (repeatable)")
    s.add_argument("--repeat", action="store_true", help="reuse recordings once exhausted")
    s.add_argument("--latency", action="store_true", help="replay recorded latency")
    s.add_argument("--timeout-sleep", type=float, default=30.0)
    s.add_argument("--duration", type=float, default=None, help="stop after N seconds")
    s.set_defaults(fn=cmd_serve)

    s = sub.add_parser("redact", help="scrub signatures, nonces and auth headers before sharing a tape")
    s.add_argument("tape")
    s.add_argument("-o", "--output")
    s.add_argument("--header", action="append", help="extra header to redact (repeatable)")
    s.set_defaults(fn=cmd_redact)
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.fn(args) or 0)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
