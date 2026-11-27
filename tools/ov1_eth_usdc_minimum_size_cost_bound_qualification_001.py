from __future__ import annotations

import hashlib
import json
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Any

from tools.ov1_eth_usdc_minimum_size_fee_risk_sensitivity_001 import build_report_data

ROOT = Path(__file__).resolve().parents[1]
PREVIOUS_MISSION = "OV1_ETH_USDC_MINIMUM_SIZE_FEE_AND_RISK_SENSITIVITY_001"
CURRENT_MISSION = "OV1_ETH_USDC_MINIMUM_SIZE_COST_BOUND_QUALIFICATION_001"
RESULTS_PATH = Path(
    "evidence/OV1-001/OV1_ETH_USDC_MINIMUM_SIZE_FEE_AND_RISK_SENSITIVITY_001/calculation_results.json"
)
OUTPUT_DIR = Path("evidence/OV1-001/OV1_ETH_USDC_MINIMUM_SIZE_COST_BOUND_QUALIFICATION_001")
SOURCE_CAPTURE_DIR = Path(
    "evidence/OV1-001/OV1_ETH_USDC_PRIMARY_CONTRACT_AND_FEE_SOURCE_CAPTURE_001"
)
D = Decimal


def _decimal(value: object) -> Decimal:
    return D(str(value))


def _text(value: Decimal) -> str:
    return format(value, "f")


def _sum(rows: list[dict[str, Any]], field: str) -> Decimal:
    return sum((_decimal(row[field]) for row in rows), D("0"))


def _find_expiry(rows: list[dict[str, Any]], scenario_id: str, terminal: str) -> dict[str, Any]:
    return next(
        row
        for row in rows
        if row["scenario_id"] == scenario_id and row["terminal_underlying_usdc_per_eth"] == terminal
    )


