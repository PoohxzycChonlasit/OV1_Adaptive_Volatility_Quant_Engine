from __future__ import annotations

import json
from argparse import Namespace
from datetime import UTC, datetime
from typing import Any

from ov1.research.config import load_research_config, validate_research_config
from ov1.research.governance import ResearchGovernance, yaml_safe_summary
from ov1.research.models import ResearchStage
from ov1.research.trial_ledger import LedgerIntegrityError, TrialLedger


def _print(payload: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False))


def run_research_command(args: Namespace) -> int:
    try:
        if args.research_cmd == "validate-config":
            _print(validate_research_config(args.config))
            return 0
        config = load_research_config(args.config)
        ledger = TrialLedger(config.ledger_path)
        if args.research_cmd == "verify-ledger":
            result = ledger.verify()
            if result["event_count"] == 0:
                result["result"] = "PASS_EMPTY"
            _print(result)
            return 0
        if args.research_cmd == "evaluate-promotion":
            decision = ResearchGovernance(ledger, config.baseline_registry).evaluate_promotion(
                trial_id=args.trial_id,
                requested_stage=ResearchStage(args.stage),
                evaluated_at_utc=datetime.now(UTC),
                ai_recommendation=args.ai_recommendation,
                owner_recommendation=args.owner_recommendation,
            )
            _print(decision.model_dump(mode="json"))
            return 0 if decision.eligible_for_next_research_gate else 2
        state = ledger.replay()
        if args.research_cmd == "summary":
            _print(yaml_safe_summary(state))
            return 0
        if args.research_cmd == "trial-counts":
            counts = {
                family_id: state.trial_count(family_id)
                for family_id in sorted(state.attempt_count_by_family)
                if args.family is None or family_id == args.family
            }
            if args.family is not None and args.family not in counts:
                counts[args.family] = state.trial_count(args.family)
            _print({"result": "PASS", "trial_counts": counts})
            return 0
        if args.research_cmd == "oos-state":
            _print({"result": "PASS", "oos": yaml_safe_summary(state)["oos"]})
            return 0
        _print({"result": "FAIL", "error": "unknown research command"})
        return 2
    except (LedgerIntegrityError, OSError, ValueError) as exc:
        _print({"result": "FAIL", "error": str(exc)})
        return 2
