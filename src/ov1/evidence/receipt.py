from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path


@dataclass(frozen=True)
class EvidenceReceipt:
    task_id: str
    verdict: str
    summary: str
    artifacts: tuple[str, ...]


def write_receipt(path: str | Path, receipt: EvidenceReceipt) -> str:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(asdict(receipt), indent=2, sort_keys=True)
    p.write_text(payload + "\n", encoding="utf-8")
    return sha256(payload.encode("utf-8")).hexdigest()
