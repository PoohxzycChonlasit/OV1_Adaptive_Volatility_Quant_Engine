from __future__ import annotations

import argparse
import json
import time
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, cast

from ov1.config.settings import Settings
from ov1.quant.pricing.black76 import Black76Inputs, greeks, price
from ov1.quant.pricing.implied_vol import implied_vol_bisection
from ov1.research.models import ResearchStage
from ov1.runtime.guards import evaluate_live_gate

if TYPE_CHECKING:
    from ov1.accounting.paper_ledger import PaperJournalProjectionSnapshot
    from ov1.risk.paper_entry_gate import PaperActionGateResult
    from ov1.runtime.control_api import RuntimeControlServer
    from ov1.runtime.offline_paper_app import OfflinePaperApplication


def _status(settings: Settings) -> int:
    gate = evaluate_live_gate(settings)
    payload = {
        "project": "OV1",
        "mode": settings.env,
        "deribit_env": settings.deribit_env,
        "live_permitted": gate.permitted,
        "live_blockers": list(gate.reasons),
        "private_execution": "NOT_IMPLEMENTED",
        "validated_profit_strategy": "NONE",
    }
    print(json.dumps(payload, indent=2))
    return 0


def _validate(settings: Settings) -> int:
    errors: list[str] = []
    if settings.deribit_env not in {"test", "production"}:
        errors.append("DERIBIT_ENV must be test or production")
    if settings.live_trading_enabled:
        errors.append("starter safety violation: OV1_LIVE_TRADING_ENABLED must remain false")
    if settings.owner_live_authorized:
        errors.append("starter safety violation: owner live authorization must remain false")
    if settings.deribit_client_secret:
        print("WARNING: DERIBIT_CLIENT_SECRET is set locally; ensure .env is not committed.")
    if errors:
        for e in errors:
            print(f"FAIL: {e}")
        return 2
    print("PASS: safe starter configuration")
    return 0


def _smoke() -> int:
    f, k, tau, vol = 100_000.0, 100_000.0, 7.0 / 365.0, 0.60
    discount_factor = 1.0
    call = price("call", f, k, tau, vol, discount_factor)
    put = price("put", f, k, tau, vol, discount_factor)
    iv = implied_vol_bisection("call", call, f, k, tau, discount_factor).vol
    g = greeks(Black76Inputs(f, k, tau, vol, discount_factor, "call"))
    print(
        json.dumps(
            {
                "call": call,
                "put": put,
                "recovered_iv": iv,
                "delta": g.delta,
                "gamma": g.gamma,
                "vega": g.vega,
            },
            indent=2,
        )
    )
    return 0


def _paper(once: bool) -> int:
    print("PAPER_TEMPLATE_ONLY: no live orders; execution simulator is not yet calibrated.")
    if once:
        print("Completed one no-order paper template cycle.")
    return 0


def _paper_fixture_demo(database: str) -> int:
    from pathlib import Path

    from ov1.runtime.paper_session import run_synthetic_long_call_round_trip

    result = run_synthetic_long_call_round_trip(Path(database))
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


def _paper_loop_demo(database: str, scenario: str) -> int:
    from pathlib import Path

    from ov1.runtime.paper_session import run_synthetic_options_quote_loop

    result = run_synthetic_options_quote_loop(
        Path(database),
        scenario.upper().replace("-", "_"),
    )
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