def build_qualification_data(root: Path = ROOT) -> dict[str, Any]:
    """Independently decompose the existing fixed grid without changing it."""
    root = root.resolve()
    archived_path = root / RESULTS_PATH
    archived = json.loads(archived_path.read_text(encoding="utf-8"))
    reproduced = build_report_data(root)
    if reproduced != archived:
        raise ValueError("existing 15-case grid does not reproduce byte-semantic JSON values")
    if archived["mission"] != PREVIOUS_MISSION:
        raise ValueError("unexpected source grid mission")

    initial_cash = _decimal(archived["invariants"]["initial_cash_usdc"])
    existing_risk_evidence = archived["invariants"]["existing_aggregate_risk_and_reserves_usdc"]
    if existing_risk_evidence != "0 per latest PROJECT_STATUS checkpoint":
        raise ValueError("existing aggregate risk is not the preregistered zero baseline")
    existing_risk = D("0")
    risk_cap = _decimal(archived["invariants"]["aggregate_risk_cap_usdc"])
    cases: list[dict[str, Any]] = []
    for entry in archived["entry_scenarios"]:
        legs = entry["legs"]
        ask_debit = _sum(legs, "ask_debit_usdc")
        adverse_entry = _sum(legs, "adverse_execution_cost_usdc")
        entry_fees = _sum(legs, "entry_fee_usdc")
        reserve = _sum(legs, "risk_reserve_usdc")
        entry_debit = ask_debit + adverse_entry + entry_fees
        risk_load = existing_risk + entry_debit + reserve
        cash_after_entry = initial_cash - entry_debit
        if entry_debit != _decimal(entry["entry_cash_debit_and_otm_maximum_loss_usdc"]):
            raise ValueError(f"entry-debit reconciliation failed for {entry['scenario_id']}")
        if reserve != _decimal(entry["separate_risk_reserve_usdc_not_cash_debit"]):
            raise ValueError(f"risk-reserve reconciliation failed for {entry['scenario_id']}")
        if risk_load != _decimal(entry["aggregate_risk_load_usdc"]):
            raise ValueError(f"aggregate-risk reconciliation failed for {entry['scenario_id']}")
        if cash_after_entry != _decimal(entry["cash_after_entry_usdc"]):
            raise ValueError(f"cash reconciliation failed for {entry['scenario_id']}")

        # At the strike, each long option has zero intrinsic value. The exit
        # non-fill case below keeps the same position open; it does not book a
        # close, fee, or recovery observation.
        worthless = _find_expiry(archived["expiry_sensitivities"], entry["scenario_id"], "2420")
        if _decimal(worthless["gross_intrinsic_settlement_sensitivity_usdc"]) != 0:
            raise ValueError(f"expected zero terminal intrinsic for {entry['scenario_id']}")
        if _decimal(worthless["delivery_fee_if_reported_row_applies_usdc"]) != 0:
            raise ValueError(f"zero-payoff settlement fee was nonzero for {entry['scenario_id']}")
        if (
            _decimal(worthless["cash_after_expiry_if_reported_delivery_row_applies_usdc"])
            != cash_after_entry
        ):
            raise ValueError(
                f"worthless-expiry cash reconciliation failed for {entry['scenario_id']}"
            )

        cases.append(
            {
                "scenario_id": entry["scenario_id"],
                "structure": entry["structure"],
                "classification": "SYNTHETIC_ESTIMATE_ONLY",
                "leg_quantity_units": [
                    {
                        "option_type": leg["option_type"],
                        "quantity_eth": leg["quantity_eth"],
                        "quantity_contracts": leg["quantity_contracts"],
                    }
                    for leg in legs
                ],
                "entry_decomposition_usdc": {
                    "displayed_ask_debit": _text(ask_debit),
                    "one_tick_adverse_entry_cost": _text(adverse_entry),
                    "published_standard_taker_fee_scenario": _text(entry_fees),
                    "cash_debit_and_conditional_worst_case_loss": _text(entry_debit),
                    "separate_policy_risk_reserve_not_cash_or_pnl": _text(reserve),
                    "aggregate_risk_load_including_existing_risk": _text(risk_load),
                    "risk_headroom_under_5_usdc_cap": _text(risk_cap - risk_load),
                    "cash_after_entry": _text(cash_after_entry),
                },
                "early_exit_nonfill": {
                    "exit_fill_quantity_eth": "0",
                    "exit_proceeds_usdc": "0",
                    "exit_fee_usdc": "0",
                    "cash_after_nonfill": _text(cash_after_entry),
                    "position_state": "REMAINS_OPEN; no close or fill is inferred",
                    "risk_load_remains_usdc": _text(risk_load),
                    "conditional_maximum_loss_after_nonfill_usdc": _text(entry_debit),
                    "incremental_loss_created_by_nonfill_usdc": "0",
                    "classification": (
                        "SYNTHETIC_ESTIMATE; algebraic non-fill control, not an observed execution"
                    ),
                },
                "worthless_expiry": {
                    "terminal_underlying_usdc_per_eth": "2420",
                    "gross_intrinsic_usdc": "0",
                    "delivery_fee_sensitivity_usdc": "0",
                    "cash_after_expiry_usdc": _text(cash_after_entry),
                    "net_pnl_usdc": _text(-entry_debit),
                    "conditional_maximum_loss_usdc": _text(entry_debit),
                    "policy_risk_reserve_released_on_close_usdc": _text(reserve),
                    "post_close_open_risk_usdc": "0",
                    "additional_standalone_liabilities": "UNKNOWN; not set to zero",
                    "classification": (
                        "SYNTHETIC_ESTIMATE; ETH daily settlement applicability "
                        "and standalone liabilities remain unresolved"
                    ),
                },
            }
        )

    positive_intrinsic_count = 0
    proceeds_deducted_fee_count = 0
    for expiry in archived["expiry_sensitivities"]:
        gross = _decimal(expiry["gross_intrinsic_settlement_sensitivity_usdc"])
        fee = _decimal(expiry["delivery_fee_if_reported_row_applies_usdc"])
        if gross > 0:
            positive_intrinsic_count += 1
            if fee < 0 or fee > gross:
                raise ValueError("reported-row fee sensitivity exceeds positive proceeds")
            expected_cash = (
                initial_cash
                - _decimal(
                    next(
                        row["entry_cash_debit_and_otm_maximum_loss_usdc"]
                        for row in archived["entry_scenarios"]
                        if row["scenario_id"] == expiry["scenario_id"]
                    )
                )
                + gross
                - fee
            )
            actual_cash = _decimal(
                expiry["cash_after_expiry_if_reported_delivery_row_applies_usdc"]
            )
            if expected_cash != actual_cash:
                raise ValueError("delivery fee appears double-counted or cash does not reconcile")
            proceeds_deducted_fee_count += 1
        elif fee != 0:
            raise ValueError("zero intrinsic case unexpectedly charges a delivery fee")

    with localcontext() as context:
        context.prec = 80
        return {
            "mission": CURRENT_MISSION,
            "status": "CLOSED_CONDITIONAL_BOUND_VERIFIED_PRODUCT_BOUND_NOT_ESTABLISHED",
            "input_grid": str(RESULTS_PATH).replace("\\", "/"),
            "input_grid_reproduced": True,
            "entry_case_count": len(cases),
            "risk_screen_counts_under_frozen_cost_scenario": {
                "within_cap": archived["scenario_screen"][
                    "cases_within_5_usdc_risk_cap_under_modeled_costs"
                ],
                "over_cap": archived["scenario_screen"][
                    "cases_exceeding_5_usdc_risk_cap_under_modeled_costs"
                ],
                "decision_quantity_eth": archived["final_decision_quantity_eth"],
                "decision_quantity_contracts": archived["final_decision_quantity_contracts"],
            },
            "conditional_loss_proof": {
                "assumptions": [
                    "Option premium is fully paid at entry.",
                    "Option payoff is nonnegative.",
                    (
                        "No external liability exists beyond entry costs and fees "
                        "deducted from nonnegative proceeds."
                    ),
                    (
                        "Modeled entry execution and fee assumptions equal the "
                        "amounts actually paid in the scenario."
                    ),
                ],
                "equation": "cash_T = cash_0 - entry_debit + payoff - proceeds_deducted_fees",
                "bound": "If 0 <= fees <= payoff and no external liability, loss <= entry_debit",
                "worthless_expiry_worst_case": (
                    "Loss equals entry debit; policy reserve is not cash or P&L."
                ),
                "early_exit_nonfill_result": (
                    "Zero proceeds and zero exit fee; position stays open; "
                    "the failed close adds no loss."
                ),
                "mathematical_result": "VERIFIED_CONDITIONAL_ON_ASSUMPTIONS",
                "product_scope_result": "NOT_ESTABLISHED",
            },
            "cash_and_risk_baseline_usdc": {
                "initial_paper_cash": _text(initial_cash),
                "existing_aggregate_risk": _text(existing_risk),
                "aggregate_risk_cap": _text(risk_cap),
                "normal_strategy_mode": "NO_TRADE",
            },
            "settlement_fee_sensitivity": {
                "positive_intrinsic_expiry_rows": positive_intrinsic_count,
                "rows_reconciled_as_fee_deducted_from_proceeds": proceeds_deducted_fee_count,
                "double_charged_rows": 0,
                "delivery_fee_scope": "REPORTED_FORMULA_SENSITIVITY_ONLY; ETH daily scope UNKNOWN",
                "generated_future_fee": (
                    "REPORTED no additional fee in local truth; exact ETH scope "
                    "is not re-established here"
                ),
            },
            "classification": {
                "conditional_loss_bound": "VERIFIED_UNDER_EXPLICIT_ASSUMPTIONS",
                "published_eth_usdc_long_loss_bound_qualified": "NOT_ESTABLISHED",
                "account_cost_bound_unknown": True,
                "early_exit_economics_unknown": True,
                "market_affordability_unknown": True,
                "risk_accounting_defect": "NOT_FOUND",
                "account_effective_fees": "UNKNOWN",
                "minimum_fee_rounding_and_lot_counting": "UNKNOWN",
                "eth_daily_delivery_fee_applicability": "UNKNOWN",
                "standalone_settlement_liabilities": "UNKNOWN",
                "matching_put_metadata": "UNKNOWN_NOT_CAPTURED",
                "maximum_exit_impact_and_executable_depth": "UNKNOWN",
                "maker_fill_assumed": False,
                "current_market_prices_or_profitability_inferred": False,
            },
            "cases": cases,
            "source_grid_identity": archived["hashes"],
            "safety": {
                "network_http_requests": 0,
                "websocket_sessions": 0,
                "protected_data_access": False,
                "alpha_evaluation": False,
                "strategy_mode": "NO_TRADE",
                "paper_equity_usdc": "100",
                "aggregate_risk_cap_usdc": "5",
            },
        }


