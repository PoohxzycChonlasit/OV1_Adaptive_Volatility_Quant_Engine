from __future__ import annotations

import subprocess
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Protocol

from ov1.research.models import ExternalLedgerAnchor


class ExecutionTrustDomain(StrEnum):
    PRODUCTION = "PRODUCTION"
    SYNTHETIC_TEST_ONLY = "SYNTHETIC_TEST_ONLY"


class AnchorTrustDomain(StrEnum):
    NONE = "NONE"
    SYNTHETIC_TEST_ONLY = "SYNTHETIC_TEST_ONLY"
    PRODUCTION_TRUSTED = "PRODUCTION_TRUSTED"


class ExternalAnchorProvider(Protocol):
    """Interface contract only; implementing this protocol does not confer trust."""

    @property
    def provider_id(self) -> str: ...

    def anchor(
        self,
        *,
        ledger_id: str,
        sequence: int,
        head_hash: str,
        anchored_at_utc: datetime,
    ) -> ExternalLedgerAnchor | None: ...

    def verify(
        self,
        anchor: ExternalLedgerAnchor,
        *,
        ledger_id: str,
        sequence: int,
        head_hash: str,
    ) -> bool: ...

    def verify_current(
        self,
        anchor: ExternalLedgerAnchor,
        *,
        ledger_id: str,
        sequence: int,
        head_hash: str,
    ) -> bool: ...


@dataclass(frozen=True, init=False)
class ProjectRepositoryIdentity:
    """Repository identity discovered at bootstrap, never supplied by a trial caller."""

    root: Path
    project_id: str
    is_canonical_ov1: bool

    @classmethod
    def discover_ov1(cls) -> ProjectRepositoryIdentity:
        root = Path(__file__).resolve().parents[3]
        required = (
            root / "pyproject.toml",
            root / "AGENTS.md",
            root / "src" / "ov1" / "research" / "trial_ledger.py",
        )
        if not all(path.is_file() for path in required):
            raise RuntimeError("OV1 repository markers are incomplete at the package root")
        top = _git_top_level(root)
        if top is None or top != root.resolve():
            raise RuntimeError("OV1 package root does not match its Git repository identity")
        result = object.__new__(cls)
        object.__setattr__(result, "root", root.resolve())
        object.__setattr__(result, "project_id", "OV1")
        object.__setattr__(result, "is_canonical_ov1", True)
        return result

    @classmethod
    def for_synthetic_test(cls, repository_root: str | Path) -> ProjectRepositoryIdentity:
        root = Path(repository_root).resolve()
        top = _git_top_level(root)
        if top is None or top != root:
            raise ValueError("synthetic test repository root must be a Git top-level directory")
        result = object.__new__(cls)
        object.__setattr__(result, "root", root)
        object.__setattr__(result, "project_id", "SYNTHETIC_TEST_ONLY")
        object.__setattr__(result, "is_canonical_ov1", False)
        return result


def _git_top_level(root: Path) -> Path | None:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=root,
            check=False,
            capture_output=True,
            text=True,
            timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    return Path(result.stdout.strip()).resolve()


def trusted_provider_for_config(provider_name: str) -> ExternalAnchorProvider | None:
    """Resolve only registered production providers; OV1 currently registers NONE."""
    if provider_name == "NONE":
        return None
    raise ValueError(f"external anchor provider is not in the trusted registry: {provider_name}")