def _paper_app(
    data_dir: str,
    scenario: str,
    port: int,
    pace_seconds: float,
    evidence_root: str | None,
    initial_cash_usdc: Decimal,
    terminal: bool = False,
) -> int:
    from pathlib import Path

    from ov1.runtime.offline_paper_app import OfflinePaperApplication
    from ov1.runtime.supervisor import RuntimeOperationError

    if terminal and initial_cash_usdc != Decimal("100.00"):
        print("ERROR: --terminal requires exactly 100.00 USDC initial paper cash.", flush=True)
        return 2

    application: OfflinePaperApplication | None = None
    terminal_observations: dict[str, object] | None = None
    server: RuntimeControlServer | None = None
    result_code = 0
    interrupted = False
    try:
        application = OfflinePaperApplication(
            Path(data_dir),
            scenario,
            pace_seconds=pace_seconds,
            evidence_root=Path(evidence_root) if evidence_root is not None else None,
            initial_cash_usdc=initial_cash_usdc,
        )
        if terminal:
            terminal_observations = {
                "decisions": set(),
                "journal_events": set(),
                "account_states": set(),
                "projection_events": set(),
                "risk_gate_states": set(),
            }
            result_code = _run_terminal_paper_session(
                application,
                terminal_observations,
                pace_seconds=pace_seconds,
            )
        else:
            from ov1.runtime.control_api import RuntimeControlServer

            server = RuntimeControlServer(application, host="127.0.0.1", port=port)
            print(
                json.dumps(
                    {
                        "mode": "OFFLINE_PAPER",
                        "authority": "NO_TRADE",
                        "scenario": scenario.upper().replace("-", "_"),
                        "initial_cash_usdc": format(application.initial_cash_usdc, "f"),
                        "url": server.url,
                        "data_directory": str(application.root),
                        "session_id": application.status()["session_id"],
                        "shutdown": "Ctrl+C in this terminal",
                    },
                    sort_keys=True,
                ),
                flush=True,
            )
            server.serve_forever()
    except RuntimeOperationError as exc:
        if not terminal or not str(exc).startswith("RECOVERY_BLOCKED:"):
            raise
        _print_terminal_record(
            {
                "record": "RECOVERY_BLOCKED",
                "mode": "OFFLINE_PAPER",
                "source": "SYNTHETIC_FIXTURE",
                "action": "NO_TRADE",
                "reason_code": str(exc),
            }
        )
        return 4
    except KeyboardInterrupt:
        interrupted = True
        if terminal:
            _print_terminal_record(
                {
                    "record": "SHUTDOWN",
                    "mode": "OFFLINE_PAPER",
                    "source": "SYNTHETIC_FIXTURE",
                    "reason": "CTRL_C",
                    "message": "stopping safely",
                }
            )
        else:
            print("Offline paper application received Ctrl+C; stopping safely.", flush=True)
    finally:
        if application is not None:
            if terminal:
                application.close()
            else:
                application.stop()
        if server is not None:
            server.close()
    if terminal and application is not None and terminal_observations is not None:
        status = _stream_terminal_paper_state(application, terminal_observations)
        from ov1.accounting.paper_ledger import (
            PaperJournalProjectionSnapshot,
            PaperJournalProjectionStatus,
        )

        snapshot = terminal_observations.get("journal_projection")
        if type(snapshot) is not PaperJournalProjectionSnapshot:
            raise RuntimeError("terminal paper finalization has no validated journal projection")
        state = snapshot.final_state
        if state is None:
            raise RuntimeError("terminal paper journal has no recoverable state")
        replay = cast(dict[str, object], status["paper_replay"])
        paper_recovery = cast(dict[str, object], status["paper_recovery"])
        journal_decision_count = sum(
            event.event_type == "PAPER_DECISION" for event in snapshot.events
        )
        _print_terminal_record(
            {
                "record": "FINAL",
                "mode": "OFFLINE_PAPER",
                "source": "SYNTHETIC_FIXTURE",
                "session_id": status["session_id"],
                "run_id": status["run_id"],
                "recovery_status": paper_recovery["status"],
                "restored_quote_cursor": paper_recovery["restored_quote_cursor"],
                "scenario": status["scenario"],
                "journal_path": str(status["journal_path"]),
                "runtime_state": status["paper_state"],
                "replay_status": replay["status"],
                "replay_complete": replay["complete"],
                "processed_quotes": journal_decision_count,
                "journal_decision_count": journal_decision_count,
                "runtime_processed_quotes": replay["processed_quotes"],
                "decision_count": journal_decision_count,
                "journal_status": snapshot.status.value,
                "journal_integrity": (
                    "UNKNOWN"
                    if snapshot.status is PaperJournalProjectionStatus.EMPTY
                    else "PASS"
                ),
                "journal_event_count": len(snapshot.events),
                "last_event_hash": state.last_hash,
                "initial_cash_usdc": format(state.initial_cash, "f"),
                "cash_usdc": format(state.cash_balance, "f"),
                "equity_usdc": (
                    format(state.equity_usdc, "f")
                    if state.equity_usdc is not None
                    else "UNKNOWN"
                ),
                "position_contracts": format(state.position_quantity, "f"),
                "position_cost_basis_usdc": format(state.cost_basis, "f"),
                "fees_paid_usdc": format(state.fees_paid, "f"),
                "realized_pnl_usdc": format(state.realized_pnl, "f"),
                "emergency_stop_latched": status["emergency_stop_latched"],
                "live_trading_enabled": status["live_trading_enabled"],
                "private_execution": status["private_execution"],
                "cash_currency": "USDC",
                "projection_status": "COMPLETE" if snapshot.actionable else "PENDING",
                "projection_actionable": snapshot.actionable,
                "journal_sequence": state.last_sequence,
                "event_identity": f"{state.session_id}:{state.last_sequence}:{state.last_hash}",
                "canonical_capital_tier": status["canonical_capital_tier"],
                "canonical_capital_tier_reason": status["canonical_capital_tier_reason"],
                "nav_usd": "UNKNOWN",
                "reserves_usdc": "UNKNOWN",
                "collateral_usdc": "UNKNOWN",
                "shutdown_reason": "CTRL_C" if interrupted else "REPLAY_FINISHED",
            }
        )
    if interrupted and terminal:
        return 130
    return result_code


