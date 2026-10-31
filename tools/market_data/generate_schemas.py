from __future__ import annotations

import json
from pathlib import Path

from ov1.market.data import CaptureManifest, NormalizedMarketRecord, RawCaptureRecord
from ov1.market.deribit.ov1_001_pilot import Ov1001PilotConfig, PilotFinalizationReport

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
    for filename, model in SCHEMAS.items():
        target = ROOT / "schemas" / filename
        schema = model.model_json_schema(mode="serialization")
        _allow_decimal_exponents(schema)
        schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
        schema["$id"] = f"https://ov1.local/schemas/{filename}"
        schema["title"] = f"OV1 {filename.removesuffix('.schema.json').replace('_', ' ').title()}"
        text = json.dumps(schema, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
        target.write_text(text, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
