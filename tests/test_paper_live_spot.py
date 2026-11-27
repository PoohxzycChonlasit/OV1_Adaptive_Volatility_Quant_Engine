from __future__ import annotations

import hashlib
import json
import time
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from ov1.accounting.spot_paper_journal import (
    SpotPaperJournal,
    SpotPaperJournalIntegrityError,
)
from ov1.domain.enums import OrderSide
from ov1.execution.spot_paper import (
    PaperSpotExecutionRejected,
    simulate_spot_market_order,
)
from ov1.market.binance_spot_public import (
    BinanceSpotDataError,
    BinanceSpotPublicClient,
    PUBLIC_BASE_URL,
)
from ov1.runtime.paper_live_spot import (
    PaperLiveConfig,
    PaperLiveConfigurationError,
    create_emergency_stop,
    run_paper_session,
)
from ov1.strategies.ethusdt_spot_ema_baseline import (
    STRATEGY_CONTRACT_SHA256,
    STRATEGY_ID,
    assess_long_buy_risk,
    evaluate_strategy,
)

D = Decimal


def _payloads(*, server_time_ms: int | None = None, closes: list[str] | None = None, price: str = "3501.00") -> dict[str, object]:
    now = server_time_ms or int(time.time() * 1000)
    interval = 5 * 60 * 1000
    latest_open = (now // interval - 1) * interval
    candle_closes = closes or [price] * 100
    if len(candle_closes) != 100:
        raise ValueError("fixture requires exactly 100 completed candle closes")
    first_open = latest_open - 99 * interval
    klines = []
    for index, close in enumerate([*candle_closes, candle_closes[-1]]):
        open_time = first_open + index * interval
        klines.append([
            open_time,
            close,
            close,
            close,
            close,
            "10.0",
            open_time + interval - 1,
            "0",
            1,
            "0",
            "0",
            "0",
        ])
    ask = D(price)
    bid = ask - D("1")
    return {
        "/api/v3/exchangeInfo": {
            "symbols": [
                {
                    "symbol": "ETHUSDT",
                    "status": "TRADING",
                    "baseAsset": "ETH",
                    "quoteAsset": "USDT",
                    "isSpotTradingAllowed": True,
                    "orderTypes": ["LIMIT", "MARKET"],
                    "filters": [
                        {"filterType": "PRICE_FILTER", "tickSize": "0.01"},
                        {
                            "filterType": "LOT_SIZE",
                            "minQty": "0.0001",
                            "maxQty": "1000",
                            "stepSize": "0.0001",
                        },
                        {
                            "filterType": "MARKET_LOT_SIZE",
                            "minQty": "0.0001",
                            "maxQty": "1000",
                            "stepSize": "0.0001",
                        },
                        {"filterType": "MIN_NOTIONAL", "minNotional": "5", "applyToMarket": True, "avgPriceMins": 5},
                    ],
                }
            ]
        },
        "/api/v3/depth": {
            "lastUpdateId": 987654,
            "bids": [[str(bid), "1.0"], [str(bid - D("1")), "2.0"]],
            "asks": [[str(ask), "0.5"], [str(ask + D("1")), "1.0"]],
        },
        "/api/v3/trades": [{"price": price, "qty": "0.2", "time": now - 500}],
        "/api/v3/ticker/24hr": {
            "symbol": "ETHUSDT",
            "lastPrice": price,
            "volume": "1234.5",
            "quoteVolume": "4321000.00",
            "closeTime": now - 500,
        },
        "/api/v3/time": {"serverTime": now},
        "/api/v3/avgPrice": {"mins": 5, "price": price, "closeTime": now - 500},
        "/api/v3/klines": klines,
    }


class _MockBinance:
    def __init__(self, *, fail_route: str | None = None, payloads: dict[str, object] | None = None) -> None:
        self.requests: list[httpx.Request] = []
        self.payloads = payloads or _payloads()
        self.fail_route = fail_route

        def handler(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            assert request.method == "GET"
            assert request.url.scheme == "https"
            assert request.url.host == "data-api.binance.vision"
            if request.url.path == "/api/v3/avgPrice":
                assert request.url.params.get("symbol") == "ETHUSDT"
            if request.url.path == self.fail_route:
                body = json.dumps({"code": -1003, "msg": "rate limited"}).encode()
                return httpx.Response(
                    429,
                    headers={"content-type": "application/json"},
                    stream=httpx.ByteStream(body),
                )
            body = self.payloads[request.url.path]
            return httpx.Response(
                200,
                headers={"content-type": "application/json"},
                stream=httpx.ByteStream(json.dumps(body).encode()),
            )

        self.http = httpx.Client(transport=httpx.MockTransport(handler), trust_env=False)
        self.client = BinanceSpotPublicClient(client=self.http)

    def close(self) -> None:
        self.http.close()


def _config(**overrides: str) -> PaperLiveConfig:
    from ov1.runtime.paper_live_spot import DEFAULTS

    env = dict(DEFAULTS)
    env.update(overrides)
    return PaperLiveConfig.from_env(env)


def _snapshot() -> Any:
    mock = _MockBinance()
    try:
        return mock.client.fetch_snapshot()
    finally:
        mock.close()


def test_config_defaults_strict_flags_and_live_guard() -> None:
    config = _config()
    assert config.market == "BINANCE_SPOT"
    assert config.symbol == "ETHUSDT"
    assert config.initial_cash == D("100")
    assert config.max_cycles == 1
    assert config.raw_capture_enabled is False
    assert config.telegram_enabled is False
    assert config.paper_live_enabled is False

    capture = _config(OV1_MARKET_DATA_CAPTURE_ENABLED="true")
    assert capture.raw_capture_enabled is True
    with pytest.raises(PaperLiveConfigurationError):
        _config(OV1_PAPER_LIVE_ENABLED="true")
    with pytest.raises(PaperLiveConfigurationError):
        _config(OV1_LIVE_TRADING_ENABLED="true")
    with pytest.raises(PaperLiveConfigurationError):
        _config(OV1_OWNER_LIVE_AUTHORIZED="true")
    with pytest.raises(PaperLiveConfigurationError):
        _config(OV1_MARKET_DATA_CAPTURE_ENABLED="yes")
    with pytest.raises(PaperLiveConfigurationError):
        _config(OV1_PAPER_MAX_CYCLES="11")
    with pytest.raises(PaperLiveConfigurationError):
        _config(OV1_PAPER_INITIAL_CASH="NaN")


def test_public_client_reads_bounded_allowlisted_gets_and_normalizes_units() -> None:
    mock = _MockBinance()
    try:
        snapshot = mock.client.fetch_snapshot()
        assert mock.client.request_count == 7
        assert [request.url.path for request in mock.requests] == [
            "/api/v3/exchangeInfo",
            "/api/v3/depth",
            "/api/v3/trades",
            "/api/v3/ticker/24hr",
            "/api/v3/time",
            "/api/v3/avgPrice",
            "/api/v3/klines",
        ]
        assert all(request.url.host == "data-api.binance.vision" for request in mock.requests)
        assert all(request.headers.get("x-mbx-apikey") is None for request in mock.requests)
        assert snapshot.rules.price_tick_quote_per_base == D("0.01")
        assert snapshot.rules.market_quantity_step_base == D("0.0001")
        assert snapshot.rules.min_notional_quote == D("5")
        assert snapshot.best_bid.price_quote_per_base == D("3500.00")
        assert snapshot.best_ask.price_quote_per_base == D("3501.00")
        assert snapshot.latest_trade_price == D("3501.00")
        assert snapshot.volume_24h_base == D("1234.5")
        assert snapshot.market_freshness_status == "FRESH"
        assert snapshot.book_time_quality.startswith("LOCAL_REQUEST_ARRIVAL_ONLY")
        assert len(snapshot.request_receipts) == 7
        assert len(snapshot.candles_5m) == 100
        assert snapshot.candles_5m[-1].close_time_ms < snapshot.exchange_server_time_ms
        assert snapshot.market_reference_price == D("3501.00")
        assert all(item.status_code == 200 and item.response_sha256 for item in snapshot.request_receipts)
        assert snapshot.to_dict()["price_unit"] == "USDT_PER_ETH"
    finally:
        mock.close()


def test_missing_exchange_filters_fail_before_following_requests() -> None:
    payloads = _payloads()
    exchange = payloads["/api/v3/exchangeInfo"]
    assert isinstance(exchange, dict)
    symbol = exchange["symbols"][0]
    symbol["filters"] = [item for item in symbol["filters"] if item["filterType"] != "MARKET_LOT_SIZE"]
    mock = _MockBinance(payloads=payloads)
    try:
        with pytest.raises(BinanceSpotDataError, match="MARKET_LOT_SIZE") as error:
            mock.client.fetch_snapshot()
        assert mock.client.request_count == 1
        assert len(error.value.receipts) == 1
        assert error.value.receipts[0].status_code == 200
    finally:
        mock.close()


def test_zero_market_lot_filter_falls_back_to_general_lot_constraints() -> None:
    payloads = _payloads()
    exchange = payloads["/api/v3/exchangeInfo"]
    assert isinstance(exchange, dict)
    symbol = exchange["symbols"][0]
    for item in symbol["filters"]:
        if item["filterType"] == "MARKET_LOT_SIZE":
            item.update({"minQty": "0", "maxQty": "0", "stepSize": "0"})
    mock = _MockBinance(payloads=payloads)
    try:
        snapshot = mock.client.fetch_snapshot()
        assert snapshot.rules.market_lot_filter_active is False
        assert snapshot.rules.market_min_quantity_base == snapshot.rules.min_quantity_base
        assert snapshot.rules.market_max_quantity_base == snapshot.rules.max_quantity_base
        assert snapshot.rules.market_quantity_step_base == snapshot.rules.quantity_step_base
        assert "LOT_SIZE_FALLBACK" in snapshot.to_dict()["trading_rules"]["market_quantity_rule_source"]
    finally:
        mock.close()


def test_stale_trade_crossed_book_and_http_failure_reject_without_retry() -> None:
    stale = _payloads(server_time_ms=1_800_000_000_000)
    stale["/api/v3/trades"] = [{"price": "3501", "qty": "0.2", "time": 1_799_999_900_000}]
    mock = _MockBinance(payloads=stale)
    try:
        with pytest.raises(BinanceSpotDataError, match="stale"):
            mock.client.fetch_snapshot()
        assert mock.client.request_count == 5
    finally:
        mock.close()

    crossed = _payloads()
    depth = crossed["/api/v3/depth"]
    depth["bids"] = [["3501.00", "1"]]
    mock = _MockBinance(payloads=crossed)
    try:
        with pytest.raises(BinanceSpotDataError, match="crossed"):
            mock.client.fetch_snapshot()
        assert mock.client.request_count == 2
    finally:
        mock.close()

    mock = _MockBinance(fail_route="/api/v3/depth")
    try:
        with pytest.raises(BinanceSpotDataError, match="HTTP 429") as error:
            mock.client.fetch_snapshot()
        assert mock.client.request_count == 2
        assert len(mock.requests) == 2
        assert [item.status_code for item in error.value.receipts] == [200, 429]
    finally:
        mock.close()


def test_redirect_is_not_followed_and_byte_limit_stops_stream() -> None:
    calls: list[str] = []

    def redirect_handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return httpx.Response(302, headers={"location": f"{PUBLIC_BASE_URL}/api/v3/time"})

    http = httpx.Client(transport=httpx.MockTransport(redirect_handler), follow_redirects=False)
    client = BinanceSpotPublicClient(client=http)
    try:
        with pytest.raises(BinanceSpotDataError, match="HTTP 302") as error:
            client.fetch_snapshot()
        assert calls == ["/api/v3/exchangeInfo"]
        assert client.request_count == 1
        assert error.value.receipts[0].status_code == 302
    finally:
        http.close()

    def oversized_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            stream=httpx.ByteStream(b"x" * (512 * 1024 + 1)),
        )

    http = httpx.Client(transport=httpx.MockTransport(oversized_handler), trust_env=False)
    client = BinanceSpotPublicClient(client=http)
    try:
        with pytest.raises(BinanceSpotDataError, match="byte limit"):
            client.fetch_snapshot()
        assert client.request_count == 1
        assert len(client.receipts) == 1
        assert client.receipts[0].response_body_bytes <= 512 * 1024 + 4096
    finally:
        http.close()


def test_paper_fill_uses_visible_depth_fees_slippage_and_filters() -> None:
    snapshot = _snapshot()
    fill = simulate_spot_market_order(
        snapshot,
        side=OrderSide.BUY,
        quantity_base=D("0.01"),
        fee_bps=D("10"),
        slippage_bps=D("5"),
        available_cash_quote=D("100"),
    )
    assert fill.raw_book_notional_quote == D("35.0100")
    assert fill.modeled_slippage_quote == D("0.0175050")
    assert fill.modeled_fee_quote == D("0.0350275050")
    assert fill.cash_debit_quote == D("35.0625325050")
    assert fill.cash_credit_quote == 0
    assert fill.visible_depth_levels_used == 1
    assert fill.execution_source == "VISIBLE_PUBLIC_BOOK_WITH_EXPLICIT_SLIPPAGE"
    assert fill.to_dict()["is_exchange_fill"] is False

    with pytest.raises(PaperSpotExecutionRejected, match="INSUFFICIENT_VISIBLE_DEPTH"):
        simulate_spot_market_order(
            snapshot,
            side=OrderSide.BUY,
            quantity_base=D("2"),
            fee_bps=D("10"),
            slippage_bps=D("5"),
        )
    with pytest.raises(PaperSpotExecutionRejected, match="STEP_MISMATCH"):
        simulate_spot_market_order(
            snapshot,
            side=OrderSide.BUY,
            quantity_base=D("0.00015"),
            fee_bps=D("10"),
            slippage_bps=D("5"),
        )
    with pytest.raises(PaperSpotExecutionRejected, match="INSUFFICIENT_AVAILABLE_QUOTE_CASH"):
        simulate_spot_market_order(
            snapshot,
            side=OrderSide.BUY,
            quantity_base=D("0.01"),
            fee_bps=D("10"),
            slippage_bps=D("5"),
            available_cash_quote=D("1"),
        )
    with pytest.raises(PaperSpotExecutionRejected, match="MARKET_DATA_NOT_FRESH"):
        simulate_spot_market_order(
            replace(snapshot, market_freshness_status="STALE"),
            side=OrderSide.BUY,
            quantity_base=D("0.01"),
            fee_bps=D("10"),
            slippage_bps=D("5"),
        )


def test_spot_journal_entry_exit_restart_and_idempotency(tmp_path: Path) -> None:
    snapshot = _snapshot()
    path = tmp_path / "spot.jsonl"
    journal = SpotPaperJournal(path=path, session_id="fixture-spot-1", starting_cash=D("100"))
    buy = simulate_spot_market_order(
        snapshot,
        side=OrderSide.BUY,
        quantity_base=D("0.01"),
        fee_bps=D("10"),
        slippage_bps=D("5"),
        available_cash_quote=D("100"),
    )
    assert journal.record_fill(intent_id="entry-1", fill=buy) is True
    assert journal.record_fill(intent_id="entry-1", fill=buy) is False
    assert journal.snapshot.available_cash == D("100") - buy.cash_debit_quote
    assert journal.snapshot.base_quantity == D("0.01")
    assert journal.snapshot.fees_paid_quote == buy.modeled_fee_quote

    journal = SpotPaperJournal.open_existing(path=path)
    assert journal.snapshot.base_quantity == D("0.01")
    assert journal.snapshot.fill_count == 1
    sell = simulate_spot_market_order(
        snapshot,
        side=OrderSide.SELL,
        quantity_base=D("0.01"),
        fee_bps=D("10"),
        slippage_bps=D("5"),
        available_base_quantity=journal.snapshot.base_quantity,
    )
    assert journal.record_fill(intent_id="exit-1", fill=sell) is True
    state = journal.snapshot
    assert state.base_quantity == 0
    assert state.available_cash == D("100") - buy.cash_debit_quote + sell.cash_credit_quote
    assert state.realized_pnl_quote == sell.cash_credit_quote - buy.cash_debit_quote
    assert state.equity_quote == state.available_cash
    assert state.fill_count == 2

    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 3
    loaded = SpotPaperJournal.from_jsonl("\n".join(lines))
    assert loaded.snapshot == state
    tampered = json.loads(lines[-1])
    tampered["payload"]["cash_credit_quote"] = "999"
    with pytest.raises(SpotPaperJournalIntegrityError, match="hash mismatch"):
        SpotPaperJournal.from_jsonl("\n".join([*lines[:-1], json.dumps(tampered)]))


def test_cycle_decision_rejection_stop_and_replay_are_durable(tmp_path: Path) -> None:
    path = tmp_path / "cycle.jsonl"
    journal = SpotPaperJournal(path=path, session_id="cycle-session", starting_cash=D("100"))
    observation = {"observation_id": "a" * 64, "source": "fixture"}
    assert journal.record_cycle(
        cycle_id="cycle-a",
        reason="NO_COMPATIBLE_EXPLICIT_SPOT_STRATEGY_CONTRACT",
        observation=observation,
        mark_price_quote_per_base=D("3500"),
    ) is True
    assert journal.record_cycle(
        cycle_id="cycle-a",
        reason="NO_COMPATIBLE_EXPLICIT_SPOT_STRATEGY_CONTRACT",
        observation=observation,
        mark_price_quote_per_base=D("3500"),
    ) is False
    assert journal.record_rejection(intent_id="intent-1", reason="INSUFFICIENT_VISIBLE_DEPTH") is True
    assert journal.snapshot.cycle_count == 1
    assert journal.snapshot.rejection_count == 1
    assert journal.snapshot.equity_quote == D("100")
    assert journal.snapshot.drawdown_fraction == D("0")
    assert journal.emergency_stop() is True
    assert journal.emergency_stop() is False
    with pytest.raises(SpotPaperJournalIntegrityError, match="emergency stop"):
        journal.record_cycle(
            cycle_id="cycle-b",
            reason="NO_COMPATIBLE_EXPLICIT_SPOT_STRATEGY_CONTRACT",
            observation=None,
            mark_price_quote_per_base=None,
        )
    reopened = SpotPaperJournal.open_existing(path=path)
    assert reopened.snapshot.emergency_stop_latched is True
    assert reopened.snapshot.cycle_count == 1


def test_bounded_public_cycle_runs_frozen_strategy_and_capture_toggle(tmp_path: Path) -> None:
    config = _config()
    mock = _MockBinance()
    try:
        report = run_paper_session(
            config=config,
            data_dir=tmp_path / "external-evidence",
            client_factory=lambda: mock.client,
        )
        assert report["delivery_status"] == "REAL_PUBLIC_STRATEGY_EVALUATION_COMPLETED"
        assert report["strategy_contract"]["strategy_id"] == STRATEGY_ID
        assert report["strategy_contract"]["contract_sha256"] == STRATEGY_CONTRACT_SHA256
        assert report["decision"]["action"] == "NO_TRADE"
        assert report["decision"]["reason"] == "NO_ENTRY_CROSSOVER"
        assert report["decision"]["no_alpha_or_profitability_claim"] is True
        assert report["private_api_attempts"] == 0
        assert report["exchange_order_attempts"] == 0
        assert report["live_trading_enabled"] is False
        assert report["owner_live_authorized"] is False
        assert report["resource_metrics"]["public_get_requests"] == 7
        assert report["resource_metrics"]["request_retries"] == 0
        assert report["paper_account"]["starting_paper_cash"] == "100"
        assert report["paper_account"]["available_cash"] == "100"
        assert report["paper_account"]["asset_quantity"] == "0"
        assert report["paper_account"]["last_decision"] == "NO_TRADE"
        assert report["risk_policy_verdict"] == "RISK_POLICY_BLOCKED"
        assert report["risk_contract_result"]["permitted"] is False
        assert report["risk_contract_result"]["reason"] == "RISK_POLICY_BLOCKED"
        assert report["paper_account"]["paper_fill_count"] == 0
        run_dir = Path(report["evidence_dir"])
        assert (Path(report["journal_path"])).exists()
        assert (run_dir / "paper_live_report.json").exists()
        assert not (run_dir / "raw").exists()
        assert hashlib.sha256((run_dir / "paper_live_report.json").read_bytes()).hexdigest() == Path(
            run_dir / "paper_live_report.sha256"
        ).read_text(encoding="ascii").split()[0]
    finally:
        mock.close()

    config = _config(OV1_MARKET_DATA_CAPTURE_ENABLED="true")
    mock = _MockBinance()
    try:
        report = run_paper_session(
            config=config,
            data_dir=tmp_path / "raw-capture-evidence",
            client_factory=lambda: mock.client,
        )
        assert report["raw_market_data_capture_enabled"] is True
        raw_files = list((Path(report["evidence_dir"]) / "raw").glob("*.json"))
        assert len(raw_files) == 7
        assert sum(item.stat().st_size for item in raw_files) <= 2 * 1024 * 1024
    finally:
        mock.close()


def test_frozen_ema_strategy_completes_entry_exit_restart_and_accounting(tmp_path: Path) -> None:
    now = int(time.time() * 1000)
    entry_closes = ["1000"] * 80 + ["900"] * 19 + ["1300"]
    entry_payloads = _payloads(server_time_ms=now, closes=entry_closes, price="1000")
    filters = entry_payloads["/api/v3/exchangeInfo"]["symbols"][0]["filters"]  # type: ignore[index]
    for item in filters:
        if item["filterType"] == "MIN_NOTIONAL":
            item["minNotional"] = "1"

    first = _MockBinance(payloads=entry_payloads)
    try:
        entry_report = run_paper_session(
            config=_config(),
            data_dir=tmp_path / "lifecycle",
            client_factory=lambda: first.client,
        )
    finally:
        first.close()
    assert entry_report["decision"]["action"] == "ENTER_LONG"
    assert entry_report["exchange_order_attempts"] == 0
    assert entry_report["private_api_attempts"] == 0
    assert entry_report["paper_account"]["paper_fill_count"] == 1
    assert D(entry_report["paper_account"]["asset_quantity"]) > 0
    assert D(entry_report["risk_contract_result"]["maximum_possible_loss_quote"]) <= D("5")
    assert entry_report["strategy_contract"]["contract_sha256"] == STRATEGY_CONTRACT_SHA256

    journal_path = Path(entry_report["journal_path"])
    recovered = SpotPaperJournal.open_existing(path=journal_path)
    original_quantity = recovered.snapshot.base_quantity
    assert recovered.snapshot.strategy_position is not None
    assert recovered.snapshot.strategy_position["strategy_id"] == STRATEGY_ID

    duplicate = _MockBinance(payloads=entry_payloads)
    try:
        duplicate_report = run_paper_session(
            config=_config(),
            data_dir=tmp_path / "lifecycle",
            client_factory=lambda: duplicate.client,
        )
    finally:
        duplicate.close()
    assert duplicate_report["decision"]["reason"] == "DUPLICATE_CANDLE_INTENT_SUPPRESSED"
    assert duplicate_report["paper_account"]["paper_fill_count"] == 1
    assert D(duplicate_report["paper_account"]["asset_quantity"]) == original_quantity

    exit_closes = entry_closes[1:] + ["900"]
    exit_payloads = _payloads(
        server_time_ms=now + 5 * 60 * 1000 + 2_000,
        closes=exit_closes,
        price="900",
    )
    exit_filters = exit_payloads["/api/v3/exchangeInfo"]["symbols"][0]["filters"]  # type: ignore[index]
    for item in exit_filters:
        if item["filterType"] == "MIN_NOTIONAL":
            item["minNotional"] = "1"
    final = _MockBinance(payloads=exit_payloads)
    try:
        exit_report = run_paper_session(
            config=_config(),
            data_dir=tmp_path / "lifecycle",
            client_factory=lambda: final.client,
        )
    finally:
        final.close()
    assert exit_report["decision"]["action"] == "EXIT_LONG"
    assert exit_report["cycles"][0]["strategy_signal"]["reason"] == "CLOSE_AT_OR_BELOW_STOP"
    assert exit_report["cycles"][0]["paper_fill"]["side"] == OrderSide.SELL.value
    assert D(exit_report["paper_account"]["asset_quantity"]) == 0
    assert D(exit_report["paper_account"]["cost_basis_quote"]) == 0
    assert exit_report["paper_account"]["paper_fill_count"] == 2
    assert D(exit_report["paper_account"]["fees_paid_quote"]) > 0
    assert D(exit_report["paper_account"]["realized_pnl_quote"]) < 0
    assert D(exit_report["net_paper_pnl_quote"]) == D(exit_report["paper_account"]["available_cash"]) - D("100")
    assert exit_report["exchange_order_attempts"] == 0
    assert exit_report["private_api_attempts"] == 0


def test_crossover_entry_is_rejected_when_exchange_minimum_breaks_risk_cap(tmp_path: Path) -> None:
    closes = ["3501"] * 80 + ["3000"] * 19 + ["4000"]
    mock = _MockBinance(payloads=_payloads(closes=closes, price="3501"))
    try:
        report = run_paper_session(
            config=_config(),
            data_dir=tmp_path / "risk-blocked",
            client_factory=lambda: mock.client,
        )
    finally:
        mock.close()
    assert report["cycles"][0]["strategy_signal"]["action"] == "ENTER_LONG"
    assert report["decision"]["action"] == "RISK_REJECTED"
    assert report["risk_policy_verdict"] == "RISK_POLICY_BLOCKED"
    assert D(report["risk_contract_result"]["minimum_eligible_order_debit_quote"]) > D("5")
    assert report["paper_account"]["paper_fill_count"] == 0
    assert report["paper_account"]["order_rejection_count"] == 1
    assert report["exchange_order_attempts"] == 0


def test_public_cycle_does_not_trade_on_incomplete_or_gapped_candles() -> None:
    now = int(time.time() * 1000)
    payloads = _payloads(server_time_ms=now)
    klines = payloads["/api/v3/klines"]
    assert isinstance(klines, list)
    klines.pop(-2)
    mock = _MockBinance(payloads=payloads)
    try:
        with pytest.raises(BinanceSpotDataError, match="fewer than 100 completed 5-minute candles"):
            mock.client.fetch_snapshot()
    finally:
        mock.close()

    payloads = _payloads(server_time_ms=now)
    klines = payloads["/api/v3/klines"]
    assert isinstance(klines, list)
    interval = 5 * 60 * 1000
    first_open = klines[0][0]
    klines.pop(20)
    klines.insert(0, [first_open - interval, "3501", "3501", "3501", "3501", "10", first_open - 1, "0", 1, "0", "0", "0"])
    mock = _MockBinance(payloads=payloads)
    try:
        with pytest.raises(BinanceSpotDataError, match="sequence contains a gap"):
            mock.client.fetch_snapshot()
    finally:
        mock.close()

def test_http_error_records_metrics_and_stops_session_without_retry(tmp_path: Path) -> None:
    mock = _MockBinance(fail_route="/api/v3/depth")
    try:
        report = run_paper_session(
            config=_config(),
            data_dir=tmp_path / "failed-evidence",
            client_factory=lambda: mock.client,
        )
        assert report["delivery_status"] == "BLOCKED"
        assert report["connection_status"] == "ERROR"
        assert report["resource_metrics"]["public_get_requests"] == 2
        assert [item["status_code"] for item in report["resource_metrics"]["request_receipts"]] == [200, 429]
        assert report["exchange_order_attempts"] == 0
        assert report["private_api_attempts"] == 0
        assert report["paper_account"]["last_decision_reason"] == "MARKET_DATA_INVALID_OR_UNAVAILABLE"
    finally:
        mock.close()


def test_stop_marker_prevents_public_calls_and_telegram_failure_is_isolated(tmp_path: Path) -> None:
    stop_root = tmp_path / "stopped"
    marker = create_emergency_stop(stop_root)
    assert marker.exists()
    report = run_paper_session(
        config=_config(),
        data_dir=stop_root,
        client_factory=lambda: pytest.fail("public request occurred after stop latch"),
    )
    assert report["resource_metrics"]["public_get_requests"] == 0
    assert report["paper_account"]["emergency_stop_latched"] is True
    assert report["decision"]["reason"] == "EMERGENCY_STOP_LATCHED"

    mock = _MockBinance()
    try:
        report = run_paper_session(
            config=_config(OV1_PAPER_TELEGRAM_ENABLED="true"),
            data_dir=tmp_path / "telegram-evidence",
            client_factory=lambda: mock.client,
            telegram_sender=lambda _message: (_ for _ in ()).throw(RuntimeError("synthetic telegram failure")),
        )
        assert report["telegram_status"] == "ERROR_IGNORED:RuntimeError"
        assert report["decision"]["action"] == "NO_TRADE"
        assert report["paper_account"]["last_decision"] == "NO_TRADE"
        assert report["resource_metrics"]["public_get_requests"] == 7
    finally:
        mock.close()

