from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from ov1.settlement.linear_usdc import (
    CompletedSyntheticDeliveryTwap,
    ExpireOption,
    LinearSettlementDuplicateCommand,
    LinearSettlementInsufficientCash,
    LinearSettlementIntegrityError,
    LinearSettlementSequenceError,
    LinearUsdcSettlementLedger,
    OpenExistingFuture,
    OpenLongOption,
    SettleExpiryFutures,
    TwapSample,
    make_completed_synthetic_twap,
)

_FEE_AS_OF = datetime(2026, 10, 22, 4, 0, tzinfo=UTC)
_OPENED_AT = datetime(2026, 10, 22, 5, 0, tzinfo=UTC)
_EXPIRY = datetime(2026, 10, 23, 8, 0, tzinfo=UTC)
_D = Decimal


def _ledger(path: Path, *, cash: Decimal = _D("1000.00")) -> LinearUsdcSettlementLedger:
    return LinearUsdcSettlementLedger(
        path,
        session_id="linear-settlement-test-session",
        fixture_id="btc-usdc-linear-settlement-synthetic-v1",
        starting_cash_usdc=cash,
        fee_assumption_as_of_utc=_FEE_AS_OF,
    )


def _open_option(
    ledger: LinearUsdcSettlementLedger,
    *,
    option_id: str = "opt-1",
    option_type: str = "call",
    strike: str = "100000",
    quantity: str = "0.01",
    premium: str = "100",
    index: str = "100000",
    command_id: str = "open-opt-1",
) -> object:
    return ledger.open_option(
        OpenLongOption(
            command_id=command_id,
            option_id=option_id,
            option_type=option_type,  # type: ignore[arg-type]
            strike_usdc_per_btc=_D(strike),
            quantity_contracts=_D(quantity),
            premium_usdc_per_btc=_D(premium),
            entry_index_usdc_per_btc=_D(index),
            expiry_utc=_EXPIRY,
            occurred_at_utc=_OPENED_AT,
        )
    )


def _twap(price: str) -> CompletedSyntheticDeliveryTwap:
    return make_completed_synthetic_twap(_EXPIRY, (_D(price) for _ in range(450)))


def _expire(
    ledger: LinearUsdcSettlementLedger,
    *,
    option_id: str = "opt-1",
    price: str,
    command_id: str = "expire-opt-1",
) -> object:
    return ledger.expire_option(
        ExpireOption(
            command_id=command_id,
            option_id=option_id,
            twap=_twap(price),
            occurred_at_utc=_EXPIRY,
        )
    )


def _settle(
    ledger: LinearUsdcSettlementLedger,
    *,
    price: str,
    command_id: str = "settle-futures-1",
) -> object:
    return ledger.settle_expiry_futures(
        SettleExpiryFutures(
            command_id=command_id,
            expiry_utc=_EXPIRY,
            twap=_twap(price),
            occurred_at_utc=_EXPIRY,
        )
    )


def test_itm_call_converts_to_future_then_cash_settles_exact_250_usdc(
    tmp_path: Path,
) -> None:
    ledger = _ledger(tmp_path / "itm-call.sqlite3")
    first_open = _open_option(
        ledger, option_type="call", strike="100000", quantity="0.01", index="125000"
    )
    repeat_open = _open_option(
        ledger, option_type="call", strike="100000", quantity="0.01", index="125000"
    )
    assert first_open.already_applied is False  # type: ignore[attr-defined]
    assert repeat_open.already_applied is True  # type: ignore[attr-defined]
    opened = ledger.state()
    assert opened.option_premium_paid_usdc == _D("1.00")
    assert opened.fees_paid_usdc == _D("0.12500")
    assert opened.cash_balance_usdc == _D("998.87500")

    conversion = _expire(ledger, price="125000")
    repeated_conversion = _expire(ledger, price="125000")
    assert repeated_conversion.already_applied is True  # type: ignore[attr-defined]
    converted_state = ledger.state()
    assert conversion.event.event_type == "OV1_SYNTHETIC_OPTION_CONVERTED_TO_FUTURE_AT_STRIKE"  # type: ignore[attr-defined]
    assert converted_state.options[0].closed is True
    assert converted_state.open_future_net_quantity_btc == _D("0.01")
    assert converted_state.realized_future_pnl_usdc == _D("0")
    assert converted_state.fees_paid_usdc == _D("0.31250")
    assert converted_state.equity_usdc is None
    payload = json.loads(conversion.event.payload_json)  # type: ignore[attr-defined]
    assert payload["intrinsic_usdc"] == "250.00"
    assert payload["delivery_fee_usdc"] == "0.1875000"
    assert payload["future_delivery_fee_usdc"] == "0"

    settled = _settle(ledger, price="125000")
    final = settled.state  # type: ignore[attr-defined]
    assert final.realized_future_pnl_usdc == _D("250.000")
    assert final.fees_paid_usdc == _D("0.31250")
    assert final.option_premium_paid_usdc == _D("1.00")
    assert final.cash_balance_usdc == _D("1248.68750")
    assert final.net_pnl_if_flat_usdc == _D("248.68750")
    assert final.equity_usdc == final.cash_balance_usdc
    assert final.is_flat is True
    assert final.open_future_net_quantity_btc == _D("0")


