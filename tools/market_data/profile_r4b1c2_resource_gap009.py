"""One-use local A+B resource-gap measurement for OV1-001.

This entry point uses the existing deterministic replay and proof functions,
but writes only beneath the unique Package 009 output directory. It has no
network or authenticated-account path.
"""

from __future__ import annotations

import argparse
import builtins
import ctypes
import hashlib
import io
import json
import os
import re
import signal
import socket
import sys
import threading
import time
import urllib.request
from collections import defaultdict
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from types import TracebackType
from typing import Any, cast
from unittest.mock import patch

if str(Path(__file__).resolve().parents[2]) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from ov1.market import normalize as normalize_module
from ov1.market.normalize import VerifiedReplaySession
from ov1.market.replay_spool import ReplaySpoolBuilder, _VerifiedReplaySource
from tools.market_data import qualify_r4_replay as qualification
from tools.market_data.profile_r4a_throughput import (
    EXPECTED_SOURCE_IDENTITY,
    EXPECTED_SPOOL_MANIFEST_SHA256,
    R4_RECEIPT,
    R4_RECEIPT_SHA256,
    SOURCE,
    SPOOL,
)
from tools.market_data.r4_resource_plan import (
    IO_HARD_CAP_BYTES,
    PINNED_PLAN_SHA256,
    load_resource_plan,
)
from tools.market_data.r4b1c2_artifact_paths import (
    ArtifactPathContractError,
    package_output_relative,
    validate_package_artifact_paths,
)
from tools.market_data.r4b1c2_eligibility import (
    SUCCESSOR_REQUIRED_CODE_PATHS,
    EligibilityContractError,
    adjudicate_successor_eligibility,
    assert_measurement_entry_eligible,
    canonical_sha256,
    validate_successor_preparation_facts,
)

ROOT = Path(__file__).resolve().parents[2]
PLAN = ROOT / "evidence/OV1-001/R4B1C_RESOURCE_CONTRACT/r4b2-resource-plan-v1.json"
GAP_REVIEW_RECEIPT = ROOT / (
    "evidence/OV1-001/R4B1C2_RESOURCE_PLAN_V2_GAP_CLOSURE_REVIEW/"
    "OV1-001_R4B1C2_RESOURCE_PLAN_V2_GAP_CLOSURE_REVIEW_EVIDENCE_RECEIPT.json"
)
PACKAGE009_ID = "OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-009"
PACKAGE009_TASK_ID = "OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-PACKAGE-009-PREPARATION"
PACKAGE010_ID = "OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-010"
PACKAGE010_TASK_ID = "OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-PACKAGE-010-PREPARATION"
PACKAGE011_ID = "OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-011"
PACKAGE011_TASK_ID = "OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-PACKAGE-011-PREPARATION"
PACKAGE012_ID = "OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-012"
PACKAGE012_TASK_ID = "OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-PACKAGE-012-PREPARATION"
PACKAGE012_STARTING_HEAD = "a8656b3efa4ce3c5bf6e2b152fca5d850793c359"
PACKAGE013_ID = "OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-013"
PACKAGE013_TASK_ID = "OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-PACKAGE-013-PREPARATION"
PACKAGE013_STARTING_HEAD = "7bc8f895b48bace371ad1ef9c65ba4e7cedefbf4"
PACKAGE014_ID = "OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-014"
PACKAGE014_TASK_ID = "OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-PACKAGE-014-PREPARATION"
PACKAGE013_DELIVERY_HEAD = "5ef1e168cee7e1b4f5290696b876c9902faad5d1"
PACKAGE013_SHA256 = "ca29bad7bfaef5e08ed9f23e8f337b6517de3957c73e07e9c3b90df3229a00dc"
PACKAGE013_ATTEMPT_ID = "8432f269-90f2-4645-84d6-fa41683afb55"
PACKAGE014_LEGACY_STARTING_HEAD = "2f0f20f1ff40767eb7bcc100ccb1a2cf008834fc"
PACKAGE014_STARTING_HEAD = "dfd580e3811c4b22fbc736bfcb7e8db734207658"
PACKAGE013_TERMINAL_RECEIPT = Path(
    "evidence/OV1-001/OV1-001_R4B1C2_PACKAGE013_TERMINAL_ADJUDICATION_RECEIPT.json"
)
PACKAGE013_TERMINAL_RECEIPT_SHA256 = (
    "9ab2cd7d38591ba6d3e4f122b8a6524e54e9f815a52a9c227d054378080b941b"
)
PACKAGE013_AUTHORIZATION_SHA256 = "e5187ee4ea1c84f8dd50c2e04982c2f73689ffe025a0fd6a301c25bfbf815c63"
PACKAGE013_CONSUMPTION_MARKER_SHA256 = (
    "4e6019c6c879b72e00aad160bf513c8c28a1177b914ce0ab131eb0dbcb8c0aaa"
)
PACKAGE013_TERMINAL_DISPOSITION = {
    "package_id": PACKAGE013_ID,
    "package_sha256": PACKAGE013_SHA256,
    "delivery_head": PACKAGE013_DELIVERY_HEAD,
    "attempt_id": PACKAGE013_ATTEMPT_ID,
    "child_started": True,
    "authorization_consumed": True,
    "measurement_complete": False,
    "terminal_state": "INCOMPLETE",
    "terminal_reason": "COMPETING_HEAVY_PROCESS_APPEARED",
    "process_accounting_closed": True,
    "io_accounting_closed": False,
    "timing_bound_closed": False,
    "measurement_output_present": True,
    "retry_permitted": False,
    "superseded_for_execution": True,
    "terminal_receipt_path": PACKAGE013_TERMINAL_RECEIPT.as_posix(),
    "terminal_receipt_sha256": PACKAGE013_TERMINAL_RECEIPT_SHA256,
    "authorization_sha256": PACKAGE013_AUTHORIZATION_SHA256,
    "consumption_marker_sha256": PACKAGE013_CONSUMPTION_MARKER_SHA256,
}
SOURCE_ID = "20260930T120436Z-adc7adb1b7"
SOURCE_IDENTITY = "6ae97bf0d0f9284e545cf6b95f3da055eeafb95388a23ae9509f4dddb598a367"
SOURCE_BYTES = 2_489_906_215
SOURCE_SELECTED_FILE_COUNT = 51
SOURCE_SELECTED_NAMES_SHA256 = "b772728a4514005cf03bc6b5ba6e685c51e5d24faaa680027c6d920d00cdce78"
SOURCE_SELECTION_CONTRACT = (
    "capture-manifest.json raw_artifacts plus the five fixed source artifacts; "
    "each selected basename exactly once"
)
CAPTURE_RECEIPT_SHA256 = "300ff9568b760bd905e3e5c406f225aeb27786c7256d63874d2b00132153370e"
R2_RECEIPT_SHA256 = "4ca4a977959d8f90127d5c0df9dbedfaebbd9a01b20b11f2407bac0aa0204500"
CAPTURE_MANIFEST_FILE_SHA256 = "eeab713e21c993406b417a9275733968fe9edca7dd37dac0d73474c10035ddee"
SESSION_MANIFEST_FILE_SHA256 = "7a0222cc33b4d40fb22471eb2b3c493d926157f8d04592439b2de465e1942091"
CAPTURE_MANIFEST_SHA256 = "685d00d9e992cab4307ff42213dc2703bdc816dac85fd97c612d76175310c3a1"
SESSION_MANIFEST_SHA256 = "811287dab8089d8938759c2e0c0ba72bc0679ca958598df96fc5e5dd52c1c435"
SPOOL_SHA256 = "3a9a6aee9c3b82966d4b42dffeacf4c191e09fd8c1ccb215361d7c99f79524f5"
SPOOL_BYTES = 2_544_727_389
TARGET_RAW = 671_670
TARGET_NORMALIZED = 751_085
RSS_CAP_BYTES = 603_979_776
IO_CAP_BYTES = IO_HARD_CAP_BYTES
ADMIN_STOP_SECONDS = 3_459
HEARTBEAT_SECONDS = 5.0
STARTUP_PROGRESS_TIMEOUT_SECONDS = 10.0
RUNTIME_PROGRESS_STALE_TIMEOUT_SECONDS = 15.0
PACKAGE009_OUTPUT_RELATIVE = package_output_relative(PACKAGE009_ID)
PACKAGE009_PACKAGE_RELATIVE = Path(
    "evidence/OV1-001/R4B1C2_INSTRUMENTED_RESOURCE_GAP_009_PREP/owner-run-package.json"
)
PACKAGE010_OUTPUT_RELATIVE = package_output_relative(PACKAGE010_ID)
PACKAGE010_PACKAGE_RELATIVE = Path(
    "evidence/OV1-001/R4B1C2_INSTRUMENTED_RESOURCE_GAP_010_PREP/owner-run-package.json"
)
PACKAGE011_OUTPUT_RELATIVE = package_output_relative(PACKAGE011_ID)
PACKAGE011_PACKAGE_RELATIVE = Path(
    "evidence/OV1-001/R4B1C2_INSTRUMENTED_RESOURCE_GAP_011_PREP/owner-run-package.json"
)
PACKAGE012_OUTPUT_RELATIVE = package_output_relative(PACKAGE012_ID)
PACKAGE012_PACKAGE_RELATIVE = Path(
    "evidence/OV1-001/R4B1C2_INSTRUMENTED_RESOURCE_GAP_012_PREP/owner-run-package.json"
)
PACKAGE013_OUTPUT_RELATIVE = package_output_relative(PACKAGE013_ID)
PACKAGE013_PACKAGE_RELATIVE = Path(
    "evidence/OV1-001/R4B1C2_INSTRUMENTED_RESOURCE_GAP_013_PREP/owner-run-package.json"
)
PACKAGE014_OUTPUT_RELATIVE = package_output_relative(PACKAGE014_ID)
PACKAGE014_PACKAGE_RELATIVE = Path(
    "evidence/OV1-001/R4B1C2_INSTRUMENTED_RESOURCE_GAP_014_PREP/owner-run-package.json"
)
PACKAGE014_QUALIFICATION_RECEIPT = Path(
    "evidence/OV1-001/R4B1C2_PACKAGE014_LOW_RESOURCE_QUALIFICATION/"
    "OV1-001_R4B1C2_PACKAGE014_LOW_RESOURCE_QUALIFICATION_EVIDENCE_RECEIPT.json"
)
PACKAGE014_QUALIFICATION_IMPLEMENTATION_PATHS = frozenset(
    {
        "src/ov1/market/normalize.py",
        "src/ov1/market/replay_spool.py",
        "tools/market_data/qualify_r4_replay.py",
        "tools/market_data/profile_r4b1c2_resource_gap009.py",
        "tools/market_data/r4b1c2_resource_gap_native.cs",
        "tools/market_data/run_r4b1c2_resource_gap.ps1",
        "tests/test_market_data_capture.py",
        "tests/test_r4b1c2_low_resource_v1.py",
        "tests/test_r4b1c2_low_resource_v1.ps1",
        "tests/low_resource_v1_readiness.psm1",
        "tests/test_r4b1c2_low_resource_v1_readiness.ps1",
        "tools/market_data/qualify_r4b1c2_package014.py",
        "tools/market_data/prepare_r4b1c2_package014.py",
    }
)
PACKAGE014_DIRECT_QUALIFICATION_IMPLEMENTATION_PATHS = frozenset(
    (
        PACKAGE014_QUALIFICATION_IMPLEMENTATION_PATHS
        - {
            "tests/test_r4b1c2_low_resource_v1.ps1",
            "tests/low_resource_v1_readiness.psm1",
            "tests/test_r4b1c2_low_resource_v1_readiness.ps1",
        }
    )
    | {
        "tools/market_data/r4b1c2_resource_gap_helpers.ps1",
        "tools/market_data/r4b1c2_direct_python_resource_qualification.py",
        "tools/market_data/run_r4b1c2_direct_python_resource_qualification.ps1",
        "tests/test_r4b1c2_direct_python_resource_qualification.py",
    }
)
PROGRESS_NAME = "resource-gap-progress.json"
REPORT_NAME = "resource-gap-measurement-report.json"
FAILURE_NAME = "resource-gap-failure-receipt.json"
IO_LEDGER_NAME = "resource-gap-io-ledger.json"
PHASE_TIMING_NAME = "resource-gap-phase-timing.json"
OUTPUT_MANIFEST_NAME = "resource-gap-output-manifest.json"
ONE_USE_NAME = "one-use-consumption.json"
OS_PEAK_NAME = "resource-gap-os-peak-process-tree.json"
WRAPPER_IO_NAME = "resource-gap-wrapper-io-ledger.json"
WRAPPER_PHASE_NAME = "resource-gap-wrapper-phase-timing.json"
EXPECTED_BRANCH = "task/ov1-001-historical-live-readonly-feasibility"
EXPECTED_MAIN = "9daab97bfa9952436a649cceec78319cba2cb8bb"
PLAN_FILE_SHA256 = "f35149407c978d913b57392425dae38ad05a54fcf7d02d94b443faba83a3418e"
PACKAGE009_ALLOWED_DELIVERY_PATHS = {
    "HANDOFF.md",
    "MANIFEST_SHA256.json",
    "PROJECT_STATUS.md",
    "evidence/OV1-001/R4B1C2_INSTRUMENTED_RESOURCE_GAP_009_PREP/owner-run-package.json",
    "evidence/OV1-001/R4B1C2_INSTRUMENTED_RESOURCE_GAP_009_PREP/OV1-001_R4B1C2_INSTRUMENTED_RESOURCE_GAP_009_PREPARATION_EVIDENCE_RECEIPT.json",
}
PACKAGE010_ALLOWED_DELIVERY_PATHS = {
    "HANDOFF.md",
    "MANIFEST_SHA256.json",
    "PROJECT_STATUS.md",
    "evidence/OV1-001/R4B1C2_INSTRUMENTED_RESOURCE_GAP_010_PREP/OV1-001_R4B1C2_INSTRUMENTED_RESOURCE_GAP_010_PREPARATION_EVIDENCE_RECEIPT.json",
    "evidence/OV1-001/R4B1C2_INSTRUMENTED_RESOURCE_GAP_010_PREP/owner-run-package.json",
}
PACKAGE011_ALLOWED_DELIVERY_PATHS = {
    "HANDOFF.md",
    "MANIFEST_SHA256.json",
    "PROJECT_STATUS.md",
    "evidence/OV1-001/R4B1C2_INSTRUMENTED_RESOURCE_GAP_011_PREP/OV1-001_R4B1C2_INSTRUMENTED_RESOURCE_GAP_011_PREPARATION_EVIDENCE_RECEIPT.json",
    "evidence/OV1-001/R4B1C2_INSTRUMENTED_RESOURCE_GAP_011_PREP/owner-run-package.json",
}
PACKAGE012_ALLOWED_DELIVERY_PATHS = {
    "HANDOFF.md",
    "MANIFEST_SHA256.json",
    "PROJECT_STATUS.md",
    "evidence/OV1-001/R4B1C2_INSTRUMENTED_RESOURCE_GAP_012_PREP/OV1-001_R4B1C2_INSTRUMENTED_RESOURCE_GAP_012_PREPARATION_EVIDENCE_RECEIPT.json",
    "evidence/OV1-001/R4B1C2_INSTRUMENTED_RESOURCE_GAP_012_PREP/owner-run-package.json",
}
PACKAGE013_ALLOWED_DELIVERY_PATHS = {
    "HANDOFF.md",
    "MANIFEST_SHA256.json",
    "PROJECT_STATUS.md",
    "evidence/OV1-001/R4B1C2_INSTRUMENTED_RESOURCE_GAP_013_PREP/OV1-001_R4B1C2_INSTRUMENTED_RESOURCE_GAP_013_PREPARATION_EVIDENCE_RECEIPT.json",
    "evidence/OV1-001/R4B1C2_INSTRUMENTED_RESOURCE_GAP_013_PREP/owner-run-package.json",
}
PACKAGE014_ALLOWED_DELIVERY_PATHS = {
    "HANDOFF.md",
    "MANIFEST_SHA256.json",
    "PROJECT_STATUS.md",
    "evidence/OV1-001/R4B1C2_INSTRUMENTED_RESOURCE_GAP_014_PREP/OV1-001_R4B1C2_INSTRUMENTED_RESOURCE_GAP_014_PREPARATION_EVIDENCE_RECEIPT.json",
    "evidence/OV1-001/R4B1C2_INSTRUMENTED_RESOURCE_GAP_014_PREP/owner-run-package.json",
}
PACKAGE009_MARKER_PATH_RULE = r"LOCALAPPDATA\OV1\R4B1C2-Package009-{sha256}.consumed.json"
PACKAGE010_MARKER_PATH_RULE = r"LOCALAPPDATA\OV1\R4B1C2-Package010-{sha256}.consumed.json"
PACKAGE011_MARKER_PATH_RULE = r"LOCALAPPDATA\OV1\R4B1C2-Package011-{sha256}.consumed.json"
PACKAGE012_MARKER_PATH_RULE = r"LOCALAPPDATA\OV1\R4B1C2-Package012-{sha256}.consumed.json"
PACKAGE013_MARKER_PATH_RULE = r"LOCALAPPDATA\OV1\R4B1C2-Package013-{sha256}.consumed.json"
PACKAGE014_MARKER_PATH_RULE = r"LOCALAPPDATA\OV1\R4B1C2-Package014-{sha256}.consumed.json"
QUALIFIED_HOST_GUARD_COMMIT = "5154eaf32c5a9ee1e1ca3ccdb09f5d794428aef9"
HOST_GUARD_CONTRACT_ID = "ov1.r4b1c2.whole-host-resource-guard.v1"
HOST_GUARD_RECEIPT_RELATIVE = Path(
    "evidence/OV1-001/R4B1C2_WHOLE_HOST_RESOURCE_GUARD_REPAIR/"
    "OV1-001_R4B1C2_WHOLE_HOST_RESOURCE_GUARD_REPAIR_EVIDENCE_RECEIPT.json"
)
HOST_GUARD_RECEIPT_SHA256 = "8663dde7c011497797805bab3450ac65f38008915e6b8eea199905c29675fc13"

