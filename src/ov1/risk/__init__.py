"""Public risk API, loaded lazily to keep unrelated engines isolated.

The historical eager imports pulled market/research modules into every risk
submodule import.  That made the USDT offline paper path depend on unrelated
research packages at import time.  Preserve the package-level API while
loading each public symbol only when requested.
"""

from __future__ import annotations

from importlib import import_module
from typing import Any

_EXPORT_MODULES = {
    "RiskAssessment": "authority",
    "evaluate_new_risk": "authority",
    "BankrollSnapshot": "bankroll",
    "Currency": "bankroll",
    "GranularityEvidenceState": "bankroll",
    "InstrumentQuantityGranularity": "bankroll",
    "OpenRiskState": "bankroll",
    "QuantityResult": "bankroll",
    "RealisticLoss": "bankroll",
    "RiskCapitalInputs": "bankroll",
    "RiskCapitalResult": "bankroll",
    "TreasurySnapshot": "bankroll",
    "canonical_capital_tier": "bankroll",
    "defined_risk_spread_loss": "bankroll",
    "delta_hedged_gamma_loss": "bankroll",
    "derive_risk_capital": "bankroll",
    "derive_synthetic_risk_capital": "bankroll",
    "floor_quantity": "bankroll",
    "long_premium_realistic_loss": "bankroll",
    "quantity_granularity_from_replay": "bankroll",
    "realistic_loss_from_000f": "bankroll",
    "synthetic_quantity_granularity": "bankroll",
    "DrawdownGovernorResult": "money_management",
    "FinalFractionResult": "money_management",
    "FractionInput": "money_management",
    "KellyReference": "money_management",
    "RobustKellyReference": "money_management",
    "TailRiskResult": "money_management",
    "compose_final_fraction": "money_management",
    "drawdown_governor": "money_management",
    "drawdown_series": "money_management",
    "empirical_var_cvar": "money_management",
    "fractional_kelly_reference": "money_management",
    "kelly_reference": "money_management",
    "robust_kelly_reference": "money_management",
    "BankrollResearchDecision": "research_decision",
    "make_bankroll_research_decision": "research_decision",
    "validate_bankroll_research_decision": "research_decision",
    "EquityPathScenario": "ruin",
    "IIDScenarioPolicy": "ruin",
    "RiskPeriod": "ruin",
    "RuinSimulationResult": "ruin",
    "RuinSimulationSpecification": "ruin",
    "RuinThreshold": "ruin",
    "RuinThresholdBasis": "ruin",
    "SimulationSource": "ruin",
    "sample_iid_reference_scenarios": "ruin",
    "simulate_risk_of_ruin": "ruin",
    "validate_ruin_simulation_result": "ruin",
}

__all__ = [
    "BankrollResearchDecision",
    "BankrollSnapshot",
    "DrawdownGovernorResult",
    "EquityPathScenario",
    "FinalFractionResult",
    "FractionInput",
    "GranularityEvidenceState",
    "InstrumentQuantityGranularity",
    "IIDScenarioPolicy",
    "KellyReference",
    "QuantityResult",
    "OpenRiskState",
    "RealisticLoss",
    "RiskAssessment",
    "RiskCapitalInputs",
    "RiskCapitalResult",
    "RiskPeriod",
    "RuinSimulationResult",
    "RuinSimulationSpecification",
    "RuinThreshold",
    "RuinThresholdBasis",
    "RobustKellyReference",
    "SimulationSource",
    "TailRiskResult",
    "TreasurySnapshot",
    "Currency",
    "canonical_capital_tier",
    "compose_final_fraction",
    "defined_risk_spread_loss",
    "delta_hedged_gamma_loss",
    "derive_risk_capital",
    "derive_synthetic_risk_capital",
    "drawdown_governor",
    "drawdown_series",
    "empirical_var_cvar",
    "evaluate_new_risk",
    "floor_quantity",
    "fractional_kelly_reference",
    "kelly_reference",
    "long_premium_realistic_loss",
    "make_bankroll_research_decision",
    "quantity_granularity_from_replay",
    "realistic_loss_from_000f",
    "robust_kelly_reference",
    "sample_iid_reference_scenarios",
    "simulate_risk_of_ruin",
    "synthetic_quantity_granularity",
    "validate_bankroll_research_decision",
    "validate_ruin_simulation_result",
]


def __getattr__(name: str) -> Any:
    module_name = _EXPORT_MODULES.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(f".{module_name}", __name__), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
