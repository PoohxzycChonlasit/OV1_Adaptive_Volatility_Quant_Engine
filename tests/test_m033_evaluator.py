from __future__ import annotations

import builtins
import csv
import hashlib
import io
import random
import zipfile
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import pytest

from ov1.research import m033_evaluator as m033

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
TEST_DAY = date(2025, 1, 1)


def epoch_microseconds(value: datetime) -> int:
    delta = value - EPOCH
    return (delta.days * 86_400 + delta.seconds) * 1_000_000 + delta.microseconds


def synthetic_candle(
    trading_date: date,
    minute_of_day: int,
    *,
    open_price: Decimal = Decimal("100"),
    close_price: Decimal = Decimal("100"),
) -> m033.Candle:
    open_time = datetime.combine(trading_date, time.min, tzinfo=UTC) + timedelta(
        minutes=minute_of_day
    )
    low = min(open_price, close_price) - Decimal("1")
    high = max(open_price, close_price) + Decimal("1")
    return m033.Candle(
        open_time_us=epoch_microseconds(open_time),
        open=open_price,
        high=high,
        low=low,
        close=close_price,
        volume=Decimal("0"),
        close_time_us=epoch_microseconds(open_time) + 59_999_999,
        quote_asset_volume=Decimal("0"),
        number_of_trades=0,
        taker_buy_base_asset_volume=Decimal("0"),
        taker_buy_quote_asset_volume=Decimal("0"),
        ignore="0",
    )


def synthetic_archive(
    trading_date: date,
    signal_close: Decimal,
    *,
    exit_open: Decimal = Decimal("101"),
) -> m033.DailyArchive:
    candles: list[m033.Candle] = []
    for minute in range(m033.EXPECTED_BARS_PER_DAY):
        open_price = Decimal("100")
        close_price = Decimal("100")
        if minute == 8 * 60:
            open_price = exit_open
        if minute == 8 * 60 + 59:
            close_price = signal_close
        candles.append(
            synthetic_candle(
                trading_date,
                minute,
                open_price=open_price,
                close_price=close_price,
            )
        )
    return m033.DailyArchive(
        trading_date=trading_date,
        candles=tuple(candles),
        evidence_kind=m033.ArchiveEvidenceKind.SYNTHETIC_TEST_ONLY,
    )


def synthetic_dataset(
    *, long_count: int = 30, missing_date: date | None = None
) -> m033.M033Dataset:
    archives: list[m033.DailyArchive] = []
    level = Decimal("100")
    for offset, trading_date in enumerate(m033.expected_archive_dates()):
        if 1 <= offset <= long_count:
            level += Decimal("1")
        archive = synthetic_archive(trading_date, level)
        if trading_date != missing_date:
            archives.append(archive)
    failures = (
        (m033.ArchiveFailure(missing_date, "synthetic missing archive"),)
        if missing_date is not None
        else ()
    )
    return m033.M033Dataset(
        archives=tuple(archives),
        failures=failures,
        archive_pair_count=m033.EXPECTED_ARCHIVE_COUNT,
        archive_object_count=m033.EXPECTED_ARCHIVE_OBJECT_COUNT,
    )


def csv_payload(trading_date: date, *, include_header: bool = True) -> bytes:
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\n")
    if include_header:
        writer.writerow(m033.KLINE_HEADER)
    for minute in range(m033.EXPECTED_BARS_PER_DAY):
        candle = synthetic_candle(trading_date, minute)
        writer.writerow(
            (
                candle.open_time_us,
                candle.open,
                candle.high,
                candle.low,
                candle.close,
                candle.volume,
                candle.close_time_us,
                candle.quote_asset_volume,
                candle.number_of_trades,
                candle.taker_buy_base_asset_volume,
                candle.taker_buy_quote_asset_volume,
                candle.ignore,
            )
        )
    return output.getvalue().encode("utf-8")


@pytest.fixture(scope="module")
def all_long_dataset() -> m033.M033Dataset:
    return synthetic_dataset(long_count=30)


@pytest.fixture(scope="module")
def all_long_result(all_long_dataset: m033.M033Dataset) -> m033.M033Evaluation:
    return m033.evaluate_m033(all_long_dataset)