def test_itm_put_uses_short_generated_future_and_exact_250_usdc_intrinsic(
    tmp_path: Path,
) -> None:
    ledger = _ledger(tmp_path / "itm-put.sqlite3")
    _open_option(ledger, option_type="put", strike="100000", quantity="0.01", index="75000")
    conversion = _expire(ledger, price="75000")
    assert ledger.state().open_future_net_quantity_btc == _D("-0.01")
    payload = json.loads(conversion.event.payload_json)  # type: ignore[attr-defined]
    assert payload["intrinsic_usdc"] == "250.00"
    assert payload["delivery_fee_usdc"] == "0.1125000"

    final = _settle(ledger, price="75000").state
    assert final.realized_future_pnl_usdc == _D("250.00")
    assert final.fees_paid_usdc == _D("0.23750")
    assert final.cash_balance_usdc == _D("1248.76250")
    assert final.net_pnl_if_flat_usdc == _D("248.76250")


def test_near_strike_delivery_fee_uses_published_intrinsic_cap(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path / "delivery-fee-cap.sqlite3")
    _open_option(
        ledger,
        option_type="call",
        strike="83500",
        quantity="0.01",
        premium="0.01",
        index="83500",
    )
    event = _expire(ledger, price="83501.44")
    payload = json.loads(event.event.payload_json)  # type: ignore[attr-defined]
    # 0.00015 * 83501.44 * 0.01 = 0.12525216, capped at 12.5% of 0.0144.
    assert payload["intrinsic_usdc"] == "0.0144"
    assert Decimal(payload["delivery_fee_usdc"]) == _D("0.0018")
    assert payload["delivery_fee_formula"] == "MIN(DELIVERY_INDEX*QTY*RATE, INTRINSIC*CAP)"


@pytest.mark.parametrize(
    ("delivery_price", "expected_type"),
    (
        ("75000", "OV1_SYNTHETIC_OPTION_EXPIRED_WORTHLESS"),
        ("100000", "OV1_SYNTHETIC_OPTION_EXPIRED_ATM"),
    ),
)
def test_otm_and_atm_expiry_close_without_delivery_fee_or_future(
    tmp_path: Path,
    delivery_price: str,
    expected_type: str,
) -> None:
    ledger = _ledger(tmp_path / f"expiry-{delivery_price}.sqlite3")
    _open_option(ledger, option_type="call")
    event = _expire(ledger, price=delivery_price)
    final = ledger.state()

    assert event.event.event_type == expected_type  # type: ignore[attr-defined]
    assert final.options[0].closed is True
    assert final.options[0].expiry_event == expected_type
    assert final.futures == ()
    assert final.fees_paid_usdc == _D("0.12500")  # entry fee only
    assert final.cash_balance_usdc == _D("998.87500")
    assert final.is_flat is True
    assert final.equity_usdc == final.cash_balance_usdc
    assert json.loads(event.event.payload_json)["intrinsic_usdc"] == "0.00"  # type: ignore[attr-defined]


