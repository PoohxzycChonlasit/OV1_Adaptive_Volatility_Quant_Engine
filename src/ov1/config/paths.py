from __future__ import annotations

import os
from pathlib import Path


DATA_ROOT_ENV_VAR = "OV1_DATA_ROOT"
DEFAULT_DATA_ROOT = Path(r"F:\quant\OV1_local_evidence")


def resolve_data_root(root: Path | str | None = None) -> Path:
    configured = root if root is not None else os.getenv(DATA_ROOT_ENV_VAR)
    candidate = Path(configured).expanduser() if configured else DEFAULT_DATA_ROOT
    if not candidate.is_absolute():
        raise ValueError("OV1 persistent data root must be absolute")
    try:
        resolved = candidate.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ValueError("OV1 persistent data root is unavailable") from exc
    if not resolved.is_dir():
        raise ValueError("OV1 persistent data root is not a directory")
    if candidate.drive.upper() == "F:" and resolved.drive.upper() != "F:":
        raise ValueError("OV1 F: persistent data root resolves outside F:")
    return resolved


def default_owner_run_root() -> Path:
    root = resolve_data_root()
    candidate = root / "OV1-001" / "owner_pilot_runs"
    try:
        resolved = candidate.resolve()
    except (OSError, RuntimeError) as exc:
        raise ValueError("OV1 owner run root is unavailable") from exc
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise ValueError("OV1 owner run root resolves outside OV1_DATA_ROOT") from exc
    return resolved