def classification_fixture(
    evaluation: m033.M033Evaluation,
    *,
    candidate_return: Decimal,
    cash_return: Decimal,
    always_long_return: Decimal,
    cash_ci: m033.ConfidenceInterval | None = None,
    always_long_ci: m033.ConfidenceInterval | None = None,
) -> m033.M033Evaluation:
    primary = evaluation.primary_cost
    assert primary is not None
    primary = replace(
        primary,
        candidate=replace(
            primary.candidate,
            net_total_return=candidate_return,
            net_ending_nav=Decimal("1") + candidate_return,
        ),
        cash=replace(
            primary.cash,
            net_total_return=cash_return,
            net_ending_nav=Decimal("1") + cash_return,
        ),
        always_long=replace(
            primary.always_long,
            net_total_return=always_long_return,
            net_ending_nav=Decimal("1") + always_long_return,
        ),
        paired_vs_cash=replace(
            primary.paired_vs_cash,
            confidence_interval_95=cash_ci,
        ),
        paired_vs_always_long=replace(
            primary.paired_vs_always_long,
            confidence_interval_95=always_long_ci,
        ),
    )
    return replace(evaluation, primary_cost=primary)


def test_frozen_calendar_and_preregistration_hash() -> None:
    assert len(m033.expected_decision_dates()) == 30
    assert len(m033.expected_archive_dates()) == 32
    assert m033.expected_decision_dates()[0] == date(2026, 10, 23)
    assert m033.expected_decision_dates()[-1] == date(2026, 11, 21)
    assert m033.expected_archive_dates()[0] == date(2026, 10, 22)
    assert m033.expected_archive_dates()[-1] == date(2026, 11, 22)
    preregistration = (
        Path(__file__).parents[1]
        / "evidence/OV1-001/OV1_M033_PROSPECTIVE_MOMENTUM_OOS/OV1_M033_PREREGISTRATION.json"
    )
    assert m033.verify_frozen_preregistration(preregistration) == (
        m033.M033_FROZEN_PREREGISTRATION_SHA256
    )


@pytest.mark.parametrize(
    ("previous", "current", "expected_action"),
    (
        ("100", "101", m033.Action.LONG),
        ("100", "100", m033.Action.CASH),
        ("101", "100", m033.Action.CASH),
    ),
)
def test_signal_sign_rule(previous: str, current: str, expected_action: m033.Action) -> None:
    signal = m033.compute_signal_return(Decimal(previous), Decimal(current))
    assert m033.action_for_signal(signal) is expected_action


def test_correct_previous_current_and_entry_exit_timestamp_alignment(
    all_long_result: m033.M033Evaluation,
) -> None:
    first = all_long_result.decisions[0]
    assert first.decision_date == date(2026, 10, 23)
    assert first.signal_return == Decimal("101") / Decimal("100") - Decimal("1")
    assert first.signal_bar_close_time_utc == datetime(2026, 10, 23, 8, 59, 59, 999999, tzinfo=UTC)
    assert first.decision_time_utc == datetime(2026, 10, 23, 9, 0, tzinfo=UTC)
    assert first.entry_time_utc == datetime(2026, 10, 23, 9, 1, tzinfo=UTC)
    assert first.exit_time_utc == datetime(2026, 10, 24, 8, 0, tzinfo=UTC)
    assert first.signal_bar_close_time_utc < first.decision_time_utc < first.entry_time_utc
    assert first.entry_open == Decimal("100")
    assert first.exit_open == Decimal("101")
    assert m033.HOLDING_MINUTES == 1_379


def test_post_decision_bar_does_not_change_signal_or_entry(
    all_long_dataset: m033.M033Dataset,
) -> None:
    target_date = date(2026, 10, 23)
    original = m033.evaluate_m033(all_long_dataset).decisions[0]
    archives = list(all_long_dataset.archives)
    target_index = next(
        i for i, archive in enumerate(archives) if archive.trading_date == target_date
    )
    archive = archives[target_index]
    changed = list(archive.candles)
    changed[9 * 60 + 2] = synthetic_candle(
        target_date,
        9 * 60 + 2,
        open_price=Decimal("100"),
        close_price=Decimal("999"),
    )
    archives[target_index] = replace(archive, candles=tuple(changed))
    modified = replace(all_long_dataset, archives=tuple(archives))
    after = m033.evaluate_m033(modified).decisions[0]
    assert (after.signal_return, after.action, after.entry_open) == (
        original.signal_return,
        original.action,
        original.entry_open,
    )


def test_missing_archive_produces_unavailable_decision_and_inconclusive() -> None:
    dataset = synthetic_dataset(long_count=30, missing_date=date(2026, 10, 22))
    result = m033.evaluate_m033(dataset)
    assert result.status is m033.EvaluationStatus.INCONCLUSIVE
    assert result.eligible_decision_count == 29
    assert result.decisions[0].action is m033.Action.UNAVAILABLE
    assert result.decisions[0].reason is not None
    assert result.primary_cost is not None
    assert result.primary_cost.paired_vs_cash.confidence_interval_95 is None