def build_source_matrix(root: Path = ROOT) -> dict[str, Any]:
    """Bind claims to existing local receipts without making source requests."""
    root = root.resolve()
    capture_dir = root / SOURCE_CAPTURE_DIR
    capture = json.loads((capture_dir / "capture_summary.json").read_text(encoding="utf-8"))
    qualification = json.loads((capture_dir / "qualification.json").read_text(encoding="utf-8"))
    if (
        capture["mission_id"] != qualification["mission_id"]
        or capture["public_get_attempts"] != qualification["public_get_attempts"]
    ):
        raise ValueError("existing source-capture summary and qualification receipt disagree")
    local_sources: list[dict[str, Any]] = [
        {
            "source_id": "exact_instrument_metadata",
            "title": "Deribit public/get_instrument exact ETH_USDC Call response",
            "url": "https://www.deribit.com/api/v2/public/get_instrument?instrument_name=ETH_USDC-11NOV26-2420-C",
            "evidence_level": "VERIFIED_RAW_PUBLIC_RESPONSE",
            "path": str(SOURCE_CAPTURE_DIR / "raw/004_exact_instrument.raw").replace("\\", "/"),
            "expected_sha256": "6d9cefe9099f04a5ce0c52f7fc7350ac144a1e56f4e72818ce3a9b9bdcc16d94",
            "claims": [
                (
                    "Exact Call identity, option kind, linear type, ETH base, "
                    "USDC currencies, strike and expiry"
                ),
                (
                    "Raw contract_size=1.0, min_trade_amount=0.1, tick rules, "
                    "instrument taker_commission=0.0003"
                ),
            ],
            "limitations": [
                "No matching Put metadata in this exact-instrument capture",
                (
                    "Existing parser maps contract_size to 1 ETH/contract and "
                    "min_trade_amount to a 0.1 ETH minimum/increment; the blocked "
                    "API Guidance page means these mappings are not newly revalidated."
                ),
                (
                    "Fee formula/minimum/rounding, account fees and ETH daily "
                    "settlement scope are not established by this response."
                ),
            ],
        },
        {
            "source_id": "linear_usdc_options_page",
            "title": "Deribit Linear USDC Options support page",
            "url": "https://support.deribit.com/hc/en-us/articles/31424932728093-Linear-USDC-Options",
            "evidence_level": "BLOCKED_HTTP_403_CHALLENGE_NOT_PRODUCT_EVIDENCE",
            "path": str(SOURCE_CAPTURE_DIR / "raw/001_linear_usdc_options.raw").replace("\\", "/"),
            "expected_sha256": "9de65f749451fbc0498e1e6b7177239f80bdd0de18a645698cd475fe70f142f3",
            "claims": [],
            "limitations": [
                (
                    "Complete preserved body is a challenge page; no product rules "
                    "extracted; no retry or redirect in this mission"
                )
            ],
        },
        {
            "source_id": "published_fees_page",
            "title": "Deribit Fees support page",
            "url": "https://support.deribit.com/hc/en-us/articles/25944746248989-Fees",
            "evidence_level": "BLOCKED_HTTP_403_CHALLENGE_NOT_FEE_EVIDENCE",
            "path": str(SOURCE_CAPTURE_DIR / "raw/002_fees.raw").replace("\\", "/"),
            "expected_sha256": "b1455434ccb2eb9ab3b5aca87de64a49b9ec8fa97a4936c3181d3b1dbfa29c4a",
            "claims": [],
            "limitations": [
                (
                    "Complete preserved body is a challenge page; it establishes no "
                    "fees, minima, rounding or delivery scope; no retry or redirect"
                )
            ],
        },
        {
            "source_id": "api_guidance_page",
            "title": "Deribit API Guidance support page",
            "url": "https://support.deribit.com/hc/en-us/articles/38507223482781-API-guidance",
            "evidence_level": "BLOCKED_HTTP_403_CHALLENGE_NOT_SEMANTIC_EVIDENCE",
            "path": str(SOURCE_CAPTURE_DIR / "raw/003_api_guidance.raw").replace("\\", "/"),
            "expected_sha256": "b6c7c22c0d3612be548868828287dd81e7842313e257a75d7f19d405a89df4f1",
            "claims": [],
            "limitations": [
                (
                    "Complete preserved body is a challenge page; parser mappings "
                    "remain local model behavior; no retry or redirect"
                )
            ],
        },
    ]
    local_truth = [
        (
            "fee_truth_pack",
            "configs/market_truth/deribit_btc_usdc.yaml",
            "REPORTED_LOCAL_TRUTH",
            [
                (
                    "Local truth pack represents a 3 bps standard option fee and "
                    "12.5% option-premium cap"
                ),
                (
                    "USDC linear delivery fee row is represented; daily scope is "
                    "BTC-focused, not ETH-qualified"
                ),
            ],
        ),
        (
            "fee_reference",
            "docs/market_truth/deribit/FEES.md",
            "REPORTED_LOCAL_TRUTH",
            [
                (
                    "Local source-derived summary distinguishes published schedule "
                    "from account-effective fees"
                ),
                "ETH daily applicability and account-effective fees remain unverified",
            ],
        ),
        (
            "settlement_reference",
            "docs/market_truth/deribit/SETTLEMENT_DELIVERY.md",
            "REPORTED_LOCAL_TRUTH_WITH_BTC_FOCUS",
            [
                (
                    "Local summary describes linear USDC intrinsic settlement and "
                    "no additional fee for the generated matching future"
                ),
                (
                    "Detailed adjudication is BTC-focused; exact ETH applicability "
                    "is not re-established"
                ),
            ],
        ),
        (
            "margin_reference",
            "docs/market_truth/deribit/ACCOUNT_MARGIN.md",
            "REPORTED_LOCAL_TRUTH",
            [
                (
                    "Standard Margin long premium is paid in full; Portfolio Margin "
                    "can liquidate long-only positions"
                ),
                "Owner account mode and effective account costs remain unknown",
            ],
        ),
    ]
    for source_id, path_text, level, claims in local_truth:
        path = root / path_text
        local_sources.append(
            {
                "source_id": source_id,
                "title": path.name,
                "url": None,
                "evidence_level": level,
                "path": path_text,
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "claims": claims,
                "limitations": [
                    (
                        "Existing admitted local summary only; no source acquisition "
                        "or fresh official capture in this mission"
                    )
                ],
            }
        )
    for source in local_sources[:4]:
        raw_path = root / source["path"]
        actual = hashlib.sha256(raw_path.read_bytes()).hexdigest()
        if actual != source["expected_sha256"]:
            raise ValueError(f"existing raw source digest changed: {source['source_id']}")
        source["sha256"] = actual

    return {
        "mission": CURRENT_MISSION,
        "source_acquisition_this_mission": {"http_gets": 0, "websocket_sessions": 0},
        "prior_capture": {
            "mission": qualification["mission_id"],
            "attempted_public_gets": qualification["public_get_attempts"],
            "redirects": qualification["redirects_followed"],
            "retries": qualification["retries"],
            "fallback_used": qualification["fallback_attempted"],
            "capture_summary_sha256": hashlib.sha256(
                (capture_dir / "capture_summary.json").read_bytes()
            ).hexdigest(),
            "qualification_sha256": hashlib.sha256(
                (capture_dir / "qualification.json").read_bytes()
            ).hexdigest(),
        },
        "sources": local_sources,
        "liabilities": [
            {
                "item": "Long-option premium",
                "state": (
                    "SYNTHETIC_GRID_AMOUNT_VERIFIED; fully-paid treatment "
                    "REPORTED for Standard Margin"
                ),
                "bounded_effect": (
                    "Paid entry debit sets the conditional worthless-expiry loss; "
                    "no market fill is asserted."
                ),
                "evidence_refs": ["exact_instrument_metadata", "margin_reference"],
                "remaining_unknown": "Owner margin mode and actual execution price are unknown.",
            },
            {
                "item": "Entry trading fee",
                "state": "REPORTED_STANDARD_SCENARIO; raw instrument commission is 0.0003",
                "bounded_effect": (
                    "Included in the frozen cash debit; model applies 3 bps with 12.5% premium cap."
                ),
                "evidence_refs": [
                    "exact_instrument_metadata",
                    "fee_truth_pack",
                    "published_fees_page",
                ],
                "remaining_unknown": (
                    "Current official formula, fee minimum, rounding and account-effective amount."
                ),
            },
            {
                "item": "Early-exit non-fill",
                "state": "CONDITIONAL_MATHEMATICAL_RESULT_VERIFIED",
                "bounded_effect": (
                    "No close means zero proceeds and zero exit fee; position and risk remain open."
                ),
                "evidence_refs": ["conditional_loss_analysis.json"],
                "remaining_unknown": (
                    "Time to eventual close, depth, impact and realizable proceeds."
                ),
            },
            {
                "item": "Early-exit execution and fee",
                "state": "SYNTHETIC_SENSITIVITY_ONLY",
                "bounded_effect": (
                    "Fees are deducted once from modeled proceeds; the bid "
                    "already represents the spread."
                ),
                "evidence_refs": ["fee_truth_pack", "fee_reference"],
                "remaining_unknown": (
                    "Actual spread, depth, impact, fill probability and owner-effective fee."
                ),
            },
            {
                "item": "Expiry delivery fee",
                "state": "REPORTED_FORMULA_SENSITIVITY; ETH_DAILY_SCOPE_UNKNOWN",
                "bounded_effect": (
                    "If the capped formula applies, sensitivity is deducted "
                    "from positive intrinsic proceeds, not added as a second debit."
                ),
                "evidence_refs": ["fee_truth_pack", "fee_reference", "settlement_reference"],
                "remaining_unknown": (
                    "ETH daily applicability, current schedule and exact venue ledger treatment."
                ),
            },
            {
                "item": "Generated matching future delivery fee",
                "state": "REPORTED_LOCAL_TRUTH; EXACT_ETH_SCOPE_UNKNOWN",
                "bounded_effect": "No second fee is assumed in the conditional grid.",
                "evidence_refs": ["settlement_reference", "linear_usdc_options_page"],
                "remaining_unknown": (
                    "Exact ETH applicability is not established by the blocked product page."
                ),
            },
            {
                "item": "Liquidation, collateral and other standalone account charges",
                "state": "UNKNOWN_FOR_OWNER_ACCOUNT",
                "bounded_effect": (
                    "Not treated as zero or included as an amount in the "
                    "synthetic position-only formula."
                ),
                "evidence_refs": ["fee_reference", "margin_reference"],
                "remaining_unknown": (
                    "Account mode, balance state, fee applicability, and "
                    "whether charges use proceeds or wider collateral."
                ),
            },
            {
                "item": "One-tick policy risk reserve",
                "state": "VERIFIED_LOCAL_MODEL_POLICY",
                "bounded_effect": (
                    "Added once to aggregate risk load; excluded from cash debit and realized P&L."
                ),
                "evidence_refs": [
                    "tools/ov1_eth_usdc_minimum_size_fee_risk_sensitivity_001.py",
                    "eth_usdc_options_paper.py",
                ],
                "remaining_unknown": (
                    "Accounting role is clear; the risk threshold remains "
                    "conditional on input costs."
                ),
            },
        ],
        "evidence_classification": {
            "exact_call_metadata": "VERIFIED_RAW_PUBLIC_RESPONSE",
            "published_fee_and_product_formula": (
                "REPORTED_LOCAL_TRUTH; official pages were blocked in the prior capture"
            ),
            "account_effective_fees": "UNKNOWN; no private account access",
            "eth_daily_delivery_and_standalone_liabilities": "UNKNOWN",
            "put_and_straddle_instrument_pair": "UNKNOWN; hypothetical unit assumptions only",
        },
    }


def write_outputs(root: Path = ROOT) -> dict[str, Any]:
    root = root.resolve()
    data = build_qualification_data(root)
    output_dir = root / OUTPUT_DIR
    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / "conditional_loss_analysis.json"
    output_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    source_matrix = build_source_matrix(root)
    (output_dir / "liability_matrix.json").write_text(
        json.dumps(source_matrix, indent=2) + "\n", encoding="utf-8"
    )
    return data


if __name__ == "__main__":
    result = write_outputs()
    print(
        f"{result['mission']}: {result['status']} ({result['entry_case_count']} frozen entry cases)"
    )
