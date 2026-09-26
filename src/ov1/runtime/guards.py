from __future__ import annotations

from dataclasses import dataclass

from ov1.config.settings import Settings


class LiveTradingBlocked(RuntimeError):
    pass


@dataclass(frozen=True)
class LiveGate:
    permitted: bool
    reasons: tuple[str, ...]


def evaluate_live_gate(settings: Settings) -> LiveGate:
    reasons: list[str] = []
    if not settings.live_trading_enabled:
        reasons.append("OV1_LIVE_TRADING_ENABLED is false")
    if not settings.owner_live_authorized:
        reasons.append("OV1_OWNER_LIVE_AUTHORIZED is false")
    if not settings.live_promotion_receipt:
        reasons.append("no live promotion receipt configured")
    # Starter intentionally has no private execution adapter.
    reasons.append("private live execution adapter is not implemented in this template")
    return LiveGate(permitted=False, reasons=tuple(reasons))


def require_live_allowed(settings: Settings) -> None:
    gate = evaluate_live_gate(settings)
    if not gate.permitted:
        raise LiveTradingBlocked("; ".join(gate.reasons))
