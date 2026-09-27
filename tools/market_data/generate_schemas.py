from __future__ import annotations

import json
from pathlib import Path

from ov1.market.data import CaptureManifest, NormalizedMarketRecord, RawCaptureRecord

ROOT = Path(__file__).resolve().parents[2]
SCHEMAS = {
    "raw_capture.schema.json": RawCaptureRecord,
    "normalized_market.schema.json": NormalizedMarketRecord,
    "capture_manifest.schema.json": CaptureManifest,
}


def main() -> None:
    for filename, model in SCHEMAS.items():
        target = ROOT / "schemas" / filename
        schema = model.model_json_schema()
        schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
        schema["$id"] = f"https://ov1.local/schemas/{filename}"
        schema["title"] = f"OV1 {filename.removesuffix('.schema.json').replace('_', ' ').title()}"
        text = json.dumps(schema, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
        target.write_text(text, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
