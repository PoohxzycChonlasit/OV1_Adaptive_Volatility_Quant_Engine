"""Independent Decimal reconciliation for the controlled 80-hour fixture.

This deliberately does not import OV1 runtime, risk, adapter, journal, or
payoff code. It checks the event fixture and CLI result using a small
independent cash-flow calculation.
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime
from decimal import Decimal, getcontext
from pathlib import Path

getcontext().prec = 36
D = Decimal
ENTRY_TAKER_RATE = D("0.0003")
ENTRY_TAKER_PREMIUM_CAP = D("0.07")


def standard_taker_fee(index_price: Decimal, option_price: Decimal, quantity: Decimal) -> Decimal:
    """Independent Bybit standard entry fee formula; no account tier is inferred."""
    return min(index_price * ENTRY_TAKER_RATE, option_price * ENTRY_TAKER_PREMIUM_CAP) * quantity


def utc(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def reconcile(fixture_path: Path, run_path: Path) -> dict[str, object]:
    rows = [json.loads(line) for line in fixture_path.read_text(encoding="utf-8").splitlines() if line]
    header = rows[0]
    assert header["record_type"] == "HEADER"
    assert header["provenance"] == "CONTROLLED_OFFLINE_FIXTURE"
    assert header["currency"] == "USDT"
    assert header["network_allowed"] is False and header["orders_allowed"] is False
    initial = D(header["initial_cash"])
    cash = initial
    risk_fraction = D(header["risk_fraction"])
    events = rows[1:]
    start = utc(events[0]["event_time_utc"])
    end = utc(events[-1]["event_time_utc"])
    settlements = {row["cycle_id"]: row for row in events if row["event_type"] == "SETTLEMENT"}
    active: dict[str, object] | None = None
    cycles: list[dict[str, str]] = []
    rejected: list[dict[str, str]] = []
    fees_total = D(0)
    debits_total = D(0)
    payoff_total = D(0)

    for event in events:
        event_time = utc(event["event_time_utc"])
        available = utc(event["available_at_utc"])
        assert event_time <= available, "fixture event is unavailable at its event time"
        if event["event_type"] == "DECISION" and event.get("action") == "LONG_CALL":
            candidate = event["candidate"]
            contract = candidate["contract"]
            quote = candidate["quote"]
            cycle_id = event["cycle_id"]
            quantity = D(candidate["quantity_btc"])
            ask = D(quote["recorded_ask"])
            tick = D(contract["price_tick"])
            execution_price = ask + tick  # one adverse tick, included in debit
            index = D(quote["fee_reference_index"])
            fee = standard_taker_fee(index, execution_price, quantity)
            premium = execution_price * quantity
            debit = premium + fee
            reserve = tick * quantity  # risk-only reserve; never cash PnL
            risk_load = debit + reserve
            risk_budget = cash * risk_fraction

            assert contract["quote_currency"] == contract["settlement_currency"] == "USDT"
            assert contract["uses_borrowing"] is False
            assert contract["is_long"] is True and contract["option_type"] == "CALL"
            assert contract["fee_classification"] == "DAILY_FEE_EXEMPT"
            assert quantity % D(contract["quantity_increment"]) == 0
            assert execution_price % tick == 0
            assert D(quote["fixture_capacity_btc"]) >= quantity

            observed = utc(quote["source_observed_at_utc"])
            age_seconds = D(str((event_time - observed).total_seconds()))
            if age_seconds > D(str(quote["max_quote_age_seconds"])):
                rejected.append({"cycle_id": cycle_id, "reason": "STALE_QUOTE_FIXTURE", "risk_load": str(risk_load)})
                continue
            if active is not None:
                rejected.append({"cycle_id": cycle_id, "reason": "CURRENT_NAV_UNKNOWN", "risk_load": str(risk_load)})
                continue
            if risk_load > risk_budget:
                rejected.append({
                    "cycle_id": cycle_id,
                    "reason": "RISK_CAP_EXCEEDED",
                    "risk_load": str(risk_load),
                    "risk_budget": str(risk_budget),
                })
                continue
            assert debit <= cash, "entry debit exceeds available cash"
            cash -= debit
            fees_total += fee
            debits_total += debit
            active = {
                "cycle_id": cycle_id,
                "quantity": quantity,
                "strike": D(contract["strike"]),
                "expiry": utc(contract["expiry_at_utc"]),
                "debit": debit,
            }
            continue

        if event["event_type"] == "SETTLEMENT":
            assert active is not None and active["cycle_id"] == event["cycle_id"]
            settlement = settlements[event["cycle_id"]]
            assert event_time >= active["expiry"]
            terminal = D(settlement["terminal_index_usdt_per_btc"])
            payoff = max(terminal - active["strike"], D(0)) * active["quantity"]
            # All accepted soak entries explicitly use the daily fee-exempt fixture.
            cash += payoff
            payoff_total += payoff
            cycles.append({
                "cycle_id": str(active["cycle_id"]),
                "cash_before_entry": str(cash - payoff + active["debit"]),
                "debit_including_entry_fee": str(active["debit"]),
                "terminal_index": str(terminal),
                "intrinsic_credit": str(payoff),
                "cash_after_settlement": str(cash),
            })
            active = None

    cli = json.loads(run_path.read_text(encoding="utf-8"))
    assert active is None
    assert cli["status"] == "COMPLETED"
    assert D(cli["ending_cash"]) == cash
    assert D(cli["fees_paid"]) == fees_total
    assert D(cli["current_nav"]) == cash
    assert cli["network_attempts"] == 0 and cli["order_attempts"] == 0
    assert cli["external_data_accessed"] is False
    assert len(cycles) == cli["settlements"] == 3
    assert D(str((end - start).total_seconds())) / D(3600) == D("80")

    return {
        "classification": "CONTROLLED_OFFLINE_FIXTURE_ARITHMETIC_ONLY",
        "runtime_imported": False,
        "initial_cash_usdt": str(initial),
        "risk_fraction": str(risk_fraction),
        "cycle_reconciliation": cycles,
        "rejected_decisions": rejected,
        "entry_debits_including_fees_usdt": str(debits_total),
        "entry_fees_usdt": str(fees_total),
        "settlement_intrinsic_credits_usdt": str(payoff_total),
        "risk_reserve_realized_as_cash": False,
        "ending_cash_usdt": str(cash),
        "simulated_hours": "80",
        "entry_fee_formula": "min(index_price*0.0003, option_traded_price*0.07)*quantity",
        "network_attempts": 0,
        "order_attempts": 0,
        "runtime_event_log_sha256": cli["runtime_event_log_sha256"],
        "formula": "100 - (2.568 + 2.568 + 4.868) + 15.000 = 104.996 USDT",
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--fixture", required=True, type=Path)
    parser.add_argument("--run-result", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    result = reconcile(args.fixture, args.run_result)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=2, sort_keys=True))
