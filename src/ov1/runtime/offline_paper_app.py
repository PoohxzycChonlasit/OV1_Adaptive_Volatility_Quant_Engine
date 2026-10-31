"""Interactive, loopback-only application for the fixed synthetic paper fixtures."""

from __future__ import annotations

import hashlib
import json
import re
import threading
import uuid
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation, localcontext
from pathlib import Path

from ov1.accounting.paper_ledger import (
    PaperJournal,
    PaperJournalError,
    PaperJournalProjectionSnapshot,
    PaperJournalProjectionStatus,
    PaperJournalSnapshot,
)
from ov1.config.settings import Settings
from ov1.domain.enums import OrderSide
from ov1.execution.paper import (
    SYNTHETIC_FIXTURE_LABEL,
    PaperCommand,
    SyntheticBtcUsdcOptionContract,
)
from ov1.risk.bankroll import (
    BankrollSnapshot,
    Currency,
    LossEvidenceState,
    OpenRiskState,
    TreasurySnapshot,
    long_premium_realistic_loss,
    synthetic_quantity_granularity,
)
from ov1.risk.money_management import REQUIRED_FRACTION_INPUTS, FractionInput
from ov1.risk.paper_entry_gate import (
    PaperActionGateResult,
    PaperEntryRiskInputs,
    evaluate_paper_action_gate,
)

from .control_room_adapter import ControlRoomReadModel, OfflineControlRoomAdapter
from .paper_session import (
    PaperLoopAction,
    PaperLoopReason,
    SyntheticOptionQuote,
    SyntheticPaperScenario,
    _decide_paper_quote,
    _make_command,
    _verify_replayed_paper_command,
    synthetic_options_quote_fixture,
)
from .store import RuntimeEventWindow, RuntimeStore, RuntimeStoreError
from .supervisor import (
    OFFLINE_PAPER_RUNTIME,
    OwnerRuntimeState,
    RuntimeOperationError,
    RuntimeSupervisor,
)

DEFAULT_INITIAL_PAPER_CASH_USDC = Decimal("100.00")
_PAPER_CASH_CENT = Decimal("0.01")
_SOURCE_IDENTITY = hashlib.sha256(b"OV1_OFFLINE_PAPER_QUOTE_FIXTURE_V1").hexdigest()
_MAX_FIXTURE_QUOTES = 32
_MAX_RECOVERY_RUNS = 4096
_SYNTHETIC_APP_OPTION_ID = "BTC_USDC-02JAN30-100000-C"
_SYNTHETIC_APP_OPTION_EXPIRY = datetime(2030, 1, 2, 8, 0, tzinfo=UTC)
_SYNTHETIC_QUANTITY_STEP = Decimal("0.01")
_SYNTHETIC_MINIMUM_QUANTITY = Decimal("0.01")
_SYNTHETIC_FEE_PER_BTC = Decimal("0.10")
_SYNTHETIC_STRATEGY_FRACTION = Decimal("0.05")

RiskInputsFactory = Callable[
    [PaperJournalProjectionSnapshot, SyntheticOptionQuote], PaperEntryRiskInputs | None
]


def _synthetic_paper_risk_inputs(
    projection: PaperJournalProjectionSnapshot,
    quote: SyntheticOptionQuote,
) -> PaperEntryRiskInputs | None:
    """Create explicitly synthetic, journal-bound inputs for the offline paper fixture only."""
    state = projection.final_state
    if state is None or state.position_quantity != 0 or state.cash_balance < 0:
        return None
    zero = Decimal("0")
    nav = max(state.initial_cash, state.cash_balance)
    bankroll = BankrollSnapshot(
        currency=Currency.USDC,
        total_strategy_nav=nav,
        active_trading_capital=state.cash_balance,
        venue_equity=state.cash_balance,
        free_collateral=state.cash_balance,
        hedge_reserve=zero,
        fee_reserve=zero,
        settlement_reserve=zero,
        open_risk=zero,
        open_risk_state=OpenRiskState.VERIFIED_ZERO,
        locked_requirements=zero,
    )
    treasury = TreasurySnapshot(
        currency=Currency.USDC,
        total_strategy_nav=nav,
        off_venue_reserve=zero,
        venue_working_capital=state.cash_balance,
        strategy_allocation=state.cash_balance,
        hedge_reserve=zero,
        fee_settlement_buffer=zero,
        profit_lock=zero,
        withdrawable_cash=zero,
    )
    fractions = tuple(
        FractionInput(
            name=name,
            value=(
                _SYNTHETIC_STRATEGY_FRACTION if name == "f_strategy" else Decimal("1")
            ),
            source="OFFLINE_PAPER_SYNTHETIC_FIXTURE",
            evidence_status="SYNTHETIC_SCENARIO_ONLY",
            applicable=True,
            calibrated=False,
        )
        for name in REQUIRED_FRACTION_INPUTS
    )
    loss = long_premium_realistic_loss(
        currency=Currency.USDC,
        premium_debit_per_btc=quote.ask,
        entry_execution_cost_per_btc=_SYNTHETIC_FEE_PER_BTC,
        modeled_exit_execution_cost_per_btc=_SYNTHETIC_FEE_PER_BTC,
        hedge_reserve_per_btc=zero,
        stress_reserve_per_btc=zero,
        evidence_state=LossEvidenceState.SYNTHETIC_SCENARIO,
    )
    granularity = synthetic_quantity_granularity(
        instrument_id=_SYNTHETIC_APP_OPTION_ID,
        quantity_step=_SYNTHETIC_QUANTITY_STEP,
        minimum_quantity=_SYNTHETIC_MINIMUM_QUANTITY,
        scenario_id="offline-paper-app-v1",
    )
    return PaperEntryRiskInputs(
        journal_last_hash=state.last_hash,
        journal_cash_balance_usdc=state.cash_balance,
        bankroll_snapshot=bankroll,
        treasury_snapshot=treasury,
        fraction_inputs=fractions,
        realistic_loss=loss,
        granularity=granularity,
    )


def _synthetic_app_option_contract() -> SyntheticBtcUsdcOptionContract:
    return SyntheticBtcUsdcOptionContract(
        option_id=_SYNTHETIC_APP_OPTION_ID,
        option_type="call",
        strike_usdc_per_btc=Decimal("100000"),
        expiry_utc=_SYNTHETIC_APP_OPTION_EXPIRY,
    )


