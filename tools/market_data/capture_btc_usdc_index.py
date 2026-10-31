"""Owner-attended, bounded Deribit BTC_USDC index-only capture command."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ov1.market.deribit.public_capture import capture_btc_usdc_index_session_sync


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", required=True, type=Path)
    parser.add_argument("--duration-seconds", required=True, type=int)
    arguments = parser.parse_args()
    if not sys.stdin.isatty():
        parser.error("an interactive owner-attended terminal is required")
    try:
        if arguments.duration_seconds < 1 or arguments.duration_seconds > 120:
            parser.error("duration must be between 1 and 120 seconds")
    except TypeError:
        parser.error("duration must be an integer")
    print(
        "This connects to Deribit's public read-only WebSocket and subscribes only to "
        "deribit_price_index.btc_usdc. It creates no order or private API request. "
        "The result is raw observation only; this channel has no verified completeness "
        "guarantee and cannot produce a qualified causal reference by itself. "
        "Type START INDEX-ONLY CAPTURE while present to continue."
    )
    if input("> ").strip() != "START INDEX-ONLY CAPTURE":
        print("Capture not started.")
        return 2
    outcome = capture_btc_usdc_index_session_sync(
        output_root=arguments.output_root,
        duration_seconds=arguments.duration_seconds,
    )
    print(
        json.dumps(
            {
                "status": outcome.status,
                "session_directory": str(outcome.session_directory),
                "session_id": outcome.session_id,
                "manifest_sha256": outcome.manifest_sha256,
                "normalized_record_count": outcome.normalized_record_count,
                "error": outcome.error,
            },
            sort_keys=True,
        )
    )
    return 0 if outcome.status == "RAW_INDEX_OBSERVED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