def test_daily_archive_rejects_missing_duplicate_unordered_and_malformed_bars() -> None:
    good = tuple(synthetic_candle(TEST_DAY, minute) for minute in range(m033.EXPECTED_BARS_PER_DAY))
    with pytest.raises(m033.M033DataError, match="expected 1440 bars"):
        m033.validate_daily_archive(TEST_DAY, good[:-1])

    duplicate = list(good)
    duplicate[1] = replace(duplicate[1], open_time_us=duplicate[0].open_time_us)
    with pytest.raises(m033.M033DataError, match="duplicate open_time"):
        m033.validate_daily_archive(TEST_DAY, duplicate)

    unordered = list(good)
    unordered[1], unordered[2] = unordered[2], unordered[1]
    with pytest.raises(m033.M033DataError, match="unordered"):
        m033.validate_daily_archive(TEST_DAY, unordered)

    malformed = list(good)
    malformed[5] = replace(malformed[5], high=Decimal("1"))
    with pytest.raises(m033.M033DataError, match="OHLC bounds"):
        m033.validate_daily_archive(TEST_DAY, malformed)


def test_daily_archive_rejects_bad_close_time_and_non_decimal_price() -> None:
    good = tuple(synthetic_candle(TEST_DAY, minute) for minute in range(m033.EXPECTED_BARS_PER_DAY))
    bad_close = list(good)
    bad_close[0] = replace(bad_close[0], close_time_us=bad_close[0].close_time_us - 1)
    with pytest.raises(m033.M033DataError, match="close_time mismatch"):
        m033.validate_daily_archive(TEST_DAY, bad_close)

    bad_type = list(good)
    bad_type[0] = replace(bad_type[0], open="100")  # type: ignore[arg-type]
    with pytest.raises(m033.M033DataError, match="OHLC prices must be Decimal"):
        m033.validate_daily_archive(TEST_DAY, bad_type)


def test_kline_parser_rejects_malformed_rows() -> None:
    with pytest.raises(m033.M033DataError, match="expected 12"):
        m033._parse_kline_row(["1", "2"], 1)
    row = ["0", "100", "101", "99", "100", "0", "59999999", "0", "0", "0", "0", "0"]
    row[1] = "NaN"
    with pytest.raises(m033.M033DataError, match="finite"):
        m033._parse_kline_row(row, 1)


def test_maximum_drawdown_tracks_compounded_daily_nav() -> None:
    total_return, drawdown = m033._max_drawdown((Decimal("1.2"), Decimal("0.8"), Decimal("1.1")))
    assert total_return == Decimal("0.056")
    assert drawdown == Decimal("0.2")


def test_minimum_eligibility_and_long_count_gates() -> None:
    nine_longs = m033.evaluate_m033(synthetic_dataset(long_count=9))
    ten_longs = m033.evaluate_m033(synthetic_dataset(long_count=10))
    assert nine_longs.status is m033.EvaluationStatus.INCONCLUSIVE
    assert nine_longs.eligible_decision_count == 30
    assert nine_longs.long_decision_count == 9
    assert ten_longs.status is m033.EvaluationStatus.EVALUABLE
    assert ten_longs.long_decision_count == 10


def test_classification_falsifies_positive_or_negative_returns_that_fail_a_control(
    all_long_result: m033.M033Evaluation,
) -> None:
    cases = (
        # Positive candidate return still fails when always-long is better.
        (Decimal("0.04"), Decimal("0"), Decimal("0.05")),
        # Candidate return below cash fails the same frozen rule.
        (Decimal("-0.01"), Decimal("0"), Decimal("0.05")),
        # Strictly-exceeds means an exact tie with a control also fails.
        (Decimal("0.05"), Decimal("0"), Decimal("0.05")),
    )
    for candidate_return, cash_return, always_long_return in cases:
        evaluation = classification_fixture(
            all_long_result,
            candidate_return=candidate_return,
            cash_return=cash_return,
            always_long_return=always_long_return,
        )
        classification = m033.classify_m033_outcome(evaluation)
        assert classification.admission_status is m033.EvaluationStatus.EVALUABLE
        assert classification.frozen_rule_result is m033.OutcomeVerdict.OOS_FALSIFIED
        assert not classification.is_empirical_oos_verdict


