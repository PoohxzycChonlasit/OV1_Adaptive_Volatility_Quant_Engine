from __future__ import annotations

import json
from pathlib import Path

from ov1.research.models import EVENT_ADAPTER

ROOT = Path(__file__).resolve().parents[2]
SCHEMA_PATH = ROOT / "schemas" / "research_governance.schema.json"


def main() -> None:
    schema = EVENT_ADAPTER.json_schema()
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["$id"] = "https://ov1.local/schemas/research_governance.schema.json"
    schema["title"] = "OV1 Research Governance Ledger Event"
    schema["description"] = (
        "Typed append-only research-governance events. Generated from the Python contracts."
    )
    SCHEMA_PATH.write_text(
        json.dumps(schema, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(
        json.dumps(
            {
                "result": "GENERATED",
                "schema": SCHEMA_PATH.relative_to(ROOT).as_posix(),
                "definitions": len(schema.get("$defs", {})),
                "event_variants": len(schema.get("oneOf", [])),
            },
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
