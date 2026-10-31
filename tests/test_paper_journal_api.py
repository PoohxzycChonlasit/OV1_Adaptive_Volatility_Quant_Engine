from __future__ import annotations

import hashlib
import http.client
import json
import sqlite3
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from ov1.accounting.paper_ledger import PaperJournal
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
)
from ov1.runtime.control_api import RuntimeControlServer
from ov1.runtime.store import RuntimeStore
from ov1.runtime.supervisor import SYNTHETIC_FIXTURE_RUNTIME, RuntimeSupervisor

_SOURCE_IDENTITY = hashlib.sha256(b"PAPER_JOURNAL_API_TEST").hexdigest()


def _settings() -> Settings:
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


def _command(
    command_id: str,
    side: OrderSide,
    price: str,
    timestamp: datetime,
) -> PaperCommand:
    intent_id = f"{command_id}:intent"
    order = OrderIntent(
        intent_id=intent_id,
        strategy_id=SYNTHETIC_STRATEGY_ID,
        instrument=SYNTHETIC_LONG_CALL_INSTRUMENT,
        side=side,
        quantity=1.0,
        mode=OrderMode.PAPER,
        created_at=timestamp,
    )
    return PaperCommand(
        intent=PaperIntent(
            command_id=command_id,
            fixture_id="paper-journal-api-fixture",
            order=order,
            quantity=Decimal("1"),
        ),
        fill=PaperFill(
            fill_id=f"{command_id}:fill",
            intent_id=intent_id,
            fixture_id="paper-journal-api-fixture",
            instrument=SYNTHETIC_LONG_CALL_INSTRUMENT,
            side=side,
            quantity=Decimal("1"),
            price=Decimal(price),
            fee=Decimal("0.10"),
            timestamp=timestamp,
        ),
    )


class _Api:
    def __init__(self, database: Path) -> None:
        self.supervisor = RuntimeSupervisor(
            RuntimeStore(database),
            settings=_settings(),
            index_reader=lambda: (_ for _ in ()).throw(
                AssertionError("paper journal API attempted a market-data read")
            ),
            market_data_source=SYNTHETIC_FIXTURE_RUNTIME,
            market_data_source_identity=_SOURCE_IDENTITY,
        )
        self.server = RuntimeControlServer(self.supervisor, port=0)
        self.server.start_background()

    def get_paper(self) -> tuple[int, dict[str, object]]:
        connection = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=3)
        connection.request("GET", "/api/paper")
        response = connection.getresponse()
        body = json.loads(response.read())
        status = response.status
        connection.close()
        return status, body

    def _request(
        self,
        method: str,
        path: str,
        *,
        host: str | None = None,
    ) -> tuple[int, bytes, dict[str, str]]:
        connection = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=3)
        headers = {"Host": host} if host is not None else {}
        connection.request(method, path, headers=headers)
        response = connection.getresponse()
        result = (
            response.status,
            response.read(),
            {key.lower(): value for key, value in response.getheaders()},
        )
        connection.close()
        return result

    def close(self) -> None:
        self.supervisor.stop()
        self.server.close()


def _journal(database: Path) -> PaperJournal:
    return PaperJournal(
        database,
        session_id="paper-api-test-session",
        fixture_id="paper-journal-api-fixture",
        starting_cash=Decimal("1000.00"),
    )


def _next_time(journal: PaperJournal) -> datetime:
    event_time = datetime.fromisoformat(journal.state().last_event_at_utc.replace("Z", "+00:00"))
    return event_time + timedelta(microseconds=1)


def test_paper_api_empty_state_is_read_only_and_ui_is_labeled(tmp_path: Path) -> None:
    database = tmp_path / "empty.sqlite3"
    api = _Api(database)
    try:
        before = hashlib.sha256(database.read_bytes()).hexdigest()
        files_before = {path.name for path in tmp_path.iterdir()}
        status, payload = api.get_paper()
        after = hashlib.sha256(database.read_bytes()).hexdigest()
        files_after = {path.name for path in tmp_path.iterdir()}
        assert status == 200
        assert payload["journal_status"] == "EMPTY"
        assert payload["classification"] == SYNTHETIC_FIXTURE_LABEL
        assert payload["mode"] == "NO_TRADE"
        assert payload["initial_cash_usdc"] is None
        assert payload["canonical_capital_tier"] == "UNKNOWN"
        assert payload["cash_balance"] is None
        assert payload["event_history"] == []
        assert before == after
        assert files_before == files_after

        page_status, page, _ = api._request("GET", "/")
        assert page_status == 200
        assert b"SYNTHETIC_FIXTURE / NO_TRADE" in page
        assert b"Read-only fixture ledger" in page
        assert b"data-action=\"paper" not in page
    finally:
        api.close()