_PACKAGE009_REQUIRED_CODE_PATHS = {
    "tools/market_data/profile_r4b1c2_resource_gap009.py",
    "tools/market_data/run_r4b1c2_resource_gap.ps1",
    "tools/market_data/r4b1c2_resource_gap_helpers.ps1",
    "tools/market_data/r4b1c2_resource_gap_native.cs",
    "tools/market_data/profile_r4a_throughput.py",
    "tools/market_data/r4_resource_plan.py",
    "tools/market_data/qualify_r4_replay.py",
    "configs/market_truth/deribit_btc_usdc.yaml",
    "src/ov1/market/data.py",
    "src/ov1/market/normalize.py",
    "src/ov1/market/replay_spool.py",
    "tests/test_r4b1c2_resource_gap.py",
    "tests/test_r4b1c2_resource_gap_helpers.ps1",
    "tests/test_r4b1c2_resource_gap_native.ps1",
    "tests/test_r4b1c2_resource_gap_package009_startup.ps1",
    "tests/test_r4b1c2_package009.py",
    "tests/test_r4b1c2_source_byte_accounting.py",
    "tests/fixtures/r4b1c2_delayed_progress_child.py",
    "tools/market_data/prepare_r4b1c2_package009.py",
}
PACKAGE010_REQUIRED_CODE_PATHS = _PACKAGE009_REQUIRED_CODE_PATHS | {
    "tests/test_r4b1c2_host_resource_guard.ps1",
    "tests/test_r4b1c2_package010.py",
    "tools/market_data/prepare_r4b1c2_package010.py",
}
PACKAGE011_REQUIRED_CODE_PATHS = (
    PACKAGE010_REQUIRED_CODE_PATHS
    | set(SUCCESSOR_REQUIRED_CODE_PATHS)
    | {
        "tests/test_r4b1c2_backing_device_observer.ps1",
        "tests/test_r4b1c2_eligibility_contract.py",
        "tests/test_r4b1c2_package011.py",
        "tests/test_r4b1c2_package011_startup.ps1",
        "tools/market_data/prepare_r4b1c2_package011.py",
    }
)
PACKAGE012_REQUIRED_CODE_PATHS = PACKAGE011_REQUIRED_CODE_PATHS | {
    "tests/test_r4b1c2_package012.py",
    "tests/test_r4b1c2_package012_startup.ps1",
    "tools/market_data/prepare_r4b1c2_package012.py",
}
PACKAGE013_REQUIRED_CODE_PATHS = PACKAGE012_REQUIRED_CODE_PATHS | {
    "tests/test_r4b1c2_artifact_paths.py",
    "tests/test_r4b1c2_package012_artifact_mismatch_reproduction.ps1",
    "tests/test_r4b1c2_package013.py",
    "tests/test_r4b1c2_package013_startup.ps1",
    "tests/test_r4b1c2_prelaunch_only_contract.ps1",
    "tools/market_data/prepare_r4b1c2_package013.py",
    "tools/market_data/r4b1c2_artifact_paths.py",
}
PACKAGE014_REQUIRED_CODE_PATHS = PACKAGE013_REQUIRED_CODE_PATHS | {
    "src/ov1/market/normalize.py",
    "src/ov1/market/replay_spool.py",
    "tests/test_market_data_capture.py",
    "tests/test_r4b1c2_low_resource_v1.py",
    "tests/test_r4b1c2_low_resource_v1.ps1",
    "tests/low_resource_v1_readiness.psm1",
    "tests/test_r4b1c2_low_resource_v1_readiness.ps1",
    "tools/market_data/qualify_r4b1c2_package014.py",
    "tools/market_data/qualify_r4_replay.py",
    "tools/market_data/prepare_r4b1c2_package014.py",
    "tools/market_data/profile_r4b1c2_resource_gap009.py",
    "tools/market_data/r4b1c2_artifact_paths.py",
    "tools/market_data/r4b1c2_resource_gap_native.cs",
    "tools/market_data/run_r4b1c2_resource_gap.ps1",
    "tools/market_data/r4b1c2_direct_python_resource_qualification.py",
    "tools/market_data/run_r4b1c2_direct_python_resource_qualification.ps1",
    "tests/test_r4b1c2_direct_python_resource_qualification.py",
}


def package014_launch_provenance_valid(
    qualification_receipt: Any,
    cpu_marker: Any,
    replay_marker: Any,
    implementation_hashes: Any,
    *,
    code_commit: Any,
) -> bool:
    """Bind package-base, actual launch commit, and both qualification scripts."""
    if not all(
        isinstance(value, dict)
        for value in (qualification_receipt, cpu_marker, replay_marker, implementation_hashes)
    ):
        return False
    launch_head = qualification_receipt.get("launch_head")
    if not isinstance(launch_head, str) or re.fullmatch(r"[0-9a-f]{40,64}", launch_head) is None:
        return False
    cpu = qualification_receipt.get("cpu_control_synthetic")
    replay = qualification_receipt.get("small_replay_smoke")
    cpu_result = cpu.get("result") if isinstance(cpu, dict) else None
    replay_result = replay.get("result") if isinstance(replay, dict) else None
    cpu_attempt_id = cpu_marker.get("attempt_id")
    replay_attempt_id = replay_marker.get("attempt_id")
    return bool(
        code_commit == launch_head
        and qualification_receipt.get("starting_head") == PACKAGE014_LEGACY_STARTING_HEAD
        and cpu_marker.get("starting_head") == PACKAGE014_LEGACY_STARTING_HEAD
        and replay_marker.get("starting_head") == PACKAGE014_LEGACY_STARTING_HEAD
        and cpu_marker.get("launch_head") == launch_head
        and replay_marker.get("launch_head") == launch_head
        and isinstance(cpu_result, dict)
        and cpu_result.get("launch_head") == launch_head
        and isinstance(cpu_attempt_id, str)
        and bool(cpu_attempt_id.strip())
        and cpu_result.get("attempt_id") == cpu_attempt_id
        and isinstance(replay_result, dict)
        and replay_result.get("launch_head") == launch_head
        and isinstance(replay_attempt_id, str)
        and bool(replay_attempt_id.strip())
        and replay_result.get("attempt_id") == replay_attempt_id
        and cpu_marker.get("qualification_script_sha256")
        == implementation_hashes.get("tests/test_r4b1c2_low_resource_v1.ps1")
        and replay_marker.get("qualification_script_sha256")
        == implementation_hashes.get("tools/market_data/qualify_r4b1c2_package014.py")
    )


def package014_direct_python_provenance_valid(
    qualification_receipt: Any,
    direct_marker: Any,
    implementation_hashes: Any,
    *,
    code_commit: Any,
) -> bool:
    """Bind the direct Python proof, one-use marker, pinned code, and Package014 base."""
    if not all(
        isinstance(value, dict)
        for value in (qualification_receipt, direct_marker, implementation_hashes)
    ):
        return False
    direct = qualification_receipt.get("direct_python_resource_qualification")
    result = direct.get("result") if isinstance(direct, dict) else None
    marker_binding = direct.get("consumption_marker") if isinstance(direct, dict) else None
    if not isinstance(marker_binding, dict):
        return False
    attempt_id = direct_marker.get("attempt_id")
    launch_head = qualification_receipt.get("launch_head")
    return bool(
        qualification_receipt.get("schema") == "ov1.r4b1c2.package014.low-resource-qualification.v2"
        and qualification_receipt.get("starting_head") == PACKAGE014_STARTING_HEAD
        and isinstance(launch_head, str)
        and re.fullmatch(r"[0-9a-f]{40,64}", launch_head) is not None
        and launch_head == code_commit
        and qualification_receipt.get("implementation_file_sha256") == implementation_hashes
        and set(implementation_hashes) == PACKAGE014_DIRECT_QUALIFICATION_IMPLEMENTATION_PATHS
        and direct_marker.get("schema") == "ov1.r4b1c2.package014.direct-python-consumption.v1"
        and direct_marker.get("package_id") == PACKAGE014_ID
        and direct_marker.get("check_id") == "DIRECT_PYTHON_RESOURCE_REPLAY_SMOKE"
        and direct_marker.get("source_id") == SOURCE_ID
        and direct_marker.get("source_identity") == SOURCE_IDENTITY
        and direct_marker.get("starting_head") == PACKAGE014_STARTING_HEAD
        and direct_marker.get("launch_head") == launch_head
        and direct_marker.get("attempt_consumed") is True
        and direct_marker.get("child_creation_authorized") is True
        and direct_marker.get("owner_initiated") is True
        and direct_marker.get("owner_measurement_authorization_created") is False
        and direct_marker.get("automatic_retry") is False
        and direct_marker.get("retry_permitted") is False
        and direct_marker.get("measurement_launched") is False
        and direct_marker.get("package014_measurement") is False
        and direct_marker.get("implementation_file_sha256") == implementation_hashes
        and direct_marker.get("qualification_script_sha256")
        == implementation_hashes.get(
            "tools/market_data/run_r4b1c2_direct_python_resource_qualification.ps1"
        )
        and isinstance(attempt_id, str)
        and bool(attempt_id.strip())
        and isinstance(result, dict)
        and result.get("attempt_id") == attempt_id
        and result.get("launch_head") == launch_head
        and marker_binding.get("attempt_id") == attempt_id
        and marker_binding.get("launch_head") == launch_head
    )


LOW_RESOURCE_V1_THREAD_ENVIRONMENT = {
    "OMP_NUM_THREADS": "1",
    "OPENBLAS_NUM_THREADS": "1",
    "MKL_NUM_THREADS": "1",
    "NUMEXPR_NUM_THREADS": "1",
    "BLIS_NUM_THREADS": "1",
}


def low_resource_v1_actual_writer_environment_valid(cpu_result: Any) -> bool:
    """Require bounded actual environment readback tied to the identified writer."""
    if not isinstance(cpu_result, Mapping):
        return False
    actual_environment = cpu_result.get("actual_writer_environment")
    configured_policy = cpu_result.get("configured_thread_policy")
    if (
        type(actual_environment) is not dict
        or set(actual_environment) != set(LOW_RESOURCE_V1_THREAD_ENVIRONMENT)
        or type(configured_policy) is not dict
        or set(configured_policy) != set(LOW_RESOURCE_V1_THREAD_ENVIRONMENT)
        or configured_policy != LOW_RESOURCE_V1_THREAD_ENVIRONMENT
        or any(
            type(actual_environment.get(name)) is not str or actual_environment[name] != expected
            for name, expected in LOW_RESOURCE_V1_THREAD_ENVIRONMENT.items()
        )
    ):
        return False

    binding = cpu_result.get("actual_writer_environment_binding")
    required_binding_fields = {
        "evidence_source",
        "attempt_id",
        "writer_pid",
        "writer_role",
        "writer_pid_source",
    }
    if type(binding) is not dict or set(binding) != required_binding_fields:
        return False
    attempt_id = cpu_result.get("attempt_id")
    writer_pid = binding.get("writer_pid")
    if (
        type(attempt_id) is not str
        or not attempt_id.strip()
        or binding.get("evidence_source") != "IDENTIFIED_READINESS_WRITER_ARTIFACT"
        or binding.get("attempt_id") != attempt_id
        or binding.get("writer_role") != "READINESS_WRITER"
        or cpu_result.get("expected_writer_role") != "READINESS_WRITER"
        or cpu_result.get("descendant_readiness_state") != "DESCENDANT_READY"
        or type(writer_pid) is not int
        or writer_pid <= 0
        or any(
            type(cpu_result.get(name)) is not int or cpu_result[name] != writer_pid
            for name in ("expected_writer_pid", "descendant_pid", "descendant_environment_pid")
        )
    ):
        return False

    writer_pid_source = binding.get("writer_pid_source")
    return bool(
        writer_pid_source in {"PARENT_RETURNED", "PID_FILE"}
        and writer_pid_source == cpu_result.get("writer_pid_source")
    )


SOURCE_VERIFY_SPOOL_BUILD_SINGLE_PASS = {
    "result": "NOT_APPLIED",
    "reason_code": "SINGLE_PASS_EQUIVALENCE_NOT_PROVEN",
    "reason": (
        "The current source-build path first calls verify_raw_session_stream to authenticate "
        "the complete raw input and establish its trusted manifest, then iterates "
        "_iter_verified_raw_records to build the temporary replay spool. Combining those passes "
        "would change the trust-boundary, progress, and failure-publication sequence. No simple "
        "deterministic fixture currently proves exact source identity, spool bytes, and "
        "late-failure "
        "nonpublication equivalence, so the existing two-pass behavior is retained."
    ),
}


def low_resource_v1_profile(logical_processor_count: int) -> dict[str, Any]:
    """Build the package-bound one-logical-core hard-cap profile."""
    if type(logical_processor_count) is not int or logical_processor_count <= 0:
        raise ResourceGapError("LOW_RESOURCE_V1 logical processor count must be a positive integer")
    cpu_rate = 10000 // logical_processor_count
    if cpu_rate <= 0:
        raise ResourceGapError("LOW_RESOURCE_V1 one-core CPU cap is not representable")
    return {
        "policy_id": "LOW_RESOURCE_V1",
        "policy_version": 1,
        "heavy_concurrency": 1,
        "cpu_budget_mode": "ONE_LOGICAL_CORE_EQUIVALENT",
        "worker_process_concurrency": 1,
        "worker_thread_concurrency": 1,
        "worker_concurrency": {"processes": 1, "threads": 1},
        "cpu_budget_cores": 1.0,
        "process_priority": "BELOW_NORMAL",
        "native_thread_limit": 1,
        "memory_hard_limit_bytes": RSS_CAP_BYTES,
        "heartbeat_interval_seconds": HEARTBEAT_SECONDS,
        "watchdog_seconds": ADMIN_STOP_SECONDS,
        "logical_processor_count": logical_processor_count,
        "cpu_rate_denominator": 10000,
        "cpu_rate_basis_points": cpu_rate,
        "configured_cpu_rate": cpu_rate,
        "configured_cpu_rate_unit": "1/10000-of-host-capacity",
        "cpu_rate_control_flags": 5,
        "native_thread_environment": dict(LOW_RESOURCE_V1_THREAD_ENVIRONMENT),
    }


SUCCESSOR_QUALIFICATION_RECEIPTS = {
    "host_resource_guard": {
        "path": "evidence/OV1-001/R4B1C2_WHOLE_HOST_RESOURCE_GUARD_REPAIR/"
        "OV1-001_R4B1C2_WHOLE_HOST_RESOURCE_GUARD_REPAIR_EVIDENCE_RECEIPT.json",
        "sha256": "8663dde7c011497797805bab3450ac65f38008915e6b8eea199905c29675fc13",
    },
    "backing_device_observer": {
        "path": "evidence/OV1-001/R4B1C2_SUCCESSOR_ELIGIBILITY_SOURCE_BUILD_CLOSURE/"
        "OV1-001_SUCCESSOR_MEASUREMENT_ELIGIBILITY_CONTRACT_REPAIR_EVIDENCE_RECEIPT.json",
        "sha256": "b9e6d70371f3f60363024f147770d2ea1f74cc86ce9557a03ef927220d7bde4e",
    },
    "source_build_progress": {
        "path": "evidence/OV1-001/R4B1C2_SUCCESSOR_ELIGIBILITY_SOURCE_BUILD_CLOSURE/"
        "OV1-001_SUCCESSOR_MEASUREMENT_ELIGIBILITY_CONTRACT_REPAIR_EVIDENCE_RECEIPT.json",
        "sha256": "b9e6d70371f3f60363024f147770d2ea1f74cc86ce9557a03ef927220d7bde4e",
    },
    "process_lifecycle": {
        "path": "evidence/OV1-001/R4B1C2_PACKAGE006_LIFECYCLE_FORENSIC_REPAIR/"
        "OV1-001_R4B1C2_PACKAGE006_LIFECYCLE_FORENSIC_REPAIR_RECEIPT.json",
        "sha256": "4ef5ea27bcfdda77ecf0734116f20b8c6e787d9dc38f1513e56a94089769dd01",
    },
}

_PACKAGE_CONTEXTS: dict[str, dict[str, Any]] = {
    PACKAGE009_ID: {
        "task_id": PACKAGE009_TASK_ID,
        "output_relative": PACKAGE009_OUTPUT_RELATIVE,
        "package_relative": PACKAGE009_PACKAGE_RELATIVE,
        "allowed_delivery_paths": PACKAGE009_ALLOWED_DELIVERY_PATHS,
        "marker_path_rule": PACKAGE009_MARKER_PATH_RULE,
        "required_code_paths": _PACKAGE009_REQUIRED_CODE_PATHS,
        "package_009_launched": False,
    },
    PACKAGE010_ID: {
        "task_id": PACKAGE010_TASK_ID,
        "output_relative": PACKAGE010_OUTPUT_RELATIVE,
        "package_relative": PACKAGE010_PACKAGE_RELATIVE,
        "allowed_delivery_paths": PACKAGE010_ALLOWED_DELIVERY_PATHS,
        "marker_path_rule": PACKAGE010_MARKER_PATH_RULE,
        "required_code_paths": PACKAGE010_REQUIRED_CODE_PATHS,
        "package_009_launched": True,
    },
    PACKAGE011_ID: {
        "task_id": PACKAGE011_TASK_ID,
        "output_relative": PACKAGE011_OUTPUT_RELATIVE,
        "package_relative": PACKAGE011_PACKAGE_RELATIVE,
        "allowed_delivery_paths": PACKAGE011_ALLOWED_DELIVERY_PATHS,
        "marker_path_rule": PACKAGE011_MARKER_PATH_RULE,
        "required_code_paths": PACKAGE011_REQUIRED_CODE_PATHS,
        "package_009_launched": True,
    },
    PACKAGE012_ID: {
        "task_id": PACKAGE012_TASK_ID,
        "output_relative": PACKAGE012_OUTPUT_RELATIVE,
        "package_relative": PACKAGE012_PACKAGE_RELATIVE,
        "allowed_delivery_paths": PACKAGE012_ALLOWED_DELIVERY_PATHS,
        "marker_path_rule": PACKAGE012_MARKER_PATH_RULE,
        "required_code_paths": PACKAGE012_REQUIRED_CODE_PATHS,
        "package_009_launched": True,
    },
    PACKAGE013_ID: {
        "task_id": PACKAGE013_TASK_ID,
        "output_relative": PACKAGE013_OUTPUT_RELATIVE,
        "package_relative": PACKAGE013_PACKAGE_RELATIVE,
        "allowed_delivery_paths": PACKAGE013_ALLOWED_DELIVERY_PATHS,
        "marker_path_rule": PACKAGE013_MARKER_PATH_RULE,
        "required_code_paths": PACKAGE013_REQUIRED_CODE_PATHS,
        "package_009_launched": True,
    },
    PACKAGE014_ID: {
        "task_id": PACKAGE014_TASK_ID,
        "output_relative": PACKAGE014_OUTPUT_RELATIVE,
        "package_relative": PACKAGE014_PACKAGE_RELATIVE,
        "allowed_delivery_paths": PACKAGE014_ALLOWED_DELIVERY_PATHS,
        "marker_path_rule": PACKAGE014_MARKER_PATH_RULE,
        "required_code_paths": PACKAGE014_REQUIRED_CODE_PATHS,
        "package_009_launched": True,
    },
}

