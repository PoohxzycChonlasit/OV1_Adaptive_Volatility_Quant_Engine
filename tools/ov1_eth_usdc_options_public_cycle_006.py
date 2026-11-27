"""Mission 006 bounded ETH_USDC index probe and normal paper evaluation.

The command makes no public request unless both mission-specific confirmation
flags are present. It reuses the repaired JSON-RPC reader and the existing
six-request options cycle. It never enables the engineering probe or raw capture.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))
sys.path.insert(0, str(REPOSITORY_ROOT / "src"))

from ov1.execution.eth_usdc_options_paper import EthUsdcPaperSettings
from ov1.market.deribit.eth_usdc_options import BoundedDeribitPublicRpc
from tools.ov1_deribit_rpc_correlation_repair_005 import run_rpc_probe_then_public_cycle
from tools.ov1_eth_usdc_options_public_paper_cycle_004 import (
    MISSION_AUTHORIZATION_EXPIRIES_UTC,
    PUBLIC_CYCLE_006_MISSION_ID,
)

MISSION_ID = PUBLIC_CYCLE_006_MISSION_ID
AUTHORIZATION_EXPIRES_AT_UTC = MISSION_AUTHORIZATION_EXPIRIES_UTC[MISSION_ID]


def run_options_public_cycle_006(
    output_dir: Path,
    *,
    settings: EthUsdcPaperSettings,
    owner_authorization_confirmed: bool,
    explicit_probe_invocation: bool,
    probe_client: BoundedDeribitPublicRpc | None = None,
    cycle_client_factory=None,
    now_utc: datetime | None = None,
) -> dict[str, object]:
    """Run one Mission 006 probe and, on strict validation, the normal cycle."""
    if settings.probe_enabled:
        raise ValueError(
            "mission 006 requires the engineering-probe environment gate to remain false "
            "(OV1_OPTIONS_PAPER_PROBE_ENABLED=false)"
        )
    if settings.data_capture_enabled:
        settings = EthUsdcPaperSettings(
            paper_live_enabled=settings.paper_live_enabled,
            probe_enabled=False,
            data_capture_enabled=False,
            initial_cash_usdc=settings.initial_cash_usdc,
            max_risk_usdc=settings.max_risk_usdc,
            max_cycles=settings.max_cycles,
            probe_max_hold_seconds=settings.probe_max_hold_seconds,
        )
    return run_rpc_probe_then_public_cycle(
        output_dir,
        settings=settings,
        owner_authorization_confirmed=owner_authorization_confirmed,
        explicit_probe_invocation=explicit_probe_invocation,
        mission_id=MISSION_ID,
        authorization_expires_at_utc=AUTHORIZATION_EXPIRES_AT_UTC,
        probe_client=probe_client,
        cycle_client_factory=cycle_client_factory,
        now_utc=now_utc,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output-dir",
        type=Path,
        required=True,
        help="new evidence directory outside the Git repository",
    )
    parser.add_argument(
        "--confirm-owner-authorized-public-cycle-006",
        action="store_true",
        required=True,
        help="confirm the exact owner grant for Mission 006",
    )
    parser.add_argument(
        "--enable-public-index-correlation-probe",
        action="store_true",
        required=True,
        help="explicitly invoke the one initial public/get_index_price POST",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    result = run_options_public_cycle_006(
        args.output_dir,
        settings=EthUsdcPaperSettings.from_env(),
        owner_authorization_confirmed=args.confirm_owner_authorized_public_cycle_006,
        explicit_probe_invocation=args.enable_public_index_correlation_probe,
    )
    resource_usage = result.get("resource_usage")
    if not isinstance(resource_usage, dict):
        resource_usage = {}
    print(
        json.dumps(
            {
                "mission_id": MISSION_ID,
                "disposition": result.get("disposition"),
                "decision": result.get("paper_cycle", {}).get("decision")
                if isinstance(result.get("paper_cycle"), dict)
                else None,
                "request_count": result.get("request_count", resource_usage.get("request_count")),
                "response_body_bytes": result.get(
                    "response_body_bytes", resource_usage.get("response_body_bytes")
                ),
                "evidence_dir": str(args.output_dir.resolve()),
            },
            sort_keys=True,
        )
    )
    return 0 if str(result.get("disposition", "")).startswith("RPC_CORRELATION_VERIFIED") else 2


if __name__ == "__main__":
    raise SystemExit(main())
