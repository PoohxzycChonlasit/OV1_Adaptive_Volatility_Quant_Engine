"""One-shot, paper-only Binance Spot integration pilot."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
import uuid
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Callable, Mapping

from ov1.accounting.spot_paper_journal import SpotPaperJournal
from ov1.domain.enums import OrderSide
from ov1.execution.spot_paper import PaperSpotExecutionRejected, simulate_spot_market_order
from ov1.market.binance_spot_public import (
    BinanceSpotDataError,
    BinanceSpotPublicClient,
    SpotMarketSnapshot,
)
from ov1.strategies.ethusdt_spot_ema_baseline import (
    DEFAULT_SLIPPAGE_BPS,
    DEFAULT_TAKER_FEE_BPS,
    MAX_POSSIBLE_LOSS_CAP_QUOTE,
    STRATEGY_CONTRACT,
    STRATEGY_CONTRACT_SHA256,
    STRATEGY_ID,
    assess_long_buy_risk,
    evaluate_strategy,
    make_position_context,
)

DEFAULTS: dict[str, str] = {
    "OV1_PAPER_LIVE_ENABLED": "false",
    "OV1_MARKET_DATA_CAPTURE_ENABLED": "false",
    "OV1_PAPER_MARKET": "BINANCE_SPOT",
    "OV1_PAPER_SYMBOL": "ETHUSDT",
    "OV1_PAPER_INITIAL_CASH": "100",
    "OV1_PAPER_QUOTE_CURRENCY": "USDT",
    "OV1_PAPER_MAX_CYCLES": "1",
    "OV1_PAPER_TELEGRAM_ENABLED": "false",
    "OV1_LIVE_TRADING_ENABLED": "false",
    "OV1_OWNER_LIVE_AUTHORIZED": "false",
    "OV1_PAPER_TAKER_FEE_BPS": str(DEFAULT_TAKER_FEE_BPS),
    "OV1_PAPER_SLIPPAGE_BPS": str(DEFAULT_SLIPPAGE_BPS),
}
MAX_CONFIGURED_CYCLES = 10
INTER_CYCLE_DELAY_SECONDS = 10
MAX_CYCLE_SECONDS = 20
MAX_PUBLIC_REQUESTS_PER_CYCLE = 7
ZERO = Decimal("0")


class PaperLiveConfigurationError(ValueError):
    """Invalid paper-only configuration; no market request has been made."""


@dataclass(frozen=True, slots=True)
class PaperLiveConfig:
    paper_live_enabled: bool
    raw_capture_enabled: bool
    market: str
    symbol: str
    initial_cash: Decimal
    quote_currency: str
    max_cycles: int
    telegram_enabled: bool
    fee_bps: Decimal
    slippage_bps: Decimal

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "PaperLiveConfig":
        values = dict(DEFAULTS)
        if environ is None:
            environ = os.environ
        for key in DEFAULTS:
            if key in environ:
                values[key] = environ[key]

        def boolean(name: str) -> bool:
            raw = values[name]
            if raw == "true":
                return True
            if raw == "false":
                return False
            raise PaperLiveConfigurationError(f"{name} must be exactly true or false")

        def decimal(name: str, *, positive: bool = False, maximum: Decimal | None = None) -> Decimal:
            raw = values[name]
            try:
                value = Decimal(raw)
            except (InvalidOperation, ValueError) as exc:
                raise PaperLiveConfigurationError(f"{name} must be a Decimal") from exc
            if not value.is_finite() or value < 0 or (positive and value == 0):
                raise PaperLiveConfigurationError(f"{name} is outside its allowed range")
            if maximum is not None and value > maximum:
                raise PaperLiveConfigurationError(f"{name} exceeds its hard bound")
            return value

        paper_enabled = boolean("OV1_PAPER_LIVE_ENABLED")
        if paper_enabled:
            raise PaperLiveConfigurationError(
                "OV1_PAPER_LIVE_ENABLED must remain false; this pilot is invoked explicitly with --once"
            )
        if boolean("OV1_LIVE_TRADING_ENABLED") or boolean("OV1_OWNER_LIVE_AUTHORIZED"):
            raise PaperLiveConfigurationError("live trading and owner live authorization must remain false")
        if values["OV1_PAPER_MARKET"] != "BINANCE_SPOT":
            raise PaperLiveConfigurationError("OV1_PAPER_MARKET must be BINANCE_SPOT")
        if values["OV1_PAPER_SYMBOL"] != "ETHUSDT":
            raise PaperLiveConfigurationError("this pilot only permits ETHUSDT")
        if values["OV1_PAPER_QUOTE_CURRENCY"] != "USDT":
            raise PaperLiveConfigurationError("this pilot only permits USDT quote accounting")
        try:
            max_cycles = int(values["OV1_PAPER_MAX_CYCLES"])
        except ValueError as exc:
            raise PaperLiveConfigurationError("OV1_PAPER_MAX_CYCLES must be an integer") from exc
        if str(max_cycles) != values["OV1_PAPER_MAX_CYCLES"] or not 1 <= max_cycles <= MAX_CONFIGURED_CYCLES:
            raise PaperLiveConfigurationError("OV1_PAPER_MAX_CYCLES must be from 1 through 10")
        return cls(
            paper_live_enabled=paper_enabled,
            raw_capture_enabled=boolean("OV1_MARKET_DATA_CAPTURE_ENABLED"),
            market=values["OV1_PAPER_MARKET"],
            symbol=values["OV1_PAPER_SYMBOL"],
            initial_cash=decimal("OV1_PAPER_INITIAL_CASH", positive=True),
            quote_currency=values["OV1_PAPER_QUOTE_CURRENCY"],
            max_cycles=max_cycles,
            telegram_enabled=boolean("OV1_PAPER_TELEGRAM_ENABLED"),
            fee_bps=decimal("OV1_PAPER_TAKER_FEE_BPS", maximum=Decimal("1000")),
            slippage_bps=decimal("OV1_PAPER_SLIPPAGE_BPS", maximum=Decimal("5000")),
        )


def _canonical_json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def _utc_now() -> str:
    from datetime import UTC, datetime

    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _safe_data_root(path: Path) -> Path:
    if not path.is_absolute():
        raise PaperLiveConfigurationError("--data-dir must be an absolute path outside the repository")
    if path.exists() and (path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())):
        raise PaperLiveConfigurationError("--data-dir must not be a symlink or junction")
    root = path.resolve()
    repo_root = Path(__file__).resolve().parents[3]
    try:
        root.relative_to(repo_root)
    except ValueError:
        pass
    else:
        raise PaperLiveConfigurationError("--data-dir must be outside the Git repository")
    if root.exists() and not root.is_dir():
        raise PaperLiveConfigurationError("--data-dir is not a directory")
    root.mkdir(parents=True, exist_ok=True)
    return root


def _write_exclusive(path: Path, content: bytes) -> None:
    with path.open("xb") as stream:
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())


def _account_dict(journal: SpotPaperJournal) -> dict[str, object]:
    snapshot = journal.snapshot
    return {
        "session_id": snapshot.session_id,
        "symbol": snapshot.symbol,
        "quote_currency": snapshot.quote_currency,
        "starting_paper_cash": str(snapshot.initial_cash),
        "available_cash": str(snapshot.available_cash),
        "asset_quantity": str(snapshot.base_quantity),
        "cost_basis_quote": str(snapshot.cost_basis_quote),
        "fees_paid_quote": str(snapshot.fees_paid_quote),
        "realized_pnl_quote": str(snapshot.realized_pnl_quote),
        "unrealized_pnl_quote": str(snapshot.unrealized_pnl_quote) if snapshot.unrealized_pnl_quote is not None else None,
        "equity_quote": str(snapshot.equity_quote) if snapshot.equity_quote is not None else None,
        "peak_equity_quote": str(snapshot.peak_equity_quote),
        "drawdown_fraction": str(snapshot.drawdown_fraction) if snapshot.drawdown_fraction is not None else None,
        "mark_price_quote_per_base": str(snapshot.mark_price_quote_per_base) if snapshot.mark_price_quote_per_base is not None else None,
        "emergency_stop_latched": snapshot.emergency_stop_latched,
        "cycle_count": snapshot.cycle_count,
        "paper_fill_count": snapshot.fill_count,
        "order_rejection_count": snapshot.rejection_count,
        "last_decision": snapshot.last_decision,
        "last_decision_reason": snapshot.last_decision_reason,
        "last_observation_id": snapshot.last_observation_id,
        "strategy_position": snapshot.strategy_position,
    }


def _cycle_identifier(snapshot: SpotMarketSnapshot | None, receipts: tuple[object, ...], cycle_number: int) -> str:
    if snapshot is not None:
        material: object = {
            "strategy_id": STRATEGY_ID,
            "symbol": snapshot.symbol,
            "candle_open_time_ms": snapshot.candles_5m[-1].open_time_ms,
        }
    else:
        material = {
            "cycle_number": cycle_number,
            "responses": [getattr(item, "response_sha256", None) for item in receipts],
        }
    return hashlib.sha256(_canonical_json(material).encode("utf-8")).hexdigest()


def _notify_optional(
    *,
    enabled: bool,
    message: str,
    sender: Callable[[str], None] | None,
) -> str:
    if not enabled:
        return "DISABLED"
    if sender is None:
        return "NOT_CONFIGURED"
    try:
        sender(message)
    except Exception as exc:  # notification failure cannot change a paper decision or ledger
        return f"ERROR_IGNORED:{type(exc).__name__}"
    return "SENT"


def run_paper_session(
    *,
    config: PaperLiveConfig,
    data_dir: Path,
    cycles: int = 1,
    client_factory: Callable[[], BinanceSpotPublicClient] | None = None,
    telegram_sender: Callable[[str], None] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, object]:
    """Run explicitly invoked, bounded paper evaluations; no background worker is registered."""
    if type(cycles) is not int or not 1 <= cycles <= config.max_cycles:
        raise PaperLiveConfigurationError("requested cycle count exceeds OV1_PAPER_MAX_CYCLES")
    if cycles > MAX_CONFIGURED_CYCLES:
        raise PaperLiveConfigurationError("repeated operation exceeds its hard ten-cycle bound")
    root = _safe_data_root(data_dir)
    run_id = f"spot-ema921-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}-{uuid.uuid4().hex[:12]}"
    run_dir = root / run_id
    run_dir.mkdir(mode=0o700)
    journal_path = root / "spot_paper_journal.jsonl"
    if journal_path.exists():
        journal = SpotPaperJournal.open_existing(path=journal_path, expected_symbol=config.symbol)
        if journal.snapshot.initial_cash != config.initial_cash:
            raise PaperLiveConfigurationError("existing paper journal NAV differs from configured NAV")
    else:
        journal = SpotPaperJournal(
            path=journal_path,
            session_id=f"spot-paper-{config.symbol.lower()}-{STRATEGY_ID.lower()}",
            symbol=config.symbol,
            quote_currency=config.quote_currency,
            starting_cash=config.initial_cash,
        )
    stop_marker = root / "EMERGENCY_STOP"
    cycle_results: list[dict[str, object]] = []
    total_requests = 0
    total_response_bytes = 0
    telegram_status = "DISABLED"
    started_at = _utc_now()
    session_error: str | None = None

    for cycle_number in range(1, cycles + 1):
        if stop_marker.exists():
            journal.emergency_stop(reason="PERSISTED_OPERATOR_STOP_MARKER")
            cycle_results.append({
                "cycle_number": cycle_number,
                "decision": "NO_TRADE",
                "reason": "EMERGENCY_STOP_LATCHED",
                "request_count": 0,
            })
            break
        if journal.snapshot.emergency_stop_latched:
            cycle_results.append({
                "cycle_number": cycle_number,
                "decision": "NO_TRADE",
                "reason": "EMERGENCY_STOP_LATCHED",
                "request_count": 0,
            })
            break
        if (journal.snapshot.base_quantity > ZERO) != (journal.snapshot.strategy_position is not None):
            session_error = "OPEN_POSITION_AND_RECOVERED_STRATEGY_METADATA_DISAGREE"
            cycle_results.append({
                "cycle_number": cycle_number,
                "decision": "BLOCKED",
                "reason": session_error,
                "request_count": 0,
            })
            break
        if cycle_number > 1:
            sleep(INTER_CYCLE_DELAY_SECONDS)

        client = client_factory() if client_factory is not None else BinanceSpotPublicClient()
        snapshot: SpotMarketSnapshot | None = None
        receipts: tuple[object, ...] = ()
        request_count = 0
        response_bytes = 0
        try:
            with client:
                snapshot = client.fetch_snapshot(symbol=config.symbol, capture_raw=config.raw_capture_enabled)
                receipts = tuple(snapshot.request_receipts)
                request_count = client.request_count
                response_bytes = snapshot.response_body_bytes
                if request_count > MAX_PUBLIC_REQUESTS_PER_CYCLE or response_bytes > 2 * 1024 * 1024:
                    raise BinanceSpotDataError("public cycle resource ceiling exceeded", receipts=receipts)
                if config.raw_capture_enabled:
                    raw_dir = run_dir / "raw"
                    raw_dir.mkdir(exist_ok=True)
                    for name, body in snapshot.raw_responses:
                        _write_exclusive(raw_dir / name, body)

                signal = evaluate_strategy(snapshot.candles_5m, open_position=journal.snapshot.strategy_position)
                risk = (
                    assess_long_buy_risk(
                        snapshot,
                        available_cash_quote=journal.snapshot.available_cash,
                        fee_bps=config.fee_bps,
                        slippage_bps=config.slippage_bps,
                    )
                    if journal.snapshot.base_quantity == ZERO
                    else None
                )
                observation_payload = snapshot.to_dict()
                cycle_id = _cycle_identifier(snapshot, receipts, cycle_number)
                observation_id = hashlib.sha256(_canonical_json(observation_payload).encode("utf-8")).hexdigest()
                observation_payload["observation_id"] = observation_id
                decision = signal.action
                reason = signal.reason
                fill = None
                strategy_position = None
                intent_id: str | None = None

                if journal.has_cycle(cycle_id):
                    decision = "NO_TRADE"
                    reason = "DUPLICATE_CANDLE_INTENT_SUPPRESSED"
                else:
                    if signal.action == "ENTER_LONG":
                        intent_id = f"{cycle_id}:BUY"
                        if risk is None or not risk.permitted or risk.fill is None:
                            decision = "RISK_REJECTED"
                            reason = risk.reason if risk is not None else "RISK_ASSESSMENT_MISSING"
                        else:
                            fill = risk.fill
                            strategy_position = make_position_context(signal, risk)
                    elif signal.action == "EXIT_LONG":
                        intent_id = f"{cycle_id}:SELL"
                        try:
                            fill = simulate_spot_market_order(
                                snapshot,
                                side=OrderSide.SELL,
                                quantity_base=journal.snapshot.base_quantity,
                                fee_bps=config.fee_bps,
                                slippage_bps=config.slippage_bps,
                                available_base_quantity=journal.snapshot.base_quantity,
                            )
                        except PaperSpotExecutionRejected as exc:
                            decision = "EXECUTION_REJECTED"
                            reason = str(exc)

                    if intent_id is not None and decision in {"RISK_REJECTED", "EXECUTION_REJECTED"}:
                        journal.record_rejection(intent_id=intent_id, reason=reason)
                    elif intent_id is not None and fill is not None:
                        # Persist the idempotent fill intent first. If the process stops
                        # before the cycle receipt, the hash-chained position is recovered
                        # and the deterministic intent cannot fill twice.
                        journal.record_fill(
                            intent_id=intent_id,
                            fill=fill,
                            strategy_position=strategy_position,
                        )
                    journal.record_cycle(
                        cycle_id=cycle_id,
                        decision=decision,
                        reason=reason,
                        observation=observation_payload,
                        mark_price_quote_per_base=snapshot.latest_trade_price,
                    )

                cycle_results.append({
                    "cycle_number": cycle_number,
                    "cycle_id": cycle_id,
                    "decision": decision,
                    "reason": reason,
                    "strategy_signal": signal.to_dict(),
                    "risk_assessment": risk.to_dict() if risk is not None else None,
                    "paper_fill": fill.to_dict() if fill is not None else None,
                    "observation_id": observation_id,
                    "market_observation": observation_payload,
                    "request_count": request_count,
                    "response_body_bytes": response_bytes,
                    "request_receipts": [item.to_dict() for item in snapshot.request_receipts],
                    "raw_capture": "ENABLED" if config.raw_capture_enabled else "DISABLED",
                })
        except BinanceSpotDataError as exc:
            receipts = exc.receipts
            request_count = client.request_count
            response_bytes = sum(item.response_body_bytes for item in receipts)
            cycle_error = str(exc)
            cycle_id = _cycle_identifier(None, receipts, cycle_number)
            error_observation = {
                "observation_id": hashlib.sha256(_canonical_json([item.to_dict() for item in receipts]).encode()).hexdigest(),
                "source": "BINANCE_PUBLIC_SPOT_REST",
                "request_receipts": [item.to_dict() for item in receipts],
                "validation_error": cycle_error,
            }
            journal.record_cycle(
                cycle_id=cycle_id,
                decision="NO_TRADE",
                reason="MARKET_DATA_INVALID_OR_UNAVAILABLE",
                observation=error_observation,
                mark_price_quote_per_base=None,
            )
            cycle_results.append({
                "cycle_number": cycle_number,
                "decision": "NO_TRADE",
                "reason": "MARKET_DATA_INVALID_OR_UNAVAILABLE",
                "error": cycle_error,
                "request_count": request_count,
                "response_body_bytes": response_bytes,
                "request_receipts": [item.to_dict() for item in receipts],
            })
            session_error = cycle_error
        except (PaperLiveConfigurationError, PaperSpotExecutionRejected, ValueError) as exc:
            session_error = f"LOCAL_FAIL_CLOSED:{type(exc).__name__}:{str(exc)[:160]}"
            cycle_results.append({
                "cycle_number": cycle_number,
                "decision": "BLOCKED",
                "reason": session_error,
                "request_count": client.request_count,
                "response_body_bytes": sum(item.response_body_bytes for item in client.receipts),
                "request_receipts": [item.to_dict() for item in client.receipts],
            })
        finally:
            total_requests += request_count or client.request_count
            total_response_bytes += response_bytes or sum(item.response_body_bytes for item in client.receipts)

        telegram_status = _notify_optional(
            enabled=config.telegram_enabled,
            message=f"OV1 paper spot cycle {cycle_number}: {cycle_results[-1]['decision']} / {cycle_results[-1]['reason']}",
            sender=telegram_sender,
        )
        if session_error is not None:
            break

    account = _account_dict(journal)
    receipts_for_report = [receipt for item in cycle_results for receipt in item.get("request_receipts", [])]
    risk_result = cycle_results[-1].get("risk_assessment") if cycle_results else None
    risk_verdict = (
        risk_result.get("reason", "UNKNOWN") if isinstance(risk_result, dict)
        else ("POSITION_ALREADY_OPEN" if journal.snapshot.base_quantity > ZERO else "NOT_EVALUATED")
    )
    report: dict[str, object] = {
        "mission": "OV1_PAPER_SPOT_STRATEGY_AND_LIFECYCLE_002",
        "product_classification": "PAPER_SPOT_STRATEGY_EVALUATION; NOT_PROFITABILITY_OR_ALPHA_EVIDENCE",
        "run_id": run_id,
        "started_at_utc": started_at,
        "completed_at_utc": _utc_now(),
        "delivery_status": (
            "REAL_PUBLIC_STRATEGY_EVALUATION_COMPLETED"
            if cycle_results and cycle_results[0].get("market_observation") is not None
            else "BLOCKED"
        ),
        "market": config.market,
        "symbol": config.symbol,
        "public_data_source": "https://data-api.binance.vision",
        "public_data_only": True,
        "credential_use": "NONE",
        "private_api_attempts": 0,
        "exchange_order_attempts": 0,
        "live_trading_enabled": False,
        "owner_live_authorized": False,
        "paper_live_enabled_env": config.paper_live_enabled,
        "raw_market_data_capture_enabled": config.raw_capture_enabled,
        "strategy_contract": {
            "status": "FROZEN_BEFORE_PUBLIC_EVALUATION",
            "strategy_id": STRATEGY_ID,
            "contract_sha256": STRATEGY_CONTRACT_SHA256,
            "contract": STRATEGY_CONTRACT,
        },
        "decision": {
            "action": cycle_results[-1]["decision"] if cycle_results else "NO_TRADE",
            "reason": cycle_results[-1]["reason"] if cycle_results else "NO_CYCLE_COMPLETED",
            "no_alpha_or_profitability_claim": True,
        },
        "risk_policy_verdict": risk_verdict,
        "risk_contract_result": risk_result,
        "fee_assumptions": {
            "taker_fee_bps": str(config.fee_bps),
            "slippage_bps": str(config.slippage_bps),
            "fee_currency_assumption": config.quote_currency,
            "provenance": "10_BPS_PUBLIC_REGULAR_USER_SCHEDULE_ASSUMPTION; ACCOUNT_TIER_AND_DISCOUNTS_UNVERIFIED; 5_BPS_FIXED_SLIPPAGE_MODEL_ASSUMPTION",
        },
        "risk_cap_semantics": {
            "maximum_possible_loss_cap_quote": str(MAX_POSSIBLE_LOSS_CAP_QUOTE),
            "maximum_possible_loss": "ALL_IN_BUY_CASH_DEBIT_IF_ETH_VALUE_FALLS_TO_ZERO",
            "planned_stop_loss": "SEPARATE_CLOSE_TRIGGER_ESTIMATE_INCLUDES_MODELED_EXIT_COST; GAPS_CAN_EXCEED_IT",
            "position_notional": "RAW_VISIBLE_ASK_NOTIONAL",
            "fee_and_slippage_reserves": "ENTRY_COSTS_INCLUDED_IN_BUY_DEBIT; ESTIMATED_EXIT_COSTS_REPORTED_SEPARATELY",
        },
        "cycle_count_requested": cycles,
        "cycle_count_completed": len(cycle_results),
        "cycles": cycle_results,
        "paper_account": account,
        "net_paper_pnl_quote": (
            str(journal.snapshot.equity_quote - journal.snapshot.initial_cash)
            if journal.snapshot.equity_quote is not None else None
        ),
        "resource_metrics": {
            "public_get_requests": total_requests,
            "response_body_bytes": total_response_bytes,
            "request_receipts": receipts_for_report,
            "request_retries": 0,
            "redirects_followed": 0,
            "max_public_get_requests_per_cycle": MAX_PUBLIC_REQUESTS_PER_CYCLE,
            "max_response_bytes_per_request": 512 * 1024,
            "max_response_bytes_per_session": 2 * 1024 * 1024,
            "timeout_seconds": {"connect": 3, "request": 4, "cycle": MAX_CYCLE_SECONDS},
        },
        "connection_status": "ERROR" if session_error else "COMPLETED",
        "connection_error": session_error,
        "telegram_status": telegram_status,
        "telegram_integration_present": False,
        "autonomy_gate": {
            "OV1_PAPER_LIVE_ENABLED": str(config.paper_live_enabled).lower(),
            "autonomous_workers_enabled": False,
            "explicit_one_shot_invocation": True,
            "live_trading_enabled": False,
            "owner_live_authorized": False,
        },
        "public_book_limitations": [
            "REST depth has lastUpdateId but no venue event timestamp or streaming continuity proof.",
            "Local arrival timestamps and fresh recent trade are freshness proxies only.",
            "Account-specific fee tier and fee discount are unknown without private account data.",
            "5 bps slippage is a fixed paper assumption and is not calibrated to actual fills.",
        ],
        "evidence_dir": str(run_dir),
        "journal_path": str(journal_path),
        "journal_sha256": hashlib.sha256(journal_path.read_bytes()).hexdigest(),
    }
    report_bytes = (json.dumps(report, indent=2, sort_keys=True, ensure_ascii=True) + "\n").encode("utf-8")
    _write_exclusive(run_dir / "paper_live_report.json", report_bytes)
    report_hash = hashlib.sha256(report_bytes).hexdigest()
    _write_exclusive(run_dir / "paper_live_report.sha256", (report_hash + "  paper_live_report.json\n").encode("ascii"))
    report["report_sha256"] = report_hash
    return report


def create_emergency_stop(data_dir: Path) -> Path:
    root = _safe_data_root(data_dir)
    marker = root / "EMERGENCY_STOP"
    if marker.exists():
        return marker
    _write_exclusive(marker, f"latched_at_utc={_utc_now()}\nreason=OPERATOR_REQUESTED\n".encode("ascii"))
    return marker


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="paper-live", description="bounded paper-only public spot cycle")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--once", action="store_true", help="run exactly one public-data paper cycle")
    group.add_argument("--cycles", type=int, help="run a bounded number of cycles; maximum configured by OV1_PAPER_MAX_CYCLES")
    parser.add_argument("--data-dir", required=True, help="absolute evidence directory outside the repository")
    parser.add_argument("--emergency-stop", action="store_true", help="persist a stop latch and make no market requests")
    args = parser.parse_args(argv)
    try:
        config = PaperLiveConfig.from_env()
        data_dir = Path(args.data_dir)
        if args.emergency_stop:
            marker = create_emergency_stop(data_dir)
            print(json.dumps({"emergency_stop": "LATCHED", "marker": str(marker)}, sort_keys=True))
            return 0
        cycles = 1 if args.once else args.cycles
        if cycles is None or type(cycles) is not int or cycles < 1:
            raise PaperLiveConfigurationError("cycle count must be positive")
        if args.once and cycles != 1:
            raise PaperLiveConfigurationError("--once requests exactly one cycle")
        report = run_paper_session(config=config, data_dir=data_dir, cycles=cycles)
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0 if report["delivery_status"] == "REAL_PUBLIC_STRATEGY_EVALUATION_COMPLETED" else 2
    except (PaperLiveConfigurationError, OSError, ValueError) as exc:
        print(json.dumps({"delivery_status": "BLOCKED", "error": str(exc)}, sort_keys=True), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

