from __future__ import annotations

import argparse
import json

from ov1.config.settings import Settings
from ov1.quant.pricing.black76 import Black76Inputs, greeks, price
from ov1.quant.pricing.implied_vol import implied_vol_bisection
from ov1.research.models import ResearchStage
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
    discount_factor = 1.0
    call = price("call", f, k, tau, vol, discount_factor)
    put = price("put", f, k, tau, vol, discount_factor)
    iv = implied_vol_bisection("call", call, f, k, tau, discount_factor).vol
    g = greeks(Black76Inputs(f, k, tau, vol, discount_factor, "call"))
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

    research = sub.add_parser("research", help="research governance and trial ledger")
    research_sub = research.add_subparsers(dest="research_cmd", required=True)
    research_commands = (
        "validate-config",
        "verify-ledger",
        "summary",
        "trial-counts",
        "oos-state",
    )
    for command in research_commands:
        command_parser = research_sub.add_parser(command)
        command_parser.add_argument("--config", default=None)
    counts = research_sub.choices["trial-counts"]
    counts.add_argument("--family", default=None)
    promotion = research_sub.add_parser("evaluate-promotion")
    promotion.add_argument("--config", default=None)
    promotion.add_argument("--trial-id", required=True)
    promotion.add_argument(
        "--stage", required=True, choices=[stage.value for stage in ResearchStage]
    )
    promotion.add_argument("--ai-recommendation", default=None)
    promotion.add_argument("--owner-recommendation", default=None)

    data = sub.add_parser("data", help="bounded public market-data capture and replay")
    data_sub = data.add_subparsers(dest="data_cmd", required=True)
    capture = data_sub.add_parser(
        "capture", help="capture a bounded unauthenticated public session"
    )
    capture.add_argument("--duration-seconds", type=int, required=True)
    capture.add_argument("--output-dir", required=True)
    prepare_prospective = data_sub.add_parser(
        "prepare-prospective",
        help="make the single bounded public catalog preflight for the first-pair diagnostic",
    )
    prepare_prospective.add_argument("--output-dir", required=True)
    capture_prospective = data_sub.add_parser(
        "capture-prospective",
        help="manually start the one-shot prospective P/Q diagnostic within its approved window",
    )
    capture_prospective.add_argument("--profile", required=True)
    capture_prospective.add_argument("--output-dir", required=True)
    pilot = data_sub.add_parser(
        "pilot", help="run the bounded public-only OV1-001 derivative data pilot"
    )
    pilot.add_argument("--duration-seconds", type=int, required=True)
    pilot.add_argument("--output-dir", required=True)
    pilot.add_argument("--config", default="configs/research/ov1_001_minimum_data_pilot.yaml")
    pilot.add_argument("--session-id", default=None, help=argparse.SUPPRESS)
    pilot.add_argument("--owner-run-dir", default=None, help=argparse.SUPPRESS)
    pilot_config = data_sub.add_parser("pilot-config", help="validate OV1-001 pilot configuration")
    pilot_config.add_argument(
        "--config", default="configs/research/ov1_001_minimum_data_pilot.yaml"
    )
    pilot_validate = data_sub.add_parser(
        "pilot-validate", help="validate a sealed OV1-001 pilot session"
    )
    pilot_validate.add_argument("session_dir")
    pilot_validate_mode = pilot_validate.add_mutually_exclusive_group(required=True)
    pilot_validate_mode.add_argument("--smoke", action="store_true")
    pilot_validate_mode.add_argument("--full", dest="smoke", action="store_false")
    pilot_owner = data_sub.add_parser(
        "pilot-owner", help="owner-operated process-boundary controls for the OV1-001 pilot"
    )
    owner_sub = pilot_owner.add_subparsers(dest="pilot_owner_cmd", required=True)
    owner_launch = owner_sub.add_parser(
        "launch", help="launch one explicitly authorized public pilot"
    )
    owner_launch.add_argument("--duration-seconds", type=int, required=True)
    owner_launch.add_argument("--output-dir", required=True)
    owner_launch.add_argument(
        "--config", default="configs/research/ov1_001_minimum_data_pilot.yaml"
    )
    owner_launch.add_argument("--authorization-receipt", required=True)
    owner_launch.add_argument("--run-root", default="evidence/OV1-001/owner_pilot_runs")
    for command in ("inspect", "stop"):
        command_parser = owner_sub.add_parser(command, help="read or gracefully stop one owner run")
        command_parser.add_argument("run_dir")
    for command in ("validate", "normalize", "replay", "inspect"):
        command_parser = data_sub.add_parser(command)
        command_parser.add_argument("session_dir")
        if command == "replay":
            command_parser.add_argument("--decision-time", default=None)
            command_parser.add_argument("--max-arrival-sequence", type=int, default=None)

    args = parser.parse_args()
    if args.cmd == "research":
        from ov1.research.cli import run_research_command

        raise SystemExit(run_research_command(args))
    if args.cmd == "data":
        from ov1.market.data_cli import run_data_command

        raise SystemExit(run_data_command(args))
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