def test_paper_api_open_position_keeps_exact_decimal_values(tmp_path: Path) -> None:
    database = tmp_path / "open.sqlite3"
    api = _Api(database)
    try:
        journal = _journal(database)
        journal.apply(_command("buy", OrderSide.BUY, "5.00", _next_time(journal)))
        status, payload = api.get_paper()
        assert status == 200
        assert payload["journal_status"] == "AVAILABLE"
        assert payload["initial_cash_usdc"] == "1000.00"
        assert payload["cash_balance"] == "994.90"
        assert payload["realized_fixture_pnl"] == "0"
        assert payload["synthetic_fees"] == "0.10"
        position = payload["open_positions"][0]  # type: ignore[index]
        assert position["quantity"] == "1"
        assert position["cost_basis"] == "5.10"
        assert position["provenance"] == SYNTHETIC_FIXTURE_LABEL
        assert len(payload["event_history"]) == 2  # type: ignore[arg-type]
    finally:
        api.close()


def test_paper_api_closed_position_shows_realized_fixture_accounting(tmp_path: Path) -> None:
    database = tmp_path / "closed.sqlite3"
    api = _Api(database)
    try:
        journal = _journal(database)
        journal.apply(_command("buy", OrderSide.BUY, "5.00", _next_time(journal)))
        journal.apply(_command("sell", OrderSide.SELL, "15.00", _next_time(journal)))
        status, payload = api.get_paper()
        assert status == 200
        assert payload["cash_balance"] == "1009.80"
        assert payload["open_positions"] == []
        assert payload["realized_fixture_pnl"] == "9.80"
        assert payload["synthetic_fees"] == "0.20"
        assert len(payload["event_history"]) == 3  # type: ignore[arg-type]
    finally:
        api.close()


def test_paper_api_reports_stopped_emergency_latch_without_mutation(tmp_path: Path) -> None:
    database = tmp_path / "stopped.sqlite3"
    api = _Api(database)
    try:
        _journal(database)
        api.supervisor.emergency_stop()
        before = hashlib.sha256(database.read_bytes()).hexdigest()
        status, payload = api.get_paper()
        after = hashlib.sha256(database.read_bytes()).hexdigest()
        assert status == 200
        assert payload["emergency_stop_latched"] is True
        assert api.supervisor.status()["state"] == "STOPPED"
        assert before == after
    finally:
        api.close()


def test_paper_api_fails_closed_on_corrupt_journal(tmp_path: Path) -> None:
    database = tmp_path / "corrupt.sqlite3"
    api = _Api(database)
    try:
        journal = _journal(database)
        journal.apply(_command("buy", OrderSide.BUY, "5.00", _next_time(journal)))
        with sqlite3.connect(database) as connection:
            connection.execute("DROP TRIGGER paper_events_no_update")
            connection.execute(
                "UPDATE paper_events SET event_hash = ? WHERE sequence = 2",
                ("f" * 64,),
            )
        status, payload = api.get_paper()
        assert status == 503
        assert payload["journal_status"] == "CORRUPT"
        assert payload["cash_balance"] is None
        assert payload["event_history"] == []
        assert payload["emergency_stop_latched"] is False
    finally:
        api.close()


def test_paper_api_reports_unavailable_without_creating_database(tmp_path: Path) -> None:
    database = tmp_path / "available.sqlite3"
    api = _Api(database)
    try:
        missing = tmp_path / "missing" / "must-not-be-created.sqlite3"
        api.supervisor.store.path = missing
        status, payload = api.get_paper()
        assert status == 503
        assert payload["journal_status"] == "UNAVAILABLE"
        assert payload["cash_balance"] is None
        assert not missing.exists()
        assert not missing.parent.exists()
    finally:
        api.close()


