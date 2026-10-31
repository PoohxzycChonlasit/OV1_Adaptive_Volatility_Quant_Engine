from __future__ import annotations

import argparse
import json

from ov1.config.settings import Settings
from ov1.quant.pricing.black76 import greeks, price
from ov1.quant.pricing.implied_vol import implied_vol_bisection
from ov1.runtime.guards import evaluate_live_gate


def _status(settings: Settings) -> int:
    gate = evaluate_live_gate(settings)
    payload = {
        "project": "OV1",
        "mode": settings.env,
        "deribit_env": settings.deribit_env,
        "live_permitted": gate.permitted,
        "live_blockers": list(gate.reasons),
        "private_execution": "NOT_IMPLEMENTED",
        "validated_profit_strategy": "NONE",
    }
    print(json.dumps(payload, indent=2))
    return 0


def _validate(settings: Settings) -> int:
    errors: list[str] = []
    if settings.deribit_env not in {"test", "production"}:
        errors.append("DERIBIT_ENV must be test or production")
    if settings.live_trading_enabled:
        errors.append("starter safety violation: OV1_LIVE_TRADING_ENABLED must remain false")
    if settings.owner_live_authorized:
        errors.append("starter safety violation: owner live authorization must remain false")
    if settings.deribit_client_secret:
        print("WARNING: DERIBIT_CLIENT_SECRET is set locally; ensure .env is not committed.")
    if errors:
        for e in errors:
            print(f"FAIL: {e}")
        return 2
    print("PASS: safe starter configuration")
    return 0


def _smoke() -> int:
    f, k, tau, vol = 100_000.0, 100_000.0, 7.0 / 365.0, 0.60
    call = price("call", f, k, tau, vol)
    put = price("put", f, k, tau, vol)
    iv = implied_vol_bisection("call", call, f, k, tau).vol
    g = greeks("call", f, k, tau, vol)
    print(
        json.dumps(
            {
                "call": call,
                "put": put,
                "recovered_iv": iv,
                "delta": g.delta,
                "gamma": g.gamma,
                "vega": g.vega,
            },
            indent=2,
        )
    )
    return 0


def _paper(once: bool) -> int:
    print("PAPER_TEMPLATE_ONLY: no live orders; execution simulator is not yet calibrated.")
    if once:
        print("Completed one no-order paper template cycle.")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(prog="ov1")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    sub.add_parser("validate-config")
    sub.add_parser("smoke")
    paper = sub.add_parser("paper")
    paper.add_argument("--once", action="store_true")
    args = parser.parse_args()
    settings = Settings.from_env()
    if args.cmd == "status":
        raise SystemExit(_status(settings))
    if args.cmd == "validate-config":
        raise SystemExit(_validate(settings))
    if args.cmd == "smoke":
        raise SystemExit(_smoke())
    if args.cmd == "paper":
        raise SystemExit(_paper(args.once))


if __name__ == "__main__":
    main()