def _risk_gated_quote_decision(
    projection: PaperJournalProjectionSnapshot,
    quote: SyntheticOptionQuote,
    *,
    position_open: bool,
    emergency_stop_latched: bool,
    session_id: str,
    fixture_id: str,
    risk_inputs_factory: RiskInputsFactory,
) -> tuple[PaperLoopAction, str, PaperCommand | None, PaperActionGateResult]:
    """Bind the fixed fixture action to the existing fail-closed risk gate."""
    state = projection.final_state
    if state is None:
        raise RuntimeOperationError("paper risk gate requires a complete projected journal state")
    candidate_action, candidate_reason = _decide_paper_quote(
        quote,
        position_open=position_open,
        emergency_stop_latched=emergency_stop_latched,
    )
    gate_action = (
        "BUY"
        if candidate_action is PaperLoopAction.BUY
        else "CLOSE"
        if candidate_action is PaperLoopAction.CLOSE
        else "NO_TRADE"
    )
    risk_inputs: PaperEntryRiskInputs | None = None
    if candidate_action is PaperLoopAction.BUY:
        try:
            candidate_inputs = risk_inputs_factory(projection, quote)
        except (ArithmeticError, TypeError, ValueError):
            candidate_inputs = None
        risk_inputs = candidate_inputs if type(candidate_inputs) is PaperEntryRiskInputs else None
    gate = evaluate_paper_action_gate(
        projection,
        gate_action,
        risk_inputs=risk_inputs,
        requested_instrument_id=_SYNTHETIC_APP_OPTION_ID,
    )

    if candidate_action in {PaperLoopAction.BUY, PaperLoopAction.CLOSE}:
        if gate.action != candidate_action.value:
            return PaperLoopAction.NO_TRADE, gate.reason_code, None, gate
        action = candidate_action
        reason_code = candidate_reason.value
    else:
        action = candidate_action
        reason_code = candidate_reason.value

    command = None
    if action in {PaperLoopAction.BUY, PaperLoopAction.CLOSE}:
        side = OrderSide.BUY if action is PaperLoopAction.BUY else OrderSide.SELL
        price = quote.ask if side is OrderSide.BUY else quote.bid
        command_id = (
            f"{session_id}-{quote.quote_id}-buy"
            if side is OrderSide.BUY
            else f"{session_id}-{quote.quote_id}-sell"
        )
        quantity = gate.quantity_btc
        fee = quantity * _SYNTHETIC_FEE_PER_BTC
        command = _make_command(
            command_id=command_id,
            side=side,
            price=price,
            occurred_at=quote.timestamp,
            fixture_id=fixture_id,
            quantity=quantity,
            fee=fee,
            option_contract=_synthetic_app_option_contract(),
        )
        if action is PaperLoopAction.BUY and (
            quantity * price + fee > state.cash_balance
        ):
            return (
                PaperLoopAction.NO_TRADE,
                PaperLoopReason.INSUFFICIENT_PAPER_CASH_FOR_ENTRY.value,
                None,
                gate,
            )
    return action, reason_code, command, gate


def _fixture_source_identity(
    scenario: SyntheticPaperScenario,
    quotes: tuple[SyntheticOptionQuote, ...],
) -> str:
    manifest = {
        "decision_policy": "OV1_FIXED_FIXTURE_DECISION_POLICY_V1",
        "fixture_version": "offline-paper-v1",
        "scenario": scenario.value,
        "quotes": [
            {
                "quote_id": quote.quote_id,
                "timestamp_utc": quote.timestamp.isoformat(timespec="microseconds").replace(
                    "+00:00", "Z"
                ),
                "bid": format(quote.bid, "f"),
                "ask": format(quote.ask, "f"),
            }
            for quote in quotes
        ],
    }
    encoded = json.dumps(manifest, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _canonical_utc_text(value: str) -> str | None:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def validate_initial_cash_usdc(value: Decimal) -> Decimal:
    """Return an exact cent-denominated initial balance in the journal's bounded domain."""
    if type(value) is not Decimal:
        raise ValueError("initial paper cash must be supplied as an exact Decimal USDC amount")
    if not value.is_finite() or value <= 0:
        raise ValueError("initial paper cash must be finite and greater than zero USDC")
    try:
        with localcontext() as context:
            context.prec = 256
            normalized = value.quantize(_PAPER_CASH_CENT)
    except InvalidOperation as exc:
        raise ValueError("initial paper cash is outside the supported Decimal range") from exc
    if value != normalized:
        raise ValueError("initial paper cash must be representable to whole USDC cents")
    number = normalized.as_tuple()
    if (
        len(number.digits) > 64
        or type(number.exponent) is not int
        or not -18 <= number.exponent <= 18
    ):
        raise ValueError("initial paper cash exceeds the paper journal's numeric bound")
    return normalized


def _is_reparse_point(path: Path) -> bool:
    return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())


def _safe_data_root(path: Path) -> Path:
    requested = Path(path).expanduser()
    if not requested.is_absolute():
        raise ValueError("offline paper data directory must be an absolute path")
    repository_root = Path(__file__).resolve().parents[3]
    for ancestor in reversed((requested, *requested.parents)):
        if _is_reparse_point(ancestor):
            raise ValueError("offline paper data directory cannot pass through a reparse point")
    unresolved = requested.resolve()
    if unresolved == repository_root or repository_root in unresolved.parents:
        raise ValueError("offline paper data directory must be outside the repository")
    requested.mkdir(parents=True, exist_ok=True)
    if not requested.is_dir() or _is_reparse_point(requested):
        raise ValueError("offline paper data directory is not a real directory")
    resolved = requested.resolve(strict=True)
    if resolved == repository_root or repository_root in resolved.parents:
        raise ValueError("offline paper data directory resolved inside the repository")
    return resolved


def _fixture_settings() -> Settings:
    """Build an offline credential-free configuration without reading environment files."""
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


