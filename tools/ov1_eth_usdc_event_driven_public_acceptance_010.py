"""One bounded Mission 010 ETH_USDC Options event-driven paper evaluation."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))
sys.path.insert(0, str(REPOSITORY_ROOT / "src"))

from ov1.execution.eth_usdc_options_paper import EthUsdcPaperSettings  # noqa: E402
from tools.ov1_eth_usdc_options_book_stream_008 import (  # noqa: E402
    MISSION_010_ID,
    run_mission_010,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output-dir",
        type=Path,
        required=True,
        help="new evidence directory outside the repository",
    )
    parser.add_argument(
        "--confirm-owner-authorized-event-driven-public-acceptance-010",
        action="store_true",
        required=True,
        help="confirm the exact Mission 010 owner grant",
    )
    parser.add_argument(
        "--run-one-public-websocket-session",
        action="store_true",
        required=True,
        help="explicitly invoke the single bounded public observation",
    )
    return parser


def main(
    argv: list[str] | None = None,
    *,
    settings: EthUsdcPaperSettings | None = None,
    public_rpc_opener_factory: Callable[..., Any] | None = None,
    websocket_connect: Callable[..., Any] | None = None,
) -> int:
    args = build_parser().parse_args(argv)
    result = run_mission_010(
        args.output_dir,
        owner_authorization_confirmed=args.confirm_owner_authorized_event_driven_public_acceptance_010,
        explicit_public_stream_invocation=args.run_one_public_websocket_session,
        settings=settings or EthUsdcPaperSettings.from_env(),
        public_rpc_opener_factory=public_rpc_opener_factory,
        websocket_connect=websocket_connect,
    )
    market = result["market_quality"]
    paper = result.get("paper_evaluation")
    assert isinstance(market, dict)
    assert isinstance(paper, dict)
    print(
        json.dumps(
            {
                "mission_id": MISSION_010_ID,
                "disposition": result["disposition"],
                "gates": result["gates"],
                "rest_request_count": result["rest_request_count"],
                "rest_response_body_bytes": result["rest_response_body_bytes"],
                "ws_messages": market.get("received_message_count"),
                "ws_bytes": market.get("received_payload_bytes"),
                "event_evaluation_count": market.get("event_evaluation_count"),
                "paper_decision": paper.get("decision"),
                "evidence_directory": result["evidence_directory"],
            },
            sort_keys=True,
        )
    )
    return 0 if result["disposition"] == "OPTIONS_PUBLIC_CYCLE_VERIFIED" else 2


if __name__ == "__main__":
    raise SystemExit(main())
