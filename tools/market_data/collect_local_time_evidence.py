"""Collect a bounded local-only UTC/monotonic evidence sidecar."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from ov1.market.time_evidence import collect_local_clock_evidence, write_local_clock_evidence


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--samples", type=int, default=11)
    parser.add_argument("--interval-ms", type=int, default=100)
    arguments = parser.parse_args()
    try:
        evidence = collect_local_clock_evidence(
            sample_count=arguments.samples,
            interval_ms=arguments.interval_ms,
        )
        file_sha256 = write_local_clock_evidence(arguments.output, evidence)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(
        json.dumps(
            {
                "output": str(arguments.output),
                "sha256": file_sha256,
                "sample_count": evidence["measurement"]["sample_count"],
                "observed_monotonic_elapsed_ns": evidence["measurement"][
                    "observed_monotonic_elapsed_ns"
                ],
                "clock_error_bound": evidence["clock_error_bound"],
                "discontinuities": evidence["discontinuities"],
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