def _print_terminal_record(record: dict[str, object]) -> None:
    print(json.dumps(record, sort_keys=True), flush=True)


def _terminal_projection_records(
    projection: PaperJournalProjectionSnapshot,
    *,
    run_id: str,
    canonical_capital_tier_reason: str,
) -> list[dict[str, object]]:
    """Format reducer-derived per-event states and existing paper gates for terminal output."""
    from ov1.risk.paper_entry_gate import PaperEntryRiskInputs, evaluate_paper_action_gate

    records: list[dict[str, object]] = []
    for event in projection.events:
        state = event.state
        equity_known = state.equity_usdc is not None
        records.append(
            {
                "record": "BANKROLL_PROJECTION",
                "mode": "OFFLINE_PAPER",
                "source": "SYNTHETIC_FIXTURE",
                "run_id": run_id,
                "session_id": event.session_id,
                "journal_sequence": event.sequence,
                "command_id": event.command_id,
                "event_type": event.event_type,
                "occurred_at_utc": event.occurred_at_utc,
                "event_identity": f"{event.session_id}:{event.sequence}:{event.event_hash}",
                "previous_hash": event.previous_hash,
                "event_hash": event.event_hash,
                "source_identity": event.source_identity,
                "transition_status": event.transition_status.value,
                "projection_status": "COMPLETE" if event.actionable else "PENDING",
                "actionable": event.actionable,
                "actionability": "ACTIONABLE" if event.actionable else "NON_ACTIONABLE",
                "non_actionable_reason": event.non_actionable_reason,
                "cash_currency": "USDC",
                "cash_usdc": format(state.cash_balance, "f"),
                "equity_usdc": (
                    format(state.equity_usdc, "f") if equity_known else "UNKNOWN"
                ),
                "equity_reason": (
                    "FLAT_POSITION_CASH_VALUE"
                    if equity_known
                    else "OPEN_POSITION_HAS_NO_VALIDATED_MARK"
                ),
                "position_contracts": format(state.position_quantity, "f"),
                "position_cost_basis_usdc": format(state.cost_basis, "f"),
                "fees_paid_usdc": format(state.fees_paid, "f"),
                "realized_pnl_usdc": format(state.realized_pnl, "f"),
                "canonical_capital_tier": "UNKNOWN",
                "canonical_capital_tier_reason": canonical_capital_tier_reason,
                "nav_usd": "UNKNOWN",
                "reserves_usdc": "UNKNOWN",
                "collateral_usdc": "UNKNOWN",
            }
        )

    state = projection.final_state
    if state is None:
        records.append(
            {
                "record": "PAPER_RISK_GATE",
                "mode": "OFFLINE_PAPER",
                "source": "SYNTHETIC_FIXTURE",
                "run_id": run_id,
                "projection_status": "UNAVAILABLE",
                "actionable": False,
                "quant_entry_authorization": "NOT_GRANTED",
                "entry_decision": "NO_TRADE",
                "entry_reason_code": "JOURNAL_STATE_UNAVAILABLE",
                "risk_policy_inputs_status": "UNKNOWN",
                "production_eligible": False,
            }
        )
        return records

    risk_inputs = PaperEntryRiskInputs(
        journal_last_hash=state.last_hash,
        journal_cash_balance_usdc=state.cash_balance,
    )
    entry = evaluate_paper_action_gate(
        projection,
        "BUY",
        risk_inputs=risk_inputs,
    )
    close_instrument_id = (
        state.option_contract.option_id if state.option_contract is not None else None
    )
    close = evaluate_paper_action_gate(
        projection,
        "CLOSE",
        requested_instrument_id=close_instrument_id,
    )

    def gate_fields(result: PaperActionGateResult) -> dict[str, object]:
        # Keep the JSON contract scalar/list-only and preserve exact Decimal strings.
        return {
            "status": result.status.value,
            "action": result.action,
            "reason_code": result.reason_code,
            "quantity_btc": format(result.quantity_btc, "f"),
            "cash_currency": result.cash_currency.value,
            "cash_balance_usdc": (
                format(result.cash_balance, "f")
                if result.cash_balance is not None
                else "UNKNOWN"
            ),
            "journal_state_hash": result.journal_state_hash,
            "source_identity": result.source_identity,
            "risk_capital_state": result.risk_capital_state,
            "risk_capital_missing_inputs": list(result.risk_capital_missing_inputs),
            "final_fraction_state": result.final_fraction_state,
            "final_fraction_missing_inputs": list(result.final_fraction_missing_inputs),
            "quantity_state": result.quantity_state,
            "quantity_reasons": list(result.quantity_reasons),
            "production_eligible": result.production_eligible,
        }

    records.append(
        {
            "record": "PAPER_RISK_GATE",
            "mode": "OFFLINE_PAPER",
            "source": "SYNTHETIC_FIXTURE",
            "run_id": run_id,
            "session_id": state.session_id,
            "projection_status": "COMPLETE" if projection.actionable else "PENDING",
            "actionable": projection.actionable,
            "journal_sequence": state.last_sequence,
            "event_identity": f"{state.session_id}:{state.last_sequence}:{state.last_hash}",
            "journal_state_hash": state.last_hash,
            "cash_currency": "USDC",
            "cash_balance_usdc": format(state.cash_balance, "f"),
            "quant_entry_authorization": "NOT_GRANTED",
            "risk_policy_inputs_status": "INCOMPLETE",
            "risk_policy_missing_inputs": [
                "bankroll_snapshot",
                "treasury_snapshot",
                "fraction_inputs",
                "realistic_loss",
                "granularity",
            ],
            "entry_gate": gate_fields(entry),
            "risk_reducing_close_eligibility": (
                "ELIGIBLE"
                if close.status.value == "PAPER_ACTION_ALLOWED"
                and close.action == "CLOSE"
                else "NOT_ELIGIBLE"
            ),
            "close_gate": gate_fields(close),
            "canonical_capital_tier": "UNKNOWN",
            "canonical_capital_tier_reason": canonical_capital_tier_reason,
            "nav_usd": "UNKNOWN",
            "reserves_usdc": "UNKNOWN",
            "collateral_usdc": "UNKNOWN",
            "production_eligible": False,
        }
    )
    return records


