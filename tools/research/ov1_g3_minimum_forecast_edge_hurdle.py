"""Derive theoretical P-over-Q break-even hurdles from the accepted G3 cost matrix.

This is an offline Decimal-only cost reconciliation. It consumes the committed
scenario artifact and never prices a market quote, accesses an API/account, or
changes trading runtime or risk authority.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import defaultdict
from decimal import Decimal
from pathlib import Path
from typing import Any, Mapping

D = Decimal

MISSION = "OV1_G3_MINIMUM_FORECAST_EDGE_HURDLE_001"
FEE_CASE_CAP = "CAP_ONLY_CONSERVATIVE_UPPER_BOUND"
FEE_CASE_FORWARD_PROXY = "STANDARD_RATE_WITH_SCENARIO_FORWARD_PROXY"
FEE_CASES = (FEE_CASE_CAP, FEE_CASE_FORWARD_PROXY)
EXTRA_SLIPPAGE_TICKS = (0, 1, 5)
CANDIDATE_ORDER = (
    "ATM_LONG_STRADDLE",
    "ATM_LONG_CALL",
    "ATM_LONG_PUT",
    "OTM_LONG_CALL_5PCT",
    "OTM_LONG_PUT_5PCT",
)
DEFAULT_MATRIX = (
    Path(__file__).resolve().parents[2]
    / "evidence/OV1-001/OV1_G3_CAPITAL_CONSTRAINED_OPTIONS_RESEARCH_001/"
    "CAPITAL_CONSTRAINED_OPTIONS_SCENARIO_MATRIX.json"
)


def _d(name: str, value: Any) -> Decimal:
    try:
        result = D(str(value))
    except Exception as exc:  # pragma: no cover - exact bad input is asserted below
        raise ValueError(f"{name} must be a finite decimal string") from exc
    if not result.is_finite():
        raise ValueError(f"{name} must be a finite decimal string")
    return result


def derive_hurdle_row(cost: Mapping[str, Any]) -> dict[str, Any]:
    """Derive expected-payoff and break-even fields from one accepted cost row."""

    q_gross = _d("theoretical_premium_debit_usdc", cost["theoretical_premium_debit_usdc"])
    premium_debit = _d("combined_premium_debit_usdc", cost["combined_premium_debit_usdc"])
    entry_fee = _d("combined_entry_fee_usdc", cost["combined_entry_fee_usdc"])
    entry_debit = premium_debit + entry_fee
    recorded_paid_loss = _d("maximum_paid_loss_usdc", cost["maximum_paid_loss_usdc"])
    if entry_debit != recorded_paid_loss:
        raise ValueError("entry premium plus fees must equal the accepted maximum-paid-loss field")

    reserve = _d("illustrative_reserve_usdc", cost["illustrative_reserve_usdc"])
    risk_load = _d("risk_load_usdc", cost["risk_load_usdc"])
    if entry_debit + reserve != risk_load:
        raise ValueError("entry debit plus the shared reserve must equal risk load")

    q_net = q_gross - entry_debit
    hurdle = entry_debit - q_gross
    hurdle_pct = None if q_gross == 0 else hurdle / q_gross * D("100")
    if q_gross < 0 or entry_debit < 0:
        raise ValueError("gross payoff and entry debit must be nonnegative")

    return {
        "candidate": str(cost["candidate"]),
        "forward_usdc_per_btc": str(cost["forward_usdc_per_btc"]),
        "annualized_iv": str(cost["annualized_iv"]),
        "expiry_hours": int(cost["expiry_hours"]),
        "fee_case": str(cost["fee_case"]),
        "extra_slippage_ticks_per_leg": int(cost["extra_slippage_ticks_per_leg"]),
        "q_expected_gross_payoff_usdc": q_gross,
        "stressed_entry_premium_debit_usdc": premium_debit,
        "entry_fee_usdc": entry_fee,
        "stressed_entry_debit_usdc": entry_debit,
        "q_expected_net_pnl_usdc": q_net,
        "minimum_p_gross_payoff_break_even_usdc": entry_debit,
        "p_over_q_hurdle_usdc": hurdle,
        "p_over_q_hurdle_pct_of_q_gross": hurdle_pct,
        "shared_reserve_usdc": reserve,
        "shared_risk_load_usdc": risk_load,
        "risk_budget_usdc": _d("risk_budget_usdc", cost["risk_budget_usdc"]),
        "symbolically_affordable": bool(cost["conservative_cost_feasible"]),
        "risk_feasible": bool(cost["risk_feasible"]),
        "cash_feasible": bool(cost["cash_feasible"]),
    }


def _median(values: list[Decimal]) -> Decimal:
    if not values:
        raise ValueError("cannot summarize an empty scenario group")
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / D("2")


def _stats(rows: list[dict[str, Any]], field: str) -> dict[str, Decimal | None]:
    values = [row[field] for row in rows]
    numeric = [value for value in values if isinstance(value, Decimal)]
    if len(numeric) != len(values):
        return {"min": None, "median": None, "max": None}
    return {"min": min(numeric), "median": _median(numeric), "max": max(numeric)}


def summarize_matrix(matrix: Mapping[str, Any]) -> dict[str, Any]:
    """Return compact per-candidate and fee/slippage sensitivity summaries."""

    raw_rows = matrix.get("cost_sensitivity_matrix")
    if not isinstance(raw_rows, list) or not raw_rows:
        raise ValueError("accepted matrix has no cost sensitivity rows")
    derived = [derive_hurdle_row(row) for row in raw_rows]
    grouped: dict[tuple[str, str, int], list[dict[str, Any]]] = defaultdict(list)
    for row in derived:
        grouped[(row["candidate"], row["fee_case"], row["extra_slippage_ticks_per_leg"])].append(row)

    scenario_rows = matrix.get("scenario_matrix")
    candidate_summary = matrix.get("candidate_summary")
    if not isinstance(scenario_rows, list) or not isinstance(candidate_summary, dict):
        raise ValueError("accepted matrix is missing the original scenario summary")
    scenario_count = len(scenario_rows)

    primary: list[dict[str, Any]] = []
    stresses: list[dict[str, Any]] = []
    for candidate in CANDIDATE_ORDER:
        candidate_primary = grouped.get((candidate, FEE_CASE_CAP, 0), [])
        if len(candidate_primary) != scenario_count:
            raise ValueError(f"expected {scenario_count} primary rows for {candidate}")
        original = candidate_summary[candidate]
        primary.append(
            {
                "candidate": candidate,
                "existing_affordable_scenarios": int(
                    original["primary_conservative_cost_feasible_count"]
                ),
                "scenario_count": scenario_count,
                "q_gross_usdc": _stats(candidate_primary, "q_expected_gross_payoff_usdc"),
                "entry_debit_usdc": _stats(candidate_primary, "stressed_entry_debit_usdc"),
                "q_net_usdc": _stats(candidate_primary, "q_expected_net_pnl_usdc"),
                "minimum_p_gross_payoff_usdc": _stats(
                    candidate_primary, "minimum_p_gross_payoff_break_even_usdc"
                ),
                "p_over_q_hurdle_usdc": _stats(candidate_primary, "p_over_q_hurdle_usdc"),
                "p_over_q_hurdle_pct": _stats(
                    candidate_primary, "p_over_q_hurdle_pct_of_q_gross"
                ),
                "q_net_negative_scenarios": sum(
                    row["q_expected_net_pnl_usdc"] < 0 for row in candidate_primary
                ),
            }
        )

        for fee_case in FEE_CASES:
            for extra_ticks in EXTRA_SLIPPAGE_TICKS:
                stress_rows = grouped.get((candidate, fee_case, extra_ticks), [])
                if len(stress_rows) != scenario_count:
                    raise ValueError(
                        f"expected {scenario_count} rows for {candidate}/{fee_case}/{extra_ticks}"
                    )
                stresses.append(
                    {
                        "candidate": candidate,
                        "fee_case": fee_case,
                        "extra_slippage_ticks_per_leg": extra_ticks,
                        "scenario_count": scenario_count,
                        "median_p_over_q_hurdle_usdc": _median(
                            [row["p_over_q_hurdle_usdc"] for row in stress_rows]
                        ),
                        "median_p_over_q_hurdle_pct": _median(
                            [row["p_over_q_hurdle_pct_of_q_gross"] for row in stress_rows]
                        ),
                        "q_net_negative_scenarios": sum(
                            row["q_expected_net_pnl_usdc"] < 0 for row in stress_rows
                        ),
                    }
                )

    return {
        "mission": MISSION,
        "candidate_count": len(CANDIDATE_ORDER),
        "scenario_count": scenario_count,
        "sensitivity_row_count": len(derived),
        "primary_fee_case": FEE_CASE_CAP,
        "primary_extra_slippage_ticks_per_leg": 0,
        "mandatory_adverse_tick_per_leg_inherited_from_source": 1,
        "primary_summaries": primary,
        "fee_slippage_sensitivities": stresses,
        "all_candidate_primary_q_net_negative": all(
            item["q_net_negative_scenarios"] == scenario_count for item in primary
        ),
        "all_cost_sensitivity_q_net_negative": all(
            item["q_net_negative_scenarios"] == scenario_count for item in stresses
        ),
        "physical_forecast_available": False,
        "economic_classification": "ECONOMICALLY_UNPROVEN_NO_ADMITTED_PHYSICAL_P_EVIDENCE",
        "costs_omitted": [
            "expiry settlement/delivery costs",
            "exit premium, fees, and execution costs",
            "hedging, funding/basis, market impact, nonfill, and adverse-selection costs",
        ],
    }


def _format_stats(stats: Mapping[str, Decimal | None], places: int = 4) -> str:
    def fmt(value: Decimal | None) -> str:
        if value is None:
            return "n/a"
        if value != 0 and (abs(value) >= D("1000000") or abs(value) < D("0.0001")):
            return f"{value:.3E}"
        return f"{value:.{places}f}"

    return f"{fmt(stats['median'])} [{fmt(stats['min'])}, {fmt(stats['max'])}]"


def _format_pct_pair(dollars: Decimal, percent: Decimal) -> str:
    return f"${dollars:.4f} / {percent:.2f}%"


def format_markdown(summary: Mapping[str, Any], source_sha256: str) -> str:
    """Render bounded reproducible output suitable for review or a receipt."""

    lines = [
        "# Minimum Forecast Edge Hurdle - derived summary",
        "",
        f"**Mission:** `{MISSION}`  ",
        f"**Accepted matrix SHA-256:** `{source_sha256}`  ",
        f"**Grid:** {summary['candidate_count']} candidates x {summary['scenario_count']} scenarios; "
        f"{summary['sensitivity_row_count']} fee/slippage rows.",
        "",
        "Primary case is the existing 12.5% premium-cap fee bound, one mandatory adverse tick per leg, "
        "zero additional slippage ticks, and the source matrix's one-time 0.50 USDC risk reserve. "
        "Reserve is risk capital only, excluded from P&L. Each table value below is median [min, max] "
        "over the 84 hypothetical forward/IV/expiry points.",
        "",
        "| Candidate | Affordable points (existing) | Q gross USDC | Entry debit USDC | Q net USDC | "
        "P gross break-even USDC | P-Q USDC | P-Q / Q gross |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in summary["primary_summaries"]:
        lines.append(
            "| {candidate} | {affordable}/{count} | {q} | {debit} | {net} | {p} | {hurdle} | {pct} |".format(
                candidate=row["candidate"],
                affordable=row["existing_affordable_scenarios"],
                count=row["scenario_count"],
                q=_format_stats(row["q_gross_usdc"]),
                debit=_format_stats(row["entry_debit_usdc"]),
                net=_format_stats(row["q_net_usdc"]),
                p=_format_stats(row["minimum_p_gross_payoff_usdc"]),
                hurdle=_format_stats(row["p_over_q_hurdle_usdc"]),
                pct=_format_stats(row["p_over_q_hurdle_pct"], places=2),
            )
        )
    lines.extend(
        [
            "",
            "## Fee and extra-slippage sensitivities",
            "",
            "Cells show median P-Q hurdle in USDC / percent of Q gross payoff across the same 84 points. "
            "Every setting retains the source's one mandatory adverse tick per leg.",
            "",
            "| Candidate | Cap fee +0 | Cap fee +1 | Cap fee +5 | 3bp forward proxy +0 | "
            "3bp forward proxy +1 | 3bp forward proxy +5 |",
            "|---|---:|---:|---:|---:|---:|---:|",
        ]
    )
    sensitivity_map = {
        (row["candidate"], row["fee_case"], row["extra_slippage_ticks_per_leg"]): row
        for row in summary["fee_slippage_sensitivities"]
    }
    for candidate in CANDIDATE_ORDER:
        cells: list[str] = []
        for fee_case in FEE_CASES:
            for extra_ticks in EXTRA_SLIPPAGE_TICKS:
                cell = sensitivity_map[(candidate, fee_case, extra_ticks)]
                cells.append(
                    _format_pct_pair(
                        cell["median_p_over_q_hurdle_usdc"],
                        cell["median_p_over_q_hurdle_pct"],
                    )
                )
        lines.append(f"| {candidate} | " + " | ".join(cells) + " |")
    lines.extend(
        [
            "",
            f"Q expected net P&L is negative in every primary point for all five candidates: "
            f"{summary['all_candidate_primary_q_net_negative']}. It is also negative in all "
            f"{summary['sensitivity_row_count']} fee/slippage sensitivity rows: "
            f"{summary['all_cost_sensitivity_q_net_negative']}.",
            "",
            "P gross break-even equals entry premium debit plus entry fee. A positive P-Q hurdle is "
            "the additional expected gross payoff required over modeled Q; it is not a forecast of "
            "how P differs from Q. Positive net after omitted costs requires a larger P payoff.",
        ]
    )
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--matrix", type=Path, default=DEFAULT_MATRIX)
    args = parser.parse_args()
    raw_bytes = args.matrix.read_bytes()
    matrix = json.loads(raw_bytes)
    summary = summarize_matrix(matrix)
    print(format_markdown(summary, hashlib.sha256(raw_bytes).hexdigest()), end="")


if __name__ == "__main__":
    main()
