"""Validate the canonical Deribit truth pack and write derived evidence reports."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]
from jsonschema import Draft202012Validator, FormatChecker  # type: ignore[import-untyped]

from ov1.market.deribit.truth import TruthPack, current_facts, load_truth_pack

ROOT = Path(__file__).resolve().parents[2]
PACK_PATH = ROOT / "configs" / "market_truth" / "deribit_btc_usdc.yaml"
SCHEMA_PATH = ROOT / "schemas" / "deribit_market_truth.schema.json"
EVIDENCE_DIR = ROOT / "evidence" / "OV1-000B"
SKIP_YAML_PARTS = {".git", ".venv", "__pycache__", ".pytest_cache", ".mypy_cache"}


def check_all_yaml_deterministic() -> list[str]:
    """Load every repository YAML document twice and compare parsed values."""
    paths = sorted(
        path
        for path in ROOT.rglob("*")
        if path.is_file()
        and path.suffix.lower() in {".yaml", ".yml"}
        and not SKIP_YAML_PARTS.intersection(path.relative_to(ROOT).parts)
    )
    checked: list[str] = []
    for path in paths:
        content = path.read_text(encoding="utf-8")
        if yaml.safe_load(content) != yaml.safe_load(content):
            raise ValueError(f"YAML loading is not deterministic: {path.relative_to(ROOT)}")
        checked.append(path.relative_to(ROOT).as_posix())
    return checked


def validate_pack() -> tuple[dict[str, Any], dict[str, Any]]:
    """Load all truth/evidence, validate schema, and return derived reports."""
    pack = load_truth_pack(PACK_PATH)
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    serialized = json.loads(pack.model_dump_json())
    Draft202012Validator(schema, format_checker=FormatChecker()).validate(serialized)

    original = PACK_PATH.read_bytes()
    yaml_files_checked = check_all_yaml_deterministic()
    second_pack = load_truth_pack(PACK_PATH)
    if pack.model_dump_json() != second_pack.model_dump_json():
        raise ValueError("typed truth-pack loading is not deterministic")

    source_report = {
        "report_type": "derived_source_inventory",
        "truth_pack_version": pack.truth_pack_version,
        "source_count": len(pack.sources),
        "observation_count": len(pack.observation_files),
        "yaml_files_checked": yaml_files_checked,
        "sources": [source.model_dump(mode="json") for source in pack.sources],
        "observations": [item.model_dump(mode="json") for item in pack.observation_files],
        "runtime_fact_temporal_classes": {
            fact.fact_id: {
                "temporal_class": fact.temporal_class,
                "freshness_ttl_seconds": fact.freshness_ttl_seconds,
                "observation_ids": fact.runtime_observation_ids,
            }
            for fact in pack.facts
            if fact.runtime_observation_ids
        },
        "truth_pack_sha256": hashlib.sha256(original).hexdigest(),
    }
    contradiction_report = {
        "report_type": "derived_contradiction_report",
        "truth_pack_version": pack.truth_pack_version,
        "contradiction_count": len(pack.contradictions),
        "scope_exception_count": len(pack.scope_exceptions),
        "scope_exceptions": [item.model_dump(mode="json") for item in pack.scope_exceptions],
        "resolved": [
            item.model_dump(mode="json")
            for item in pack.contradictions
            if item.resolution_status == "RESOLVED"
        ],
        "unresolved": [
            item.model_dump(mode="json")
            for item in pack.contradictions
            if item.resolution_status == "UNRESOLVED"
        ],
        "blocked_coverage": [
            item.model_dump(mode="json") for item in pack.coverage_matrix if item.blocker
        ],
        "conflicted_fact_ids": [
            fact.fact_id
            for fact in pack.facts
            if fact.verification_state == "CONFLICT_REQUIRES_REVIEW"
        ],
        "account_specific_unverified_fact_ids": [
            fact.fact_id
            for fact in pack.facts
            if fact.verification_state == "ACCOUNT_SPECIFIC_UNVERIFIED"
        ],
        "current_verified_fact_count": len(current_facts(pack)),
    }
    return source_report, contradiction_report


def write_schema() -> None:
    """Regenerate the schema from the strict typed model."""
    schema = TruthPack.model_json_schema()
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    SCHEMA_PATH.write_text(json.dumps(schema, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write-reports", action="store_true")
    parser.add_argument("--write-schema", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.write_schema:
            write_schema()
        source_report, contradiction_report = validate_pack()
        if args.write_reports:
            EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
            (EVIDENCE_DIR / "source_inventory.json").write_text(
                json.dumps(source_report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
            )
            (EVIDENCE_DIR / "contradiction_report.json").write_text(
                json.dumps(contradiction_report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
            )
        print(
            json.dumps(
                {
                    "result": "PASS",
                    "truth_pack_version": source_report["truth_pack_version"],
                    "source_count": source_report["source_count"],
                    "fact_count": len(load_truth_pack(PACK_PATH).facts),
                    "observation_count": source_report["observation_count"],
                    "yaml_file_count": len(source_report["yaml_files_checked"]),
                    "contradiction_count": contradiction_report["contradiction_count"],
                    "scope_exception_count": contradiction_report["scope_exception_count"],
                    "unresolved_count": len(contradiction_report["unresolved"]),
                    "current_verified_fact_count": contradiction_report[
                        "current_verified_fact_count"
                    ],
                    "reports_written": args.write_reports,
                },
                indent=2,
                sort_keys=True,
            )
        )
    except (OSError, ValueError, json.JSONDecodeError, yaml.YAMLError) as exc:
        print(json.dumps({"result": "FAIL", "error": f"{type(exc).__name__}: {exc}"}))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