def test_classification_requires_beating_both_controls_at_primary_cost(
    all_long_result: m033.M033Evaluation,
) -> None:
    evaluation = classification_fixture(
        all_long_result,
        candidate_return=Decimal("0.06"),
        cash_return=Decimal("0"),
        always_long_return=Decimal("0.05"),
        cash_ci=m033.ConfidenceInterval(Decimal("-0.02"), Decimal("0.08")),
        always_long_ci=m033.ConfidenceInterval(Decimal("-0.03"), Decimal("0.04")),
    )
    secondary = evaluation.secondary_cost
    assert secondary is not None
    evaluation = replace(
        evaluation,
        secondary_cost=replace(
            secondary,
            candidate=replace(secondary.candidate, net_total_return=Decimal("-0.5")),
        ),
    )

    classification = m033.classify_m033_outcome(evaluation)

    assert classification.admission_status is m033.EvaluationStatus.EVALUABLE
    assert classification.frozen_rule_result is m033.OutcomeVerdict.OOS_PRELIMINARY_POSITIVE
    assert not classification.is_empirical_oos_verdict
    assert evaluation.primary_cost is not None
    assert evaluation.primary_cost.paired_vs_cash.confidence_interval_95 == m033.ConfidenceInterval(
        Decimal("-0.02"), Decimal("0.08")
    )
    assert evaluation.primary_cost.paired_vs_always_long.confidence_interval_95 == (
        m033.ConfidenceInterval(Decimal("-0.03"), Decimal("0.04"))
    )


def test_classification_preserves_admission_and_minimum_sample_gates(
    all_long_result: m033.M033Evaluation,
) -> None:
    nine_long_result = m033.evaluate_m033(synthetic_dataset(long_count=9))
    nine_long_classification = m033.classify_m033_outcome(nine_long_result)
    assert nine_long_classification.admission_status is m033.EvaluationStatus.INCONCLUSIVE
    assert nine_long_classification.frozen_rule_result is m033.OutcomeVerdict.INCONCLUSIVE

    ten_long_result = m033.evaluate_m033(synthetic_dataset(long_count=10))
    ten_long_result = classification_fixture(
        ten_long_result,
        candidate_return=Decimal("0.06"),
        cash_return=Decimal("0"),
        always_long_return=Decimal("0.05"),
    )
    ten_long_classification = m033.classify_m033_outcome(ten_long_result)
    assert ten_long_result.long_decision_count == 10
    assert ten_long_classification.admission_status is m033.EvaluationStatus.EVALUABLE
    assert (
        ten_long_classification.frozen_rule_result is m033.OutcomeVerdict.OOS_PRELIMINARY_POSITIVE
    )

    twenty_nine_dates = m033.evaluate_m033(
        synthetic_dataset(long_count=30, missing_date=date(2026, 10, 22))
    )
    twenty_nine_classification = m033.classify_m033_outcome(twenty_nine_dates)
    assert twenty_nine_dates.eligible_decision_count == 29
    assert twenty_nine_classification.admission_status is m033.EvaluationStatus.INCONCLUSIVE
    assert twenty_nine_classification.frozen_rule_result is m033.OutcomeVerdict.INCONCLUSIVE

    thirty_date_result = classification_fixture(
        all_long_result,
        candidate_return=Decimal("0.06"),
        cash_return=Decimal("0"),
        always_long_return=Decimal("0.05"),
    )
    thirty_date_classification = m033.classify_m033_outcome(thirty_date_result)
    assert thirty_date_result.eligible_decision_count == 30
    assert thirty_date_classification.admission_status is m033.EvaluationStatus.EVALUABLE
    assert (
        thirty_date_classification.frozen_rule_result
        is m033.OutcomeVerdict.OOS_PRELIMINARY_POSITIVE
    )


def test_classifier_keeps_synthetic_positive_outcome_non_empirical(
    all_long_result: m033.M033Evaluation,
) -> None:
    positive = classification_fixture(
        all_long_result,
        candidate_return=Decimal("0.06"),
        cash_return=Decimal("0"),
        always_long_return=Decimal("0.05"),
    )
    classification = m033.classify_m033_outcome(positive)
    assert classification.frozen_rule_result is m033.OutcomeVerdict.OOS_PRELIMINARY_POSITIVE
    assert classification.evidence_scope == m033.ArchiveEvidenceKind.SYNTHETIC_TEST_ONLY.value
    assert not classification.is_empirical_oos_verdict


