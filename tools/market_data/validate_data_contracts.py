from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator

from ov1.market.data import CaptureManifest, NormalizedMarketRecord, RawCaptureRecord
from ov1.market.deribit.ov1_001_pilot import Ov1001PilotConfig, PilotFinalizationReport
from ov1.market.normalize import verify_normalized_session
from ov1.market.storage import load_session_manifest, verify_raw_session

ROOT = Path(__file__).resolve().parents[2]
SCHEMAS = {
    "raw_capture.schema.json": RawCaptureRecord,
    "normalized_market.schema.json": NormalizedMarketRecord,
    "capture_manifest.schema.json": CaptureManifest,
    "ov1_001_pilot_config.schema.json": Ov1001PilotConfig,
    "ov1_001_finalization.schema.json": PilotFinalizationReport,
}
PYDANTIC_DECIMAL_PATTERN = r"^(?!^[-+.]*$)[+-]?0*\d*\.?\d*$"
JSON_DECIMAL_PATTERN = r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$"


def _allow_decimal_exponents(node: object) -> None:
    if isinstance(node, dict):
        if node.get("type") == "string" and node.get("pattern") == PYDANTIC_DECIMAL_PATTERN:
            node["pattern"] = JSON_DECIMAL_PATTERN
        for value in node.values():
            _allow_decimal_exponents(value)
    elif isinstance(node, list):
        for value in node:
            _allow_decimal_exponents(value)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--session-dir", type=Path, default=None)
    args = parser.parse_args()
    schema_count = 0
    schema_validators: dict[str, Draft202012Validator] = {}
    for name, model in SCHEMAS.items():
        schema_path = ROOT / "schemas" / name
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
        expected_schema = model.model_json_schema(mode="serialization")
        _allow_decimal_exponents(expected_schema)
        expected_schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
        expected_schema["$id"] = f"https://ov1.local/schemas/{name}"
        expected_schema["title"] = (
            f"OV1 {name.removesuffix('.schema.json').replace('_', ' ').title()}"
        )
        if schema != expected_schema:
            raise SystemExit(f"schema is stale relative to {model.__name__}: {name}")
        schema_validators[name] = Draft202012Validator(schema)
        schema_count += 1
    tracked_paths = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ).stdout.splitlines()
    yaml_paths = sorted(
        ROOT / name for name in tracked_paths if (ROOT / name).suffix.lower() in {".yaml", ".yml"}
    )
    yaml_count = 0
    pilot_config_validator = schema_validators["ov1_001_pilot_config.schema.json"]
    for path in yaml_paths:
        first = yaml.safe_load(path.read_text(encoding="utf-8"))
        second = yaml.safe_load(path.read_text(encoding="utf-8"))
        if first != second:
            raise SystemExit(f"nondeterministic YAML load: {path.relative_to(ROOT)}")
        if path == ROOT / "configs/research/ov1_001_minimum_data_pilot.yaml":
            pilot_config_validator.validate(first)
            Ov1001PilotConfig.model_validate(first)
        yaml_count += 1
    raw_count = 0
    normalized_count = 0
    if args.session_dir is not None:
        raw = verify_raw_session(args.session_dir)
        raw_count = len(raw.records)
        raw_validator = schema_validators["raw_capture.schema.json"]
        for record in raw.records:
            raw_validator.validate(record.model_dump(mode="json"))
        manifest_validator = schema_validators["capture_manifest.schema.json"]
        manifest_validator.validate(raw.capture_manifest.model_dump(mode="json"))
        if (args.session_dir / "session-manifest.json").exists():
            normalized = verify_normalized_session(args.session_dir)
            normalized_count = len(normalized)
            normalized_validator = schema_validators["normalized_market.schema.json"]
            for record in normalized:
                normalized_validator.validate(record.model_dump(mode="json"))
            manifest_validator.validate(
                load_session_manifest(args.session_dir).model_dump(mode="json")
            )
    print(
        json.dumps(
            {
                "result": "PASS",
                "draft_2020_12_schemas": schema_count,
                "yaml_files_loaded_twice": yaml_count,
                "raw_records_verified": raw_count,
                "normalized_records_verified": normalized_count,
            },
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
