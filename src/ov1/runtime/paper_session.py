"""Run the one fixed, offline synthetic long-call paper demonstration."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Literal

from ov1.accounting.paper_ledger import (
    PaperJournal,
    PaperJournalEvent,
    PaperJournalIntegrityError,
)
from ov1.config.settings import Settings
from ov1.domain.enums import OrderMode, OrderSide
from ov1.domain.models import OrderIntent
from ov1.execution.paper import (
    SYNTHETIC_FIXTURE_LABEL,
    SYNTHETIC_LONG_CALL_INSTRUMENT,
    SYNTHETIC_STRATEGY_ID,
    PaperCommand,
    PaperFill,
    PaperIntent,
    SyntheticBtcUsdcOptionContract,
)
from ov1.execution.options_paper_adapter import (
    BtcUsdcOptionBookFixture,
    BtcUsdcOptionPaperResult,
    apply_btc_usdc_option_fixture_decision as _apply_btc_usdc_option_fixture_decision,
)
from ov1.quant.valuation.payoff import OptionLeg, TerminalPortfolio, terminal_payoff
from ov1.risk.paper_entry_gate import (
    PaperEntryRiskInputs,
    evaluate_paper_action_gate,
)

from .store import RuntimeStore
from .supervisor import (
    SYNTHETIC_FIXTURE_RUNTIME,
    RuntimeOperationError,
    RuntimeSupervisor,
)

_FIXTURE_ID = "synthetic-long-call-fixture-v1"
_SOURCE_IDENTITY = hashlib.sha256(b"OV1_SYNTHETIC_PAPER_FIXTURE_V1").hexdigest()
_STARTING_CASH = Decimal("1000.00")
_QUANTITY = Decimal("1")
_STRIKE = Decimal("100.00")
_ENTRY_PREMIUM = Decimal("5.00")
_TERMINAL_UNDERLYING = Decimal("115.00")
_FEE_PER_SIDE = Decimal("0.10")
_EXPIRY_UTC = datetime(2030, 1, 1, tzinfo=UTC)
_PAPER_LOOP_FIXTURE_ID = "ov1-synthetic-options-loop-v1"
_PAPER_LOOP_SOURCE_IDENTITY = hashlib.sha256(
    b"OV1_SYNTHETIC_OPTIONS_QUOTE_LOOP_FIXTURE_V1"
).hexdigest()
_PAPER_LOOP_STARTING_CASH = Decimal("1000.00")
_PAPER_LOOP_QUANTITY = Decimal("1")
_PAPER_LOOP_FEE_PER_SIDE = Decimal("0.10")
_PAPER_LOOP_ENTRY_ASK_LIMIT = Decimal("5.00")
_PAPER_LOOP_EXIT_BID_TARGET = Decimal("6.00")
_PAPER_LOOP_EXIT_BID_RISK_LIMIT = Decimal("3.75")
_PAPER_LOOP_MAX_QUOTES = 32


class SyntheticPaperScenario(StrEnum):
    FAVORABLE = "FAVORABLE"
    ADVERSE = "ADVERSE"
    NO_OPPORTUNITY = "NO_OPPORTUNITY"


class PaperLoopAction(StrEnum):
    BUY = "BUY"
    HOLD = "HOLD"
    CLOSE = "CLOSE"
    NO_TRADE = "NO_TRADE"


class PaperLoopReason(StrEnum):
    ENTRY_ASK_WITHIN_FIXTURE_LIMIT = "ENTRY_ASK_WITHIN_FIXTURE_LIMIT"
    ENTRY_ASK_ABOVE_FIXTURE_LIMIT = "ENTRY_ASK_ABOVE_FIXTURE_LIMIT"
    BID_WITHIN_FIXTURE_EXIT_BANDS = "BID_WITHIN_FIXTURE_EXIT_BANDS"
    EXIT_BID_AT_FIXTURE_TARGET = "EXIT_BID_AT_FIXTURE_TARGET"
    EXIT_BID_AT_FIXTURE_RISK_LIMIT = "EXIT_BID_AT_FIXTURE_RISK_LIMIT"
    EMERGENCY_STOP_LATCHED = "EMERGENCY_STOP_LATCHED"
    INSUFFICIENT_PAPER_CASH_FOR_ENTRY = "INSUFFICIENT_PAPER_CASH_FOR_ENTRY"


def apply_btc_usdc_options_fixture_decision(
    journal: PaperJournal,
    fixture: BtcUsdcOptionBookFixture,
    *,
    action: Literal["BUY", "CLOSE", "NO_TRADE"],
    quantity_btc: Decimal,
    book_index: int,
    decision_at_utc: datetime,
    reason_code: str = "SYNTHETIC_FIXTURE_DECISION",
    risk_inputs: PaperEntryRiskInputs | None = None,
) -> BtcUsdcOptionPaperResult:
    """Apply one fixture option action after validating durable state and risk authority.

    The underlying adapter remains a mechanical fixture fill simulator. Runtime
    BUY requests pass this additional gate; absent or incomplete quantitative
    policy becomes a durable NO_TRADE. A complete, journal-bound CLOSE remains
    available without new-entry sizing inputs.
    """

    instrument_id = getattr(fixture.instrument_record.payload, "instrument_id", None)
    projection = PaperJournal.read_only_projection(journal.path)
    if not projection.actionable:
        raise PaperJournalIntegrityError(
            "paper action is blocked because the authoritative journal tail is pending"
        )
    gate = evaluate_paper_action_gate(
        projection,
        action,
        risk_inputs=risk_inputs,
        requested_instrument_id=instrument_id if type(instrument_id) is str else None,
    )
    if action == "NO_TRADE":
        effective_action = "NO_TRADE"
        effective_quantity = fixture.rules.minimum_quantity_btc
        effective_reason = reason_code
    elif gate.action == "NO_TRADE":
        effective_action = "NO_TRADE"
        effective_quantity = fixture.rules.minimum_quantity_btc
        effective_reason = gate.reason_code
    else:
        effective_action = gate.action
        effective_quantity = gate.quantity_btc
        effective_reason = reason_code if gate.action == action else gate.reason_code

    return _apply_btc_usdc_option_fixture_decision(
        journal,
        fixture,
        action=effective_action,
        quantity_btc=effective_quantity,
        book_index=book_index,
        decision_at_utc=decision_at_utc,
        reason_code=effective_reason,
        risk_decision_identity=gate.risk_decision_identity,
        risk_decision=gate.to_dict(),
    )


@dataclass(frozen=True, slots=True)
class SyntheticOptionQuote:
    """One explicitly synthetic, time-ordered option bid/ask observation."""

    quote_id: str
    timestamp: datetime
    bid: Decimal
    ask: Decimal

    def __post_init__(self) -> None:
        if (
            type(self.quote_id) is not str
            or re.fullmatch(r"[A-Za-z0-9_-]{1,80}", self.quote_id) is None
        ):
            raise ValueError("synthetic quote_id must be 1-80 simple identifier characters")
        if not isinstance(self.timestamp, datetime):
            raise ValueError("synthetic quote timestamp must be a datetime")
        offset = self.timestamp.utcoffset()
        if self.timestamp.tzinfo is None or offset is None or offset.total_seconds() != 0:
            raise ValueError("synthetic quote timestamp must be timezone-aware UTC")
        for name, value in (("bid", self.bid), ("ask", self.ask)):
            if type(value) is not Decimal or not value.is_finite() or value <= 0:
                raise ValueError(f"synthetic quote {name} must be a finite positive Decimal")
            number = value.as_tuple()
            if (
                len(number.digits) > 64
                or type(number.exponent) is not int
                or not -18 <= number.exponent <= 18
            ):
                raise ValueError(f"synthetic quote {name} exceeds the bounded Decimal domain")
        if self.bid > self.ask:
            raise ValueError("synthetic option quote cannot have bid above ask")


def synthetic_options_quote_fixture(
    scenario: SyntheticPaperScenario | str,
) -> tuple[SyntheticOptionQuote, ...]:
    """Return one fixed synthetic bid/ask sequence; no market source is consulted."""
    try:
        selected = SyntheticPaperScenario(scenario)
    except ValueError as exc:
        raise ValueError("unknown synthetic paper-loop scenario") from exc

    start = datetime(2030, 1, 1, 9, 0, tzinfo=UTC)
    if selected is SyntheticPaperScenario.FAVORABLE:
        prices = (("entry", "4.80", "5.00"), ("hold", "5.20", "5.40"), ("target", "6.00", "6.20"))
    elif selected is SyntheticPaperScenario.ADVERSE:
        prices = (("entry", "4.80", "5.00"), ("hold", "4.50", "4.70"), ("risk", "3.75", "3.95"))
    else:
        prices = (("no-entry-a", "5.01", "5.21"), ("no-entry-b", "5.10", "5.30"))
    return tuple(
        SyntheticOptionQuote(
            quote_id=quote_id,
            timestamp=start + timedelta(minutes=index * 5),
            bid=Decimal(bid),
            ask=Decimal(ask),
        )
        for index, (quote_id, bid, ask) in enumerate(prices)
    )


def _fixture_only_reader() -> Decimal:
    raise AssertionError("synthetic fixture runtime must never read market data")


def _validate_new_database_path(database_path: Path) -> Path:
    path = Path(database_path).expanduser()
    if not path.is_absolute():
        raise ValueError("paper database path must be absolute")
    if not path.parent.is_dir():
        raise ValueError("paper database parent must already exist")
    resolved = path.resolve()
    repository_root = Path(__file__).resolve().parents[3]
    if resolved == repository_root or repository_root in resolved.parents:
        raise ValueError("paper database must be outside the repository")
    if path.exists() or path.is_symlink() or resolved.exists():
        raise FileExistsError("paper fixture database already exists; refusing to overwrite it")
    return resolved


def _settings() -> Settings:
    """Construct a credential-free configuration without reading process or dotenv state."""
    return Settings(
        env="research",
        deribit_env="test",
        live_trading_enabled=False,
        owner_live_authorized=False,
        live_promotion_receipt="",
        deribit_client_id="",
        deribit_client_secret="",
        test_http_url="fixture://disabled.invalid/api/v2",
        prod_http_url="fixture://disabled.invalid/api/v2",
    )


def _supervisor(database_path: Path, settings: Settings) -> RuntimeSupervisor:
    return RuntimeSupervisor(
        RuntimeStore(database_path),
        settings=settings,
        index_reader=_fixture_only_reader,
        market_data_source=SYNTHETIC_FIXTURE_RUNTIME,
        market_data_source_identity=_SOURCE_IDENTITY,
    )


def _make_command(
    *,
    command_id: str,
    side: OrderSide,
    price: Decimal,
    occurred_at: datetime,
    fixture_id: str = _FIXTURE_ID,
    quantity: Decimal = _QUANTITY,
    fee: Decimal = _FEE_PER_SIDE,
    option_contract: SyntheticBtcUsdcOptionContract | None = None,
) -> PaperCommand:
    intent_id = f"{command_id}:intent"
    order = OrderIntent(
        intent_id=intent_id,
        strategy_id=SYNTHETIC_STRATEGY_ID,
        instrument=SYNTHETIC_LONG_CALL_INSTRUMENT,
        side=side,
        quantity=float(quantity),
        mode=OrderMode.PAPER,
        created_at=occurred_at,
    )
    intent = PaperIntent(
        command_id=command_id,
        fixture_id=fixture_id,
        order=order,
        quantity=quantity,
        option_contract=option_contract,
    )
    fill = PaperFill(
        fill_id=f"{command_id}:fill",
        intent_id=intent_id,
        fixture_id=fixture_id,
        instrument=SYNTHETIC_LONG_CALL_INSTRUMENT,
        side=side,
        quantity=quantity,
        price=price,
        fee=fee,
        timestamp=occurred_at,
    )
    return PaperCommand(intent=intent, fill=fill)


def _fixture_call_payout() -> Decimal:
    leg = OptionLeg(
        option_type="call",
        strike=float(_STRIKE),
        signed_contracts=float(_QUANTITY),
        contract_size_btc=1.0,
        expiry_utc=_EXPIRY_UTC,
    )
    portfolio = TerminalPortfolio(
        legs=(leg,),
        expiry_utc=_EXPIRY_UTC,
        terminal_cash_adjustment_usdc=0.0,
    )
    payoff_value = terminal_payoff(portfolio, float(_TERMINAL_UNDERLYING))
    payoff = Decimal(str(payoff_value))
    exact_fixture_value = max(_TERMINAL_UNDERLYING - _STRIKE, Decimal(0)) * _QUANTITY
    if payoff != exact_fixture_value:
        raise RuntimeError(
            "existing option payoff primitive disagrees with exact fixture arithmetic"
        )
    return payoff


def _event_time(journal: PaperJournal) -> datetime:
    return datetime.fromisoformat(journal.state().last_event_at_utc.replace("Z", "+00:00"))


def run_synthetic_long_call_round_trip(database_path: Path) -> dict[str, object]:
    """Execute one deterministic, fixture-labelled buy/close journal sequence.

    The SQLite file is intentionally shared with RuntimeStore so the persisted
    Emergency Stop latch and paper journal are part of one isolated database.
    This function never starts the runtime worker or constructs a venue adapter.
    """
    path = _validate_new_database_path(database_path)
    # Reserve exclusively so a pre-existing or racing path is never reused.
    with path.open("xb"):
        pass
    settings = _settings()
    supervisor = _supervisor(path, settings)
    journal = PaperJournal(
        path,
        session_id=f"paper-{uuid.uuid4()}",
        fixture_id=_FIXTURE_ID,
        starting_cash=_STARTING_CASH,
    )

    opened_at = _event_time(journal)
    buy_command = _make_command(
        command_id="synthetic-buy-open",
        side=OrderSide.BUY,
        price=_ENTRY_PREMIUM,
        occurred_at=opened_at + timedelta(microseconds=1),
    )
    buy_result = supervisor.apply_synthetic_paper_command(journal, buy_command)

    # Reopen both existing components to verify durable replay before closing.
    supervisor = _supervisor(path, settings)
    journal = PaperJournal(path)
    terminal_payout = _fixture_call_payout()
    sell_command = _make_command(
        command_id="synthetic-sell-close",
        side=OrderSide.SELL,
        price=terminal_payout,
        occurred_at=_event_time(journal) + timedelta(microseconds=1),
    )
    sell_result = supervisor.apply_synthetic_paper_command(journal, sell_command)

    supervisor.emergency_stop()
    supervisor = _supervisor(path, settings)
    final_runtime = supervisor.status()
    final_journal = PaperJournal(path)
    final_state = final_journal.state()
    final_events = final_journal.events()
    emergency_events = [
        event
        for event in supervisor.store.recent_events(limit=200)
        if event["kind"] == "EMERGENCY_STOP"
    ]

    if final_state.position_quantity != 0:
        raise RuntimeError("synthetic paper round trip did not close the position")
    if final_state.completed_round_trips != 1:
        raise RuntimeError("synthetic paper journal did not record one completed round trip")
    if final_runtime["state"] != "STOPPED" or final_runtime["emergency_stop_latched"] is not True:
        raise RuntimeError("persisted Emergency Stop state failed verification")
    if len(emergency_events) != 1:
        raise RuntimeError("runtime event store did not retain exactly one Emergency Stop event")

    try:
        supervisor.start()
    except RuntimeOperationError as exc:
        start_after_latch = {"blocked": True, "reason": str(exc)}
    else:
        supervisor.stop()
        raise RuntimeError("runtime unexpectedly started after Emergency Stop was latched")

    denied_command = _make_command(
        command_id="synthetic-buy-after-stop",
        side=OrderSide.BUY,
        price=_ENTRY_PREMIUM,
        occurred_at=_event_time(final_journal) + timedelta(microseconds=1),
    )
    try:
        supervisor.apply_synthetic_paper_command(final_journal, denied_command)
    except RuntimeOperationError as exc:
        exposure_after_latch = {"blocked": True, "reason": str(exc)}
    else:
        raise RuntimeError("paper exposure unexpectedly passed the persisted stop latch")

    return {
        "classification": "SYNTHETIC_FIXTURE_ONLY",
        "session_id": final_state.session_id,
        "database_path": str(path),
        "runtime_source": SYNTHETIC_FIXTURE_RUNTIME,
        "runtime_source_identity": _SOURCE_IDENTITY,
        "fixture": {
            "instrument": SYNTHETIC_LONG_CALL_INSTRUMENT,
            "quantity_contracts": str(_QUANTITY),
            "strike_usdc_per_btc": str(_STRIKE),
            "entry_premium_per_contract_usdc": str(_ENTRY_PREMIUM),
            "terminal_underlying_usdc_per_btc": str(_TERMINAL_UNDERLYING),
            "synthetic_close_payout_usdc": str(terminal_payout),
            "fee_per_side_usdc": str(_FEE_PER_SIDE),
            "provenance": SYNTHETIC_FIXTURE_LABEL,
        },
        "journal": {
            "accepted_command_events": [buy_result.event.event_type, sell_result.event.event_type],
            "event_count_including_session_open": len(final_events),
            "last_event_hash": final_state.last_hash,
            "cash_usdc": str(final_state.cash_balance),
            "position_contracts": str(final_state.position_quantity),
            "fees_paid_usdc": str(final_state.fees_paid),
            "realized_net_pnl_usdc": str(final_state.realized_pnl),
            "net_pnl_if_flat_usdc": str(final_state.net_pnl_if_flat),
            "completed_round_trips": final_state.completed_round_trips,
        },
        "runtime_safety": {
            "state_after_emergency_stop": final_runtime["state"],
            "emergency_stop_latched": final_runtime["emergency_stop_latched"],
            "emergency_stop_event_count": len(emergency_events),
            "start_after_latch": start_after_latch,
            "new_paper_exposure_after_latch": exposure_after_latch,
            "live_trading_enabled": final_runtime["live_trading_enabled"],
            "owner_live_authorized": final_runtime["owner_live_authorized"],
            "private_execution": final_runtime["private_execution"],
        },
        "execution_boundary": {
            "external_market_data_reads": 0,
            "exchange_order_adapter": "ABSENT",
            "orders_submitted": 0,
            "fixture_close_is_not_an_executable_fill": True,
        },
    }


def _paper_loop_session_id(scenario: SyntheticPaperScenario) -> str:
    return f"paper-loop-{scenario.value.lower()}-v1"


def _paper_loop_fixture_id(scenario: SyntheticPaperScenario) -> str:
    return f"{_PAPER_LOOP_FIXTURE_ID}:{scenario.value.lower()}"


def _validate_paper_loop_database_path(database_path: Path) -> tuple[Path, bool]:
    path = Path(database_path).expanduser()
    if not path.is_absolute():
        raise ValueError("paper loop database path must be absolute")
    if not path.parent.is_dir():
        raise ValueError("paper loop database parent must already exist")
    if path.is_symlink():
        raise ValueError("paper loop database cannot be a symbolic link")
    resolved = path.resolve()
    repository_root = Path(__file__).resolve().parents[3]
    if resolved == repository_root or repository_root in resolved.parents:
        raise ValueError("paper loop database must be outside the repository")
    exists = resolved.exists()
    if exists and not resolved.is_file():
        raise ValueError("paper loop database path must be a file")
    return resolved, exists


def _verify_existing_paper_loop_database(
    database_path: Path,
    *,
    session_id: str,
    fixture_id: str,
) -> bool:
    """Validate restart identity read-only before constructing a writable store."""
    snapshot = PaperJournal.read_only_snapshot(database_path)
    state = snapshot.state
    if (
        snapshot.status != "AVAILABLE"
        or state is None
        or state.session_id != session_id
        or state.fixture_id != fixture_id
        or state.initial_cash != _PAPER_LOOP_STARTING_CASH
    ):
        raise RuntimeOperationError("existing database is not this paper-loop fixture session")

    connection: sqlite3.Connection | None = None
    try:
        connection = sqlite3.connect(
            f"{database_path.as_uri()}?mode=ro",
            uri=True,
            timeout=2.0,
        )
        connection.execute("PRAGMA query_only = ON")
        tables = {
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        if "runtime_snapshot" not in tables:
            raise RuntimeOperationError("existing paper-loop runtime snapshot is unavailable")
        row = connection.execute(
            "SELECT payload FROM runtime_snapshot WHERE singleton = 1"
        ).fetchone()
        if row is None:
            raise RuntimeOperationError("existing paper-loop runtime snapshot is unavailable")
        payload = json.loads(str(row[0]))
    except RuntimeOperationError:
        raise
    except (OSError, sqlite3.Error, json.JSONDecodeError, TypeError, ValueError) as exc:
        raise RuntimeOperationError("existing paper-loop database could not be verified") from exc
    finally:
        if connection is not None:
            connection.close()

    if not isinstance(payload, dict):
        raise RuntimeOperationError("existing paper-loop runtime snapshot has an invalid shape")
    latch = payload.get("emergency_stop_latched")
    if (
        payload.get("market_data_source") != SYNTHETIC_FIXTURE_RUNTIME
        or payload.get("market_data_source_identity") != _PAPER_LOOP_SOURCE_IDENTITY
        or payload.get("state") != "STOPPED"
        or payload.get("research_only") is not True
        or payload.get("execution_validated") is not False
        or type(latch) is not bool
    ):
        raise RuntimeOperationError("existing paper-loop runtime safety identity is invalid")
    return latch


def _decide_paper_quote(
    quote: SyntheticOptionQuote,
    *,
    position_open: bool,
    emergency_stop_latched: bool,
) -> tuple[PaperLoopAction, PaperLoopReason]:
    if emergency_stop_latched:
        if position_open:
            raise RuntimeOperationError(
                "persisted Emergency Stop is latched while a synthetic position remains open"
            )
        return PaperLoopAction.NO_TRADE, PaperLoopReason.EMERGENCY_STOP_LATCHED
    if not position_open:
        if quote.ask <= _PAPER_LOOP_ENTRY_ASK_LIMIT:
            return PaperLoopAction.BUY, PaperLoopReason.ENTRY_ASK_WITHIN_FIXTURE_LIMIT
        return PaperLoopAction.NO_TRADE, PaperLoopReason.ENTRY_ASK_ABOVE_FIXTURE_LIMIT
    if quote.bid >= _PAPER_LOOP_EXIT_BID_TARGET:
        return PaperLoopAction.CLOSE, PaperLoopReason.EXIT_BID_AT_FIXTURE_TARGET
    if quote.bid <= _PAPER_LOOP_EXIT_BID_RISK_LIMIT:
        return PaperLoopAction.CLOSE, PaperLoopReason.EXIT_BID_AT_FIXTURE_RISK_LIMIT
    return PaperLoopAction.HOLD, PaperLoopReason.BID_WITHIN_FIXTURE_EXIT_BANDS


def _verify_replayed_paper_command(
    event: PaperJournalEvent,
    command: PaperCommand,
    *,
    session_id: str,
    expected_event_type: str,
) -> None:
    try:
        payload = json.loads(event.payload_json)
    except (json.JSONDecodeError, TypeError) as exc:
        raise RuntimeOperationError("paper-loop replay event payload is invalid") from exc
    fill = command.fill
    order = command.intent.order
    expected_values = {
        "fill_id": fill.fill_id,
        "fixture_id": fill.fixture_id,
        "instrument": fill.instrument,
        "intent_id": order.intent_id,
        "mode": order.mode.value,
        "provenance": SYNTHETIC_FIXTURE_LABEL,
        "side": fill.side.value,
        "strategy_id": order.strategy_id,
    }
    if (
        event.event_type != expected_event_type
        or event.session_id != session_id
        or event.command_id != command.intent.command_id
    ):
        raise RuntimeOperationError("paper-loop replay command identity differs from fixture")
    if any(payload.get(key) != value for key, value in expected_values.items()):
        raise RuntimeOperationError("paper-loop replay fill identity differs from fixture")
    for key, expected in (
        ("fee", fill.fee),
        ("price", fill.price),
        ("quantity", fill.quantity),
    ):
        try:
            actual = Decimal(str(payload[key]))
        except (KeyError, ArithmeticError, ValueError) as exc:
            raise RuntimeOperationError("paper-loop replay fill amount is invalid") from exc
        if not actual.is_finite() or actual != expected:
            raise RuntimeOperationError("paper-loop replay fill amount differs from fixture")
    try:
        actual_timestamp = datetime.fromisoformat(event.occurred_at_utc.replace("Z", "+00:00"))
    except (AttributeError, ValueError) as exc:
        raise RuntimeOperationError("paper-loop replay timestamp is invalid") from exc
    if actual_timestamp != fill.timestamp:
        raise RuntimeOperationError("paper-loop replay timestamp differs from fixture")


def run_synthetic_options_quote_loop(
    database_path: Path,
    scenario: SyntheticPaperScenario | str,
    *,
    max_quotes: int | None = None,
) -> dict[str, object]:
    """Replay a fixed synthetic quote fixture through the existing paper journal.

    Re-running against the same scenario database verifies existing command
    identities and resumes without appending a duplicate fill. ``max_quotes``
    provides a deterministic interruption point for restart regressions.
    """
    try:
        selected = SyntheticPaperScenario(scenario)
    except ValueError as exc:
        raise ValueError("unknown synthetic paper-loop scenario") from exc
    quotes = synthetic_options_quote_fixture(selected)
    if max_quotes is not None and (
        type(max_quotes) is not int or not 1 <= max_quotes <= len(quotes)
    ):
        raise ValueError("max_quotes must be between 1 and the fixture quote count")
    if len(quotes) > _PAPER_LOOP_MAX_QUOTES:
        raise ValueError("synthetic quote fixture exceeds its bounded quote count")
    for previous, current in zip(quotes, quotes[1:], strict=False):
        if current.timestamp <= previous.timestamp:
            raise ValueError("synthetic quote timestamps must be strictly increasing")
    if len({quote.quote_id for quote in quotes}) != len(quotes):
        raise ValueError("synthetic quote IDs must be unique")

    session_id = _paper_loop_session_id(selected)
    fixture_id = _paper_loop_fixture_id(selected)
    path, exists = _validate_paper_loop_database_path(database_path)
    prior_latch = False
    if exists:
        prior_latch = _verify_existing_paper_loop_database(
            path,
            session_id=session_id,
            fixture_id=fixture_id,
        )
    else:
        # Exclusive creation prevents silently reusing an unrelated or racing file.
        with path.open("xb"):
            pass

    settings = _settings()
    supervisor = RuntimeSupervisor(
        RuntimeStore(path),
        settings=settings,
        index_reader=_fixture_only_reader,
        market_data_source=SYNTHETIC_FIXTURE_RUNTIME,
        market_data_source_identity=_PAPER_LOOP_SOURCE_IDENTITY,
    )
    journal = PaperJournal(
        path,
        session_id=session_id,
        fixture_id=fixture_id,
        starting_cash=_PAPER_LOOP_STARTING_CASH,
    )
    persisted_state = journal.state()
    if prior_latch and persisted_state.position_quantity != 0:
        raise RuntimeOperationError("Emergency Stop is latched with an open paper position")
    completed_replay = prior_latch and persisted_state.completed_round_trips == 1

    existing_events = {event.command_id: event for event in journal.events()}
    opening_command_id = f"{session_id}:SESSION_OPENED"
    accepted_command_ids: set[str] = set()
    trace: list[dict[str, object]] = []
    position_open = False
    processed = 0
    quote_limit = max_quotes if max_quotes is not None else len(quotes)

    for quote in quotes[:quote_limit]:
        runtime_status = supervisor.status()
        latch = runtime_status.get("emergency_stop_latched")
        if type(latch) is not bool:
            raise RuntimeOperationError("paper-loop Emergency Stop state is invalid")
        replay_only = completed_replay
        if latch and not replay_only and persisted_state.position_quantity != 0:
            raise RuntimeOperationError("Emergency Stop is latched with an open paper position")
        action, reason = _decide_paper_quote(
            quote,
            position_open=position_open,
            emergency_stop_latched=latch and not replay_only,
        )
        position_before = "LONG" if position_open else "FLAT"
        command_id: str | None = None

        if action in {PaperLoopAction.BUY, PaperLoopAction.CLOSE}:
            side = OrderSide.BUY if action is PaperLoopAction.BUY else OrderSide.SELL
            fill_price = quote.ask if side is OrderSide.BUY else quote.bid
            command_id = f"{session_id}:{quote.quote_id}:{action.value}"
            command = _make_command(
                command_id=command_id,
                side=side,
                price=fill_price,
                occurred_at=quote.timestamp,
                fixture_id=fixture_id,
                quantity=_PAPER_LOOP_QUANTITY,
                fee=_PAPER_LOOP_FEE_PER_SIDE,
            )
            expected_event_type = "PAPER_BUY_OPEN" if side is OrderSide.BUY else "PAPER_SELL_CLOSE"
            existing_event = existing_events.get(command_id)
            if existing_event is not None:
                _verify_replayed_paper_command(
                    existing_event,
                    command,
                    session_id=session_id,
                    expected_event_type=expected_event_type,
                )
                accepted_command_ids.add(command_id)
            elif replay_only:
                raise RuntimeOperationError("completed paper-loop replay is missing a fill event")
            else:
                try:
                    supervisor.apply_synthetic_paper_command(journal, command)
                except RuntimeOperationError as exc:
                    if side is OrderSide.BUY and "emergency stop is latched" in str(exc):
                        action = PaperLoopAction.NO_TRADE
                        reason = PaperLoopReason.EMERGENCY_STOP_LATCHED
                        command_id = None
                    else:
                        raise
                else:
                    accepted_command_ids.add(command_id)

            if action is PaperLoopAction.BUY:
                position_open = True
            elif action is PaperLoopAction.CLOSE:
                position_open = False

        trace.append(
            {
                "quote_id": quote.quote_id,
                "timestamp_utc": quote.timestamp.isoformat().replace("+00:00", "Z"),
                "bid_usdc_per_contract": str(quote.bid),
                "ask_usdc_per_contract": str(quote.ask),
                "provenance": SYNTHETIC_FIXTURE_LABEL,
                "position_before": position_before,
                "action": action.value,
                "reason_code": reason.value,
                "command_id": command_id,
            }
        )
        processed += 1

    final_journal_state = journal.state()
    final_event_ids = {event.command_id for event in journal.events()}
    expected_event_ids = {opening_command_id, *accepted_command_ids}
    if final_event_ids != expected_event_ids:
        raise RuntimeOperationError(
            "paper-loop journal events do not match the deterministic trace"
        )
    expected_position = _PAPER_LOOP_QUANTITY if position_open else Decimal(0)
    if final_journal_state.position_quantity != expected_position:
        raise RuntimeOperationError(
            "paper-loop journal position differs from replayed decision state"
        )
    complete = processed == len(quotes)
    if complete and final_journal_state.position_quantity != 0:
        raise RuntimeOperationError("completed paper-loop fixture left synthetic exposure open")

    final_runtime = supervisor.status()
    final_events = journal.events()
    return {
        "classification": "SYNTHETIC_FIXTURE_ONLY / NO_TRADE_AUTHORITY",
        "scenario": selected.value,
        "fixture_id": fixture_id,
        "source_identity_sha256": _PAPER_LOOP_SOURCE_IDENTITY,
        "session_id": session_id,
        "database_path": str(path),
        "complete": complete,
        "policy": {
            "entry_action": "BUY when current fixture ask <= 5.00 USDC per contract",
            "hold_action": "HOLD while current bid is between the fixed exit bands",
            "close_action": "CLOSE when current bid >= 6.00 or <= 3.75 USDC per contract",
            "entry_ask_limit_usdc": str(_PAPER_LOOP_ENTRY_ASK_LIMIT),
            "exit_bid_target_usdc": str(_PAPER_LOOP_EXIT_BID_TARGET),
            "exit_bid_risk_limit_usdc": str(_PAPER_LOOP_EXIT_BID_RISK_LIMIT),
            "parameters_tuned": False,
        },
        "execution_assumptions": {
            "instrument": SYNTHETIC_LONG_CALL_INSTRUMENT,
            "quantity_contracts": str(_PAPER_LOOP_QUANTITY),
            "buy_at": "fixture ask; no price improvement",
            "sell_at": "fixture bid; no price improvement",
            "fill_assumption": "full synthetic fixture fill; no depth or latency claim",
            "synthetic_fee_per_side_usdc": str(_PAPER_LOOP_FEE_PER_SIDE),
            "provenance": SYNTHETIC_FIXTURE_LABEL,
        },
        "decision_trace": trace,
        "journal": {
            "event_count_including_session_open": len(final_events),
            "last_event_hash": final_journal_state.last_hash,
            "starting_cash_usdc": str(final_journal_state.initial_cash),
            "cash_usdc": str(final_journal_state.cash_balance),
            "position_contracts": str(final_journal_state.position_quantity),
            "fees_paid_usdc": str(final_journal_state.fees_paid),
            "realized_net_pnl_usdc": str(final_journal_state.realized_pnl),
            "net_pnl_if_flat_usdc": (
                None
                if final_journal_state.net_pnl_if_flat is None
                else str(final_journal_state.net_pnl_if_flat)
            ),
            "completed_round_trips": final_journal_state.completed_round_trips,
            "accepted_commands": sorted(accepted_command_ids),
        },
        "runtime_safety": {
            "state": final_runtime["state"],
            "emergency_stop_latched": final_runtime["emergency_stop_latched"],
            "research_only": final_runtime["research_only"],
            "execution_validated": final_runtime["execution_validated"],
            "live_trading_enabled": settings.live_trading_enabled,
            "owner_live_authorized": settings.owner_live_authorized,
            "credentials_present": bool(
                settings.deribit_client_id or settings.deribit_client_secret
            ),
            "private_execution": "ABSENT",
        },
        "execution_boundary": {
            "external_market_data_reads": 0,
            "external_network_requests": 0,
            "exchange_orders_submitted": 0,
            "wallet_or_signing_used": False,
        },
    }