def test_zero_long_and_all_long_cases(
    all_long_result: m033.M033Evaluation,
) -> None:
    zero_long = m033.evaluate_m033(synthetic_dataset(long_count=0))
    assert zero_long.status is m033.EvaluationStatus.INCONCLUSIVE
    assert zero_long.long_decision_count == 0
    assert zero_long.primary_cost is not None
    assert zero_long.primary_cost.trade_count == 0
    assert zero_long.primary_cost.candidate.net_ending_nav == Decimal("1")
    assert zero_long.primary_cost.net_expectancy_per_long_trade is None

    assert all_long_result.status is m033.EvaluationStatus.EVALUABLE
    assert not all_long_result.metrics_are_decisional
    assert all_long_result.evidence_scope == m033.ArchiveEvidenceKind.SYNTHETIC_TEST_ONLY.value
    assert all_long_result.long_decision_count == 30
    assert all(decision.action is m033.Action.LONG for decision in all_long_result.decisions)


def test_primary_and_secondary_cost_factors_are_applied_once(
    all_long_result: m033.M033Evaluation,
) -> None:
    primary = m033.long_net_factor(Decimal("100"), Decimal("100"), Decimal("0.0025"))
    secondary = m033.long_net_factor(Decimal("100"), Decimal("100"), Decimal("0.0015"))
    assert primary == (Decimal("0.9975") / Decimal("1.0025"))
    assert secondary == (Decimal("0.9985") / Decimal("1.0015"))
    assert primary < Decimal("1")
    assert secondary < Decimal("1")
    assert all_long_result.primary_cost is not None
    assert all_long_result.secondary_cost is not None
    assert all_long_result.primary_cost.executed_transaction_sides == 60
    expected_nav = Decimal("1")
    for _ in range(30):
        expected_nav *= Decimal("1.01") * Decimal("0.9975") / Decimal("1.0025")
    assert all_long_result.primary_cost.candidate.net_ending_nav == expected_nav
    assert all_long_result.primary_cost.always_long.net_ending_nav == expected_nav
    expected_secondary_nav = Decimal("1")
    for _ in range(30):
        expected_secondary_nav *= Decimal("1.01") * Decimal("0.9985") / Decimal("1.0015")
    assert all_long_result.secondary_cost.candidate.net_ending_nav == expected_secondary_nav


def test_cash_and_always_long_controls_and_nav_drawdown(
    all_long_result: m033.M033Evaluation,
) -> None:
    scenario = all_long_result.primary_cost
    assert scenario is not None
    assert scenario.cash.net_total_return == Decimal("0")
    assert scenario.cash.net_ending_nav == Decimal("1")
    assert scenario.cash.net_max_drawdown == Decimal("0")
    assert scenario.always_long.net_total_return == scenario.candidate.net_total_return
    assert scenario.candidate.net_max_drawdown == Decimal("0")
    assert scenario.decision_frequency_exposure == Decimal("1")
    assert scenario.time_exposure == Decimal(1_379) / Decimal(1_440)
    assert scenario.net_expectancy_per_eligible_date == (
        Decimal("1.01") * Decimal("0.9975") / Decimal("1.0025") - Decimal("1")
    )
    assert scenario.net_expectancy_per_long_trade == scenario.net_expectancy_per_eligible_date
    assert scenario.gross_to_net_cost_drag_percentage_points > Decimal("0")
    assert scenario.monetary_turnover is None
    assert scenario.monetary_turnover_status == "NOT_DEFINED_IN_FROZEN_PREREGISTRATION"


def test_fixed_blocks_winner_concentration_and_bootstrap_are_reproducible(
    all_long_result: m033.M033Evaluation,
) -> None:
    eligible = tuple(
        decision
        for decision in all_long_result.decisions
        if decision.action is not m033.Action.UNAVAILABLE
    )
    scenario = m033._scenario(eligible, m033.PRIMARY_COST_PER_SIDE, sample_gates_passed=True)
    assert scenario is not None
    assert len(scenario.fixed_block_returns) == 3
    assert [(block.start_date, block.end_date) for block in scenario.fixed_block_returns] == [
        (date(2026, 10, 23), date(2026, 11, 1)),
        (date(2026, 11, 2), date(2026, 11, 11)),
        (date(2026, 11, 12), date(2026, 11, 21)),
    ]
    assert len(scenario.winner_concentration) == 2
    assert [row.requested_top_winners for row in scenario.winner_concentration] == [2, 5]
    comparison = scenario.paired_vs_cash.confidence_interval_95
    assert comparison is not None
    paired_return = Decimal("1.01") * Decimal("0.9975") / Decimal("1.0025") - Decimal("1")
    bootstrap_expected = Decimal(str(float(paired_return)))
    assert comparison.lower == bootstrap_expected
    assert comparison.upper == bootstrap_expected
    assert (
        m033._paired_bootstrap_ci([paired_return for _ in range(m033.EXPECTED_DECISION_COUNT)])
        == comparison
    )
    indices = m033._circular_block_indices(random.Random(m033.BOOTSTRAP_SEED))
    assert len(indices) == 30
    assert all(0 <= index < 30 for index in indices)
    for block_start in range(0, 30, m033.BOOTSTRAP_BLOCK_DAYS):
        block = indices[block_start : block_start + m033.BOOTSTRAP_BLOCK_DAYS]
        assert all((right - left) % 30 == 1 for left, right in zip(block, block[1:], strict=False))
    assert m033.BOOTSTRAP_REPLICATES == 10_000
    assert m033.BOOTSTRAP_BLOCK_STARTS == 5