def test_existing_future_nets_against_generated_put_future_for_5000_usdc(
    tmp_path: Path,
) -> None:
    ledger = _ledger(tmp_path / "future-netting.sqlite3", cash=_D("100000"))
    _open_option(
        ledger,
        option_type="put",
        strike="80000",
        quantity="1",
        premium="1000",
        index="80000",
    )
    ledger.open_existing_future(
        OpenExistingFuture(
            command_id="open-existing-future",
            future_id="existing-long-half-btc",
            signed_quantity_btc=_D("0.5"),
            entry_price_usdc_per_btc=_D("80000"),
            expiry_utc=_EXPIRY,
            occurred_at_utc=_OPENED_AT + timedelta(minutes=1),
        )
    )
    _expire(ledger, price="70000")
    mid = ledger.state()
    assert mid.open_future_net_quantity_btc == _D("-0.5")

    final = _settle(ledger, price="70000").state
    # Existing +0.5 BTC future: -5000; generated -1 BTC future: +10000.
    assert final.realized_future_pnl_usdc == _D("5000.0")
    assert final.fees_paid_usdc == _D("34.50000")
    assert final.option_premium_paid_usdc == _D("1000")
    assert final.cash_balance_usdc == _D("103965.50000")
    assert final.net_pnl_if_flat_usdc == _D("3965.50000")
    assert final.is_flat is True


def test_reapplying_same_settlement_is_idempotent_and_conflicts_are_rejected(
    tmp_path: Path,
) -> None:
    ledger = _ledger(tmp_path / "duplicate-settlement.sqlite3")
    _open_option(ledger)
    _expire(ledger, price="125000")
    command = SettleExpiryFutures(
        command_id="settle-once",
        expiry_utc=_EXPIRY,
        twap=_twap("125000"),
        occurred_at_utc=_EXPIRY,
    )
    first = ledger.settle_expiry_futures(command)
    event_count = len(ledger.events())
    cash = ledger.state().cash_balance_usdc
    fees = ledger.state().fees_paid_usdc
    second = ledger.settle_expiry_futures(command)

    assert second.already_applied is True
    assert second.event.event_hash == first.event.event_hash
    assert len(ledger.events()) == event_count
    assert ledger.state().cash_balance_usdc == cash
    assert ledger.state().fees_paid_usdc == fees
    with pytest.raises(LinearSettlementSequenceError, match="already cash settled"):
        ledger.settle_expiry_futures(
            SettleExpiryFutures(
                command_id="settle-again-new-id",
                expiry_utc=_EXPIRY,
                twap=_twap("125000"),
                occurred_at_utc=_EXPIRY,
            )
        )
    with pytest.raises(LinearSettlementDuplicateCommand):
        ledger.settle_expiry_futures(
            SettleExpiryFutures(
                command_id="settle-once",
                expiry_utc=_EXPIRY,
                twap=_twap("126000"),
                occurred_at_utc=_EXPIRY,
            )
        )


def test_incomplete_conversion_survives_new_os_process_then_finishes_once(
    tmp_path: Path,
) -> None:
    database = tmp_path / "restart-between-stages.sqlite3"
    ledger = _ledger(database)
    _open_option(ledger)
    _expire(ledger, price="125000")
    after_conversion = ledger.state()
    assert after_conversion.settlement_pending_expiries == (_EXPIRY,)
    assert after_conversion.open_future_net_quantity_btc == _D("0.01")
    assert after_conversion.realized_future_pnl_usdc == _D("0")

    source_root = Path(__file__).resolve().parents[1]
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(
        filter(None, (str(source_root / "src"), env.get("PYTHONPATH")))
    )
    script = (
        "import json, sys; from datetime import UTC, datetime; from decimal import Decimal; "
        "from pathlib import Path; from ov1.settlement.linear_usdc import LinearUsdcSettlementLedger, "
        "SettleExpiryFutures, make_completed_synthetic_twap; "
        "db=Path(sys.argv[1]); expiry=datetime(2026,10,23,8,0,tzinfo=UTC); "
        "l=LinearUsdcSettlementLedger(db); before=l.state(); "
        "cmd=SettleExpiryFutures('settle-after-restart', expiry, "
        "make_completed_synthetic_twap(expiry,(Decimal('125000') for _ in range(450))), expiry); "
        "after=l.settle_expiry_futures(cmd).state; "
        "print(json.dumps({'before_cash':str(before.cash_balance_usdc), "
        "'before_open_future':str(before.open_future_net_quantity_btc), "
        "'after_cash':str(after.cash_balance_usdc), 'pnl':str(after.realized_future_pnl_usdc), "
        "'fees':str(after.fees_paid_usdc), 'flat':after.is_flat, "
        "'events':after.last_sequence}, sort_keys=True))"
    )
    completed = subprocess.run(
        [sys.executable, "-c", script, str(database)],
        check=True,
        capture_output=True,
        text=True,
        timeout=15,
        env=env,
    )
    output = json.loads(completed.stdout)
    assert Decimal(output["after_cash"]) == _D("1248.68750")
    assert Decimal(output["before_cash"]) == _D("998.68750")
    assert Decimal(output["pnl"]) == _D("250")
    assert Decimal(output["fees"]) == _D("0.3125")
    assert output["before_open_future"] == "0.01"
    assert output["events"] == 4
    assert output["flat"] is True

    restored = LinearUsdcSettlementLedger(database)
    assert restored.state().cash_balance_usdc == _D("1248.68750")
    assert restored.state().is_flat is True