def _stream_terminal_paper_state(
    application: OfflinePaperApplication,
    observations: dict[str, object],
) -> dict[str, object]:
    from pathlib import Path

    from ov1.accounting.paper_ledger import PaperJournal, PaperJournalProjectionStatus

    # Runtime status must not perform a second PaperJournal read here. The
    # validated reducer projection below is the sole journal snapshot used by
    # every journal-derived terminal record in this trace.
    status = application.status(include_paper_decision_trace=False)
    projection = PaperJournal.read_only_projection(Path(str(status["journal_path"])))
    state = projection.final_state
    if projection.status is PaperJournalProjectionStatus.EMPTY or state is None:
        raise RuntimeError("terminal paper journal failed integrity or recovery checks")
    journal_events = projection.events

    session_id = str(status["session_id"])
    if state.session_id != session_id:
        raise RuntimeError("terminal paper journal session identity does not match runtime state")
    replay = cast(dict[str, object], status["paper_replay"])
    seen_decisions = cast(set[tuple[str, str, str]], observations["decisions"])
    seen_events = cast(set[str], observations["journal_events"])
    seen_accounts = cast(set[tuple[object, ...]], observations["account_states"])
    seen_projections = cast(set[str], observations.setdefault("projection_events", set()))
    seen_risk_gates = cast(set[str], observations.setdefault("risk_gate_states", set()))

    for record in _terminal_projection_records(
        projection,
        run_id=str(status["run_id"]),
        canonical_capital_tier_reason=str(status["canonical_capital_tier_reason"]),
    ):
        if record["record"] == "BANKROLL_PROJECTION":
            identity = str(record["event_hash"])
            if identity in seen_projections:
                continue
            seen_projections.add(identity)
        elif record["record"] == "PAPER_RISK_GATE":
            identity = str(record["journal_state_hash"])
            if identity in seen_risk_gates:
                continue
            seen_risk_gates.add(identity)
        _print_terminal_record(record)

    decisions: list[dict[str, object]] = []
    for event in journal_events:
        if event.event_type != "PAPER_DECISION" or event.session_id != session_id:
            continue
        try:
            payload = json.loads(event.payload_json)
        except json.JSONDecodeError as exc:
            raise RuntimeError("validated paper decision payload could not be decoded") from exc
        if type(payload) is not dict or any(
            type(payload.get(key)) is not str
            for key in ("action", "provenance", "quote_id", "reason_code", "source_identity")
        ):
            raise RuntimeError("validated paper decision payload is missing terminal trace fields")
        decisions.append(
            {
                "action": payload["action"],
                "decision_id": event.command_id,
                "event_hash": event.event_hash,
                "journal_sequence": event.sequence,
                "non_actionable_reason": event.non_actionable_reason,
                "projection_actionable": event.actionable,
                "projection_status": "COMPLETE" if event.actionable else "PENDING",
                "provenance": payload["provenance"],
                "quote_id": payload["quote_id"],
                "quote_time_utc": event.occurred_at_utc,
                "reason_code": payload["reason_code"],
                "source_identity": payload["source_identity"],
            }
        )
    decisions.sort(key=lambda row: (str(row["quote_time_utc"]), str(row["quote_id"])))
    status["decision_trace"] = decisions
    status["decision_history_status"] = (
        "AVAILABLE_HASH_LINKED_PAPER_JOURNAL"
        if decisions
        else "UNKNOWN_INCOMPLETE_JOURNAL_TRANSITION"
        if not projection.actionable
        else "NO_DECISIONS_RECORDED_YET"
    )
    observations["journal_projection"] = projection

    for decision in decisions:
        identity = (session_id, decision["quote_id"], decision["quote_time_utc"])
        if identity in seen_decisions:
            continue
        seen_decisions.add(identity)
        reason = str(decision["reason_code"])
        risk_rejection = (
            reason
            if reason in {"INSUFFICIENT_PAPER_CASH_FOR_ENTRY", "EMERGENCY_STOP_LATCHED"}
            else "NONE"
        )
        _print_terminal_record(
            {
                "record": "DECISION",
                "identity": ":".join(identity),
                "session_id": session_id,
                "quote_id": decision["quote_id"],
                "quote_time_utc": decision["quote_time_utc"],
                "mode": "OFFLINE_PAPER",
                "source": decision["provenance"],
                "source_identity": decision["source_identity"],
                "action": decision["action"],
                "action_kind": "FIXTURE_ACTION",
                "fixture_action": decision["action"],
                "quant_entry_authorization": "NOT_GRANTED_BY_FIXTURE",
                "projection_status": decision["projection_status"],
                "projection_actionable": decision["projection_actionable"],
                "non_actionable_reason": decision["non_actionable_reason"],
                "decision_reason_code": reason,
                "risk_rejection_code": risk_rejection,
                "decision_id": decision["decision_id"],
                "journal_sequence": decision["journal_sequence"],
                "event_hash": decision["event_hash"],
            }
        )

    for event in journal_events:
        if event.event_type == "PAPER_DECISION":
            continue  # Already emitted once as a DECISION with its journal identity.
        event_hash = event.event_hash
        if event_hash in seen_events:
            continue
        seen_events.add(event_hash)
        payload = json.loads(event.payload_json)
        fill = None
        if event.event_type in {"PAPER_BUY_OPEN", "PAPER_SELL_CLOSE"}:
            fill = {
                key: payload.get(key)
                for key in (
                    "fill_id",
                    "intent_id",
                    "side",
                    "quantity",
                    "price",
                    "fee",
                    "provenance",
                )
            }
        _print_terminal_record(
            {
                "record": "JOURNAL_EVENT",
                "identity": event_hash,
                "session_id": event.session_id,
                "sequence": event.sequence,
                "command_id": event.command_id,
                "event_type": event.event_type,
                "occurred_at_utc": event.occurred_at_utc,
                "event_hash": event_hash,
                "fill": fill,
            }
        )

    journal_decision_count = len(decisions)
    account_identity = (
        session_id,
        state.last_hash,
        journal_decision_count,
        status["state"],
    )
    processed_quotes = journal_decision_count
    total_quotes = int(cast(int, replay["total_quotes"]))
    stopping_snapshot_is_stale = (
        status["state"] == "STOPPED"
        and replay["complete"] is not True
        and processed_quotes < total_quotes
    )
    if account_identity not in seen_accounts and not stopping_snapshot_is_stale:
        seen_accounts.add(account_identity)
        _print_terminal_record(
            {
                "record": "ACCOUNT",
                "identity": ":".join(str(item) for item in account_identity),
                "mode": "OFFLINE_PAPER",
                "source": "SYNTHETIC_FIXTURE",
                "runtime_state": status["paper_state"],
                "replay_status": replay["status"],
                "processed_quotes": processed_quotes,
                "journal_decision_count": processed_quotes,
                "runtime_processed_quotes": replay["processed_quotes"],
                "total_quotes": replay["total_quotes"],
                "initial_cash_usdc": format(state.initial_cash, "f"),
                "cash_usdc": format(state.cash_balance, "f"),
                "equity_usdc": (
                    format(state.equity_usdc, "f")
                    if state.equity_usdc is not None
                    else "UNKNOWN"
                ),
                "position_contracts": format(state.position_quantity, "f"),
                "position_cost_basis_usdc": format(state.cost_basis, "f"),
                "fees_paid_usdc": format(state.fees_paid, "f"),
                "realized_pnl_usdc": format(state.realized_pnl, "f"),
                "cash_currency": "USDC",
                "journal_status": (
                    "PENDING"
                    if projection.status is PaperJournalProjectionStatus.PENDING
                    else "AVAILABLE"
                ),
                "projection_status": "COMPLETE" if projection.actionable else "PENDING",
                "projection_actionable": projection.actionable,
                "journal_sequence": state.last_sequence,
                "event_identity": f"{state.session_id}:{state.last_sequence}:{state.last_hash}",
                "last_event_hash": state.last_hash,
                "canonical_capital_tier": status["canonical_capital_tier"],
                "canonical_capital_tier_reason": status["canonical_capital_tier_reason"],
                "nav_usd": "UNKNOWN",
                "reserves_usdc": "UNKNOWN",
                "collateral_usdc": "UNKNOWN",
            }
        )
    return status