PACKAGE_ID = PACKAGE009_ID
TASK_ID = PACKAGE009_TASK_ID
OUTPUT_RELATIVE = PACKAGE009_OUTPUT_RELATIVE
PACKAGE_RELATIVE = PACKAGE009_PACKAGE_RELATIVE
ALLOWED_DELIVERY_PATHS = PACKAGE009_ALLOWED_DELIVERY_PATHS
PERSISTENT_ONE_USE_MARKER_PATH_RULE = PACKAGE009_MARKER_PATH_RULE
IO_CLASSES = (
    "SOURCE",
    "SPOOL_BUILD_INPUT",
    "SPOOL_BUILD_OUTPUT",
    "SPOOL_VERIFY",
    "TRAVERSAL_A",
    "A_DIGESTS",
    "A_PROBES",
    "A_DIAGNOSTICS",
    "TRAVERSAL_B",
    "B_DIGESTS",
    "B_PROBES",
    "COMPARISON",
    "PROGRESS",
    "HEARTBEAT",
    "RESOURCE_SAMPLES",
    "STDOUT",
    "STDERR",
    "REPORT",
    "TERMINAL_RECEIPT",
    "TEMP_FILES",
    "MANIFEST_INVENTORY",
    "OTHER",
)
_INTERRUPTED = False


class ResourceGapError(RuntimeError):
    """A fail-closed Package 009 measurement error."""


def _configure_package_context(package_id: Any) -> dict[str, Any]:
    """Select one fixed package identity while reusing the qualified profile."""
    global PACKAGE_ID, TASK_ID, OUTPUT_RELATIVE, PACKAGE_RELATIVE
    global ALLOWED_DELIVERY_PATHS, PERSISTENT_ONE_USE_MARKER_PATH_RULE
    if not isinstance(package_id, str) or package_id not in _PACKAGE_CONTEXTS:
        raise ResourceGapError("unexpected owner resource-gap package")
    context = _PACKAGE_CONTEXTS[package_id]
    PACKAGE_ID = package_id
    TASK_ID = str(context["task_id"])
    OUTPUT_RELATIVE = cast(Path, context["output_relative"])
    PACKAGE_RELATIVE = cast(Path, context["package_relative"])
    ALLOWED_DELIVERY_PATHS = cast(set[str], context["allowed_delivery_paths"])
    PERSISTENT_ONE_USE_MARKER_PATH_RULE = str(context["marker_path_rule"])
    return context


def _validate_source_pre_hash_byte_totals(
    source_hash_read_bytes: int, raw_bytes: int, normalized_bytes: int
) -> None:
    if raw_bytes != 1_138_396_986 or normalized_bytes != 1_349_330_750:
        raise ResourceGapError("pinned source byte extents differ")
    if source_hash_read_bytes != SOURCE_BYTES:
        raise ResourceGapError("source size differs from the pinned 2,489,906,215 bytes")