def test_settlement_before_option_expiry_is_rejected_without_journal_mutation(
    tmp_path: Path,
) -> None:
    ledger = _ledger(tmp_path / "bad-sequence.sqlite3")
    _open_option(ledger)
    before = ledger.state()
    before_count = len(ledger.events())
    with pytest.raises(LinearSettlementSequenceError, match="all matching options must expire"):
        _settle(ledger, price="125000", command_id="settle-too-early")
    assert ledger.state() == before
    assert len(ledger.events()) == before_count


def test_unaffordable_option_debit_fails_closed_without_persisting_event(
    tmp_path: Path,
) -> None:
    ledger = _ledger(tmp_path / "insufficient-cash.sqlite3", cash=_D("1.00"))
    before = ledger.state()
    count = len(ledger.events())
    with pytest.raises(LinearSettlementInsufficientCash):
        _open_option(ledger, premium="1000", quantity="0.01")
    assert ledger.state() == before
    assert len(ledger.events()) == count


def test_twap_requires_exact_complete_regular_grid_and_valid_prices() -> None:
    samples = tuple(
        TwapSample(
            _EXPIRY - timedelta(minutes=30) + timedelta(seconds=4 * index),
            _D("125000"),
        )
        for index in range(450)
    )
    assert CompletedSyntheticDeliveryTwap(_EXPIRY, samples).delivery_price_usdc_per_btc == _D(
        "125000"
    )
    with pytest.raises(ValueError, match="exactly 450 samples"):
        CompletedSyntheticDeliveryTwap(_EXPIRY, samples[:-1])
    duplicate = list(samples)
    duplicate[50] = duplicate[49]
    with pytest.raises(ValueError, match="complete ordered four-second grid"):
        CompletedSyntheticDeliveryTwap(_EXPIRY, tuple(duplicate))
    with pytest.raises(ValueError, match="exactly 450 prices"):
        make_completed_synthetic_twap(_EXPIRY, (_D("100000") for _ in range(451)))


def test_mismatched_future_twap_and_reopened_corrupt_hash_fail_closed(
    tmp_path: Path,
) -> None:
    database = tmp_path / "integrity.sqlite3"
    ledger = _ledger(database)
    _open_option(ledger)
    _expire(ledger, price="125000")
    with pytest.raises(LinearSettlementSequenceError, match="different TWAP"):
        _settle(ledger, price="124000", command_id="settle-mismatch")
    with sqlite3.connect(database) as connection:
        with pytest.raises(sqlite3.IntegrityError, match="append only"):
            connection.execute("UPDATE settlement_events SET event_type='ALTERED' WHERE sequence=2")
        with pytest.raises(sqlite3.IntegrityError, match="append only"):
            connection.execute("DELETE FROM settlement_events WHERE sequence=2")
        connection.execute("DROP TRIGGER settlement_events_no_update")
        row = connection.execute(
            "SELECT payload_json FROM settlement_events WHERE sequence=2"
        ).fetchone()
        record = json.loads(row[0])
        record["premium_debit_usdc"] = "999"
        tampered = json.dumps(record, sort_keys=True, separators=(",", ":"))
        connection.execute(
            "UPDATE settlement_events SET payload_json=? WHERE sequence=2", (tampered,)
        )
        connection.execute(
            "CREATE TRIGGER settlement_events_no_update BEFORE UPDATE ON settlement_events "
            "BEGIN SELECT RAISE(ABORT, 'settlement journal is append only'); END"
        )
    with pytest.raises(LinearSettlementIntegrityError, match="hash does not match"):
        LinearUsdcSettlementLedger(database)