def _run_terminal_paper_session(
    application: OfflinePaperApplication,
    observations: dict[str, object],
    *,
    pace_seconds: float,
) -> int:
    status = application.status()
    paper_recovery = cast(dict[str, object], status["paper_recovery"])
    _print_terminal_record(
        {
            "record": "START",
            "mode": "OFFLINE_PAPER",
            "source": "SYNTHETIC_FIXTURE",
            "authority": "NO_TRADE",
            "scenario": status["scenario"],
            "initial_cash_usdc": status["initial_cash_usdc"],
            "session_id": status["session_id"],
            "run_id": status["run_id"],
            "recovery_status": paper_recovery["status"],
            "restored_quote_cursor": paper_recovery["restored_quote_cursor"],
            "journal_path": status["journal_path"],
            "live_trading_enabled": status["live_trading_enabled"],
            "private_execution": status["private_execution"],
        }
    )
    _print_terminal_record(
        {
            "record": "QUANT_ENTRY_AUTHORIZATION",
            "mode": "OFFLINE_PAPER",
            "source": "SYNTHETIC_FIXTURE",
            "status": "NOT_GRANTED",
            "reason_code": "FIXTURE_REPLAY_DOES_NOT_GRANT_QUANT_ENTRY_AUTHORITY",
            "live_trading_enabled": False,
            "private_execution": "NOT_IMPLEMENTED",
        }
    )
    initial_replay = cast(dict[str, object], status["paper_replay"])
    if initial_replay.get("complete") is not True:
        application.start()
    started_at = time.monotonic()
    last_progress_at = started_at
    last_processed_quotes: int | None = None
    stopped_since: float | None = None
    total_quotes = int(cast(int, cast(dict[str, object], status["paper_replay"])["total_quotes"]))
    deadline = started_at + max(5.0, total_quotes * (pace_seconds + 1.0) + 5.0)
    while True:
        status = _stream_terminal_paper_state(application, observations)
        replay = cast(dict[str, object], status["paper_replay"])
        if replay["complete"] is True:
            break
        processed_quotes = int(cast(int, replay["processed_quotes"]))
        now = time.monotonic()
        if processed_quotes != last_processed_quotes:
            last_processed_quotes = processed_quotes
            last_progress_at = now
            stopped_since = None
        if status["state"] == "STOPPED":
            if stopped_since is None:
                stopped_since = now
        else:
            stopped_since = None
        stopped_grace_seconds = max(0.5, pace_seconds + 0.25)
        if (
            stopped_since is not None
            and now - max(stopped_since, last_progress_at) >= stopped_grace_seconds
        ):
            _print_terminal_record(
                {
                    "record": "INCOMPLETE",
                    "mode": "OFFLINE_PAPER",
                    "source": "SYNTHETIC_FIXTURE",
                    "session_id": status["session_id"],
                    "processed_quotes": replay["processed_quotes"],
                    "total_quotes": replay["total_quotes"],
                }
            )
            return 3
        if now >= deadline:
            _print_terminal_record(
                {
                    "record": "INCOMPLETE",
                    "mode": "OFFLINE_PAPER",
                    "source": "SYNTHETIC_FIXTURE",
                    "session_id": status["session_id"],
                    "processed_quotes": processed_quotes,
                    "total_quotes": replay["total_quotes"],
                    "reason": "bounded terminal replay wait expired",
                }
            )
            return 3
        time.sleep(0.02)

    final_status = _stream_terminal_paper_state(application, observations)
    final_replay = cast(dict[str, object], final_status["paper_replay"])
    processed_quotes = int(cast(int, final_replay["processed_quotes"]))
    decision_count = len(cast(set[object], observations["decisions"]))
    if decision_count != processed_quotes:
        _print_terminal_record(
            {
                "record": "ERROR",
                "mode": "OFFLINE_PAPER",
                "source": "SYNTHETIC_FIXTURE",
                "reason": "persisted decision count does not match processed fixture quotes",
                "decision_count": decision_count,
                "processed_quotes": processed_quotes,
            }
        )
        return 4
    return 0