def validate_source_metadata(package: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Check the manifest-selected source extent using file metadata only."""
    selected_names, raw_names, _expected_hashes, expected_source = (
        qualification._source_artifact_selection(SOURCE)
    )
    if len(selected_names) != SOURCE_SELECTED_FILE_COUNT or len(set(selected_names)) != len(
        selected_names
    ):
        raise ResourceGapError("selected source file count or uniqueness differs from Package 009")
    entries = list(SOURCE.iterdir())
    if {entry.name for entry in entries} != set(selected_names) or any(
        entry.is_symlink() or not entry.is_file() for entry in entries
    ):
        raise ResourceGapError(
            "selected source file tree contains a missing, linked, or extra path"
        )
    sizes = {entry.name: entry.stat(follow_symlinks=False).st_size for entry in entries}
    source_bytes = qualification._source_tree_total_bytes(selected_names, sizes)
    raw_bytes = sum(sizes[name] for name in raw_names)
    normalized_bytes = sizes["normalized.jsonl"]
    names_sha256 = hashlib.sha256(
        ("\n".join(sorted(selected_names)) + "\n").encode("utf-8")
    ).hexdigest()
    capture_manifest_occurrences = selected_names.count("capture-manifest.json")
    if (
        source_bytes != SOURCE_BYTES
        or raw_bytes != expected_source["raw_bytes"]
        or normalized_bytes != expected_source["normalized_bytes"]
        or names_sha256 != SOURCE_SELECTED_NAMES_SHA256
        or capture_manifest_occurrences != 1
    ):
        raise ResourceGapError("metadata-only selected source identity differs from Package 009")
    if package is not None:
        expected_fields = {
            "source_bytes": source_bytes,
            "source_selected_file_count": len(selected_names),
            "source_selected_file_names_sha256": names_sha256,
            "source_selected_file_contract": SOURCE_SELECTION_CONTRACT,
            "source_selected_duplicate_path_count": 0,
        }
        if any(package.get(key) != value for key, value in expected_fields.items()):
            raise ResourceGapError("Package 009 source-selection contract differs from metadata")
    return {
        "result": "PASS_METADATA_ONLY",
        "selected_file_count": len(selected_names),
        "selected_bytes": source_bytes,
        "duplicate_selected_paths": len(selected_names) - len(set(selected_names)),
        "capture_manifest_occurrences": capture_manifest_occurrences,
        "selected_file_names_sha256": names_sha256,
        "raw_bytes": raw_bytes,
        "normalized_bytes": normalized_bytes,
        "payload_bytes_read": 0,
    }


@dataclass(slots=True)
class FileIo:
    path: str
    io_class: str
    read_bytes: int = 0
    write_bytes: int = 0
    read_operations: int = 0
    write_operations: int = 0
    authenticated_logical_bytes: int = 0


class IoLedger:
    """Logical file payload ledger; authenticated bytes are a non-additive subset."""

    def __init__(self, source: Path, output: Path) -> None:
        self.source = source.resolve()
        self.output = output.resolve()
        self.phase = "PACKAGE_PREFLIGHT"
        self.files: dict[tuple[str, str], FileIo] = {}
        self.total_read_bytes = 0
        self._lock = threading.Lock()

    def set_phase(self, phase: str) -> None:
        self.phase = phase

    def mark_authenticated(self, path: Path, count: int, observed_read_bytes: int) -> None:
        if count < 0 or observed_read_bytes != count:
            raise ResourceGapError(
                "authenticated read differs from the instrumented logical file read"
            )
        key = str(self._canonical_path(path))
        with self._lock:
            io_class = self._class(path)
            row = self.files.get((key, io_class))
            if row is None:
                raise ResourceGapError(
                    "authenticated read was absent from the per-path/phase I/O ledger"
                )
            row.authenticated_logical_bytes += count

    def _class(self, path: Path) -> str:
        try:
            resolved = path.resolve(strict=False)
        except OSError:
            resolved = path.absolute()
        if resolved.is_relative_to(self.output) and path.name.endswith(".tmp"):
            atomic_json = re.fullmatch(r"\.(.+\.json)\.\d+\.tmp", path.name)
            if atomic_json is None:
                return "TEMP_FILES"
            resolved = (self.output / atomic_json.group(1)).resolve(strict=False)
        try:
            resolved.relative_to(self.output / ".ov1-replay-spools")
            if self.phase == "SPOOL_INVENTORY":
                return "MANIFEST_INVENTORY"
            if self.phase in {"SPOOL_VERIFY_PRE", "SPOOL_VERIFY_POST"}:
                return "SPOOL_VERIFY"
            if self.phase.startswith("TRAVERSAL_A") or self.phase == "TRAVERSAL_A":
                return "TRAVERSAL_A"
            if self.phase.startswith("A_DIGEST"):
                return "A_DIGESTS"
            if self.phase.startswith("A_PROBE"):
                return "A_PROBES"
            if self.phase.startswith("A_DIAGNOSTIC") or self.phase.startswith("A_SNAPSHOT"):
                return "A_DIAGNOSTICS"
            if self.phase.startswith("TRAVERSAL_B") or self.phase == "TRAVERSAL_B":
                return "TRAVERSAL_B"
            if self.phase.startswith("B_DIGEST"):
                return "B_DIGESTS"
            if self.phase.startswith("B_PROBE"):
                return "B_PROBES"
            if self.phase == "COMPARISON":
                return "COMPARISON"
            return "SPOOL_BUILD_OUTPUT"
        except ValueError:
            pass
        try:
            resolved.relative_to(self.source)
            if self.phase == "SOURCE_BUILD":
                return "SPOOL_BUILD_INPUT"
            if self.phase == "SOURCE_POST_HASH":
                return "SOURCE"
            if self.phase.startswith("TRAVERSAL_A"):
                return "TRAVERSAL_A"
            if self.phase.startswith("A_DIGEST"):
                return "A_DIGESTS"
            if self.phase.startswith("A_PROBE"):
                return "A_PROBES"
            if self.phase.startswith("A_DIAGNOSTIC") or self.phase.startswith("A_SNAPSHOT"):
                return "A_DIAGNOSTICS"
            if self.phase.startswith("TRAVERSAL_B"):
                return "TRAVERSAL_B"
            if self.phase.startswith("B_DIGEST"):
                return "B_DIGESTS"
            if self.phase.startswith("B_PROBE"):
                return "B_PROBES"
            if self.phase == "SOURCE_PRE_HASH":
                return "SOURCE"
            return "SOURCE"
        except ValueError:
            pass
        if resolved in (
            PLAN,
            R4_RECEIPT,
            GAP_REVIEW_RECEIPT,
            ROOT / PACKAGE009_PACKAGE_RELATIVE,
            ROOT / PACKAGE010_PACKAGE_RELATIVE,
            ROOT / PACKAGE011_PACKAGE_RELATIVE,
            ROOT / PACKAGE012_PACKAGE_RELATIVE,
        ):
            return "MANIFEST_INVENTORY"
        category_path = resolved
        if category_path == self.output / PROGRESS_NAME:
            return "PROGRESS"
        if category_path == self.output / IO_LEDGER_NAME:
            return "REPORT"
        if category_path == self.output / PHASE_TIMING_NAME:
            return "REPORT"
        if category_path == self.output / REPORT_NAME:
            return "REPORT"
        if category_path == self.output / FAILURE_NAME:
            return "REPORT"
        if category_path == self.output / "owner-wrapper-heartbeat.json":
            return "HEARTBEAT"
        if category_path == self.output / "process-tree-resource-samples.jsonl":
            return "RESOURCE_SAMPLES"
        if category_path == self.output / "measurement.stdout.log":
            return "STDOUT"
        if category_path == self.output / "measurement.stderr.log":
            return "STDERR"
        if category_path == self.output / "owner-resource-terminal-receipt.json":
            return "TERMINAL_RECEIPT"
        if category_path == self.output / OUTPUT_MANIFEST_NAME:
            return "MANIFEST_INVENTORY"
        if resolved.is_relative_to(self.output):
            return "TEMP_FILES" if path.name.endswith(".tmp") else "OTHER"
        if resolved.is_relative_to(ROOT):
            return "MANIFEST_INVENTORY"
        return "OTHER"

    def record(
        self, path: Path, direction: str, count: int, *, authenticated: bool = False
    ) -> None:
        if direction not in {"read", "write"} or count < 0:
            raise ResourceGapError("invalid logical I/O observation")
        key = str(self._canonical_path(path))
        with self._lock:
            io_class = self._class(path)
            row = self.files.get((key, io_class))
            if row is None:
                row = FileIo(path=key, io_class=io_class)
                self.files[(key, io_class)] = row
            if direction == "read":
                row.read_bytes += count
                row.read_operations += 1
                self.total_read_bytes += count
                if authenticated:
                    row.authenticated_logical_bytes += count
                if self.total_read_bytes > IO_CAP_BYTES:
                    raise ResourceGapError(
                        "cumulative logical read I/O exceeded the unchanged 64-GiB cap"
                    )
            else:
                row.write_bytes += count
                row.write_operations += 1

    @staticmethod
    def _canonical_path(path: Path) -> Path:
        match = re.fullmatch(r"\.(.+\.json)\.\d+\.tmp", path.name)
        return path.with_name(match.group(1)) if match else path.resolve(strict=False)

    def record_operation(self, path: Path, direction: str, io_class: str) -> None:
        if direction not in {"read", "write"} or io_class not in IO_CLASSES:
            raise ResourceGapError("invalid zero-byte logical file operation")
        key = str(path.resolve(strict=False))
        with self._lock:
            row = self.files.get((key, io_class))
            if row is None:
                row = FileIo(path=key, io_class=io_class)
                self.files[(key, io_class)] = row
            if direction == "read":
                row.read_operations += 1
            else:
                row.write_operations += 1

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            rows: list[dict[str, Any]] = [
                {
                    "path": item.path,
                    "class": item.io_class,
                    "read_bytes": item.read_bytes,
                    "write_bytes": item.write_bytes,
                    "read_operations": item.read_operations,
                    "write_operations": item.write_operations,
                    "authenticated_logical_bytes_subset": item.authenticated_logical_bytes,
                }
                for item in sorted(self.files.values(), key=lambda item: (item.path, item.io_class))
            ]
            total_read_bytes = self.total_read_bytes
        totals: dict[str, dict[str, int]] = defaultdict(
            lambda: {
                "read_bytes": 0,
                "write_bytes": 0,
                "read_operations": 0,
                "write_operations": 0,
                "authenticated_logical_bytes_subset": 0,
            }
        )
        for row in rows:
            total = totals[cast(str, row["class"])]
            for name in total:
                total[name] += cast(int, row[name])
        io_keys = (
            "read_bytes",
            "write_bytes",
            "read_operations",
            "write_operations",
            "authenticated_logical_bytes_subset",
        )
        complete_totals: dict[str, dict[str, int]] = {
            name: {key: 0 for key in io_keys} for name in IO_CLASSES
        }
        for io_class, values in totals.items():
            complete_totals[io_class] = dict(values)
        return {
            "semantics": (
                "Logical payload bytes delivered to or accepted from instrumented "
                "Python file APIs; "
                "operation counts are API calls, not kernel syscalls. Authenticated logical bytes "
                "are a subset annotation, never added to read_bytes. Windows process I/O transfer "
                "counters and wrapper file observations are reported separately, not summed."
            ),
            "files": rows,
            "by_class": dict(sorted(complete_totals.items())),
            "read_bytes": total_read_bytes,
            "write_bytes": sum(row["write_bytes"] for row in rows),
            "read_operations": sum(row["read_operations"] for row in rows),
            "write_operations": sum(row["write_operations"] for row in rows),
            "authenticated_logical_bytes": sum(
                row["authenticated_logical_bytes_subset"] for row in rows
            ),
        }


class TrackedFile:
    """File proxy that counts logical payloads from `open`, `Path.open`, and `io.open`."""

    def __init__(self, stream: Any, path: Path, mode: str, ledger: IoLedger) -> None:
        self._stream = stream
        self._path = path
        self._ledger = ledger
        self._readable = "r" in mode or "+" in mode
        self._writable = any(flag in mode for flag in "wax+")

    @staticmethod
    def _payload_size(value: Any, stream: Any) -> int:
        if isinstance(value, bytes | bytearray | memoryview):
            return len(value)
        if isinstance(value, str):
            return len(value.encode(getattr(stream, "encoding", None) or "utf-8"))
        return 0

    def read(self, size: int = -1) -> Any:
        value = self._stream.read(size)
        if self._readable:
            self._ledger.record(self._path, "read", self._payload_size(value, self._stream))
        return value

    def read1(self, size: int = -1) -> Any:
        value = self._stream.read1(size)
        if self._readable:
            self._ledger.record(self._path, "read", self._payload_size(value, self._stream))
        return value

    def readline(self, size: int = -1) -> Any:
        value = self._stream.readline(size)
        if self._readable:
            self._ledger.record(self._path, "read", self._payload_size(value, self._stream))
        return value

    def readlines(self, hint: int = -1) -> Any:
        values = self._stream.readlines(hint)
        if self._readable:
            amount = sum(self._payload_size(value, self._stream) for value in values)
            self._ledger.record(self._path, "read", amount)
        return values

    def readinto(self, buffer: Any) -> Any:
        count = self._stream.readinto(buffer)
        if self._readable:
            self._ledger.record(self._path, "read", int(count or 0))
        return count

    def write(self, value: Any) -> Any:
        result = self._stream.write(value)
        if self._writable:
            if isinstance(value, str):
                written = len(
                    value[: result if isinstance(result, int) else len(value)].encode(
                        getattr(self._stream, "encoding", None) or "utf-8"
                    )
                )
            else:
                written = min(len(value), result) if isinstance(result, int) else len(value)
            self._ledger.record(self._path, "write", written)
        return result

    def writelines(self, values: Any) -> Any:
        materialized = list(values)
        result = self._stream.writelines(materialized)
        if self._writable:
            amount = sum(self._payload_size(value, self._stream) for value in materialized)
            self._ledger.record(self._path, "write", amount)
        return result

    def __iter__(self) -> TrackedFile:
        return self

    def __next__(self) -> Any:
        value = next(self._stream)
        if self._readable:
            self._ledger.record(self._path, "read", self._payload_size(value, self._stream))
        return value

    def __enter__(self) -> TrackedFile:
        self._stream.__enter__()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool | None:
        self.close()
        return None

    def close(self) -> None:
        if self._stream.closed:
            return
        self._stream.close()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._stream, name)


class TrackedTextStream:
    """Count child stdout/stderr payloads while preserving the redirected stream."""

    def __init__(self, stream: Any, path: Path, ledger: IoLedger) -> None:
        self._stream = stream
        self._path = path
        self._ledger = ledger

    def write(self, value: str) -> int:
        result = self._stream.write(value)
        written = value[: cast(int, result)].encode(
            getattr(self._stream, "encoding", None) or "utf-8", errors="replace"
        )
        if written:
            self._ledger.record(self._path, "write", len(written))
        return cast(int, result)

    def flush(self) -> None:
        self._stream.flush()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._stream, name)


class OpenInstrumentation:
    def __init__(self, ledger: IoLedger) -> None:
        self.ledger = ledger
        self._patches: list[Any] = []

    def __enter__(self) -> OpenInstrumentation:
        for target, name in ((builtins, "open"), (io, "open")):
            original = getattr(target, name)

            def tracked_open(
                file: Any,
                mode: str = "r",
                *args: Any,
                _original: Callable[..., Any] = original,
                **kwargs: Any,
            ) -> Any:
                stream = _original(file, mode, *args, **kwargs)
                if isinstance(file, str | os.PathLike):
                    path = Path(file)
                    if (
                        any(flag in mode for flag in "wax")
                        and path.name.endswith(".tmp")
                        and path.resolve(strict=False).is_relative_to(self.ledger.output)
                    ):
                        self.ledger.record_operation(path, "write", "TEMP_FILES")
                    return TrackedFile(stream, path, mode, self.ledger)
                return stream

            patcher = patch.object(target, name, tracked_open)
            patcher.start()
            self._patches.append(patcher)
        return self

    def __exit__(self, *_args: Any) -> None:
        for patcher in reversed(self._patches):
            patcher.stop()


@dataclass(slots=True)
class PhaseEvent:
    phase_id: str
    name: str
    start_monotonic_ns: int
    end_monotonic_ns: int
    wall_seconds: float
    process_cpu_seconds: float
    inclusion_relationship: str
    traversal: int | None = None
    observation_role: str = "DISJOINT_PHASE"
    details: dict[str, Any] = field(default_factory=dict)


class PhaseRecorder:
    def __init__(self) -> None:
        self.events: list[PhaseEvent] = []

    @contextmanager
    def span(
        self,
        phase_id: str,
        name: str,
        *,
        inclusion: str = "DISJOINT; INCLUDED ONCE IN TOTAL",
        traversal: int | None = None,
        role: str = "DISJOINT_PHASE",
        details: Mapping[str, Any] | None = None,
    ) -> Iterator[PhaseEvent]:
        start_ns = time.monotonic_ns()
        cpu_ns = time.process_time_ns()
        event = PhaseEvent(
            phase_id=phase_id,
            name=name,
            start_monotonic_ns=start_ns,
            end_monotonic_ns=start_ns,
            wall_seconds=0.0,
            process_cpu_seconds=0.0,
            inclusion_relationship=inclusion,
            traversal=traversal,
            observation_role=role,
            details=dict(details or {}),
        )
        try:
            yield event
        finally:
            end_ns = time.monotonic_ns()
            event.end_monotonic_ns = end_ns
            event.wall_seconds = (end_ns - start_ns) / 1_000_000_000
            event.process_cpu_seconds = (time.process_time_ns() - cpu_ns) / 1_000_000_000
            self.events.append(event)

    def record_aggregate(
        self,
        phase_id: str,
        name: str,
        *,
        start_ns: int,
        end_ns: int,
        active_wall_seconds: float,
        active_cpu_seconds: float,
        calls: int,
    ) -> None:
        self.events.append(
            PhaseEvent(
                phase_id=phase_id,
                name=name,
                start_monotonic_ns=start_ns,
                end_monotonic_ns=end_ns,
                wall_seconds=active_wall_seconds,
                process_cpu_seconds=active_cpu_seconds,
                inclusion_relationship=(
                    "AGGREGATED ACTIVE SUBPHASE; SUM OF NON-OVERLAPPING BUILDER CALLS; "
                    "SUBPHASE OF SOURCE SEMANTIC VERIFICATION"
                ),
                observation_role="AGGREGATED_ACTIVE_SUBPHASES",
                details={
                    "method_calls": calls,
                    "envelope_wall_seconds": (end_ns - start_ns) / 1_000_000_000,
                },
            )
        )

    def aggregate(
        self, phase_id: str, name: str, *, subtract: set[str] | None = None
    ) -> dict[str, Any]:
        members = [item for item in self.events if item.phase_id == phase_id]
        if not members:
            return {
                "phase_id": phase_id,
                "name": name,
                "classification": "UNOBSERVED",
                "segments": [],
                "wall_seconds": None,
                "process_cpu_seconds": None,
            }
        inclusive_wall = sum(item.wall_seconds for item in members)
        inclusive_cpu = sum(item.process_cpu_seconds for item in members)
        parent_intervals = [(item.start_monotonic_ns, item.end_monotonic_ns) for item in members]
        nested = [
            item
            for item in self.events
            if subtract
            and item.phase_id in subtract
            and any(
                item.start_monotonic_ns >= parent_start and item.end_monotonic_ns <= parent_end
                for parent_start, parent_end in parent_intervals
            )
        ]
        nested_wall = sum(item.wall_seconds for item in nested)
        nested_cpu = sum(item.process_cpu_seconds for item in nested)
        return {
            "phase_id": phase_id,
            "name": name,
            "classification": "MEASURED_SINGLE_ATTEMPT",
            "segments": [
                {
                    "start_monotonic_ns": item.start_monotonic_ns,
                    "end_monotonic_ns": item.end_monotonic_ns,
                    "wall_seconds": item.wall_seconds,
                    "process_cpu_seconds": item.process_cpu_seconds,
                    "traversal": item.traversal,
                    "inclusion_relationship": item.inclusion_relationship,
                    "observation_role": item.observation_role,
                    "details": item.details,
                }
                for item in members
            ],
            "start_monotonic_ns": min(item.start_monotonic_ns for item in members),
            "end_monotonic_ns": max(item.end_monotonic_ns for item in members),
            "wall_seconds": max(0.0, inclusive_wall - nested_wall),
            "process_cpu_seconds": max(0.0, inclusive_cpu - nested_cpu),
            "inclusive_wall_seconds": inclusive_wall,
            "inclusive_process_cpu_seconds": inclusive_cpu,
            "subtracted_child_wall_seconds": nested_wall,
            "subtracted_child_cpu_seconds": nested_cpu,
            "uncertainty_seconds": None,
            "planning_upper_seconds": None,
            "uncertainty_reason": (
                "One full-cutoff A+B run is not dispersion. Use only the fixed repeated "
                "micro-measurements declared in this package and accepted comparable evidence; "
                "leave other phase uncertainty unresolved."
            ),
        }


def _phase_ledger_16(timer: PhaseRecorder) -> list[dict[str, Any]]:
    specifications: tuple[tuple[str, str, set[str] | None], ...] = (
        ("01", "Child package and wrapper preflight", None),
        ("02", "Source prehash", None),
        ("03", "Fresh spool pre-verification", None),
        (
            "04",
            "Source semantic verification/normalization exclusive of fresh spool builder",
            {"04S"},
        ),
        ("05", "Traversal A setup", None),
        ("06", "Traversal A including transcript and retained diagnostics", {"07", "08", "09"}),
        ("07", "Traversal A canonical digests", None),
        ("08", "Traversal A bounded probes", None),
        ("09", "Traversal A diagnostics and snapshots", None),
        ("10", "Traversal B setup", None),
        ("11", "Traversal B including transcript", {"12", "13"}),
        ("12", "Traversal B canonical digests", None),
        ("13", "Traversal B probes, foreign-view rejection, and A/B comparison", None),
        ("14", "Source posthash", None),
        ("15", "Fresh spool postverification", None),
        ("16", "Durable report, terminal reporting, and child finalization", None),
    )
    return [
        timer.aggregate(phase_id, name, subtract=subtract)
        for phase_id, name, subtract in specifications
    ]


def _json_bytes(value: Any, *, pretty: bool = False) -> bytes:
    text = json.dumps(
        value,
        indent=2 if pretty else None,
        sort_keys=True,
        separators=None if pretty else (",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return (text + "\n").encode("utf-8")


def _atomic_json(path: Path, value: Any, ledger: IoLedger) -> None:
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    ledger.set_phase("PROGRESS" if path.name == PROGRESS_NAME else "REPORT")
    payload = _json_bytes(value, pretty=True)
    descriptor = os.open(
        temporary,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0),
        0o600,
    )
    try:
        offset = 0
        while offset < len(payload):
            written = os.write(descriptor, payload[offset:])
            if written <= 0:
                raise OSError("atomic JSON output made no write progress")
            ledger.record(path, "write", written)
            offset += written
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    ledger.record_operation(temporary, "write", "TEMP_FILES")
    os.replace(temporary, path)


def _sha256(path: Path, ledger: IoLedger | None = None) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while block := stream.read(1024 * 1024):
            digest.update(block)
            if ledger is not None:
                ledger.record(path, "read", len(block))
    return digest.hexdigest()


def _package014_external_evidence_path(path: Path) -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        raise ResourceGapError("Package 014 qualification requires LOCALAPPDATA")
    owner_root = (Path(local_app_data) / "OV1").resolve()
    resolved = path.resolve(strict=True)
    if path.is_symlink() or not resolved.is_relative_to(owner_root) or not resolved.is_file():
        raise ResourceGapError("Package 014 qualification evidence is outside LOCALAPPDATA\\OV1")
    return resolved


def validate_package(
    package_path: Path,
    package_sha256: str,
    ledger: IoLedger | None = None,
    *,
    package_bytes: bytes | None = None,
) -> dict[str, Any]:
    if package_bytes is not None and not isinstance(package_bytes, bytes):
        raise ResourceGapError("in-memory package candidate must be immutable bytes")
    raw = package_path.read_bytes() if package_bytes is None else package_bytes
    if ledger is not None:
        ledger.record(package_path, "read", len(raw))
    if hashlib.sha256(raw).hexdigest() != package_sha256.lower():
        raise ResourceGapError("package SHA-256 differs from owner command")
    package = json.loads(raw)
    if not isinstance(package, dict):
        raise ResourceGapError("owner resource-gap package is not a JSON object")
    context = _configure_package_context(package.get("package_id"))
    fixed = {
        "task_id": TASK_ID,
        "source_session_id": SOURCE_ID,
        "source_identity": SOURCE_IDENTITY,
        "source_bytes": SOURCE_BYTES,
        "existing_spool_manifest_sha256": SPOOL_SHA256,
        "fresh_spool_bytes_expected": SPOOL_BYTES,
        "target_raw_cutoff": TARGET_RAW,
        "expected_normalized_extent": TARGET_NORMALIZED,
        "rss_cap_bytes": RSS_CAP_BYTES,
        "authenticated_io_cap_bytes": IO_CAP_BYTES,
        "cumulative_logical_read_io_cap_bytes": IO_CAP_BYTES,
        "measurement_administrative_stop_seconds": ADMIN_STOP_SECONDS,
        "max_heavy_concurrency": 1,
        "traversal_b_enabled": True,
        "network_enabled": False,
        "private_api_enabled": False,
        "credentials_enabled": False,
        "account_access_enabled": False,
        "orders_enabled": False,
        "transfers_enabled": False,
        "paper_shadow_live_enabled": False,
        "promotion_enabled": False,
        "automatic_restart": False,
        "automatic_retry": False,
        "automatic_second_attempt": False,
        "automatic_r4b2_launch": False,
        "owner_resource_gap_measurement_authorization_present": False,
        "package_005_launched": True,
        "package_006_launched": True,
        "package_007_launched": True,
        "package_008_launched": True,
        "package_009_launched": context["package_009_launched"],
        "source_selected_file_count": SOURCE_SELECTED_FILE_COUNT,
        "source_selected_file_names_sha256": SOURCE_SELECTED_NAMES_SHA256,
        "source_selected_file_contract": SOURCE_SELECTION_CONTRACT,
        "source_selected_duplicate_path_count": 0,
        "r4b2_launched": False,
        "progress_heartbeat_seconds": HEARTBEAT_SECONDS,
        "progress_startup_timeout_seconds": STARTUP_PROGRESS_TIMEOUT_SECONDS,
        "progress_runtime_stale_timeout_seconds": RUNTIME_PROGRESS_STALE_TIMEOUT_SECONDS,
        "plan_sha256": PINNED_PLAN_SHA256,
        "plan_file_sha256": PLAN_FILE_SHA256,
        "branch": EXPECTED_BRANCH,
        "expected_main": EXPECTED_MAIN,
        "source_capture_manifest_file_sha256": CAPTURE_MANIFEST_FILE_SHA256,
        "source_capture_manifest_sha256": CAPTURE_MANIFEST_SHA256,
        "source_session_manifest_file_sha256": SESSION_MANIFEST_FILE_SHA256,
        "source_session_manifest_sha256": SESSION_MANIFEST_SHA256,
        "capture_receipt_sha256": CAPTURE_RECEIPT_SHA256,
        "r2_receipt_sha256": R2_RECEIPT_SHA256,
        "r4_receipt_sha256": R4_RECEIPT_SHA256,
        "fresh_spool_manifest_sha256": SPOOL_SHA256,
        "persistent_one_use_marker_path_rule": PERSISTENT_ONE_USE_MARKER_PATH_RULE,
        "upstream_ref": f"origin/{EXPECTED_BRANCH}",
        "required_io_classes": list(IO_CLASSES),
        "allowed_delivery_paths": sorted(ALLOWED_DELIVERY_PATHS),
    }
    for key, expected in fixed.items():
        if package.get(key) != expected:
            raise ResourceGapError(f"{PACKAGE_ID} invariant mismatch: {key}")
    if PACKAGE_ID == PACKAGE014_ID:
        resource_profile = package.get("resource_profile")
        if not isinstance(resource_profile, dict):
            raise ResourceGapError("Package 014 LOW_RESOURCE_V1 profile is missing")
        logical_processor_count = resource_profile.get("logical_processor_count")
        if type(logical_processor_count) is not int:
            raise ResourceGapError("Package 014 logical processor count is not an integer")
        expected_profile = low_resource_v1_profile(logical_processor_count)
        if resource_profile != expected_profile:
            raise ResourceGapError(
                "Package 014 LOW_RESOURCE_V1 profile differs from its fixed policy"
            )
        if (
            package.get("source_verify_spool_build_single_pass")
            != SOURCE_VERIFY_SPOOL_BUILD_SINGLE_PASS
        ):
            raise ResourceGapError("Package 014 source verify/spool build disposition differs")
        if (
            package.get("package_013_prepared") is not True
            or package.get("package_013_launched") is not True
            or package.get("package_014_prepared") is not True
            or package.get("package_014_launched") is not False
            or package.get("owner_resource_gap_measurement_authorization_present") is not False
            or package.get("package_013_disposition") != PACKAGE013_TERMINAL_DISPOSITION
        ):
            raise ResourceGapError("Package 013 consumed/no-retry disposition is missing")
        prior_receipt_path = ROOT / PACKAGE013_TERMINAL_RECEIPT
        if (
            prior_receipt_path.is_symlink()
            or not prior_receipt_path.is_file()
            or _sha256(prior_receipt_path) != PACKAGE013_TERMINAL_RECEIPT_SHA256
        ):
            raise ResourceGapError("Package 013 terminal adjudication receipt changed")
        prior_receipt = json.loads(prior_receipt_path.read_text(encoding="utf-8"))
        prior_authorization = prior_receipt.get("authorization")
        prior_attempt = prior_receipt.get("attempt")
        if (
            prior_receipt.get("verdict") != "INCOMPLETE"
            or prior_receipt.get("delivery", {}).get("package_sha256") != PACKAGE013_SHA256
            or prior_receipt.get("delivery", {}).get("head") != PACKAGE013_DELIVERY_HEAD
            or not isinstance(prior_authorization, dict)
            or prior_authorization.get("consumed") is not True
            or prior_authorization.get("attempt_count") != 1
            or prior_authorization.get("no_retry") is not True
            or prior_authorization.get("consumption_marker_sha256")
            != PACKAGE013_CONSUMPTION_MARKER_SHA256
            or not isinstance(prior_attempt, dict)
            or prior_attempt.get("attempt_id") != PACKAGE013_ATTEMPT_ID
            or prior_attempt.get("child_started") is not True
            or prior_attempt.get("authorization_consumed") is not True
            or prior_attempt.get("measurement_complete") is not False
            or prior_attempt.get("terminal_reason") != "COMPETING_HEAVY_PROCESS_APPEARED"
            or prior_receipt.get("process_accounting", {}).get("closed") is not True
            or prior_receipt.get("io_accounting", {}).get("closed") is not False
            or prior_receipt.get("timing", {}).get("timing_bound_closed") is not False
        ):
            raise ResourceGapError(
                "Package 013 terminal receipt does not support its pinned disposition"
            )
        qualification = package.get("low_resource_qualification")
        if (
            not isinstance(qualification, dict)
            or qualification.get("result") != "PASS"
            or qualification.get("receipt_path") != PACKAGE014_QUALIFICATION_RECEIPT.as_posix()
            or qualification.get("receipt_sha256")
            != package.get("low_resource_qualification_receipt_sha256")
        ):
            raise ResourceGapError(
                "Package 014 low-resource qualification receipt binding is missing"
            )
        qualification_path = ROOT / PACKAGE014_QUALIFICATION_RECEIPT
        if (
            qualification_path.is_symlink()
            or not qualification_path.is_file()
            or _sha256(qualification_path) != qualification.get("receipt_sha256")
        ):
            raise ResourceGapError("Package 014 low-resource qualification receipt hash differs")
        qualification_receipt = json.loads(qualification_path.read_text(encoding="utf-8"))
        if not isinstance(qualification_receipt, dict):
            raise ResourceGapError("Package 014 qualification receipt is not a JSON object")
        direct_evidence = qualification_receipt.get("direct_python_resource_qualification")
        if not isinstance(direct_evidence, dict):
            raise ResourceGapError("Package 014 direct-Python qualification evidence is missing")
        result_path_text = direct_evidence.get("result_path")
        result_path = Path(result_path_text) if isinstance(result_path_text, str) else Path()
        marker_binding = direct_evidence.get("consumption_marker")
        if not isinstance(marker_binding, dict):
            raise ResourceGapError(
                "Package 014 direct-Python consumption marker binding is missing"
            )
        marker_path_text = marker_binding.get("path")
        marker_path = Path(marker_path_text) if isinstance(marker_path_text, str) else Path()
        if (
            not result_path.is_absolute()
            or _package014_external_evidence_path(result_path) != result_path
            or not result_path.is_file()
            or hashlib.sha256(result_path.read_bytes()).hexdigest()
            != direct_evidence.get("result_sha256")
            or not marker_path.is_absolute()
            or _package014_external_evidence_path(marker_path) != marker_path
            or not marker_path.is_file()
            or hashlib.sha256(marker_path.read_bytes()).hexdigest() != marker_binding.get("sha256")
        ):
            raise ResourceGapError("Package 014 direct-Python result or consumption marker changed")
        direct_result = json.loads(result_path.read_text(encoding="utf-8"))
        direct_marker_receipt = json.loads(marker_path.read_text(encoding="utf-8"))
        qualification_code_hashes = qualification_receipt.get("implementation_file_sha256")
        deterministic_evidence = qualification_receipt.get("deterministic_verification")
        if not isinstance(deterministic_evidence, dict):
            raise ResourceGapError("Package 014 deterministic verification evidence is missing")
        deterministic_path_text = deterministic_evidence.get("path")
        deterministic_path = (
            Path(deterministic_path_text) if isinstance(deterministic_path_text, str) else Path()
        )
        deterministic_sha256 = deterministic_evidence.get("sha256")
        if (
            not deterministic_path.is_absolute()
            or _package014_external_evidence_path(deterministic_path) != deterministic_path
            or not deterministic_path.is_file()
            or not isinstance(deterministic_sha256, str)
            or hashlib.sha256(deterministic_path.read_bytes()).hexdigest() != deterministic_sha256
        ):
            raise ResourceGapError("Package 014 deterministic verification evidence changed")
        deterministic_check = deterministic_evidence.get("receipt")
        expected_checks = {
            "market_data_capture_tests",
            "low_resource_profile_tests",
            "direct_python_resource_qualification_tests",
            "python_ast_parse",
            "powershell_ast_parse",
            "ruff_check",
            "ruff_format_check",
            "strict_mypy",
            "git_diff_check",
            "manifest_verification",
        }
        from tools.market_data.r4b1c2_direct_python_resource_qualification import (
            validate_terminal_result,
        )

        direct_failures = validate_terminal_result(
            direct_result,
            expected_launch_head=str(qualification_receipt.get("launch_head", "")),
            expected_attempt_id=str(direct_marker_receipt.get("attempt_id", "")),
            expected_implementation_hashes=(
                qualification_code_hashes if isinstance(qualification_code_hashes, dict) else None
            ),
        )
        if (
            qualification_receipt.get("schema")
            != "ov1.r4b1c2.package014.low-resource-qualification.v2"
            or qualification_receipt.get("verdict") != "PASS"
            or qualification_receipt.get("starting_head") != PACKAGE014_STARTING_HEAD
            or qualification_receipt.get("resource_profile") != "LOW_RESOURCE_V1"
            or qualification_receipt.get("source_verify_spool_build_single_pass")
            != SOURCE_VERIFY_SPOOL_BUILD_SINGLE_PASS
            or qualification_receipt.get("measurement_launched") is not False
            or qualification_receipt.get("network_accessed") is not False
            or qualification_receipt.get("preserved_source_read") is not False
            or qualification_receipt.get("full_measurement_workload") is not False
            or qualification_receipt.get("package013_retry") is not False
            or qualification_receipt.get("package014_measurement") is not False
            or qualification_receipt.get("owner_authorization_created") is not False
            or qualification_receipt.get("package014_measurement_consumption_marker_created")
            is not False
            or qualification_receipt.get("R4B2_READY") != "NO"
            or qualification_receipt.get("LIVE") != "BLOCKED"
            or not isinstance(qualification_code_hashes, dict)
            or set(qualification_code_hashes)
            != PACKAGE014_DIRECT_QUALIFICATION_IMPLEMENTATION_PATHS
            or any(
                package.get("code_sha256", {}).get(path) != digest
                for path, digest in qualification_code_hashes.items()
            )
            or not package014_direct_python_provenance_valid(
                qualification_receipt,
                direct_marker_receipt,
                qualification_code_hashes,
                code_commit=package.get("code_commit"),
            )
            or direct_evidence.get("result_sha256")
            != hashlib.sha256(result_path.read_bytes()).hexdigest()
            or direct_evidence.get("consumption_marker", {}).get("sha256")
            != hashlib.sha256(marker_path.read_bytes()).hexdigest()
            or not isinstance(deterministic_evidence, dict)
            or deterministic_evidence.get("result") != "PASS"
            or not isinstance(deterministic_check, dict)
            or deterministic_check.get("schema")
            != "ov1.r4b1c2.package014.deterministic-verification.v1"
            or deterministic_check.get("result") != "PASS"
            or deterministic_check.get("starting_head") != PACKAGE014_STARTING_HEAD
            or not isinstance(deterministic_check.get("checks"), list)
            or {
                row.get("check_id")
                for row in deterministic_check["checks"]
                if isinstance(row, dict)
            }
            != expected_checks
            or any(
                not isinstance(row, dict)
                or row.get("result") != "PASS"
                or row.get("exit_code") != 0
                for row in deterministic_check["checks"]
            )
            or direct_failures
            or direct_result.get("resource_policy", {}).get("logical_processor_count")
            != resource_profile["logical_processor_count"]
            or direct_result.get("resource_policy", {}).get("cpu_rate_basis_points")
            != resource_profile["cpu_rate_basis_points"]
        ):
            raise ResourceGapError(
                "Package 014 direct-Python qualification evidence violates its fixed "
                "resource or nonlaunch contract"
            )
    if PACKAGE_ID == PACKAGE010_ID:
        if package.get("package_010_launched") is not False:
            raise ResourceGapError("Package 010 must remain unlaunched")
        if package.get("minimum_commit_headroom_bytes") != package.get("minimum_free_ram_bytes"):
            raise ResourceGapError("Package 010 commit-headroom reserve differs from RAM floor")
        if package.get("process_member_limit_status") != "UNRESOLVED":
            raise ResourceGapError("Package 010 process-member limit must remain unresolved")
        if package.get("measurement_authorization_eligibility") != "UNRESOLVED":
            raise ResourceGapError("Package 010 authorization eligibility must remain unresolved")
        guard_binding = package.get("qualified_host_guard")
        if not isinstance(guard_binding, dict):
            raise ResourceGapError("Package 010 qualified host-guard binding is missing")
        guard_code = guard_binding.get("code_sha256")
        if (
            guard_binding.get("contract_id") != HOST_GUARD_CONTRACT_ID
            or guard_binding.get("implementation_commit") != QUALIFIED_HOST_GUARD_COMMIT
            or guard_binding.get("verdict") != "PASS_WITH_BLOCKERS"
            or not isinstance(guard_code, dict)
            or guard_binding.get("receipt_path") != HOST_GUARD_RECEIPT_RELATIVE.as_posix()
            or guard_binding.get("receipt_sha256") != HOST_GUARD_RECEIPT_SHA256
        ):
            raise ResourceGapError("Package 010 qualified host-guard identity differs")
        guard_receipt_path = ROOT / HOST_GUARD_RECEIPT_RELATIVE
        if hashlib.sha256(guard_receipt_path.read_bytes()).hexdigest() != HOST_GUARD_RECEIPT_SHA256:
            raise ResourceGapError("Package 010 qualified host-guard receipt hash differs")
        guard_receipt = json.loads(guard_receipt_path.read_text(encoding="utf-8"))
        expected_device_contract = dict(guard_receipt["backing_device_contract"])
        expected_device_contract.pop("current_observation", None)
        if (
            package.get("host_memory_observation_contract") != guard_receipt["memory_contract"]
            or package.get("device_health_observation_contract") != expected_device_contract
            or package.get("event_log_cursor_semantics") != expected_device_contract["event_log"]
            or package.get("progress_device_classification_contract")
            != guard_receipt["progress_classification"]
            or package.get("job_object_termination_contract") != guard_receipt["shutdown"]
        ):
            raise ResourceGapError(
                "Package 010 host/device observation or termination contract differs"
            )
        for relative in (
            "tools/market_data/run_r4b1c2_resource_gap.ps1",
            "tools/market_data/r4b1c2_resource_gap_helpers.ps1",
            "tools/market_data/r4b1c2_resource_gap_native.cs",
        ):
            if guard_code.get(relative) != package.get("code_sha256", {}).get(relative):
                raise ResourceGapError(f"Package 010 host-guard code pin differs: {relative}")
        previous_package = package.get("package_009_disposition")
        if (
            not isinstance(previous_package, dict)
            or previous_package.get("attempt_id") != "97e77a4e-397d-4493-b5cc-da27e14e78ee"
            or previous_package.get("attempt_consumed") is not True
            or previous_package.get("retry_permitted") is not False
            or previous_package.get("result") != "INCOMPLETE"
        ):
            raise ResourceGapError("Package 009 consumed/nonreusable disposition is missing")
    elif PACKAGE_ID in (PACKAGE011_ID, PACKAGE012_ID, PACKAGE013_ID, PACKAGE014_ID):
        package_number = PACKAGE_ID[-3:]
        package_generation = int(package_number)
        prepared_key = f"package_{package_number}_prepared"
        launched_key = f"package_{package_number}_launched"
        if (
            package.get(prepared_key) is not True
            or package.get(launched_key) is not False
            or package.get("package_010_launched") is not False
            or package.get("package_010_prepared") is not True
            or package.get("package_011_prepared") is not True
            or package.get("package_011_launched") is not False
            or (
                package_generation >= 12
                and (
                    package.get("package_012_prepared") is not True
                    or package.get("package_012_launched") is not False
                )
            )
            or (
                package_generation >= 13
                and (
                    package.get("package_013_prepared") is not True
                    or package.get("package_013_launched") is not (package_generation >= 14)
                )
            )
            or (
                package_generation >= 14
                and (
                    package.get("package_014_prepared") is not True
                    or package.get("package_014_launched") is not False
                )
            )
            or package.get("process_member_limit_status")
            != "PROCESS_MEMBER_NUMERIC_LIMIT_REQUIRED=NO"
            or "measurement_authorization_eligibility" in package
            or "authorization_eligibility" in package
        ):
            raise ResourceGapError(
                f"Package {package_number} preparation/eligibility disposition differs"
            )
        try:
            validate_successor_preparation_facts(package, package_sha256.lower())
        except EligibilityContractError as exc:
            raise ResourceGapError(
                f"Package {package_number} successor eligibility contract differs: {exc}"
            ) from exc
        contract = package.get("successor_eligibility_contract")
        assert isinstance(contract, dict)
        qualifications = contract.get("qualified_control_evidence")
        if qualifications != SUCCESSOR_QUALIFICATION_RECEIPTS:
            raise ResourceGapError(f"Package {package_number} qualification receipt pins differ")
        for item in qualifications.values():
            receipt_path = ROOT / str(item["path"])
            if (
                receipt_path.is_symlink()
                or not receipt_path.is_file()
                or _sha256(receipt_path) != item["sha256"]
            ):
                raise ResourceGapError(
                    f"Package {package_number} qualification receipt changed: {receipt_path}"
                )
        if package_generation < 14:
            startup = package.get("startup_qualification")
            if (
                not isinstance(startup, dict)
                or startup.get("result") != "PASS"
                or startup.get("receipt_sha256")
                != package.get("startup_qualification_receipt_sha256")
            ):
                raise ResourceGapError(
                    f"Package {package_number} production-wrapper startup qualification is missing"
                )
            startup_path = Path(str(startup.get("receipt_path", "")))
            if (
                startup_path.is_absolute()
                or ".." in startup_path.parts
                or not (ROOT / startup_path).is_file()
                or (ROOT / startup_path).is_symlink()
                or _sha256(ROOT / startup_path) != startup.get("receipt_sha256")
            ):
                raise ResourceGapError(
                    f"Package {package_number} startup qualification receipt hash or path differs"
                )
            startup_receipt = json.loads((ROOT / startup_path).read_text(encoding="utf-8"))
            startup_scenarios = startup_receipt.get("scenarios")
            startup_output_key = f"package_{package_number}_production_output_before_after"
            startup_launch_key = f"package_{package_number}_measurement_launched"
            required_qualification_head = {
                "011": "bffbb174df1f7f86997b30cdf07959d3571d0abc",
                "012": PACKAGE012_STARTING_HEAD,
                "013": PACKAGE013_STARTING_HEAD,
            }[package_number]
            if (
                startup_receipt.get("verdict") != "PASS"
                or startup_receipt.get("result") != "PASS"
                or startup_receipt.get("starting_head") != required_qualification_head
                or not isinstance(startup_scenarios, list)
                or [row.get("scenario") for row in startup_scenarios if isinstance(row, dict)]
                != [
                    "delayed-progress",
                    "immediate-progress",
                    "exit-zero-before-progress",
                    "exit-nonzero-before-progress",
                    "cancel-starting",
                    "watchdog-starting",
                    "wrapper-exception",
                ]
                or startup_receipt.get(startup_launch_key) is not False
                or startup_receipt.get(startup_output_key, {}).get("unchanged") is not True
                or startup_receipt.get("network_activity") is not False
                or startup_receipt.get("preserved_source_traversal") is not False
                or startup_receipt.get("fresh_production_spool") is not False
            ):
                raise ResourceGapError(
                    f"Package {package_number} startup qualification receipt fails its no-launch "
                    "contract"
                )
        prior_package = package.get("package_010_disposition")
        if (
            not isinstance(prior_package, dict)
            or prior_package.get("package_id") != PACKAGE010_ID
            or prior_package.get("package_sha256")
            != "0226c3472e50ee092c0e91397ea7ac06f57a13af27ab2837448f77c59052b91a"
            or prior_package.get("launched") is not False
            or prior_package.get("consumed") is not False
            or prior_package.get("authorization_blocked") is not True
        ):
            raise ResourceGapError("Package 010 immutable/unlaunched disposition is missing")
        if package_generation >= 12:
            package011_disposition = package.get("package_011_disposition")
            if (
                not isinstance(package011_disposition, dict)
                or package011_disposition.get("package_id") != PACKAGE011_ID
                or package011_disposition.get("package_sha256")
                != "1de8e22019280920f3a3a520972cee76597198e2db05276e26d1053c7b5fca0b"
                or package011_disposition.get("historical_prelaunch_sha256")
                != "0817201ceebffe684901a07ae89cecc20f96fc13c4376b1e51f957697ca668f6"
                or package011_disposition.get("launched") is not False
                or package011_disposition.get("consumed") is not False
                or package011_disposition.get("superseded_for_execution") is not True
            ):
                raise ResourceGapError("Package 011 immutable/superseded disposition is missing")
            if (
                package.get("device_mapping_contract_id") != "ov1.r4b1c2.device-mapping.v1"
                or package.get("device_mapping_contract_version") != 1
                or package.get("backing_device_policy_id")
                != "BACKING_DEVICE_RUNTIME_MONITORING_SUFFICIENT"
                or package.get("backing_device_policy_version") != 1
                or package.get("successor_eligibility_policy_id")
                != "SUCCESSOR_MEASUREMENT_ELIGIBILITY"
                or package.get("successor_eligibility_policy_version") != 1
            ):
                raise ResourceGapError(
                    f"Package {package_number} mapping or policy version differs"
                )
        if package_generation >= 13:
            package012_disposition = package.get("package_012_disposition")
            if (
                not isinstance(package012_disposition, dict)
                or package012_disposition.get("package_id") != PACKAGE012_ID
                or package012_disposition.get("package_sha256")
                != "142ace4d589a0e1fcb8e69c0e13b691f17ada265b61cf90a920cf7720505f7cf"
                or package012_disposition.get("delivery_head") != PACKAGE013_STARTING_HEAD
                or package012_disposition.get("prelaunch_validation") != "FAIL"
                or package012_disposition.get("child_started") != "NO"
                or package012_disposition.get("runtime_eligibility") != "UNRESOLVED"
                or package012_disposition.get("failure_code")
                != "PACKAGE012_PRELAUNCH_ARTIFACT_PATH_ROOT_MISMATCH"
                or package012_disposition.get("repair_failure_code")
                != "PACKAGE_ARTIFACT_PATH_MISMATCH"
                or package012_disposition.get("logical_artifact_name") != "heartbeat"
                or package012_disposition.get("canonical_path")
                != str(
                    ROOT / "evidence/OV1-001/owner_pilot_runs/"
                    "R4B1C2-INSTRUMENTED-RESOURCE-GAP-012/owner-wrapper-heartbeat.json"
                )
                or package012_disposition.get("package_pinned_path")
                != package012_disposition.get("canonical_path")
                or package012_disposition.get("stale_wrapper_expected_path")
                != str(
                    ROOT / "evidence/OV1/owner_pilot_runs/"
                    "R4B1C2-INSTRUMENTED-RESOURCE-GAP-012/owner-wrapper-heartbeat.json"
                )
                or "Package 010 artifact path differs: heartbeat"
                not in str(package012_disposition.get("exact_wrapper_error"))
                or package012_disposition.get("superseded_for_execution") is not True
                or package012_disposition.get("retry_permitted") is not False
            ):
                raise ResourceGapError(
                    "Package 012 failed/unlaunched/superseded disposition is missing"
                )
    if ledger is None:
        plan = load_resource_plan(PLAN, expected_sha256=PINNED_PLAN_SHA256)
    else:
        with OpenInstrumentation(ledger):
            plan = load_resource_plan(PLAN, expected_sha256=PINNED_PLAN_SHA256)
    if plan.executable or plan.t_limit_seconds is not None:
        raise ResourceGapError("measurement package must preserve the non-executable plan v1")
    guards = plan.document["resource_guards"]
    if (
        package.get("minimum_free_ram_bytes") != guards["minimum_free_ram_bytes"]
        or package.get("minimum_free_disk_during_run_bytes")
        != guards["startup_free_disk_reserve_bytes"]
        or package.get("minimum_free_disk_before_start_bytes")
        != guards["startup_free_disk_reserve_bytes"] + SPOOL_BYTES
    ):
        raise ResourceGapError(
            "Package 009 resource floors differ from plan v1 or exact spool size"
        )
    if package.get("repository_root") != str(ROOT) or package.get("source_path") != str(SOURCE):
        raise ResourceGapError(f"{PACKAGE_ID} repository/source path differs from pinned profile")
    if package.get("existing_spool_path") != str(SPOOL):
        raise ResourceGapError(f"{PACKAGE_ID} existing spool path differs from pinned profile")
    if package.get("code_commit") != package.get("expected_package_parent"):
        raise ResourceGapError(f"{PACKAGE_ID} code commit must be its delivery commit parent")
    for name in ("code_commit", "expected_package_parent"):
        if re.fullmatch(r"[0-9a-f]{40}", str(package.get(name))) is None:
            raise ResourceGapError(f"{PACKAGE_ID} {name} is malformed")
    if package.get("package_path") != str(package_path.resolve()):
        raise ResourceGapError(f"{PACKAGE_ID} package path is not canonical")
    try:
        artifact_path_contract = validate_package_artifact_paths(package, ROOT)
    except ArtifactPathContractError as exc:
        raise ResourceGapError(str(exc)) from exc
    if (
        PACKAGE_ID in (PACKAGE013_ID, PACKAGE014_ID)
        and package.get("artifact_path_contract_id")
        != artifact_path_contract["artifact_path_contract_id"]
    ):
        raise ResourceGapError("Package 013 canonical artifact-path contract identity differs")
    if package.get("repository_root") != str(ROOT) or package.get("source_path") != str(SOURCE):
        raise ResourceGapError(f"{PACKAGE_ID} repository/source path differs from pinned profile")
    if package.get("existing_spool_path") != str(SPOOL):
        raise ResourceGapError(f"{PACKAGE_ID} existing spool path differs from pinned profile")
    code_hashes = package.get("code_sha256")
    if not isinstance(code_hashes, dict) or not code_hashes:
        raise ResourceGapError(f"{PACKAGE_ID} code hash allowlist is missing")
    required_paths = cast(set[str], context["required_code_paths"])
    if not required_paths.issubset(code_hashes):
        raise ResourceGapError(f"{PACKAGE_ID} must pin all measurement/proof implementation paths")
    for relative, expected in code_hashes.items():
        relative_path = Path(relative)
        if (
            relative_path.is_absolute()
            or ".." in relative_path.parts
            or re.fullmatch(r"[0-9a-f]{64}", str(expected)) is None
        ):
            raise ResourceGapError(f"{PACKAGE_ID} code pin is malformed: {relative}")
        path = ROOT / relative_path
        if (
            path.is_symlink()
            or not path.is_file()
            or path.resolve(strict=True).is_relative_to(ROOT) is False
            or _sha256(path, ledger) != expected
        ):
            raise ResourceGapError(f"{PACKAGE_ID} code pin mismatch: {relative}")
    return cast(dict[str, Any], package)


def _deny_network(*_args: Any, **_kwargs: Any) -> Any:
    raise ResourceGapError("network access is disabled in Package 009")


def _disable_network() -> None:
    setattr(socket, "socket", _deny_network)  # noqa: B010 - runtime network guard patch
    setattr(socket, "create_connection", _deny_network)  # noqa: B010 - runtime network guard patch
    setattr(urllib.request, "urlopen", _deny_network)  # noqa: B010 - runtime network guard patch


class _FileTime(ctypes.Structure):
    _fields_ = [("low", ctypes.c_uint32), ("high", ctypes.c_uint32)]


def _windows_process_creation_filetime(pid: int) -> int:
    if os.name != "nt":
        raise ResourceGapError("Package 009 measurement is supported only on Windows")
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    open_process = kernel32.OpenProcess
    open_process.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    open_process.restype = ctypes.c_void_p
    get_times = kernel32.GetProcessTimes
    get_times.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(_FileTime),
        ctypes.POINTER(_FileTime),
        ctypes.POINTER(_FileTime),
        ctypes.POINTER(_FileTime),
    ]
    get_times.restype = ctypes.c_int
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = [ctypes.c_void_p]
    close_handle.restype = ctypes.c_int
    handle = open_process(0x1000, 0, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        raise ResourceGapError(f"cannot open PID {pid} for creation-identity verification")
    try:
        created, exited, kernel, user = (_FileTime() for _ in range(4))
        if not get_times(
            handle,
            ctypes.byref(created),
            ctypes.byref(exited),
            ctypes.byref(kernel),
            ctypes.byref(user),
        ):
            raise ResourceGapError(f"GetProcessTimes failed for PID {pid}")
        return int((created.high << 32) | created.low)
    finally:
        close_handle(handle)


def _event_dict(event: PhaseEvent) -> dict[str, Any]:
    return {
        "phase_id": event.phase_id,
        "name": event.name,
        "start_monotonic_ns": event.start_monotonic_ns,
        "end_monotonic_ns": event.end_monotonic_ns,
        "wall_seconds": event.wall_seconds,
        "process_cpu_seconds": event.process_cpu_seconds,
        "inclusion_relationship": event.inclusion_relationship,
        "traversal": event.traversal,
        "observation_role": event.observation_role,
        "details": event.details,
    }


def _progress_payload(
    *,
    package: Mapping[str, Any],
    package_sha256: str,
    attempt_id: str,
    child_pid: int,
    child_creation_filetime: int,
    progress_sequence: int,
    phase: str,
    started_ns: int,
    ledger: IoLedger,
    raw_cursor: int = 0,
    normalized_cursor: int = 0,
    traversal: int | None = None,
    terminal_state: str = "RUNNING",
) -> dict[str, Any]:
    io_snapshot = ledger.snapshot()
    return {
        "package_id": package["package_id"],
        "package_sha256": package_sha256.lower(),
        "attempt_id": attempt_id,
        "child_pid": child_pid,
        "child_creation_filetime": child_creation_filetime,
        "progress_sequence": progress_sequence,
        "phase": phase,
        "raw_cursor": raw_cursor,
        "normalized_cursor": normalized_cursor,
        "traversal": traversal,
        "cumulative_authenticated_logical_io_bytes": io_snapshot["authenticated_logical_bytes"],
        "logical_io_read_bytes": io_snapshot["read_bytes"],
        "logical_io_write_bytes": io_snapshot["write_bytes"],
        "elapsed_seconds": (time.monotonic_ns() - started_ns) / 1_000_000_000,
        "terminal_state": terminal_state,
        "network_enabled": False,
        "private_api_enabled": False,
    }


def run_measurement(
    *,
    package_path: Path,
    package_sha256: str,
    output: Path,
    expected_head: str,
    wrapper_pid: int,
    wrapper_creation_filetime: int,
    attempt_id: str,
) -> int:
    _disable_network()
    if output.is_symlink():
        raise ResourceGapError("measurement output cannot be a symlink")
    output = output.resolve()
    ledger = IoLedger(SOURCE, output)
    resolved_package_path = package_path.resolve()
    if resolved_package_path == (ROOT / PACKAGE012_PACKAGE_RELATIVE).resolve():
        _configure_package_context(PACKAGE012_ID)
    elif resolved_package_path == (ROOT / PACKAGE014_PACKAGE_RELATIVE).resolve():
        _configure_package_context(PACKAGE014_ID)
    elif resolved_package_path == (ROOT / PACKAGE013_PACKAGE_RELATIVE).resolve():
        _configure_package_context(PACKAGE013_ID)
    elif resolved_package_path == (ROOT / PACKAGE011_PACKAGE_RELATIVE).resolve():
        _configure_package_context(PACKAGE011_ID)
    elif resolved_package_path == (ROOT / PACKAGE010_PACKAGE_RELATIVE).resolve():
        _configure_package_context(PACKAGE010_ID)
    elif resolved_package_path == (ROOT / PACKAGE009_PACKAGE_RELATIVE).resolve():
        _configure_package_context(PACKAGE009_ID)
    else:
        raise ResourceGapError("measurement package path is outside the fixed package identities")
    if output != (ROOT / OUTPUT_RELATIVE).resolve():
        raise ResourceGapError(f"measurement output differs from {PACKAGE_ID} output pin")
    if output.is_symlink() or not output.is_dir():
        raise ResourceGapError("wrapper must create a fresh output directory before child start")
    timer = PhaseRecorder()
    started_ns = time.monotonic_ns()
    deadline = time.monotonic() + ADMIN_STOP_SECONDS
    started_cpu_ns = time.process_time_ns()
    with timer.span("01", "CHILD_PACKAGE_HASH_AND_CODE_PIN_PREFLIGHT"):
        package = validate_package(package_path, package_sha256, ledger)
        if (
            PACKAGE_ID == PACKAGE010_ID
            and package.get("measurement_authorization_eligibility") != "YES"
        ):
            raise ResourceGapError(
                "Package 010 measurement eligibility is not YES; measurement child work is blocked"
            )
        if PACKAGE_ID == PACKAGE014_ID:
            resource_profile = package["resource_profile"]
            actual_processors = os.cpu_count()
            if (
                actual_processors is None
                or actual_processors != resource_profile["logical_processor_count"]
                or 10000 // actual_processors != resource_profile["cpu_rate_basis_points"]
                or any(os.environ.get(name) != "1" for name in LOW_RESOURCE_V1_THREAD_ENVIRONMENT)
            ):
                raise ResourceGapError(
                    "LOW_RESOURCE_V1 processor or measurement-child thread environment differs"
                )
    with timer.span("01", "ONE_USE_MARKER_AND_PROCESS_CREATION_IDENTITY_PREFLIGHT"):
        marker_path = output / ONE_USE_NAME
        marker_bytes = marker_path.read_bytes()
        ledger.record(marker_path, "read", len(marker_bytes))
        marker = json.loads(marker_bytes)
        if (
            marker.get("package_id") != PACKAGE_ID
            or marker.get("package_sha256") != package_sha256.lower()
            or marker.get("attempt_id") != attempt_id
            or marker.get("attempt_consumed") is not True
            or marker.get("child_creation_authorized") is not True
        ):
            raise ResourceGapError(
                "one-use consumption marker does not bind this Package 009 child attempt"
            )
        if "successor_eligibility_contract" in package:
            eligibility = marker.get("eligibility_adjudication")
            if not isinstance(eligibility, dict):
                raise ResourceGapError(
                    "successor package launch lacks separate prelaunch eligibility evidence"
                )
            try:
                assert_measurement_entry_eligible(
                    package,
                    package_sha256=package_sha256.lower(),
                    delivery_head=expected_head.lower(),
                    current_device_mapping_signature=str(
                        marker.get("device_mapping_signature", "")
                    ),
                    evidence=eligibility,
                )
            except EligibilityContractError as exc:
                raise ResourceGapError(
                    f"successor measurement eligibility evidence failed closed: {exc}"
                ) from exc
        if re.fullmatch(r"[0-9a-f]{40}", expected_head) is None:
            raise ResourceGapError("measurement child HEAD argument is malformed")
        if wrapper_pid != os.getppid() or wrapper_pid <= 0:
            raise ResourceGapError("measurement child was not started by the qualified wrapper")
        actual_wrapper_creation = _windows_process_creation_filetime(wrapper_pid)
        if actual_wrapper_creation != wrapper_creation_filetime:
            raise ResourceGapError("owner-wrapper PID creation identity changed or was reused")
        child_creation_filetime = _windows_process_creation_filetime(os.getpid())

    progress_path = output / PROGRESS_NAME
    report_path = output / REPORT_NAME
    failure_path = output / FAILURE_NAME
    io_path = output / IO_LEDGER_NAME
    phase_path = output / PHASE_TIMING_NAME
    heartbeat_last = 0.0
    progress_state: dict[str, Any] = {}
    progress_sequence = 0
    stage = "CHILD_PREFLIGHT"
    source_hashes_before: dict[str, str] = {}
    publish_sources: list[_VerifiedReplaySource] = []
    probes: dict[int, list[tuple[VerifiedReplaySession, Any]]] = {1: [], 2: []}
    original_probe = qualification._bounded_view_witnesses
    active_traversal = 0
    diagnostic_rows: list[dict[str, Any]] = []
    digest_rows: dict[int, list[dict[str, Any]]] = {1: [], 2: []}
    probe_rows: dict[int, list[dict[str, Any]]] = {1: [], 2: []}
    diagnostics_original = qualification._diagnostics
    auth_read_bytes = 0
    auth_read_ops = 0
    cancellation = threading.Event()
    cancel_path = output / "owner-cancel.requested"
    stop_watcher = threading.Event()
    original_stdout, original_stderr = sys.stdout, sys.stderr
    sys.stdout = TrackedTextStream(original_stdout, output / "measurement.stdout.log", ledger)
    sys.stderr = TrackedTextStream(original_stderr, output / "measurement.stderr.log", ledger)

    def cancel_watch() -> None:
        while not stop_watcher.wait(0.1):
            if cancel_path.exists() or _INTERRUPTED:
                cancellation.set()
                return

    watcher = threading.Thread(target=cancel_watch, name="ov1-gap-cancel-watch", daemon=True)
    watcher.start()

    def persist(
        *,
        force: bool = False,
        phase: str | None = None,
        raw_cursor: int = 0,
        normalized_cursor: int = 0,
        traversal: int | None = None,
        terminal_state: str = "RUNNING",
    ) -> None:
        nonlocal heartbeat_last, stage, progress_sequence
        now = time.monotonic()
        if not force and phase is None and now - heartbeat_last < HEARTBEAT_SECONDS:
            return
        actual_phase = phase or stage
        stage = actual_phase
        ledger.set_phase(actual_phase)
        payload = _progress_payload(
            package=package,
            package_sha256=package_sha256,
            attempt_id=attempt_id,
            child_pid=os.getpid(),
            child_creation_filetime=child_creation_filetime,
            progress_sequence=progress_sequence + 1,
            phase=actual_phase,
            started_ns=started_ns,
            ledger=ledger,
            raw_cursor=raw_cursor,
            normalized_cursor=normalized_cursor,
            traversal=traversal,
            terminal_state=terminal_state,
        )
        progress_sequence += 1
        progress_state.update(payload)
        _atomic_json(progress_path, progress_state, ledger)
        heartbeat_last = now

    def resource_progress(phase: str, raw: int, normalized: int, cursor: int) -> None:
        if time.monotonic() >= deadline:
            raise TimeoutError("Package 009 child administrative deadline reached")
        if cancellation.is_set():
            raise KeyboardInterrupt("owner cancellation requested")
        persist(
            phase=phase,
            raw_cursor=cursor,
            normalized_cursor=normalized,
            traversal=active_traversal,
        )

    def source_hash_progress(name: str, bytes_hashed: int) -> None:
        if time.monotonic() >= deadline:
            raise TimeoutError("Package 009 child administrative deadline reached")
        if cancellation.is_set():
            raise KeyboardInterrupt("owner cancellation requested")
        progress_state["artifact_name"] = name
        progress_state["artifact_bytes_hashed"] = bytes_hashed
        persist()

    def source_build_progress(checkpoint: Any) -> None:
        if time.monotonic() >= deadline:
            raise TimeoutError("Package 009 child administrative deadline reached")
        if cancellation.is_set():
            raise KeyboardInterrupt("owner cancellation requested")
        progress_state["source_build_progress"] = {
            "checkpoint_sequence": checkpoint.checkpoint_sequence,
            "phase": checkpoint.phase,
            "artifact_name": checkpoint.artifact_name,
            "source_bytes_read": checkpoint.source_bytes_read,
            "source_record_visits": checkpoint.source_record_visits,
            "normalized_records_emitted": checkpoint.normalized_records_emitted,
            "spool_bytes_written": checkpoint.spool_bytes_written,
        }
        persist()

    try:
        with OpenInstrumentation(ledger):
            with timer.span("01", "CHILD_PACKAGE_PREFLIGHT"):
                if package["source_identity"] != EXPECTED_SOURCE_IDENTITY:
                    raise ResourceGapError("source identity differs from locked profile")
                if package["existing_spool_manifest_sha256"] != EXPECTED_SPOOL_MANIFEST_SHA256:
                    raise ResourceGapError("existing spool identity differs from locked profile")
                if R4_RECEIPT.is_symlink() or _sha256(R4_RECEIPT) != R4_RECEIPT_SHA256:
                    raise ResourceGapError("pinned R4 receipt identity changed")
                existing_plan = load_resource_plan(PLAN, expected_sha256=PINNED_PLAN_SHA256)
                if existing_plan.executable or existing_plan.t_limit_seconds is not None:
                    raise ResourceGapError("Package 009 cannot make resource plan v1 executable")
                if cancel_path.exists():
                    raise ResourceGapError("cancellation was requested before measurement start")
                output_spool_root = output / ".ov1-replay-spools"
                if output_spool_root.exists() or output_spool_root.is_symlink():
                    raise FileExistsError("fresh spool output path already exists")
                persist(force=True, phase="SOURCE_PRE_HASH")

            with timer.span("02", "SOURCE_PRE_HASH"):
                ledger.set_phase("SOURCE_PRE_HASH")
                (
                    source_hashes_before,
                    source_sizes_before,
                    source_hash_read_bytes_before,
                    raw_bytes,
                    normalized_bytes,
                ) = qualification._source_hashes(SOURCE, source_hash_progress)
                _validate_source_pre_hash_byte_totals(
                    source_hash_read_bytes_before, raw_bytes, normalized_bytes
                )
                selected_names_sha256 = hashlib.sha256(
                    ("\n".join(sorted(source_sizes_before)) + "\n").encode("utf-8")
                ).hexdigest()
                if (
                    len(source_sizes_before) != package["source_selected_file_count"]
                    or selected_names_sha256 != package["source_selected_file_names_sha256"]
                ):
                    raise ResourceGapError(
                        "hashed source selection differs from Package 009 file contract"
                    )
                persist(force=True, phase="SOURCE_BUILD")

            stage = "SOURCE_SEMANTIC_VERIFICATION_AND_NORMALIZATION"
            builder_metrics: dict[str, int | float | None] = {
                "start_ns": None,
                "end_ns": None,
                "wall_ns": 0,
                "cpu_ns": 0,
                "calls": 0,
            }

            def record_builder_call(call: Callable[[], Any]) -> Any:
                started = time.monotonic_ns()
                cpu_started = time.process_time_ns()
                try:
                    return call()
                finally:
                    ended = time.monotonic_ns()
                    cpu_ended = time.process_time_ns()
                    if builder_metrics["start_ns"] is None:
                        builder_metrics["start_ns"] = started
                    builder_metrics["end_ns"] = ended
                    builder_metrics["wall_ns"] = int(builder_metrics["wall_ns"] or 0) + (
                        ended - started
                    )
                    builder_metrics["cpu_ns"] = int(builder_metrics["cpu_ns"] or 0) + (
                        cpu_ended - cpu_started
                    )
                    builder_metrics["calls"] = int(builder_metrics["calls"] or 0) + 1

            with timer.span(
                "04",
                "SOURCE_SEMANTIC_VERIFICATION_AND_NORMALIZATION_INCLUSIVE",
                inclusion="INCLUSIVE; CONTAINS FRESH SPOOL BUILDER ACTIVE SUBPHASE 04S",
                role="INCLUSIVE_PARENT",
            ):
                ledger.set_phase("SOURCE_BUILD")
                actual_plan = load_resource_plan(PLAN, expected_sha256=PINNED_PLAN_SHA256)
                planned = actual_plan.document["source_identity"]
                if planned.get("verified_source_identity") != SOURCE_IDENTITY:
                    raise ResourceGapError("plan v1 does not bind the required source identity")
                source_parent_spool = SOURCE.parent / ".ov1-replay-spools"
                original_builder = normalize_module.ReplaySpoolBuilder  # type: ignore[attr-defined]

                class Package009SpoolBuilder(ReplaySpoolBuilder):
                    def __init__(self, spool_root: Path, source_identity: str | None) -> None:
                        if spool_root.resolve(strict=False) != source_parent_spool.resolve(
                            strict=False
                        ):
                            raise ResourceGapError(
                                "verified-source builder requested an unexpected spool root"
                            )
                        record_builder_call(
                            lambda: super(Package009SpoolBuilder, self).__init__(
                                output_spool_root, source_identity
                            )
                        )

                    def add_raw(
                        self, line: bytes, normalized_start: int, normalized_count: int
                    ) -> None:
                        record_builder_call(
                            lambda: super(Package009SpoolBuilder, self).add_raw(
                                line, normalized_start, normalized_count
                            )
                        )

                    def add_normalized(
                        self, line: bytes, raw_sequence: int, item_index: int
                    ) -> None:
                        record_builder_call(
                            lambda: super(Package009SpoolBuilder, self).add_normalized(
                                line, raw_sequence, item_index
                            )
                        )

                    def publish(self, **kwargs: Any) -> _VerifiedReplaySource:
                        verified = cast(
                            _VerifiedReplaySource,
                            record_builder_call(
                                lambda: super(Package009SpoolBuilder, self).publish(**kwargs)
                            ),
                        )
                        publish_sources.append(verified)
                        return verified

                normalize_module.ReplaySpoolBuilder = Package009SpoolBuilder  # type: ignore[attr-defined]
                try:
                    replay_a = VerifiedReplaySession.from_directory_with_progress(
                        SOURCE,
                        source_build_progress,
                    )
                finally:
                    normalize_module.ReplaySpoolBuilder = original_builder  # type: ignore[attr-defined]
                if len(publish_sources) != 1:
                    raise ResourceGapError("fresh spool was not built and published exactly once")
                spool_source = publish_sources[0]
                if (
                    replay_a.verified_source_identity != SOURCE_IDENTITY
                    or replay_a.capture_session_id != SOURCE_ID
                    or spool_source.raw_count != TARGET_RAW
                    or spool_source.normalized_count != TARGET_NORMALIZED
                ):
                    raise ResourceGapError(
                        "fresh verified replay source has the wrong identity or extent"
                    )
                if not builder_metrics["calls"] or builder_metrics["start_ns"] is None:
                    raise ResourceGapError("fresh spool builder timing was not captured")
                timer.record_aggregate(
                    "04S",
                    "FRESH_SPOOL_BUILD_ACTIVE_BUILDER_METHODS",
                    start_ns=int(builder_metrics["start_ns"]),
                    end_ns=int(builder_metrics["end_ns"] or builder_metrics["start_ns"]),
                    active_wall_seconds=int(builder_metrics["wall_ns"] or 0) / 1e9,
                    active_cpu_seconds=int(builder_metrics["cpu_ns"] or 0) / 1e9,
                    calls=int(builder_metrics["calls"]),
                )
                with timer.span("04V", "FRESH_SPOOL_OUTPUT_IDENTITY_CHECK"):
                    fresh_spool_manifest_hash = spool_source.manifest_sha256
                    fresh_spool_path = spool_source.root
                    if fresh_spool_path.parent != output_spool_root.resolve(strict=True):
                        raise ResourceGapError(
                            "fresh spool was not written beneath Package 009 output"
                        )
                    if fresh_spool_manifest_hash != SPOOL_SHA256:
                        raise ResourceGapError(
                            "fresh deterministic spool manifest differs from pinned identity"
                        )
                    ledger.set_phase("SPOOL_INVENTORY")
                    spool_inventory_paths = list(fresh_spool_path.iterdir())
                    ledger.record(fresh_spool_path, "read", 0)
                    spool_size = 0
                    for inventory_path in spool_inventory_paths:
                        ledger.record(inventory_path, "read", 0)
                        spool_size += inventory_path.stat().st_size
                    if spool_size != SPOOL_BYTES:
                        raise ResourceGapError(
                            "fresh spool byte size differs from pinned full-cutoff spool"
                        )
                persist(force=True, phase="SPOOL_VERIFY_PRE")

            with timer.span("03", "SPOOL_PRE_VERIFICATION"):
                ledger.set_phase("SPOOL_VERIFY_PRE")
                spool_before = qualification._spool_snapshot(
                    output / "snapshot-source-alias", spool_source
                )
                if (
                    spool_before["manifest_sha256"] != SPOOL_SHA256
                    or spool_before["total_bytes"] != SPOOL_BYTES
                ):
                    raise ResourceGapError("fresh spool failed authenticated pre-verification")
                # The old spool is identity-checked by the wrapper; this run writes elsewhere.

            original_read = _VerifiedReplaySource._read_authenticated

            def count_authenticated(
                verified: _VerifiedReplaySource,
                name: str,
                size: int,
                expected_sha256: str,
            ) -> bytes:
                nonlocal auth_read_bytes, auth_read_ops
                ledger_bytes_before = ledger.total_read_bytes
                data = original_read(verified, name, size, expected_sha256)
                if len(data) != size:
                    raise ResourceGapError("authenticated reader returned a short block")
                auth_read_bytes += len(data)
                auth_read_ops += 1
                observed_read = ledger.total_read_bytes - ledger_bytes_before
                ledger.mark_authenticated(verified.root / name, len(data), observed_read)
                return data

            original_view = VerifiedReplaySession.authoritative_view

            def timed_view(instance: VerifiedReplaySession) -> Any:
                traversal = active_traversal
                phase_id = "07" if traversal == 1 else "12"
                name = "A_CANONICAL_DIGEST" if traversal == 1 else "B_CANONICAL_DIGEST"
                ledger.set_phase("A_DIGEST" if traversal == 1 else "B_DIGEST")
                before = auth_read_bytes
                with timer.span(phase_id, name, traversal=traversal) as event:
                    view = original_view(instance)
                event.details.update({"authenticated_logical_bytes": auth_read_bytes - before})
                digest_rows[traversal].append(_event_dict(event))
                return view

            def timed_probe(instance: VerifiedReplaySession, view: Any) -> Any:
                traversal = active_traversal
                ledger.set_phase("A_PROBE" if traversal == 1 else "B_PROBE")
                before = auth_read_bytes
                with timer.span(
                    "08" if traversal == 1 else "13",
                    "BOUNDED_RETAINED_VIEW_PROBE",
                    traversal=traversal,
                ) as event:
                    result = original_probe(instance, view)
                event.details.update(
                    {
                        "raw_cutoff": qualification._view_metadata(view)["raw_cutoff"],
                        "authenticated_logical_bytes": auth_read_bytes - before,
                        "probe_call_index": len(probe_rows[traversal]) + 1,
                    }
                )
                probe_rows[traversal].append(_event_dict(event))
                probes[traversal].append((instance, view))
                return result

            def timed_diagnostics(instance: Any, view: Any, snapshot: Any) -> dict[str, Any]:
                ledger.set_phase("A_DIAGNOSTIC")
                before = auth_read_bytes
                with timer.span("09", "A_DIAGNOSTIC_EVALUATION", traversal=1) as event:
                    result = diagnostics_original(instance, view, snapshot)
                event.details.update(
                    {
                        "raw_cutoff": qualification._view_metadata(view)["raw_cutoff"],
                        "authenticated_logical_bytes": auth_read_bytes - before,
                    }
                )
                diagnostic_rows.append(_event_dict(event))
                return result

            original_freeze = qualification._IncrementalDiagnosticObserver.freeze

            def timed_snapshot_freeze(observer: Any, **kwargs: Any) -> Any:
                ledger.set_phase("A_SNAPSHOT")
                with timer.span("09", "A_REQUIRED_SNAPSHOT_FREEZE", traversal=1) as event:
                    snapshot = original_freeze(observer, **kwargs)
                event.details.update(
                    {
                        "raw_cutoff": observer.raw_cursor,
                        "normalized_extent": observer.normalized_count,
                    }
                )
                return snapshot

            proof_a: qualification.TraversalProof
            proof_b: qualification.TraversalProof
            with (
                patch.object(_VerifiedReplaySource, "_read_authenticated", count_authenticated),
                patch.object(VerifiedReplaySession, "authoritative_view", timed_view),
                patch.object(qualification, "_bounded_view_witnesses", timed_probe),
                patch.object(qualification, "_diagnostics", timed_diagnostics),
                patch.object(
                    qualification._IncrementalDiagnosticObserver,
                    "freeze",
                    timed_snapshot_freeze,
                ),
            ):
                active_traversal = 1
                with timer.span("05", "TRAVERSAL_A_SETUP"):
                    ledger.set_phase("TRAVERSAL_A_SETUP")
                    observer = qualification._IncrementalDiagnosticObserver(replay_a)
                persist(force=True, phase="TRAVERSAL_1", traversal=1)
                with timer.span(
                    "06",
                    "TRAVERSAL_A_FULL_CUTOFF",
                    inclusion=(
                        "INCLUSIVE: CONTAINS DIGEST PHASE 08 AND PROBE/DIAGNOSTIC/SNAPSHOT "
                        "PHASE 09; REPORT EXCLUSIVE WALL AND CPU SUBTRACT CHILD EVENTS"
                    ),
                    traversal=1,
                    role="INCLUSIVE_PARENT",
                ):
                    ledger.set_phase("TRAVERSAL_A")
                    proof_a = qualification._traverse(
                        replay_a,
                        traversal=1,
                        diagnostics=timed_diagnostics,
                        diagnostic_observer=observer,
                        deadline=deadline,
                        cancellation_requested=cancellation.is_set,
                        progress_callback=lambda key, checkpoint: persist(
                            force=True,
                            phase=f"TRAVERSAL_1_{key}",
                            raw_cursor=checkpoint.raw_cursor,
                            normalized_cursor=checkpoint.normalized_count,
                            traversal=1,
                        ),
                        resource_progress_callback=resource_progress,
                    )
                if (
                    not proof_a.eof_observed
                    or proof_a.raw_steps != TARGET_RAW
                    or proof_a.normalized_emissions != TARGET_NORMALIZED
                ):
                    raise ResourceGapError("Traversal A failed exact cutoff/extent/EOF contract")

                active_traversal = 2
                with timer.span("10", "TRAVERSAL_B_SETUP"):
                    ledger.set_phase("TRAVERSAL_B_SETUP")
                    replay_b = VerifiedReplaySession.from_directory(SOURCE)
                    if replay_b is replay_a or id(replay_b) == id(replay_a):
                        raise ResourceGapError("Traversal B reused A issuer")
                persist(force=True, phase="TRAVERSAL_2", traversal=2)
                with timer.span(
                    "11",
                    "TRAVERSAL_B_FULL_CUTOFF",
                    inclusion=(
                        "INCLUSIVE: CONTAINS DIGEST PHASE 12 AND PROBE PHASE 13; "
                        "REPORT EXCLUSIVE WALL AND CPU SUBTRACT CHILD EVENTS"
                    ),
                    traversal=2,
                    role="INCLUSIVE_PARENT",
                ):
                    ledger.set_phase("TRAVERSAL_B")
                    proof_b = qualification._traverse(
                        replay_b,
                        traversal=2,
                        foreign_views=proof_a.views,
                        deadline=deadline,
                        cancellation_requested=cancellation.is_set,
                        progress_callback=lambda key, checkpoint: persist(
                            force=True,
                            phase=f"TRAVERSAL_2_{key}",
                            raw_cursor=checkpoint.raw_cursor,
                            normalized_cursor=checkpoint.normalized_count,
                            traversal=2,
                        ),
                        resource_progress_callback=resource_progress,
                    )
                if (
                    not proof_b.eof_observed
                    or proof_b.raw_steps != TARGET_RAW
                    or proof_b.normalized_emissions != TARGET_NORMALIZED
                ):
                    raise ResourceGapError("Traversal B failed exact cutoff/extent/EOF contract")

                with (
                    timer.span(
                        "13",
                        "TRAVERSAL_B_PROBES_FOREIGN_VIEW_REJECTION_AND_AB_COMPARISON",
                        role="PHASE_13_PARENT",
                    ),
                    timer.span(
                        "13C",
                        "FOREIGN_VIEW_REJECTION_AND_AB_COMPARISON",
                        inclusion="NON-ADDITIVE COMPONENT OF PHASE 13",
                    ),
                ):
                    ledger.set_phase("COMPARISON")
                    for view in proof_b.views.values():
                        qualification._assert_rejects_foreign_view(replay_a, view)
                    qualification._compare_traversals(proof_a, proof_b)

            if len(probe_rows[1]) != 8 or len(probe_rows[2]) != 8:
                raise ResourceGapError("each traversal must execute exactly eight bounded probes")
            if set(proof_a.diagnostics) != {str(cutoff) for cutoff in qualification.FROZEN_CUTOFFS}:
                raise ResourceGapError("A diagnostics do not cover the four approved cutoffs")
            if proof_b.diagnostics:
                raise ResourceGapError("B unexpectedly produced downstream diagnostics")

            # Fixed repeated micro-measurements: bounded operations only, never a replay traversal.
            micro: dict[str, Any] = {"fixed_repeats": 5, "full_replays_repeated": 0}

            def run_authenticated_probe(instance: Any, view: Any) -> Any:
                with patch.object(
                    _VerifiedReplaySource, "_read_authenticated", count_authenticated
                ):
                    return original_probe(instance, view)

            with timer.span("MICRO_PROBE", "FIVE_REPEATS_OF_EACH_OF_EIGHT_PROBES_PER_TRAVERSAL"):
                samples: list[dict[str, Any]] = []
                for traversal in (1, 2):
                    for repeat in range(1, 6):
                        for operation_index, (instance, view) in enumerate(
                            probes[traversal], start=1
                        ):
                            ledger.set_phase("A_PROBE_MICRO" if traversal == 1 else "B_PROBE_MICRO")
                            start_ns = time.monotonic_ns()
                            cpu_ns = time.process_time_ns()
                            before_auth = auth_read_bytes
                            run_authenticated_probe(instance, view)
                            end_ns = time.monotonic_ns()
                            cpu_end_ns = time.process_time_ns()
                            samples.append(
                                {
                                    "traversal": traversal,
                                    "repeat": repeat,
                                    "operation_index": operation_index,
                                    "raw_cutoff": qualification._view_metadata(view)["raw_cutoff"],
                                    "start_monotonic_ns": start_ns,
                                    "end_monotonic_ns": end_ns,
                                    "wall_seconds": (end_ns - start_ns) / 1_000_000_000,
                                    "process_cpu_seconds": (cpu_end_ns - cpu_ns) / 1_000_000_000,
                                    "authenticated_logical_bytes": auth_read_bytes - before_auth,
                                }
                            )
                micro["bounded_probe_repeat_samples"] = samples

            comparison_samples: list[dict[str, Any]] = []
            with timer.span("MICRO_COMPARE", "FIVE_REPEATS_OF_IN_MEMORY_COMPARISON"):
                for repeat in range(1, 6):
                    start_ns = time.monotonic_ns()
                    cpu_ns = time.process_time_ns()
                    for view in proof_b.views.values():
                        qualification._assert_rejects_foreign_view(replay_a, view)
                    qualification._compare_traversals(proof_a, proof_b)
                    end_ns = time.monotonic_ns()
                    cpu_end_ns = time.process_time_ns()
                    comparison_samples.append(
                        {
                            "repeat": repeat,
                            "start_monotonic_ns": start_ns,
                            "end_monotonic_ns": end_ns,
                            "wall_seconds": (end_ns - start_ns) / 1_000_000_000,
                            "process_cpu_seconds": (cpu_end_ns - cpu_ns) / 1_000_000_000,
                        }
                    )
            micro["comparison_repeat_samples"] = comparison_samples

            inventory_samples: list[dict[str, Any]] = []
            with timer.span("MICRO_INVENTORY", "FIVE_BOUNDED_SPOOL_DIRECTORY_INVENTORIES"):
                for repeat in range(1, 6):
                    sample_start = time.monotonic_ns()
                    sample_cpu = time.process_time_ns()
                    ledger.set_phase("SPOOL_INVENTORY")
                    ledger.record(fresh_spool_path, "read", 0)
                    inventory = sorted(
                        (item.name, item.stat().st_size)
                        for item in fresh_spool_path.iterdir()
                        if item.is_file() and not item.is_symlink()
                    )
                    for entry in inventory:
                        ledger.record(fresh_spool_path / entry[0], "read", 0)
                    sample_end = time.monotonic_ns()
                    cpu_end = time.process_time_ns()
                    if len(inventory) != len(spool_before["files"]):
                        raise ResourceGapError("bounded spool inventory extent changed")
                    inventory_samples.append(
                        {
                            "repeat": repeat,
                            "entries": len(inventory),
                            "start_monotonic_ns": sample_start,
                            "end_monotonic_ns": sample_end,
                            "wall_seconds": (sample_end - sample_start) / 1_000_000_000,
                            "process_cpu_seconds": (cpu_end - sample_cpu) / 1_000_000_000,
                            "inventory_sha256": hashlib.sha256(_json_bytes(inventory)).hexdigest(),
                        }
                    )
            micro["spool_inventory_repeat_samples"] = inventory_samples

            with timer.span("14", "SOURCE_POST_HASH"):
                ledger.set_phase("SOURCE_POST_HASH")
                (
                    source_hashes_after,
                    source_sizes_after,
                    source_hash_read_bytes_after,
                    raw_bytes_after,
                    normalized_bytes_after,
                ) = qualification._source_hashes(SOURCE, source_hash_progress)
                if (
                    source_hashes_after != source_hashes_before
                    or source_hash_read_bytes_after != source_hash_read_bytes_before
                    or raw_bytes_after != 1_138_396_986
                    or normalized_bytes_after != 1_349_330_750
                    or source_sizes_after != source_sizes_before
                ):
                    raise ResourceGapError("preserved source changed during the measurement")

            with timer.span("15", "SPOOL_POST_VERIFICATION"):
                ledger.set_phase("SPOOL_VERIFY_POST")
                spool_after = qualification._spool_snapshot(
                    output / "snapshot-source-alias", spool_source
                )
                if spool_after != spool_before:
                    raise ResourceGapError("fresh spool identity changed during A+B measurement")
                persist(force=True, phase="REPORT_FINALIZATION", traversal=2)

            phase16_start_ns = time.monotonic_ns()
            phase16_start_cpu_ns = time.process_time_ns()
            report: dict[str, Any] = {
                "package_id": PACKAGE_ID,
                "result": "MEASUREMENT_COMPLETE",
                "resource_profile": package.get("resource_profile"),
                "low_resource_v1_runtime_environment": (
                    {
                        "logical_processor_count": os.cpu_count(),
                        "thread_environment": {
                            name: os.environ.get(name)
                            for name in LOW_RESOURCE_V1_THREAD_ENVIRONMENT
                        },
                        "native_job_policy": "RECORDED_BY_OWNER_WRAPPER_PROCESS_SAMPLES",
                    }
                    if PACKAGE_ID == PACKAGE014_ID
                    else None
                ),
                "repository": {"head": expected_head, "branch": package["branch"]},
                "owner_wrapper": {
                    "pid": wrapper_pid,
                    "creation_filetime": wrapper_creation_filetime,
                },
                "measurement_child": {
                    "pid": os.getpid(),
                    "creation_filetime": child_creation_filetime,
                    "creation_identity_source": "Windows GetProcessTimes FILETIME",
                },
                "resource_plan_sha256": PINNED_PLAN_SHA256,
                "source": {
                    "session_id": SOURCE_ID,
                    "identity": SOURCE_IDENTITY,
                    "raw_records": TARGET_RAW,
                    "normalized_records": TARGET_NORMALIZED,
                    "source_hashes_before": source_hashes_before,
                    "source_hashes_after": source_hashes_after,
                    "source_bytes_before": SOURCE_BYTES,
                    "source_bytes_after": SOURCE_BYTES,
                },
                "fresh_spool": {
                    "built": True,
                    "path": str(fresh_spool_path),
                    "manifest_sha256": fresh_spool_manifest_hash,
                    "bytes": spool_size,
                    "before": spool_before,
                    "after": spool_after,
                    "existing_spool_mutated": False,
                },
                "traversal_a": qualification._proof_dict(proof_a),
                "traversal_b": qualification._proof_dict(proof_b),
                "traversal_counts": {
                    "a_eof": proof_a.eof_observed,
                    "b_eof": proof_b.eof_observed,
                    "a_raw": proof_a.raw_steps,
                    "b_raw": proof_b.raw_steps,
                    "a_normalized": proof_a.normalized_emissions,
                    "b_normalized": proof_b.normalized_emissions,
                    "issuer_identities_distinct": proof_a.issuer_identity
                    != proof_b.issuer_identity,
                },
                "logical_io": {
                    "cumulative_logical_read_bytes": ledger.total_read_bytes,
                    "cumulative_logical_read_cap_bytes": IO_CAP_BYTES,
                    "cap_exceeded": ledger.total_read_bytes > IO_CAP_BYTES,
                    "authenticated_logical_read_bytes_subset": auth_read_bytes,
                    "authenticated_read_operations": auth_read_ops,
                },
                "authenticated_logical_io": {
                    "bytes": auth_read_bytes,
                    "operations": auth_read_ops,
                    "cap_bytes": IO_CAP_BYTES,
                    "exceeded": auth_read_bytes > IO_CAP_BYTES,
                },
                "io_ledger_snapshot_at_report_construction": ledger.snapshot(),
                "source_read_bytes_after_hash": source_hash_read_bytes_after,
                "timing": {
                    "admin_stop_seconds": ADMIN_STOP_SECONDS,
                    "is_r4b2_t_limit": False,
                    "phase_events": [_event_dict(item) for item in timer.events],
                    "phase_ledger_16": _phase_ledger_16(timer),
                    "additional_phases": {
                        "fresh_spool_build": timer.aggregate("04S", "Fresh spool construction"),
                        "comparison": timer.aggregate(
                            "13C",
                            "Foreign-view and A/B comparison; non-additive component of phase 13",
                        ),
                        "micro_probe": [
                            _event_dict(item)
                            for item in timer.events
                            if item.phase_id == "MICRO_PROBE"
                        ],
                        "micro_comparison": [
                            _event_dict(item)
                            for item in timer.events
                            if item.phase_id == "MICRO_COMPARE"
                        ],
                        "micro_repeat_samples": micro,
                        "report_serialization": [],
                    },
                    "finite_r4b2_t_limit_derived": False,
                    "uncertainty_policy": (
                        "NO SINGLE RUN DISPERSION CLAIM; retain unresolved phase uncertainty "
                        "unless preregistered repeats or comparable evidence justify an upper"
                    ),
                },
                "diagnostic_evaluation": diagnostic_rows,
                "canonical_digest_timings": {str(key): value for key, value in digest_rows.items()},
                "bounded_probe_timings": {str(key): value for key, value in probe_rows.items()},
                "micro_measurements": micro,
                "resource_gates": {
                    "rss_cap_bytes": RSS_CAP_BYTES,
                    "authenticated_io_cap_bytes": IO_CAP_BYTES,
                    "minimum_free_ram_bytes": package["minimum_free_ram_bytes"],
                    "minimum_free_disk_during_run_bytes": package[
                        "minimum_free_disk_during_run_bytes"
                    ],
                    "max_heavy_concurrency": 1,
                    "package_005_launched": True,
                    "package_006_launched": True,
                    "package_007_launched": True,
                    "package_009_launched": True,
                    "r4b2_launched": False,
                },
                "safety": {
                    "network": False,
                    "private_api_or_credentials": False,
                    "account_or_order_activity": False,
                    "trading_or_promotion": False,
                    "automatic_retry": False,
                },
            }
            phase16_end_ns = time.monotonic_ns()
            phase16_end_cpu_ns = time.process_time_ns()
            timer.events.append(
                PhaseEvent(
                    phase_id="16",
                    name="DURABLE_REPORT_AND_CHILD_FINALIZATION_PREPARATION",
                    start_monotonic_ns=phase16_start_ns,
                    end_monotonic_ns=phase16_end_ns,
                    wall_seconds=(phase16_end_ns - phase16_start_ns) / 1_000_000_000,
                    process_cpu_seconds=(phase16_end_cpu_ns - phase16_start_cpu_ns) / 1_000_000_000,
                    inclusion_relationship=(
                        "DISJOINT REPORT CONSTRUCTION SEGMENT; report serialization, payload "
                        "hashing, and atomic sidecar writes are measured separately in "
                        "additional_phases and "
                        "the external wrapper timing ledger."
                    ),
                    observation_role="REPORT_FINALIZATION_PREPARATION",
                    details={
                        "boundary": "before fixed-repeat serialization and durable report writes"
                    },
                )
            )
            report["timing"]["phase_events"] = [_event_dict(item) for item in timer.events]
            report["timing"]["phase_ledger_16"] = _phase_ledger_16(timer)

            serialization_samples: list[dict[str, Any]] = []
            serialized_report = b""
            for repeat in range(1, 6):
                start_ns = time.monotonic_ns()
                cpu_ns = time.process_time_ns()
                serialized_report = _json_bytes(report)
                end_ns = time.monotonic_ns()
                cpu_end_ns = time.process_time_ns()
                serialization_samples.append(
                    {
                        "repeat": repeat,
                        "start_monotonic_ns": start_ns,
                        "end_monotonic_ns": end_ns,
                        "wall_seconds": (end_ns - start_ns) / 1_000_000_000,
                        "process_cpu_seconds": (cpu_end_ns - cpu_ns) / 1_000_000_000,
                        "serialized_bytes": len(serialized_report),
                    }
                )
            report["timing"]["additional_phases"]["report_serialization"] = serialization_samples
            report["micro_measurements"]["report_serialization_samples"] = serialization_samples
            terminal_hash_samples: list[dict[str, Any]] = []
            for repeat in range(1, 6):
                hash_start = time.monotonic_ns()
                hash_cpu = time.process_time_ns()
                digest = hashlib.sha256(serialized_report).hexdigest()
                hash_end = time.monotonic_ns()
                hash_cpu_end = time.process_time_ns()
                terminal_hash_samples.append(
                    {
                        "repeat": repeat,
                        "start_monotonic_ns": hash_start,
                        "end_monotonic_ns": hash_end,
                        "wall_seconds": (hash_end - hash_start) / 1_000_000_000,
                        "process_cpu_seconds": (hash_cpu_end - hash_cpu) / 1_000_000_000,
                        "sha256": digest,
                        "serialized_bytes": len(serialized_report),
                    }
                )
            report["micro_measurements"]["report_payload_hash_samples"] = terminal_hash_samples

            terminal_template = {
                "schema": "ov1.r4b1c2.terminal-receipt.v1",
                "package_id": PACKAGE_ID,
                "result": "MEASUREMENT_COMPLETE",
                "child_exit_code": 0,
                "source_identity": SOURCE_IDENTITY,
                "raw_cutoff": TARGET_RAW,
                "normalized_extent": TARGET_NORMALIZED,
                "network_activity": False,
                "one_use_consumed": True,
            }
            terminal_template_bytes = _json_bytes(terminal_template, pretty=True)
            terminal_micro_samples: list[dict[str, Any]] = []
            ledger.set_phase("TEMP_TERMINAL_MICRO")
            for repeat in range(1, 6):
                micro_path = output / f".terminal-receipt-micro-{repeat}.tmp"
                start_ns = time.monotonic_ns()
                cpu_ns = time.process_time_ns()
                with micro_path.open("xb") as micro_stream:
                    micro_stream.write(terminal_template_bytes)
                    micro_stream.flush()
                    os.fsync(micro_stream.fileno())
                digest = _sha256(micro_path, ledger)
                end_ns = time.monotonic_ns()
                cpu_end_ns = time.process_time_ns()
                micro_path.unlink()
                terminal_micro_samples.append(
                    {
                        "repeat": repeat,
                        "start_monotonic_ns": start_ns,
                        "end_monotonic_ns": end_ns,
                        "wall_seconds": (end_ns - start_ns) / 1_000_000_000,
                        "process_cpu_seconds": (cpu_end_ns - cpu_ns) / 1_000_000_000,
                        "serialized_bytes": len(terminal_template_bytes),
                        "sha256": digest,
                        "purpose": (
                            "fixed-size terminal receipt serialization, write, close, "
                            "and hash micro-sample"
                        ),
                    }
                )
            report["micro_measurements"]["terminal_receipt_write_hash_samples"] = (
                terminal_micro_samples
            )
            report["timing"]["additional_phases"]["terminal_receipt_write_hash"] = (
                terminal_micro_samples
            )
            report["timing"]["child_wall_seconds"] = (
                time.monotonic_ns() - started_ns
            ) / 1_000_000_000
            report["timing"]["child_process_cpu_seconds"] = (
                time.process_time_ns() - started_cpu_ns
            ) / 1_000_000_000
            report["timing"]["terminal_file_write_finalization"] = (
                "Measured by the external wrapper and recorded in its wrapper-phase timing "
                "and terminal receipts; "
                "child report bytes are not self-referentially included in their own write timing."
            )
            persist(force=True, phase="REPORT_FINALIZATION", terminal_state="FINALIZING")
            _atomic_json(report_path, report, ledger)
            phase_payload = {
                "package_id": PACKAGE_ID,
                "events": [_event_dict(item) for item in timer.events],
                "phase_ledger_16": report["timing"]["phase_ledger_16"],
                "additional_micro_measurements": report["micro_measurements"],
                "uncertainty_policy": report["timing"]["uncertainty_policy"],
            }
            _atomic_json(phase_path, phase_payload, ledger)
            persist(force=True, phase="CHILD_COMPLETE", terminal_state="COMPLETE")
            # This sidecar is authoritative for child per-path I/O through all
            # report, timing, and final progress writes. Its own single atomic
            # write is recorded by the wrapper from the closed file's exact size.
            _atomic_json(io_path, ledger.snapshot(), ledger)
        return 0
    except BaseException as exc:
        interrupted = isinstance(exc, (TimeoutError, KeyboardInterrupt, InterruptedError))
        progress_state.update(
            _progress_payload(
                package=package,
                package_sha256=package_sha256,
                attempt_id=attempt_id,
                child_pid=os.getpid(),
                child_creation_filetime=child_creation_filetime,
                progress_sequence=progress_sequence + 1,
                phase=stage,
                started_ns=started_ns,
                ledger=ledger,
                terminal_state="INTERRUPTED" if interrupted else "FAILED",
            )
        )
        try:
            _atomic_json(progress_path, progress_state, ledger)
            if not failure_path.exists():
                _atomic_json(
                    failure_path,
                    {
                        "package_id": PACKAGE_ID,
                        "result": "INCOMPLETE" if interrupted else "FAIL",
                        "stage": stage,
                        "failure_type": type(exc).__name__,
                        "failure": str(exc),
                        "progress": progress_state,
                        "network": False,
                    },
                    ledger,
                )
        except Exception as receipt_error:
            with suppress(Exception):
                sys.stderr.write(
                    f"Package 009 failure receipt could not be finalized: {receipt_error}\n"
                )
        return 124 if isinstance(exc, TimeoutError) else 130 if interrupted else 2
    finally:
        stop_watcher.set()
        watcher.join(timeout=1.0)
        sys.stdout, sys.stderr = original_stdout, original_stderr


def _signal(_signum: int, _frame: Any) -> None:
    global _INTERRUPTED
    _INTERRUPTED = True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package", type=Path)
    parser.add_argument("--package-sha256")
    parser.add_argument("--prelaunch-metadata-only", action="store_true")
    parser.add_argument("--adjudicate-runtime-eligibility", action="store_true")
    parser.add_argument("--direct-python-resource-qualification", action="store_true")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--expected-head")
    parser.add_argument("--wrapper-pid", type=int)
    parser.add_argument("--wrapper-creation-filetime", type=int)
    parser.add_argument("--attempt-id")
    parser.add_argument("--ready-path", type=Path)
    parser.add_argument("--progress-path", type=Path)
    parser.add_argument("--result-path", type=Path)
    args = parser.parse_args()
    selected_modes = sum(
        (
            args.prelaunch_metadata_only,
            args.adjudicate_runtime_eligibility,
            args.direct_python_resource_qualification,
        )
    )
    if selected_modes > 1:
        parser.error("profile modes are mutually exclusive")
    if args.direct_python_resource_qualification:
        required = {
            "--expected-head": args.expected_head,
            "--wrapper-pid": args.wrapper_pid,
            "--attempt-id": args.attempt_id,
            "--ready-path": args.ready_path,
            "--progress-path": args.progress_path,
            "--result-path": args.result_path,
        }
        missing = [name for name, value in required.items() if value is None]
        if missing:
            parser.error("direct Python qualification requires " + ", ".join(missing))
        assert args.expected_head is not None
        assert args.wrapper_pid is not None
        assert args.attempt_id is not None
        assert args.ready_path is not None
        assert args.progress_path is not None
        assert args.result_path is not None
        from tools.market_data.r4b1c2_direct_python_resource_qualification import run_cli

        return run_cli(
            attempt_id=args.attempt_id,
            launch_head=args.expected_head,
            wrapper_pid=args.wrapper_pid,
            ready_path=args.ready_path,
            progress_path=args.progress_path,
            result_path=args.result_path,
        )
    if args.package is None or args.package_sha256 is None:
        parser.error("measurement and eligibility modes require --package and --package-sha256")
    if args.prelaunch_metadata_only:
        try:
            package = validate_package(args.package.resolve(), args.package_sha256)
            metadata = validate_source_metadata(package)
            print(json.dumps(metadata, sort_keys=True))
        except (OSError, ResourceGapError, ValueError) as exc:
            print(f"PACKAGE009_SOURCE_METADATA=FAIL: {exc}", file=sys.stderr)
            return 2
        return 0
    if args.adjudicate_runtime_eligibility:
        try:
            package = validate_package(args.package.resolve(), args.package_sha256)
            if package.get("package_id") not in (
                PACKAGE011_ID,
                PACKAGE012_ID,
                PACKAGE013_ID,
                PACKAGE014_ID,
            ):
                raise ResourceGapError(
                    "runtime eligibility adjudication is restricted to successor Packages 011-014"
                )
            runtime_observations = json.load(sys.stdin)
            if not isinstance(runtime_observations, dict):
                raise ResourceGapError("runtime eligibility observations must be a JSON object")
            runtime_observations.setdefault("source_identity", package.get("source_identity"))
            runtime_observations.setdefault(
                "code_sha256_manifest_sha256", canonical_sha256(package["code_sha256"])
            )
            evidence = adjudicate_successor_eligibility(
                package,
                package_sha256=args.package_sha256.lower(),
                runtime_observations=runtime_observations,
            )
            print(json.dumps(evidence, sort_keys=True))
        except (
            OSError,
            ResourceGapError,
            EligibilityContractError,
            TypeError,
            ValueError,
        ) as exc:
            print(f"PACKAGE011_RUNTIME_ELIGIBILITY=UNRESOLVED: {exc}", file=sys.stderr)
            return 2
        return 0
    required = {
        "--output": args.output,
        "--expected-head": args.expected_head,
        "--wrapper-pid": args.wrapper_pid,
        "--wrapper-creation-filetime": args.wrapper_creation_filetime,
        "--attempt-id": args.attempt_id,
    }
    missing = [name for name, value in required.items() if value is None]
    if missing:
        parser.error("measurement mode requires " + ", ".join(missing))
    assert args.output is not None
    assert args.expected_head is not None
    assert args.wrapper_pid is not None
    assert args.wrapper_creation_filetime is not None
    assert args.attempt_id is not None
    signal.signal(signal.SIGINT, _signal)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _signal)
    return run_measurement(
        package_path=args.package.resolve(),
        package_sha256=args.package_sha256,
        output=args.output,
        expected_head=args.expected_head,
        wrapper_pid=args.wrapper_pid,
        wrapper_creation_filetime=args.wrapper_creation_filetime,
        attempt_id=args.attempt_id,
    )


if __name__ == "__main__":
    raise SystemExit(main())
