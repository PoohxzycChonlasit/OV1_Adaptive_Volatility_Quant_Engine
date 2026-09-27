from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]

from ov1.research.models import ResearchStage


class ResearchConfigError(ValueError):
    pass


@dataclass(frozen=True)
class ResearchConfig:
    mode: str
    orders_enabled: bool
    private_execution_enabled: bool
    locked_oos_required: bool
    trial_ledger_required: bool
    governance_schema_version: str
    ledger_format_version: str
    ledger_path: Path
    ledger_id: str
    external_anchor_provider: str
    promotion_requires_external_anchor: bool
    config_hash: str
    require_clean_tree_for_promotion: bool
    trial_count_policy: str
    technical_failure_exclusion_policy: str
    oos_policy: dict[str, bool]
    supported_research_stages: tuple[ResearchStage, ...]
    baseline_registry: tuple[str, ...]


_ROOT_KEYS = {
    "mode",
    "orders_enabled",
    "private_execution_enabled",
    "locked_oos_required",
    "trial_ledger_required",
    "governance_schema_version",
    "ledger_format_version",
    "ledger_path",
    "ledger_id",
    "external_anchor_provider",
    "promotion_requires_external_anchor",
    "require_clean_tree_for_promotion",
    "trial_count_policy",
    "technical_failure_exclusion_policy",
    "oos_policy",
    "supported_research_stages",
    "baseline_registry",
}
_OOS_KEYS = {
    "require_frozen_design_lock",
    "record_every_access",
    "reveal_is_irreversible",
    "require_new_untouched_segment_after_design_change",
}


def repository_root() -> Path:
    return Path(__file__).resolve().parents[3]


def load_research_config(path: str | Path | None = None) -> ResearchConfig:
    config_path = Path(path) if path else repository_root() / "configs" / "research.yaml"
    try:
        config_bytes = config_path.read_bytes()
        raw = yaml.safe_load(config_bytes.decode("utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ResearchConfigError(f"cannot load research config: {exc}") from exc
    if not isinstance(raw, dict):
        raise ResearchConfigError("research config must be a YAML object")
    unknown = set(raw) - _ROOT_KEYS
    missing = _ROOT_KEYS - set(raw)
    if unknown or missing:
        raise ResearchConfigError(
            f"research config key mismatch; missing={sorted(missing)}, unknown={sorted(unknown)}"
        )

    for key in (
        "orders_enabled",
        "private_execution_enabled",
        "locked_oos_required",
        "trial_ledger_required",
        "promotion_requires_external_anchor",
        "require_clean_tree_for_promotion",
    ):
        if not isinstance(raw[key], bool):
            raise ResearchConfigError(f"{key} must be a YAML boolean")
    if raw["mode"] != "research" or raw["orders_enabled"] or raw["private_execution_enabled"]:
        raise ResearchConfigError("research mode must keep orders and private execution disabled")
    if not raw["locked_oos_required"] or not raw["trial_ledger_required"]:
        raise ResearchConfigError("locked OOS and the trial ledger are mandatory")

    for key in (
        "governance_schema_version",
        "ledger_format_version",
        "trial_count_policy",
        "technical_failure_exclusion_policy",
        "ledger_id",
        "external_anchor_provider",
    ):
        if not isinstance(raw[key], str) or not raw[key].strip():
            raise ResearchConfigError(f"{key} must be a nonblank string")
    if raw["external_anchor_provider"] != "NONE":
        raise ResearchConfigError(
            "external anchor provider is absent from the trusted production registry"
        )
    if raw["promotion_requires_external_anchor"] is not True:
        raise ResearchConfigError("promotion must require an external monotonic ledger anchor")

    oos = raw["oos_policy"]
    if not isinstance(oos, dict) or set(oos) != _OOS_KEYS:
        raise ResearchConfigError(
            "oos_policy must contain exactly the four versioned governance rules"
        )
    if any(value is not True for value in oos.values()):
        raise ResearchConfigError("all fail-closed OOS governance rules must remain enabled")

    stages_raw = raw["supported_research_stages"]
    if not isinstance(stages_raw, list) or not stages_raw:
        raise ResearchConfigError("supported_research_stages must be a nonempty list")
    try:
        stages = tuple(ResearchStage(value) for value in stages_raw)
    except (ValueError, TypeError) as exc:
        raise ResearchConfigError(f"unsupported research stage: {exc}") from exc
    if len(set(stages)) != len(stages):
        raise ResearchConfigError("supported_research_stages must not contain duplicates")

    baselines_raw = raw["baseline_registry"]
    if not isinstance(baselines_raw, list) or not baselines_raw:
        raise ResearchConfigError("baseline_registry must be a nonempty identity registry")
    if any(not isinstance(item, str) or not item.strip() for item in baselines_raw):
        raise ResearchConfigError("baseline_registry entries must be nonblank strings")
    if len(set(baselines_raw)) != len(baselines_raw):
        raise ResearchConfigError("baseline_registry entries must be unique")

    ledger_value = raw["ledger_path"]
    if not isinstance(ledger_value, str) or not ledger_value.strip():
        raise ResearchConfigError("ledger_path must be a nonblank repository-relative path")
    root = repository_root()
    candidate = (root / ledger_value).resolve()
    try:
        candidate.relative_to(root.resolve())
    except ValueError as exc:
        raise ResearchConfigError("ledger_path must stay inside the OV1 repository") from exc
    if Path(ledger_value).is_absolute():
        raise ResearchConfigError("ledger_path must be repository-relative")

    return ResearchConfig(
        mode=raw["mode"],
        orders_enabled=raw["orders_enabled"],
        private_execution_enabled=raw["private_execution_enabled"],
        locked_oos_required=raw["locked_oos_required"],
        trial_ledger_required=raw["trial_ledger_required"],
        governance_schema_version=raw["governance_schema_version"],
        ledger_format_version=raw["ledger_format_version"],
        ledger_path=candidate,
        ledger_id=raw["ledger_id"],
        external_anchor_provider=raw["external_anchor_provider"],
        promotion_requires_external_anchor=raw["promotion_requires_external_anchor"],
        config_hash=hashlib.sha256(config_bytes).hexdigest(),
        require_clean_tree_for_promotion=raw["require_clean_tree_for_promotion"],
        trial_count_policy=raw["trial_count_policy"],
        technical_failure_exclusion_policy=raw["technical_failure_exclusion_policy"],
        oos_policy=dict(oos),
        supported_research_stages=stages,
        baseline_registry=tuple(baselines_raw),
    )


def validate_research_config(path: str | Path | None = None) -> dict[str, Any]:
    config = load_research_config(path)
    return {
        "result": "PASS",
        "mode": config.mode,
        "orders_enabled": config.orders_enabled,
        "private_execution_enabled": config.private_execution_enabled,
        "ledger_format_version": config.ledger_format_version,
        "governance_schema_version": config.governance_schema_version,
        "ledger_path": config.ledger_path.as_posix(),
        "external_anchor_provider": config.external_anchor_provider,
        "promotion_requires_external_anchor": config.promotion_requires_external_anchor,
        "require_clean_tree_for_promotion": config.require_clean_tree_for_promotion,
        "trial_count_policy": config.trial_count_policy,
        "baseline_count": len(config.baseline_registry),
        "stage_count": len(config.supported_research_stages),
    }