def _initial_cash_usdc_argument(value: str) -> Decimal:
    from ov1.runtime.offline_paper_app import validate_initial_cash_usdc

    try:
        amount = Decimal(value)
        return validate_initial_cash_usdc(amount)
    except (InvalidOperation, ValueError) as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def main() -> None:
    parser = argparse.ArgumentParser(prog="ov1")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    sub.add_parser("validate-config")
    sub.add_parser("smoke")
    paper = sub.add_parser("paper")
    paper.add_argument("--once", action="store_true")
    fixture = sub.add_parser(
        "paper-fixture-demo",
        help="run one offline synthetic long-call journal demonstration",
    )
    fixture.add_argument(
        "--database", required=True, help="new absolute SQLite path outside the repository"
    )
    paper_loop = sub.add_parser(
        "paper-loop-demo",
        help="run one deterministic synthetic options-quote paper scenario offline",
    )
    paper_loop.add_argument(
        "--scenario",
        required=True,
        choices=("favorable", "adverse", "no-opportunity"),
    )
    paper_loop.add_argument(
        "--database",
        required=True,
        help="absolute SQLite path outside the repository; reuse only for this scenario",
    )

    paper_app = sub.add_parser(
        "paper-app",
        help="run the loopback-only synthetic offline paper Control Center",
    )
    paper_app.add_argument(
        "--scenario",
        default="favorable",
        choices=("favorable", "adverse", "no-opportunity"),
    )
    paper_app.add_argument(
        "--data-dir",
        required=True,
        help="absolute evidence directory outside the repository",
    )
    paper_app.add_argument("--port", type=int, default=8766)
    paper_app.add_argument("--pace-seconds", type=float, default=2.0)
    paper_app.add_argument(
        "--terminal",
        action="store_true",
        help="run the existing synthetic paper replay in this terminal without an HTTP server",
    )
    paper_app.add_argument(
        "--initial-cash-usdc",
        type=_initial_cash_usdc_argument,
        default=Decimal("100.00"),
        metavar="AMOUNT",
        help="exact positive cent-denominated starting paper cash in USDC (default: 100.00)",
    )
    paper_app.add_argument(
        "--evidence-root",
        default=None,
        help="absolute local root for the fixed allowlisted paper evidence receipts",
    )

    research = sub.add_parser("research", help="research governance and trial ledger")
    research_sub = research.add_subparsers(dest="research_cmd", required=True)
    research_commands = (
        "validate-config",
        "verify-ledger",
        "summary",
        "trial-counts",
        "oos-state",
    )
    for command in research_commands:
        command_parser = research_sub.add_parser(command)
        command_parser.add_argument("--config", default=None)
    counts = research_sub.choices["trial-counts"]
    counts.add_argument("--family", default=None)
    promotion = research_sub.add_parser("evaluate-promotion")
    promotion.add_argument("--config", default=None)
    promotion.add_argument("--trial-id", required=True)
    promotion.add_argument(
        "--stage", required=True, choices=[stage.value for stage in ResearchStage]
    )
    promotion.add_argument("--ai-recommendation", default=None)
    promotion.add_argument("--owner-recommendation", default=None)

    data = sub.add_parser("data", help="bounded public market-data capture and replay")
    data_sub = data.add_subparsers(dest="data_cmd", required=True)
    capture = data_sub.add_parser(
        "capture", help="capture a bounded unauthenticated public session"
    )
    capture.add_argument("--duration-seconds", type=int, required=True)
    capture.add_argument("--output-dir", required=True)
    prepare_prospective = data_sub.add_parser(
        "prepare-prospective",
        help="make the single bounded public catalog preflight for the first-pair diagnostic",
    )
    prepare_prospective.add_argument("--output-dir", required=True)
    capture_prospective = data_sub.add_parser(
        "capture-prospective",
        help="manually start the one-shot prospective P/Q diagnostic within its approved window",
    )
    capture_prospective.add_argument("--profile", required=True)
    capture_prospective.add_argument("--output-dir", required=True)
    pilot = data_sub.add_parser(
        "pilot", help="run the bounded public-only OV1-001 derivative data pilot"
    )
    pilot.add_argument("--duration-seconds", type=int, required=True)
    pilot.add_argument("--output-dir", required=True)
    pilot.add_argument("--config", default="configs/research/ov1_001_minimum_data_pilot.yaml")
    pilot.add_argument("--session-id", default=None, help=argparse.SUPPRESS)
    pilot.add_argument("--owner-run-dir", default=None, help=argparse.SUPPRESS)
    eth_recorder = data_sub.add_parser(
        "recorder-eth",
        help="run one bounded public read-only ETH_USDC Options recorder pilot",
    )
    eth_recorder.add_argument("--duration-seconds", type=int, default=14_400)
    eth_recorder.add_argument("--output-dir", required=True)
    eth_recorder.add_argument("--approved-at-utc", required=True)
    eth_recorder.add_argument("--authorization-expires-at-utc", required=True)
    pilot_config = data_sub.add_parser("pilot-config", help="validate OV1-001 pilot configuration")
    pilot_config.add_argument(
        "--config", default="configs/research/ov1_001_minimum_data_pilot.yaml"
    )
    pilot_validate = data_sub.add_parser(
        "pilot-validate", help="validate a sealed OV1-001 pilot session"
    )
    pilot_validate.add_argument("session_dir")
    pilot_validate_mode = pilot_validate.add_mutually_exclusive_group(required=True)
    pilot_validate_mode.add_argument("--smoke", action="store_true")
    pilot_validate_mode.add_argument("--full", dest="smoke", action="store_false")
    pilot_owner = data_sub.add_parser(
        "pilot-owner", help="owner-operated process-boundary controls for the OV1-001 pilot"
    )
    owner_sub = pilot_owner.add_subparsers(dest="pilot_owner_cmd", required=True)
    owner_launch = owner_sub.add_parser(
        "launch", help="launch one explicitly authorized public pilot"
    )
    owner_launch.add_argument("--duration-seconds", type=int, required=True)
    owner_launch.add_argument("--output-dir", required=True)
    owner_launch.add_argument(
        "--config", default="configs/research/ov1_001_minimum_data_pilot.yaml"
    )
    owner_launch.add_argument("--authorization-receipt", required=True)
    owner_launch.add_argument("--run-root", default=None)
    for command in ("inspect", "stop"):
        command_parser = owner_sub.add_parser(command, help="read or gracefully stop one owner run")
        command_parser.add_argument("run_dir")
    for command in ("validate", "normalize", "replay", "inspect"):
        command_parser = data_sub.add_parser(command)
        command_parser.add_argument("session_dir")
        if command == "replay":
            command_parser.add_argument("--decision-time", default=None)
            command_parser.add_argument("--max-arrival-sequence", type=int, default=None)

    args = parser.parse_args()
    if args.cmd == "research":
        from ov1.research.cli import run_research_command

        raise SystemExit(run_research_command(args))
    if args.cmd == "data":
        from ov1.market.data_cli import run_data_command

        raise SystemExit(run_data_command(args))
    if args.cmd == "paper-fixture-demo":
        raise SystemExit(_paper_fixture_demo(args.database))
    if args.cmd == "paper-loop-demo":
        raise SystemExit(_paper_loop_demo(args.database, args.scenario))
    if args.cmd == "paper-app":
        raise SystemExit(
            _paper_app(
                args.data_dir,
                args.scenario,
                args.port,
                args.pace_seconds,
                args.evidence_root,
                args.initial_cash_usdc,
                args.terminal,
            )
        )
    settings = Settings.from_env()
    if args.cmd == "status":
        raise SystemExit(_status(settings))
    if args.cmd == "validate-config":
        raise SystemExit(_validate(settings))
    if args.cmd == "smoke":
        raise SystemExit(_smoke())
    if args.cmd == "paper":
        raise SystemExit(_paper(args.once))


if __name__ == "__main__":
    main()