class OfflinePaperApplication:
    """Control target for the existing API, with one persisted run at a time."""

    def __init__(
        self,
        data_dir: Path,
        scenario: SyntheticPaperScenario | str = SyntheticPaperScenario.FAVORABLE,
        *,
        pace_seconds: float = 2.0,
        evidence_root: Path | None = None,
        initial_cash_usdc: Decimal = DEFAULT_INITIAL_PAPER_CASH_USDC,
        risk_inputs_factory: RiskInputsFactory | None = None,
    ) -> None:
        self.initial_cash_usdc = validate_initial_cash_usdc(initial_cash_usdc)
        try:
            normalized_scenario = (
                scenario.upper().replace("-", "_") if isinstance(scenario, str) else scenario
            )
            self.scenario = SyntheticPaperScenario(normalized_scenario)
        except ValueError as exc:
            raise ValueError("scenario must be favorable, adverse, or no-opportunity") from exc
        if isinstance(pace_seconds, bool) or not isinstance(pace_seconds, (int, float)):
            raise ValueError("replay pace must be numeric")
        if not 0.05 <= pace_seconds <= 60:
            raise ValueError("replay pace must be between 0.05 and 60 seconds")
        self.pace_seconds = float(pace_seconds)
        if risk_inputs_factory is not None and not callable(risk_inputs_factory):
            raise ValueError("synthetic risk input factory must be callable when supplied")
        self._risk_inputs_factory = (
            risk_inputs_factory
            if risk_inputs_factory is not None
            else _synthetic_paper_risk_inputs
        )
        self.root = _safe_data_root(Path(data_dir))
        self.sessions_root = self.root / "sessions"
        self.sessions_root.mkdir(exist_ok=True)
        if _is_reparse_point(self.sessions_root) or not self.sessions_root.is_dir():
            raise ValueError("offline paper sessions directory is unsafe")
        self.sessions_root = self.sessions_root.resolve(strict=True)
        repository_root = Path(__file__).resolve().parents[3]
        resolved_evidence_root = repository_root / "evidence" / "OV1-001"
        if evidence_root is not None:
            resolved_evidence_root = Path(evidence_root).expanduser()
            if not resolved_evidence_root.is_absolute():
                raise ValueError("Control Room evidence root must be an absolute path")
        self._control_room_adapter = OfflineControlRoomAdapter(
            self.sessions_root,
            resolved_evidence_root,
        )
        self.safety_database = self.root / "runtime-safety.sqlite3"
        if _is_reparse_point(self.safety_database) or (
            self.safety_database.exists() and not self.safety_database.is_file()
        ):
            raise ValueError("offline paper safety database path is unsafe")
        self._lock = threading.RLock()
        self._control_lock = threading.RLock()
        self._cursor = 0
        self._complete = False
        self._last_action = "NOT_STARTED"
        self._last_reason = "SYNTHETIC_FIXTURE_ONLY"
        self._session_id = ""
        self._fixture_id = ""
        self._run_id = ""
        self._run_directory = self.sessions_root
        self._journal: PaperJournal
        self._quotes = synthetic_options_quote_fixture(self.scenario)
        if not self._quotes or len(self._quotes) > _MAX_FIXTURE_QUOTES:
            raise ValueError("offline quote fixture exceeds the bounded replay contract")
        for previous, current in zip(self._quotes, self._quotes[1:], strict=False):
            if current.timestamp <= previous.timestamp:
                raise ValueError("offline quote fixture timestamps are not strictly increasing")
        self._fixture_source_identity = _fixture_source_identity(self.scenario, self._quotes)
        self._runtime_store = RuntimeStore(self.safety_database)
        self._recovery_status = "NEW_SESSION"
        self._recovered_from_cursor = 0
        self._recover_existing_session()
        try:
            self.supervisor = RuntimeSupervisor(
                self._runtime_store,
                settings=_fixture_settings(),
                market_data_source=OFFLINE_PAPER_RUNTIME,
                market_data_source_identity=_SOURCE_IDENTITY,
                offline_paper_worker=self._run_fixture,
                offline_paper_database_root=self.sessions_root,
                offline_paper_new_run=self._new_run,
            )
        except RuntimeStoreError as exc:
            raise RuntimeOperationError(
                "RECOVERY_BLOCKED: persisted runtime safety snapshot is invalid"
            ) from exc

    def _recover_existing_session(self) -> None:
        try:
            run_directories = sorted(self.sessions_root.iterdir(), key=lambda path: path.name)
        except OSError as exc:
            raise RuntimeOperationError("RECOVERY_BLOCKED: paper run directory is unavailable") from exc
        if len(run_directories) > _MAX_RECOVERY_RUNS:
            raise RuntimeOperationError("RECOVERY_BLOCKED: paper run inventory exceeds its bound")
        try:
            persisted_runtime = self._runtime_store.load_snapshot()
        except RuntimeStoreError as exc:
            if run_directories:
                raise RuntimeOperationError(
                    "RECOVERY_BLOCKED: persisted runtime safety state is unavailable"
                ) from exc
            raise RuntimeOperationError(
                "RECOVERY_BLOCKED: persisted runtime safety state is unavailable"
            ) from exc
        if persisted_runtime is not None:
            if (
                persisted_runtime.get("market_data_source") != OFFLINE_PAPER_RUNTIME
                or persisted_runtime.get("market_data_source_identity") != _SOURCE_IDENTITY
            ):
                raise RuntimeOperationError(
                    "RECOVERY_BLOCKED: persisted runtime source identity differs"
                )
            latch = persisted_runtime.get("emergency_stop_latched")
            if type(latch) is not bool:
                raise RuntimeOperationError(
                    "RECOVERY_BLOCKED: persisted Emergency Stop state is invalid"
                )
            try:
                persisted_runtime_state = OwnerRuntimeState(
                    persisted_runtime.get("state", OwnerRuntimeState.STOPPED.value)
                )
            except (TypeError, ValueError) as exc:
                raise RuntimeOperationError(
                    "RECOVERY_BLOCKED: persisted runtime state is invalid"
                ) from exc
        else:
            latch = False
            persisted_runtime_state = OwnerRuntimeState.STOPPED
            if run_directories:
                raise RuntimeOperationError(
                    "RECOVERY_BLOCKED: paper journals exist without persisted runtime safety state"
                )

        if not run_directories:
            if persisted_runtime_state is not OwnerRuntimeState.STOPPED:
                raise RuntimeOperationError(
                    "RECOVERY_BLOCKED: active runtime snapshot has no paper journal to reconcile"
                )
            self._new_run()
            return

        incomplete: list[tuple[Path, str, str, PaperJournalSnapshot, int]] = []
        verified_runs: list[tuple[Path, str, str, PaperJournalSnapshot, int, int]] = []
        for run_directory in run_directories:
            if (
                _is_reparse_point(run_directory)
                or not run_directory.is_dir()
                or re.fullmatch(r"[0-9a-f]{32}", run_directory.name) is None
            ):
                raise RuntimeOperationError(
                    "RECOVERY_BLOCKED: paper run directory identity is uncertain"
                )
            database_path = run_directory / "paper.sqlite3"
            if _is_reparse_point(database_path) or not database_path.is_file():
                raise RuntimeOperationError(
                    "RECOVERY_BLOCKED: paper run directory has no safe journal"
                )
            try:
                snapshot = PaperJournal.read_only_snapshot(database_path)
                projection = PaperJournal.read_only_projection(database_path)
            except (OSError, PaperJournalError) as exc:
                raise RuntimeOperationError(
                    "RECOVERY_BLOCKED: paper journal integrity or persistence is unavailable"
                ) from exc
            state = snapshot.state
            if (
                snapshot.status != "AVAILABLE"
                or state is None
                or not projection.actionable
            ):
                raise RuntimeOperationError("RECOVERY_BLOCKED: paper journal has no verified state")
            prefix = "offline-paper-v1-"
            if not state.fixture_id.startswith(prefix):
                raise RuntimeOperationError("RECOVERY_BLOCKED: paper fixture identity is unknown")
            scenario_text = state.fixture_id[len(prefix) :]
            try:
                session_scenario = SyntheticPaperScenario(scenario_text.upper())
            except ValueError as exc:
                raise RuntimeOperationError(
                    "RECOVERY_BLOCKED: paper fixture scenario is unknown"
                ) from exc
            session_id = f"offline-{session_scenario.value.lower()}-{run_directory.name}"
            if state.session_id != session_id:
                raise RuntimeOperationError("RECOVERY_BLOCKED: run and journal identities differ")
            quotes = synthetic_options_quote_fixture(session_scenario)
            if not quotes or len(quotes) > _MAX_FIXTURE_QUOTES:
                raise RuntimeOperationError("RECOVERY_BLOCKED: source fixture exceeds its bound")
            source_identity = _fixture_source_identity(session_scenario, quotes)
            cursor = self._validate_recoverable_journal(
                snapshot,
                projection=projection,
                run_id=run_directory.name,
                scenario=session_scenario,
                quotes=quotes,
                source_identity=source_identity,
                emergency_stop_latched=latch,
                risk_inputs_factory=self._risk_inputs_factory,
            )
            verified_run = (
                run_directory,
                session_id,
                state.fixture_id,
                snapshot,
                cursor,
                len(quotes),
            )
            verified_runs.append(verified_run)
            if cursor < len(quotes):
                incomplete.append(
                    (run_directory, session_id, state.fixture_id, snapshot, cursor)
                )

        recovered_complete_run = False
        if not incomplete:
            if persisted_runtime_state is OwnerRuntimeState.STOPPED:
                self._new_run()
                return
            try:
                runtime_window = self._runtime_store.recent_event_window(limit=200)
            except RuntimeStoreError as exc:
                raise RuntimeOperationError(
                    "RECOVERY_BLOCKED: active runtime decision history is unavailable"
                ) from exc
            if runtime_window.history_truncated:
                raise RuntimeOperationError(
                    "RECOVERY_BLOCKED: truncated runtime history cannot identify the completed paper run"
                )
            runtime_decisions, latest_runtime_decision_session = (
                self._runtime_decision_sequences(runtime_window.events)
            )
            completed_candidates: list[
                tuple[Path, str, str, PaperJournalSnapshot, int]
            ] = []
            verified_runs_by_session = {
                verified_run[1]: verified_run for verified_run in verified_runs
            }
            if any(
                session_id not in verified_runs_by_session
                for session_id in runtime_decisions
            ):
                raise RuntimeOperationError(
                    "RECOVERY_BLOCKED: runtime decision history references a missing paper journal"
                )
            for verified_run in verified_runs:
                (
                    run_directory,
                    session_id,
                    _fixture_id,
                    journal_snapshot,
                    cursor,
                    total_quotes,
                ) = verified_run
                journal_decisions = [
                    event
                    for event in journal_snapshot.events
                    if event.event_type == "PAPER_DECISION"
                ]
                journal_quote_ids = tuple(
                    str(json.loads(event.payload_json).get("quote_id", ""))
                    for event in journal_decisions
                )
                runtime_quote_ids = runtime_decisions.get(session_id, ())
                self._validate_runtime_recovery_events(
                    runtime_window.events,
                    journal_snapshot,
                    session_id=session_id,
                )
                journal_quote_index = 0
                for quote_id in journal_quote_ids:
                    if (
                        journal_quote_index < len(runtime_quote_ids)
                        and runtime_quote_ids[journal_quote_index] == quote_id
                    ):
                        journal_quote_index += 1
                if journal_quote_index != len(runtime_quote_ids):
                    raise RuntimeOperationError(
                        "RECOVERY_BLOCKED: runtime decision order conflicts with the paper journal"
                    )
                if (
                    cursor == total_quotes
                    and journal_quote_ids
                    and (
                        len(verified_runs) == 1
                        or latest_runtime_decision_session == session_id
                    )
                ):
                    completed_candidates.append(
                        (run_directory, session_id, _fixture_id, journal_snapshot, cursor)
                    )
            if len(completed_candidates) != 1:
                raise RuntimeOperationError(
                    "RECOVERY_BLOCKED: active runtime snapshot does not identify exactly one completed paper journal"
                )
            run_directory, session_id, fixture_id, snapshot, cursor = completed_candidates[0]
            recovered_complete_run = True
        else:
            if len(incomplete) != 1:
                raise RuntimeOperationError(
                    "RECOVERY_BLOCKED: multiple incomplete paper sessions require reconciliation"
                )
            run_directory, session_id, fixture_id, snapshot, cursor = incomplete[0]
            try:
                runtime_window = self._runtime_store.recent_event_window(limit=200)
            except RuntimeStoreError as exc:
                if cursor == 0:
                    raise RuntimeOperationError(
                        "RECOVERY_BLOCKED: runtime decision history is unavailable for an unadvanced paper cursor"
                    ) from exc
                runtime_window = None
            if cursor == 0 and runtime_window is not None and runtime_window.history_truncated:
                raise RuntimeOperationError(
                    "RECOVERY_BLOCKED: truncated runtime history cannot verify an unadvanced paper cursor"
                )
            self._validate_runtime_recovery_events(
                runtime_window.events if runtime_window is not None else (),
                snapshot,
                session_id=session_id,
            )
        state = snapshot.state
        if state is None:
            raise RuntimeOperationError("RECOVERY_BLOCKED: recovered paper journal state is unavailable")
        scenario_text = fixture_id.removeprefix("offline-paper-v1-")
        pending_scenario = SyntheticPaperScenario(scenario_text.upper())
        if pending_scenario is not self.scenario:
            raise RuntimeOperationError(
                "RECOVERY_BLOCKED: recovered paper run scenario differs from the requested scenario"
            )
        if state.initial_cash != self.initial_cash_usdc:
            raise RuntimeOperationError(
                "RECOVERY_BLOCKED: recovered paper run bankroll differs from configured cash"
            )
        if state.position_quantity != 0 and latch:
            raise RuntimeOperationError(
                "RECOVERY_BLOCKED: Emergency Stop is latched with an unresolved paper position"
            )
        try:
            journal = PaperJournal(run_directory / "paper.sqlite3")
        except (OSError, PaperJournalError, ValueError) as exc:
            raise RuntimeOperationError(
                "RECOVERY_BLOCKED: pending paper journal cannot be reopened safely"
            ) from exc
        decision_events = [event for event in snapshot.events if event.event_type == "PAPER_DECISION"]
        last_payload = json.loads(decision_events[-1].payload_json) if decision_events else None
        with self._lock:
            self._run_id = run_directory.name
            self._session_id = session_id
            self._fixture_id = fixture_id
            self._run_directory = run_directory.resolve(strict=True)
            self._journal = journal
            self._cursor = cursor
            self._complete = recovered_complete_run
            self._last_action = str(last_payload.get("action", "NOT_STARTED")) if last_payload else "NOT_STARTED"
            self._last_reason = (
                str(last_payload.get("reason_code", "RECOVERED_FROM_HASH_LINKED_JOURNAL"))
                if last_payload
                else "RECOVERED_FROM_HASH_LINKED_JOURNAL"
            )
            self._recovery_status = "RESUMED"
            self._recovered_from_cursor = cursor

    @staticmethod
    def _runtime_decision_sequences(
        runtime_events: Sequence[Mapping[str, str]],
    ) -> tuple[dict[str, tuple[str, ...]], str | None]:
        """Return chronological decision quote IDs and the latest persisted decision session."""
        newest_first: dict[str, list[str]] = {}
        seen: dict[str, set[str]] = {}
        latest_session: str | None = None
        for runtime_event in runtime_events:
            if runtime_event.get("kind") != "PAPER_DECISION":
                continue
            try:
                payload = json.loads(runtime_event.get("message", ""))
            except json.JSONDecodeError as exc:
                raise RuntimeOperationError(
                    "RECOVERY_BLOCKED: runtime decision telemetry is invalid JSON"
                ) from exc
            if not isinstance(payload, dict):
                raise RuntimeOperationError(
                    "RECOVERY_BLOCKED: runtime decision telemetry has an invalid shape"
                )
            session_id = payload.get("session_id")
            quote_id = payload.get("quote_id")
            if (
                type(session_id) is not str
                or not session_id
                or type(quote_id) is not str
                or not quote_id
            ):
                raise RuntimeOperationError(
                    "RECOVERY_BLOCKED: runtime decision telemetry identity is invalid"
                )
            if latest_session is None:
                latest_session = session_id
            session_seen = seen.setdefault(session_id, set())
            if quote_id in session_seen:
                raise RuntimeOperationError(
                    "RECOVERY_BLOCKED: runtime decision telemetry identity is duplicated"
                )
            session_seen.add(quote_id)
            newest_first.setdefault(session_id, []).append(quote_id)
        return (
            {session_id: tuple(reversed(quote_ids)) for session_id, quote_ids in newest_first.items()},
            latest_session,
        )

    @staticmethod
    def _validate_runtime_recovery_events(
        runtime_events: Sequence[Mapping[str, str]],
        snapshot: PaperJournalSnapshot,
        *,
        session_id: str,
    ) -> None:
        """Reject visible runtime decision telemetry that conflicts with the durable journal."""
        decisions_by_quote: dict[str, tuple[dict[str, object], str]] = {}
        for event in snapshot.events:
            if event.event_type != "PAPER_DECISION":
                continue
            try:
                payload = json.loads(event.payload_json)
            except json.JSONDecodeError as exc:
                raise RuntimeOperationError(
                    "RECOVERY_BLOCKED: paper decision payload is invalid"
                ) from exc
            quote_id = payload.get("quote_id") if isinstance(payload, dict) else None
            if type(quote_id) is not str or not quote_id or quote_id in decisions_by_quote:
                raise RuntimeOperationError(
                    "RECOVERY_BLOCKED: paper decision identities are not unique"
                )
            decisions_by_quote[quote_id] = (payload, event.occurred_at_utc)

        seen_runtime_quotes: set[str] = set()
        for runtime_event in runtime_events:
            if runtime_event.get("kind") != "PAPER_DECISION":
                continue
            try:
                payload = json.loads(runtime_event.get("message", ""))
            except json.JSONDecodeError:
                continue
            if not isinstance(payload, dict) or payload.get("session_id") != session_id:
                continue
            quote_id = payload.get("quote_id")
            if type(quote_id) is not str or not quote_id or quote_id in seen_runtime_quotes:
                raise RuntimeOperationError(
                    "RECOVERY_BLOCKED: runtime decision telemetry identity is invalid or duplicated"
                )
            seen_runtime_quotes.add(quote_id)
            journal_entry = decisions_by_quote.get(quote_id)
            if journal_entry is None:
                raise RuntimeOperationError(
                    "RECOVERY_BLOCKED: runtime decision is missing from the authoritative paper journal"
                )
            journal_decision, journal_occurred_at = journal_entry
            if any(
                payload.get(key) != journal_decision.get(key)
                for key in (
                    "quote_id",
                    "action",
                    "reason_code",
                    "provenance",
                    "source_identity",
                    "risk_decision_identity",
                    "risk_decision",
                )
            ):
                raise RuntimeOperationError(
                    "RECOVERY_BLOCKED: runtime decision telemetry differs from the paper journal"
                )
            runtime_quote_time = payload.get("quote_time_utc")
            normalized_runtime_time = (
                _canonical_utc_text(runtime_quote_time)
                if type(runtime_quote_time) is str
                else None
            )
            if (
                normalized_runtime_time is None
                or normalized_runtime_time != _canonical_utc_text(journal_occurred_at)
            ):
                raise RuntimeOperationError(
                    "RECOVERY_BLOCKED: runtime decision time differs from the paper journal"
                )

    def _validate_recoverable_journal(
        self,
        snapshot: PaperJournalSnapshot,
        *,
        projection: PaperJournalProjectionSnapshot,
        run_id: str,
        scenario: SyntheticPaperScenario,
        quotes: tuple[SyntheticOptionQuote, ...],
        source_identity: str,
        emergency_stop_latched: bool,
        risk_inputs_factory: RiskInputsFactory,
    ) -> int:
        state = snapshot.state
        if state is None or not snapshot.events:
            raise RuntimeOperationError("RECOVERY_BLOCKED: paper journal is empty")
        if state.fixture_id != f"offline-paper-v1-{scenario.value.lower()}":
            raise RuntimeOperationError("RECOVERY_BLOCKED: paper journal fixture does not match")
        if state.session_id != f"offline-{scenario.value.lower()}-{run_id}":
            raise RuntimeOperationError("RECOVERY_BLOCKED: paper session identifier is not stable")
        if snapshot.events[0].event_type != "SESSION_OPENED":
            raise RuntimeOperationError("RECOVERY_BLOCKED: paper journal does not start with SESSION_OPENED")
        opening = json.loads(snapshot.events[0].payload_json)
        if (
            opening.get("fixture_id") != state.fixture_id
            or Decimal(str(opening.get("initial_cash"))) != state.initial_cash
            or opening.get("provenance") != SYNTHETIC_FIXTURE_LABEL
        ):
            raise RuntimeOperationError("RECOVERY_BLOCKED: paper opening identity is inconsistent")

        supported_events = {"SESSION_OPENED", "PAPER_DECISION", "PAPER_BUY_OPEN", "PAPER_SELL_CLOSE"}
        if any(event.event_type not in supported_events for event in snapshot.events):
            raise RuntimeOperationError("RECOVERY_BLOCKED: journal contains unsupported replay events")
        decision_events = [event for event in snapshot.events if event.event_type == "PAPER_DECISION"]
        if len(decision_events) > len(quotes):
            raise RuntimeOperationError("RECOVERY_BLOCKED: journal has more decisions than fixture quotes")

        fill_events = {
            event.command_id: event
            for event in snapshot.events
            if event.event_type in {"PAPER_BUY_OPEN", "PAPER_SELL_CLOSE"}
        }
        expected_fill_ids: set[str] = set()
        cash = state.initial_cash
        fees = Decimal(0)
        realized_pnl = Decimal(0)
        cost_basis = Decimal(0)
        position_quantity = Decimal(0)
        completed_round_trips = 0
        cursor = 0
        for event in decision_events:
            if cursor >= len(quotes):
                raise RuntimeOperationError("RECOVERY_BLOCKED: decision cursor exceeds fixture length")
            quote = quotes[cursor]
            payload = json.loads(event.payload_json)
            quote_time = quote.timestamp.isoformat(timespec="microseconds").replace("+00:00", "Z")
            if (
                payload.get("quote_id") != quote.quote_id
                or event.occurred_at_utc != quote_time
                or payload.get("source_identity") != source_identity
                or payload.get("provenance") != SYNTHETIC_FIXTURE_LABEL
            ):
                raise RuntimeOperationError("RECOVERY_BLOCKED: decision source or cursor identity differs")

            projection_index = next(
                (
                    index
                    for index, projected_event in enumerate(projection.events)
                    if projected_event.sequence == event.sequence
                ),
                None,
            )
            if projection_index is None or projection_index == 0:
                raise RuntimeOperationError("RECOVERY_BLOCKED: decision lacks a verified prior projection")
            prior_events = projection.events[:projection_index]
            if not prior_events or not prior_events[-1].actionable:
                raise RuntimeOperationError("RECOVERY_BLOCKED: prior decision boundary is non-actionable")
            prior_projection = PaperJournalProjectionSnapshot(
                PaperJournalProjectionStatus.AVAILABLE,
                prior_events[-1].state,
                prior_events,
            )
            action, reason_code, command, gate = _risk_gated_quote_decision(
                prior_projection,
                quote,
                position_open=position_quantity != 0,
                emergency_stop_latched=payload.get("reason_code") == PaperLoopReason.EMERGENCY_STOP_LATCHED.value,
                session_id=state.session_id,
                fixture_id=state.fixture_id,
                risk_inputs_factory=risk_inputs_factory,
            )
            if (
                action is PaperLoopAction.NO_TRADE
                and reason_code == PaperLoopReason.EMERGENCY_STOP_LATCHED.value
                and not emergency_stop_latched
            ):
                raise RuntimeOperationError("RECOVERY_BLOCKED: E-stop decision lacks a persisted latch")
            if (
                payload.get("risk_decision_identity") != gate.risk_decision_identity
                or payload.get("risk_decision") != gate.to_dict()
            ):
                raise RuntimeOperationError("RECOVERY_BLOCKED: persisted risk decision differs from replay")
            if payload.get("action") != action.value or payload.get("reason_code") != reason_code:
                raise RuntimeOperationError("RECOVERY_BLOCKED: persisted decision differs from fixture policy")
            expected_fill_id = command.intent.command_id if command is not None else None
            if payload.get("fill_command_id") != expected_fill_id:
                raise RuntimeOperationError("RECOVERY_BLOCKED: decision-to-fill identity differs")
            if command is not None:
                fill_event = fill_events.get(command.intent.command_id)
                if fill_event is None:
                    raise RuntimeOperationError("RECOVERY_BLOCKED: decision fill is missing from journal")
                expected_type = "PAPER_BUY_OPEN" if action is PaperLoopAction.BUY else "PAPER_SELL_CLOSE"
                if fill_event.event_type != expected_type or fill_event.session_id != state.session_id:
                    raise RuntimeOperationError("RECOVERY_BLOCKED: decision fill event type differs")
                try:
                    _verify_replayed_paper_command(
                        fill_event,
                        command,
                        session_id=state.session_id,
                        expected_event_type=expected_type,
                    )
                except RuntimeOperationError as exc:
                    raise RuntimeOperationError("RECOVERY_BLOCKED: decision fill does not match fixture") from exc
                expected_fill_ids.add(command.intent.command_id)
                notional = command.fill.quantity * command.fill.price
                fees += command.fill.fee
                if action is PaperLoopAction.BUY:
                    debit = notional + command.fill.fee
                    if debit > cash:
                        raise RuntimeOperationError("RECOVERY_BLOCKED: journal contains an unaffordable buy")
                    cash -= debit
                    position_quantity = command.fill.quantity
                    cost_basis = debit
                else:
                    credit = notional - command.fill.fee
                    cash += credit
                    realized_pnl += credit - cost_basis
                    position_quantity = Decimal(0)
                    cost_basis = Decimal(0)
                    completed_round_trips += 1
            cursor += 1

        if set(fill_events) != expected_fill_ids:
            raise RuntimeOperationError("RECOVERY_BLOCKED: journal has an orphan or duplicate fill identity")
        if (
            state.cash_balance != cash
            or state.fees_paid != fees
            or state.position_quantity != position_quantity
            or state.cost_basis != cost_basis
            or state.realized_pnl != realized_pnl
            or state.completed_round_trips != completed_round_trips
        ):
            raise RuntimeOperationError("RECOVERY_BLOCKED: reconstructed paper ledger differs from journal state")
        if cursor == len(quotes) and position_quantity != 0:
            raise RuntimeOperationError("RECOVERY_BLOCKED: completed fixture retains an open position")
        if position_quantity != 0 and cursor == 0:
            raise RuntimeOperationError("RECOVERY_BLOCKED: open position has no decision cursor")
        return cursor

    def _new_run(self) -> None:
        previous_journal = getattr(self, "_journal", None)
        if previous_journal is not None:
            previous_state = PaperJournal.read_only_snapshot(previous_journal.path).state
            if previous_state is None:
                raise RuntimeOperationError("RECOVERY_BLOCKED: current paper journal is unavailable")
            if previous_state.position_quantity != 0:
                raise RuntimeOperationError(
                    "RECOVERY_BLOCKED: cannot create a new run while the prior paper position is open"
                )
        run_id = uuid.uuid4().hex
        session_id = f"offline-{self.scenario.value.lower()}-{run_id}"
        fixture_id = f"offline-paper-v1-{self.scenario.value.lower()}"
        run_directory = self.sessions_root / run_id
        run_directory.mkdir()
        if _is_reparse_point(run_directory) or not run_directory.is_dir():
            raise RuntimeError("offline paper run directory is unsafe")
        database_path = run_directory / "paper.sqlite3"
        journal = PaperJournal(
            database_path,
            session_id=session_id,
            fixture_id=fixture_id,
            starting_cash=self.initial_cash_usdc,
        )
        with self._lock:
            self._run_id = run_id
            self._session_id = session_id
            self._fixture_id = fixture_id
            self._run_directory = run_directory.resolve(strict=True)
            self._journal = journal
            self._cursor = 0
            self._complete = False
            self._last_action = "NOT_STARTED"
            self._last_reason = "SYNTHETIC_FIXTURE_ONLY"
            self._recovery_status = "NEW_SESSION"
            self._recovered_from_cursor = 0

    def start(self) -> None:
        with self._control_lock:
            if self.supervisor.status()["emergency_stop_latched"] is True:
                raise RuntimeOperationError("Emergency Stop is latched; Start is blocked")
            if self._complete:
                raise RuntimeOperationError(
                    "this replay is complete; use Restart for a fresh isolated run"
                )
            self.supervisor.start()

    def pause(self) -> None:
        with self._control_lock:
            self.supervisor.pause()

    def resume(self) -> None:
        with self._control_lock:
            self.supervisor.resume()

    def stop(self) -> None:
        with self._control_lock:
            self.supervisor.stop()

    def restart(self) -> None:
        with self._control_lock:
            self.supervisor.restart()

    def emergency_stop(self) -> None:
        with self._control_lock:
            self.supervisor.emergency_stop()

    def status(self, *, include_paper_decision_trace: bool = True) -> dict[str, object]:
        with self._control_lock:
            status, _ = self._status_with_event_window(
                include_paper_decision_trace=include_paper_decision_trace
            )
            return status

    def _status_with_event_window(
        self,
        *,
        include_paper_decision_trace: bool = True,
    ) -> tuple[dict[str, object], RuntimeEventWindow | None]:
        """Build runtime status and decision trace from one persisted event window."""
        with self._lock:
            session_id = self._session_id
            scenario = self.scenario.value
            cursor = self._cursor
            complete = self._complete
            action = self._last_action
            reason = self._last_reason
            journal_path = str(self._journal.path)
        try:
            event_window = self.supervisor.recent_event_window(limit=200)
        except RuntimeStoreError:
            event_window = None
        if event_window is None:
            event_history_metadata: Mapping[str, object] = {
                "event_window_limit": 200,
                "total_event_count": None,
                "history_truncated": None,
                "availability": "UNAVAILABLE",
                "counting_scope": (
                    "All rows in this runtime-safety database's runtime_events table; "
                    "not paper-journal events and not a per-run count."
                ),
                "completeness": "UNKNOWN",
            }
        else:
            event_history_metadata = event_window.metadata()
        status = self.supervisor.status()
        trace: list[dict[str, str]] = []
        paper_snapshot = None
        if include_paper_decision_trace:
            try:
                paper_snapshot = PaperJournal.read_only_snapshot(Path(journal_path))
            except (OSError, PaperJournalError):
                paper_snapshot = None
        if paper_snapshot is not None and paper_snapshot.status == "AVAILABLE":
            for event in paper_snapshot.events:
                if event.event_type != "PAPER_DECISION" or event.session_id != session_id:
                    continue
                try:
                    decision = json.loads(event.payload_json)
                except json.JSONDecodeError:
                    continue
                if isinstance(decision, dict):
                    trace.append(
                        {
                            "occurred_at_utc": event.occurred_at_utc,
                            "quote_time_utc": event.occurred_at_utc,
                            "quote_id": str(decision.get("quote_id", "")),
                            "action": str(decision.get("action", "")),
                            "reason_code": str(decision.get("reason_code", "")),
                            "provenance": str(decision.get("provenance", "")),
                            "source_identity": str(decision.get("source_identity", "")),
                            "decision_id": event.command_id,
                            "event_hash": event.event_hash,
                            "journal_sequence": str(event.sequence),
                        }
                    )
        if not include_paper_decision_trace:
            decision_history_status = "NOT_REQUESTED_FOR_TERMINAL_JOURNAL_VIEW"
        elif trace:
            decision_history_status = "AVAILABLE_HASH_LINKED_PAPER_JOURNAL"
        elif event_window is None:
            decision_history_status = "UNKNOWN_HISTORY_COMPLETENESS"
        elif event_window.history_truncated:
            decision_history_status = "UNKNOWN_HISTORY_WINDOW_TRUNCATED"
        elif paper_snapshot is not None and paper_snapshot.status == "AVAILABLE":
            decision_history_status = "NO_DECISIONS_RECORDED_YET"
        else:
            decision_history_status = "UNKNOWN_PAPER_JOURNAL_HISTORY_UNAVAILABLE"
        status.update(
            {
                "mode": "OFFLINE_PAPER",
                "paper_state": f"PAPER_{status['state']}",
                "emergency_stop_state": (
                    "EMERGENCY_STOP_LATCHED"
                    if status["emergency_stop_latched"] is True
                    else "EMERGENCY_STOP_NOT_LATCHED"
                ),
                "paper_authority": "NO_TRADE",
                "market_data_source": "SYNTHETIC_FIXTURE",
                "market_data_source_identity": _SOURCE_IDENTITY,
                "paper_fixture_source_identity": self._fixture_source_identity,
                "market_data_status": "SYNTHETIC_FIXTURE_REPLAY",
                "market_data_index_price": None,
                "market_data_sample_count": cursor,
                "market_data_age_seconds": None,
                "scenario": scenario,
                "initial_cash_usdc": format(self.initial_cash_usdc, "f"),
                "canonical_capital_tier": "UNKNOWN",
                "canonical_capital_tier_reason": (
                    "Canonical tiers are USD-denominated; no USDC/USD conversion is "
                    "configured. No risk budget is inferred."
                ),
                "session_id": session_id,
                "run_id": self._run_id,
                "journal_path": journal_path,
                "paper_recovery": {
                    "status": self._recovery_status,
                    "restored_quote_cursor": self._recovered_from_cursor,
                    "source_identity": self._fixture_source_identity,
                },
                "paper_replay": {
                    "processed_quotes": cursor,
                    "total_quotes": len(self._quotes),
                    "complete": complete,
                    "active": (
                        status["state"] == "RUNNING"
                        and not complete
                        and status["emergency_stop_latched"] is not True
                    ),
                    "status": self._replay_status(
                        str(status["state"]),
                        complete,
                        status["emergency_stop_latched"] is True,
                    ),
                    "last_action": action,
                    "last_reason_code": reason,
                    "provenance": SYNTHETIC_FIXTURE_LABEL,
                },
                "decision_trace": trace,
                "decision_history_status": decision_history_status,
                "runtime_event_history": event_history_metadata,
                "control_availability": self._control_availability(
                    str(status["state"]),
                    status["emergency_stop_latched"] is True,
                    complete,
                ),
            }
        )
        status["model_evaluation"]["source"] = "SYNTHETIC_FIXTURE"  # type: ignore[index]
        return status, event_window

    @staticmethod
    def _replay_status(state: str, complete: bool, latched: bool) -> str:
        if complete:
            return "REPLAY_COMPLETED"
        if latched:
            return "REPLAY_STOPPED_E_STOP_LATCHED"
        if state == "RUNNING":
            return "REPLAY_ACTIVE"
        if state == "PAUSED":
            return "REPLAY_PAUSED"
        if state in {"STARTING", "STOPPING", "DEGRADED"}:
            return f"REPLAY_{state}"
        return "REPLAY_STOPPED"

    @staticmethod
    def _control_availability(
        state: str, latched: bool, complete: bool
    ) -> dict[str, dict[str, object]]:
        enabled = {
            "start": state == "STOPPED" and not complete and not latched,
            "pause": state == "RUNNING" and not latched,
            "resume": state == "PAUSED" and not latched,
            "stop": state in {"STARTING", "RUNNING", "PAUSED", "DEGRADED"},
            "restart": state != "STOPPING" and not latched,
            "emergency-stop": not latched,
        }
        stopped_reason = (
            "Paper replay is already stopped. Use Ctrl+C in the launcher terminal "
            "to shut down the server."
        )
        reasons = {
            "start": (
                "Replay is complete; use Restart for a fresh isolated run."
                if complete
                else f"Start is unavailable while paper runtime is {state}."
            ),
            "pause": "Pause is available only while paper replay is running.",
            "resume": "Resume is available only while paper replay is paused.",
            "stop": (
                stopped_reason
                if state == "STOPPED"
                else "Stop halts paper decisions; the local dashboard server remains online."
            ),
            "restart": f"Restart is unavailable while paper runtime is {state}.",
            "emergency-stop": "Emergency Stop is already latched.",
        }
        if latched:
            reasons.update(
                {
                    "start": (
                        "Emergency Stop is latched; new paper exposure and "
                        "future starts are blocked."
                    ),
                    "pause": "Emergency Stop is latched; paper replay is stopped.",
                    "resume": "Emergency Stop is latched; paper replay is stopped.",
                    "stop": (
                        stopped_reason
                        if state == "STOPPED"
                        else "Emergency Stop latched; the local dashboard server remains online."
                    ),
                    "restart": "Emergency Stop is latched; future starts are blocked.",
                }
            )
        return {
            action: {
                "enabled": allowed,
                "reason": reasons[action]
                if not allowed
                else "Available for the current paper runtime state.",
            }
            for action, allowed in enabled.items()
        }

    def read_synthetic_paper_journal(self) -> tuple[dict[str, object], PaperJournalSnapshot]:
        with self._control_lock:
            runtime_status = self.status()
            with self._lock:
                snapshot = PaperJournal.read_only_snapshot(self._journal.path)
            return runtime_status, snapshot

    def read_control_room(self) -> ControlRoomReadModel:
        """Return the bounded local operator view without mutating runtime or journal state."""
        with self._control_lock:
            runtime_status, event_window = self._status_with_event_window()
            return self._control_room_adapter.read(
                runtime_status,
                event_window.events if event_window is not None else [],
            )

    def recent_errors(self, limit: int = 50) -> list[dict[str, str]]:
        return self.supervisor.recent_errors(limit)

    def _run_fixture(self) -> None:
        while True:
            if not self.supervisor.wait_for_offline_paper_step(self.pace_seconds):
                return
            with self._lock:
                if self._cursor >= len(self._quotes):
                    self._complete = True
                    break
                index = self._cursor
                quote = self._quotes[index]
                session_id = self._session_id
                fixture_id = self._fixture_id
                journal = self._journal
            projection = PaperJournal.read_only_projection(journal.path)
            state = projection.final_state
            if state is None or not projection.actionable:
                raise RuntimeOperationError("offline paper journal has no opening state")
            runtime = self.supervisor.status()
            action, reason_code, command, gate = _risk_gated_quote_decision(
                projection,
                quote,
                position_open=state.position_quantity != 0,
                emergency_stop_latched=runtime["emergency_stop_latched"] is True,
                session_id=session_id,
                fixture_id=fixture_id,
                risk_inputs_factory=self._risk_inputs_factory,
            )
            try:
                result = self.supervisor.process_offline_paper_decision(
                    journal=journal,
                    command=command,
                    session_id=session_id,
                    quote_id=quote.quote_id,
                    action=action.value,
                    reason_code=reason_code,
                    fixture_source_identity=self._fixture_source_identity,
                    risk_decision_identity=gate.risk_decision_identity,
                    risk_decision=gate.to_dict(),
                    quote_time_utc=quote.timestamp,
                )
            except RuntimeOperationError:
                current = self.supervisor.status()
                if (
                    current["state"] in {"PAUSED", "STOPPING", "STOPPED"}
                    or current["emergency_stop_latched"] is True
                ):
                    continue
                raise
            if command is not None and result is None:
                raise RuntimeOperationError("offline paper command was not journaled")
            with self._lock:
                self._cursor += 1
                self._last_action = action.value
                self._last_reason = reason_code
                finished = self._cursor == len(self._quotes)
                if finished:
                    self._complete = True
            if finished:
                break
        with self._lock:
            self._complete = True
        self.supervisor.stop()

    def close(self) -> None:
        self.stop()


__all__ = ["OfflinePaperApplication"]