def test_paper_api_preserves_loopback_host_gate(tmp_path: Path) -> None:
    api = _Api(tmp_path / "host-check.sqlite3")
    try:
        status, body, _ = api._request("GET", "/api/paper", host="attacker.invalid")
        assert status == 403
        assert b"local Host required" in body
    finally:
        api.close()


def test_paper_api_reads_existing_wal_without_sidecar_changes(tmp_path: Path) -> None:
    database = tmp_path / "wal.sqlite3"
    api = _Api(database)
    anchor = sqlite3.connect(database)
    try:
        anchor.execute("PRAGMA journal_mode = WAL")
        anchor.execute("BEGIN IMMEDIATE")
        anchor.execute("UPDATE runtime_snapshot SET payload = payload WHERE singleton = 1")
        anchor.execute("COMMIT")
        files_before = {
            path.name: path.read_bytes()
            for path in tmp_path.iterdir()
            if path.is_file()
        }
        status, payload = api.get_paper()
        files_after = {
            path.name: path.read_bytes()
            for path in tmp_path.iterdir()
            if path.is_file()
        }
        assert status == 200
        assert payload["journal_status"] == "EMPTY"
        assert files_before == files_after
    finally:
        anchor.close()
        api.close()


def test_paper_api_tracks_committed_wal_updates_checkpoint_and_reopen(
    tmp_path: Path,
) -> None:
    database = tmp_path / "freshness.sqlite3"
    api = _Api(database)
    journal = _journal(database)
    anchor = sqlite3.connect(database)
    anchor_open = True
    api_open = True
    reopened_api: _Api | None = None
    try:
        anchor.execute("PRAGMA journal_mode = WAL")
        anchor.execute("PRAGMA wal_autocheckpoint = 0")

        journal.apply(_command("buy", OrderSide.BUY, "5.00", _next_time(journal)))
        assert Path(f"{database}-wal").exists()
        assert Path(f"{database}-shm").exists()
        files_before_buy_read = {
            path.name: path.read_bytes()
            for path in tmp_path.iterdir()
            if path.is_file()
        }
        status, after_buy = api.get_paper()
        files_after_buy_read = {
            path.name: path.read_bytes()
            for path in tmp_path.iterdir()
            if path.is_file()
        }
        assert status == 200
        assert files_before_buy_read == files_after_buy_read
        assert after_buy["cash_balance"] == "994.90"
        assert after_buy["synthetic_fees"] == "0.10"
        assert len(after_buy["event_history"]) == 2  # type: ignore[arg-type]

        journal.apply(_command("sell", OrderSide.SELL, "15.00", _next_time(journal)))
        files_before_sell_read = {
            path.name: path.read_bytes()
            for path in tmp_path.iterdir()
            if path.is_file()
        }
        status, after_sell = api.get_paper()
        files_after_sell_read = {
            path.name: path.read_bytes()
            for path in tmp_path.iterdir()
            if path.is_file()
        }
        assert status == 200
        assert files_before_sell_read == files_after_sell_read
        assert after_sell["cash_balance"] == "1009.80"
        assert after_sell["realized_fixture_pnl"] == "9.80"
        assert after_sell["synthetic_fees"] == "0.20"
        assert len(after_sell["event_history"]) == 3  # type: ignore[arg-type]

        checkpoint = anchor.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        assert checkpoint is not None and checkpoint[0] == 0
        status, checkpointed = api.get_paper()
        assert status == 200
        assert checkpointed["cash_balance"] == "1009.80"
        anchor.close()
        anchor_open = False

        api.close()
        api_open = False
        reopened_journal = PaperJournal(database)
        assert reopened_journal.state().cash_balance == Decimal("1009.80")

        reopened_api = _Api(database)
        status, after_reopen = reopened_api.get_paper()
        assert status == 200
        assert after_reopen["cash_balance"] == "1009.80"
        assert after_reopen["realized_fixture_pnl"] == "9.80"
        assert len(after_reopen["event_history"]) == 3  # type: ignore[arg-type]
    finally:
        if anchor_open:
            anchor.close()
        if api_open:
            api.close()
        if reopened_api is not None:
            reopened_api.close()


