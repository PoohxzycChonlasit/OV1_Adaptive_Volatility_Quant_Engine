from __future__ import annotations
from dataclasses import asdict, dataclass
import json
from pathlib import Path


@dataclass(frozen=True)
class TrialRecord:
    hypothesis_id: str
    trial_id: str
    strategy_family: str
    dataset_id: str
    parameters_json: str
    result: str
    decision: str


def append_trial(path: str | Path, record: TrialRecord) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(asdict(record), sort_keys=True) + "\n")