def test_evaluation_reruns_are_deterministic(
    all_long_dataset: m033.M033Dataset,
    all_long_result: m033.M033Evaluation,
) -> None:
    rerun = m033.evaluate_m033(all_long_dataset)
    assert rerun == all_long_result


def test_pure_evaluation_does_not_open_market_data_files(
    all_long_dataset: m033.M033Dataset,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def deny_file_access(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("evaluate_m033 must not open files")

    monkeypatch.setattr(builtins, "open", deny_file_access)
    monkeypatch.setattr(Path, "open", deny_file_access)
    monkeypatch.setattr(Path, "read_bytes", deny_file_access)
    monkeypatch.setattr(Path, "read_text", deny_file_access)
    monkeypatch.setattr(zipfile, "ZipFile", deny_file_access)
    result = m033.evaluate_m033(all_long_dataset)
    assert result.evidence_scope == m033.ArchiveEvidenceKind.SYNTHETIC_TEST_ONLY.value
    assert result.status is m033.EvaluationStatus.EVALUABLE


def test_local_zip_loader_verifies_checksum_crc_and_12_column_schema(
    tmp_path: Path,
) -> None:
    payload = csv_payload(TEST_DAY)
    archive_name = f"BTCUSDC-1m-{TEST_DAY.isoformat()}.zip"
    archive_path = tmp_path / archive_name
    checksum_path = tmp_path / f"{archive_name}.CHECKSUM"
    member_name = f"BTCUSDC-1m-{TEST_DAY.isoformat()}.csv"
    with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(member_name, payload)
    digest = hashlib.sha256(archive_path.read_bytes()).hexdigest()
    checksum_path.write_text(f"{digest}  {archive_name}\n", encoding="utf-8")

    loaded = m033.load_daily_archive(m033.ArchiveFilePair(TEST_DAY, archive_path, checksum_path))
    assert len(loaded.candles) == m033.EXPECTED_BARS_PER_DAY
    assert loaded.archive_sha256 == digest
    assert loaded.checksum_sha256 == digest
    assert loaded.crc_verified


def test_local_zip_loader_rejects_checksum_mismatch(tmp_path: Path) -> None:
    archive_name = f"BTCUSDC-1m-{TEST_DAY.isoformat()}.zip"
    archive_path = tmp_path / archive_name
    checksum_path = tmp_path / f"{archive_name}.CHECKSUM"
    with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("synthetic.csv", csv_payload(TEST_DAY))
    checksum_path.write_text(f"{'0' * 64}\n", encoding="utf-8")
    with pytest.raises(m033.M033DataError, match="SHA-256 does not match"):
        m033.load_daily_archive(m033.ArchiveFilePair(TEST_DAY, archive_path, checksum_path))


def test_local_zip_loader_rejects_crc_failure_with_matching_manifest(
    tmp_path: Path,
) -> None:
    archive_name = f"BTCUSDC-1m-{TEST_DAY.isoformat()}.zip"
    archive_path = tmp_path / archive_name
    checksum_path = tmp_path / f"{archive_name}.CHECKSUM"
    member_name = f"BTCUSDC-1m-{TEST_DAY.isoformat()}.csv"
    with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_STORED) as archive:
        archive.writestr(member_name, csv_payload(TEST_DAY))
        info = archive.getinfo(member_name)
        filename_length_offset = info.header_offset + 26
    content = bytearray(archive_path.read_bytes())
    filename_length = int.from_bytes(
        content[filename_length_offset : filename_length_offset + 2], "little"
    )
    extra_length = int.from_bytes(
        content[filename_length_offset + 2 : filename_length_offset + 4], "little"
    )
    payload_offset = info.header_offset + 30 + filename_length + extra_length
    content[payload_offset + 2] ^= 1
    archive_path.write_bytes(content)
    digest = hashlib.sha256(content).hexdigest()
    checksum_path.write_text(f"{digest}  {archive_name}\n", encoding="utf-8")

    with pytest.raises(m033.M033DataError, match="ZIP CRC failure"):
        m033.load_daily_archive(m033.ArchiveFilePair(TEST_DAY, archive_path, checksum_path))


def test_empty_archive_manifest_fails_closed_without_file_reads() -> None:
    dataset = m033.load_m033_dataset(())
    assert dataset.archive_pair_count == 0
    assert dataset.archive_object_count == 0
    assert len(dataset.failures) >= m033.EXPECTED_ARCHIVE_COUNT
    assert any(failure.trading_date == date(2026, 10, 22) for failure in dataset.failures)


def test_local_archive_data_stays_inconclusive_without_external_admission() -> None:
    dataset = m033.M033Dataset(
        archives=(
            m033.DailyArchive(
                trading_date=date(2026, 10, 22),
                candles=(),
                evidence_kind=m033.ArchiveEvidenceKind.LOCAL_CHECKSUM_AND_CRC_VERIFIED,
            ),
        ),
        failures=(),
        archive_pair_count=1,
        archive_object_count=2,
    )
    result = m033.evaluate_m033(dataset)
    assert result.status is m033.EvaluationStatus.INCONCLUSIVE
    assert not result.metrics_are_decisional
    assert any("external source provenance" in reason for reason in result.reasons)


def test_synthetic_archive_set_end_to_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise the full pipeline with generated files, never empirical OOS data."""
    archive_dates = [date(2026, 10, 22) + timedelta(days=i) for i in range(32)]
    pairs: list[m033.ArchiveFilePair] = []
    for day_index, day in enumerate(archive_dates):
        archive_name = f"BTCUSDC-1m-{day.isoformat()}.zip"
        archive_path = tmp_path / archive_name
        checksum_path = tmp_path / f"{archive_name}.CHECKSUM"
        output = io.StringIO(newline="")
        writer = csv.writer(output, lineterminator="\n")
        start_us = epoch_microseconds(datetime.combine(day, time.min, tzinfo=UTC))
        for minute in range(1_440):
            open_price = 102 if minute == 480 else 100 if minute == 541 else 99
            close_price = 100 + min(day_index, 15) if minute == 539 else 99
            open_time = start_us + minute * 60_000_000
            writer.writerow(
                (
                    open_time,
                    open_price,
                    max(open_price, close_price) + 1,
                    min(open_price, close_price) - 1,
                    close_price,
                    0,
                    open_time + 59_999_999,
                    0,
                    0,
                    0,
                    0,
                    0,
                )
            )
        with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_STORED) as archive:
            archive.writestr(f"BTCUSDC-1m-{day.isoformat()}.csv", output.getvalue())
        digest = hashlib.sha256(archive_path.read_bytes()).hexdigest()
        checksum_path.write_text(f"{digest}  {archive_name}\n", encoding="utf-8")
        pairs.append(m033.ArchiveFilePair(day, archive_path, checksum_path))

    # Generated ZIPs are explicitly test-only; their local checksums grant no source rights.
    temp_root = tmp_path.resolve()
    original_loader = m033.load_daily_archive
    accessed: list[Path] = []

    def guarded_loader(pair: m033.ArchiveFilePair) -> m033.DailyArchive:
        for path in (pair.archive_path, pair.checksum_path):
            assert path.resolve().parent == temp_root
            accessed.append(path.resolve())
        loaded = original_loader(pair)
        return replace(loaded, evidence_kind=m033.ArchiveEvidenceKind.SYNTHETIC_TEST_ONLY)

    monkeypatch.setattr(m033, "load_daily_archive", guarded_loader)
    dataset = m033.load_m033_dataset(pairs)
    assert not dataset.failures
    assert (dataset.archive_pair_count, dataset.archive_object_count) == (32, 64)
    assert len(dataset.archives) == 32
    assert all(
        len(archive.candles) == 1_440 and archive.crc_verified for archive in dataset.archives
    )
    assert len(accessed) == 64 and len(set(accessed)) == 64

    result = m033.evaluate_m033(dataset)
    assert result.status is m033.EvaluationStatus.EVALUABLE
    assert not result.metrics_are_decisional
    assert result.evidence_scope == m033.ArchiveEvidenceKind.SYNTHETIC_TEST_ONLY.value
    assert (result.eligible_decision_count, result.long_decision_count) == (30, 15)
    for i, decision in enumerate(result.decisions):
        day = date(2026, 10, 23) + timedelta(days=i)
        expected_signal = Decimal(100 + min(i + 1, 15)) / Decimal(100 + min(i, 15)) - 1
        assert decision.decision_date == day
        assert decision.signal_return == expected_signal
        assert decision.action is (m033.Action.LONG if i < 15 else m033.Action.CASH)
        assert decision.signal_bar_close_time_utc == datetime.combine(
            day, time(8, 59, 59, 999999), tzinfo=UTC
        )
        assert decision.entry_time_utc == datetime.combine(day, time(9, 1), tzinfo=UTC)
        assert decision.exit_time_utc == datetime.combine(
            day + timedelta(days=1), time(8, 0), tzinfo=UTC
        )
        assert (decision.entry_open, decision.exit_open) == (Decimal(100), Decimal(102))

    for scenario, cost_bps in ((result.primary_cost, 25), (result.secondary_cost, 15)):
        assert scenario is not None
        factor = Fraction(102, 100) * Fraction(10_000 - cost_bps, 10_000 + cost_bps)
        expected_candidate = factor**15
        expected_benchmark = factor**30
        candidate = Decimal(expected_candidate.numerator) / Decimal(expected_candidate.denominator)
        benchmark = Decimal(expected_benchmark.numerator) / Decimal(expected_benchmark.denominator)
        assert abs(scenario.candidate.net_ending_nav - candidate) < Decimal("1e-24")
        assert abs(scenario.always_long.net_ending_nav - benchmark) < Decimal("1e-24")
        assert scenario.cash.net_ending_nav == 1
        assert scenario.candidate.net_max_drawdown == 0
        assert (scenario.trade_count, scenario.cash_decision_count) == (15, 15)
        assert scenario.executed_transaction_sides == 30
        assert scenario.paired_vs_cash.confidence_interval_95 is not None
        # Independent count oracle: the seeded 10,000 resamples' 2.5%/97.5%
        # quantiles contain 3 and 27 LONG days, respectively.
        per_trade = Decimal(factor.numerator) / Decimal(factor.denominator) - 1
        interval = scenario.paired_vs_cash.confidence_interval_95
        assert abs(interval.lower - per_trade * Decimal(3) / Decimal(30)) < Decimal("1e-15")
        assert abs(interval.upper - per_trade * Decimal(27) / Decimal(30)) < Decimal("1e-15")

    assert m033.evaluate_m033(dataset) == result
    classification = m033.classify_m033_outcome(result)
    assert classification == m033.classify_m033_outcome(result)
    assert classification.admission_status is m033.EvaluationStatus.EVALUABLE
    assert classification.frozen_rule_result is m033.OutcomeVerdict.OOS_FALSIFIED
    assert not classification.is_empirical_oos_verdict

    # Corrupt only a generated ZIP, then update its companion to reach the CRC gate.
    last = pairs[-1]
    original_bytes = last.archive_path.read_bytes()
    with zipfile.ZipFile(last.archive_path) as archive:
        member = archive.infolist()[0]
        payload_offset = (
            member.header_offset + 30 + len(member.filename.encode()) + len(member.extra)
        )
    corrupted = bytearray(original_bytes)
    corrupted[payload_offset + 2] ^= 1
    last.archive_path.write_bytes(corrupted)
    digest = hashlib.sha256(corrupted).hexdigest()
    last.checksum_path.write_text(f"{digest}  {last.archive_path.name}\n", encoding="utf-8")
    bad_crc = m033.load_m033_dataset(pairs)
    assert any("ZIP CRC failure" in failure.reason for failure in bad_crc.failures)
    crc_result = m033.evaluate_m033(bad_crc)
    assert crc_result.status is m033.EvaluationStatus.INCONCLUSIVE
    assert crc_result.eligible_decision_count == 29
    assert not crc_result.metrics_are_decisional
    assert (
        m033.classify_m033_outcome(crc_result).frozen_rule_result
        is m033.OutcomeVerdict.INCONCLUSIVE
    )

    last.archive_path.write_bytes(original_bytes)
    last.checksum_path.write_text(f"{'0' * 64}  {last.archive_path.name}\n", encoding="utf-8")
    bad_checksum = m033.load_m033_dataset(pairs)
    assert any("SHA-256 does not match" in failure.reason for failure in bad_checksum.failures)
    checksum_result = m033.evaluate_m033(bad_checksum)
    assert checksum_result.status is m033.EvaluationStatus.INCONCLUSIVE
    assert checksum_result.eligible_decision_count == 29
    assert not checksum_result.metrics_are_decisional
    assert (
        m033.classify_m033_outcome(checksum_result).frozen_rule_result
        is m033.OutcomeVerdict.INCONCLUSIVE
    )
    assert all(path.parent == temp_root for path in accessed)
