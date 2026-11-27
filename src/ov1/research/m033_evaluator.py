"""Offline evaluator for the frozen M033 BTCUSDC spot-momentum protocol.

The evaluator performs no network access. Archive files are opened only when a
caller explicitly supplies their local paths to :func:`load_m033_dataset`.
Daily archive checksums and ZIP CRCs are verified before parsing. A matching
checksum proves byte integrity against the supplied companion; source-acquisition
provenance still belongs to the separate acquisition receipt.

This module computes historical candle-price proxies. It does not model fills,
depth, latency, account-specific fees, or trading authorization.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import random
import re
import zipfile
import zlib
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from itertools import chain
from pathlib import Path

M033_FROZEN_PREREGISTRATION_SHA256 = (
    "085c5918b690cc7baf5027e34dad0abb1ad1a3a2dfaf80db0e82b0a02c5e6c5b"
)
DECISION_START = date(2026, 10, 23)
DECISION_END = date(2026, 11, 21)
ARCHIVE_START = date(2026, 10, 22)
ARCHIVE_END = date(2026, 11, 22)
EXPECTED_DECISION_COUNT = 30
EXPECTED_ARCHIVE_COUNT = 32
EXPECTED_ARCHIVE_OBJECT_COUNT = 64
EXPECTED_BARS_PER_DAY = 1_440
MICROSECONDS_PER_MINUTE = 60_000_000
CLOSE_OFFSET_MICROSECONDS = 59_999_999
SIGNAL_BAR_TIME = time(8, 59)
DECISION_TIME = time(9, 0)
ENTRY_BAR_TIME = time(9, 1)
EXIT_BAR_TIME = time(8, 0)
HOLDING_MINUTES = 1_379
PRIMARY_COST_PER_SIDE = Decimal("0.0025")
SECONDARY_COST_PER_SIDE = Decimal("0.0015")
BOOTSTRAP_BLOCK_DAYS = 7
BOOTSTRAP_BLOCK_STARTS = 5
BOOTSTRAP_REPLICATES = 10_000
BOOTSTRAP_SEED = 3301
INITIAL_NAV = Decimal("1")
ZERO = Decimal("0")
ONE = Decimal("1")
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_UNSIGNED_INTEGER_RE = re.compile(r"^(?:0|[1-9][0-9]*)$")

KLINE_HEADER = (
    "open_time",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "close_time",
    "quote_asset_volume",
    "number_of_trades",
    "taker_buy_base_asset_volume",
    "taker_buy_quote_asset_volume",
    "ignore",
)

FIXED_RETURN_BLOCKS = (
    (date(2026, 10, 23), date(2026, 11, 1)),
    (date(2026, 11, 2), date(2026, 11, 11)),
    (date(2026, 11, 12), date(2026, 11, 21)),
)


class M033DataError(ValueError):
    """A frozen M033 data or contract invariant failed."""


class Action(StrEnum):
    LONG = "LONG"
    CASH = "CASH"
    UNAVAILABLE = "UNAVAILABLE"


class EvaluationStatus(StrEnum):
    EVALUABLE = "EVALUABLE"
    INCONCLUSIVE = "INCONCLUSIVE"


class OutcomeVerdict(StrEnum):
    OOS_FALSIFIED = "OOS_FALSIFIED"
    OOS_PRELIMINARY_POSITIVE = "OOS_PRELIMINARY_POSITIVE"
    INCONCLUSIVE = "INCONCLUSIVE"


class ArchiveEvidenceKind(StrEnum):
    LOCAL_CHECKSUM_AND_CRC_VERIFIED = "LOCAL_CHECKSUM_AND_CRC_VERIFIED"
    SYNTHETIC_TEST_ONLY = "SYNTHETIC_TEST_ONLY"


@dataclass(frozen=True, slots=True)
class Candle:
    """One UTC one-minute spot kline, with timestamps stored in microseconds."""

    open_time_us: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    close_time_us: int
    quote_asset_volume: Decimal
    number_of_trades: int
    taker_buy_base_asset_volume: Decimal
    taker_buy_quote_asset_volume: Decimal
    ignore: str


@dataclass(frozen=True, slots=True)
class DailyArchive:
    trading_date: date
    candles: tuple[Candle, ...]
    evidence_kind: ArchiveEvidenceKind
    archive_sha256: str | None = None
    checksum_sha256: str | None = None
    crc_verified: bool = False


@dataclass(frozen=True, slots=True)
class ArchiveFilePair:
    trading_date: date
    archive_path: Path
    checksum_path: Path


@dataclass(frozen=True, slots=True)
class ArchiveFailure:
    trading_date: date | None
    reason: str


@dataclass(frozen=True, slots=True)
class M033Dataset:
    archives: tuple[DailyArchive, ...]
    failures: tuple[ArchiveFailure, ...]
    archive_pair_count: int
    archive_object_count: int
    external_admission_verified: bool = False


@dataclass(frozen=True, slots=True)
class Decision:
    decision_date: date
    action: Action
    signal_return: Decimal | None
    signal_bar_close_time_utc: datetime | None
    decision_time_utc: datetime | None
    entry_time_utc: datetime | None
    entry_open: Decimal | None
    exit_time_utc: datetime | None
    exit_open: Decimal | None
    gross_return: Decimal | None
    reason: str | None


@dataclass(frozen=True, slots=True)
class Performance:
    gross_total_return: Decimal
    net_total_return: Decimal
    gross_max_drawdown: Decimal
    net_max_drawdown: Decimal
    gross_ending_nav: Decimal
    net_ending_nav: Decimal


@dataclass(frozen=True, slots=True)
class ConfidenceInterval:
    lower: Decimal
    upper: Decimal


@dataclass(frozen=True, slots=True)
class PairedComparison:
    mean_daily_difference: Decimal | None
    confidence_interval_95: ConfidenceInterval | None


@dataclass(frozen=True, slots=True)
class BlockReturn:
    start_date: date
    end_date: date
    candidate_gross: Decimal
    candidate_net: Decimal
    always_long_net: Decimal


@dataclass(frozen=True, slots=True)
class WinnerConcentration:
    requested_top_winners: int
    replaced_winners: int
    net_return_after_cash_replacement: Decimal


@dataclass(frozen=True, slots=True)
class CostScenario:
    cost_per_side: Decimal
    candidate: Performance
    cash: Performance
    always_long: Performance
    net_expectancy_per_eligible_date: Decimal
    net_expectancy_per_long_trade: Decimal | None
    trade_count: int
    cash_decision_count: int
    decision_frequency_exposure: Decimal | None
    time_exposure: Decimal | None
    executed_transaction_sides: int
    monetary_turnover: None
    monetary_turnover_status: str
    gross_to_net_cost_drag_percentage_points: Decimal
    paired_vs_cash: PairedComparison
    paired_vs_always_long: PairedComparison
    fixed_block_returns: tuple[BlockReturn, ...]
    winner_concentration: tuple[WinnerConcentration, ...]


@dataclass(frozen=True, slots=True)
class M033Evaluation:
    status: EvaluationStatus
    decisions: tuple[Decision, ...]
    eligible_decision_count: int
    long_decision_count: int
    archive_pair_count: int
    archive_object_count: int
    evidence_scope: str
    metrics_are_decisional: bool
    reasons: tuple[str, ...]
    primary_cost: CostScenario | None
    secondary_cost: CostScenario | None
    beta_attribution: None
    beta_attribution_status: str
    turnover_definition_status: str


@dataclass(frozen=True, slots=True)
class M033OutcomeClassification:
    admission_status: EvaluationStatus
    frozen_rule_result: OutcomeVerdict
    is_empirical_oos_verdict: bool
    evidence_scope: str
    reason: str


def expected_decision_dates() -> tuple[date, ...]:
    count = (DECISION_END - DECISION_START).days + 1
    return tuple(DECISION_START + timedelta(days=offset) for offset in range(count))


def expected_archive_dates() -> tuple[date, ...]:
    count = (ARCHIVE_END - ARCHIVE_START).days + 1
    return tuple(ARCHIVE_START + timedelta(days=offset) for offset in range(count))


def verify_frozen_preregistration(path: Path) -> str:
    """Verify the exact pre-OOS preregistration bytes; reads no market data."""

    payload = path.read_bytes()
    digest = hashlib.sha256(payload).hexdigest()
    if digest != M033_FROZEN_PREREGISTRATION_SHA256:
        raise M033DataError(
            "M033 preregistration SHA-256 differs from the frozen receipt: "
            f"expected {M033_FROZEN_PREREGISTRATION_SHA256}, got {digest}"
        )
    try:
        json.loads(payload)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise M033DataError("frozen M033 preregistration is not valid UTF-8 JSON") from exc
    return digest


def _epoch_microseconds(timestamp: datetime) -> int:
    if timestamp.tzinfo is None or timestamp.utcoffset() != timedelta(0):
        raise M033DataError("timestamp must be timezone-aware UTC")
    delta = timestamp - _EPOCH
    return ((delta.days * 86_400 + delta.seconds) * 1_000_000) + delta.microseconds


def _minute_open_time_us(trading_date: date, minute_of_day: int) -> int:
    if not 0 <= minute_of_day < EXPECTED_BARS_PER_DAY:
        raise M033DataError("minute-of-day must be in [0, 1439]")
    bar_time = datetime.combine(trading_date, time.min, tzinfo=UTC) + timedelta(
        minutes=minute_of_day
    )
    return _epoch_microseconds(bar_time)


def _minute_time(trading_date: date, bar_time: time) -> datetime:
    return datetime.combine(trading_date, bar_time, tzinfo=UTC)


def _parse_unsigned_integer(value: str, field: str) -> int:
    if _UNSIGNED_INTEGER_RE.fullmatch(value) is None:
        raise M033DataError(f"{field} must be an unsigned base-10 integer")
    return int(value)


def _parse_decimal(value: str, field: str) -> Decimal:
    if not value:
        raise M033DataError(f"{field} is empty")
    try:
        parsed = Decimal(value)
    except InvalidOperation as exc:
        raise M033DataError(f"{field} is not a decimal number") from exc
    if not parsed.is_finite():
        raise M033DataError(f"{field} must be finite")
    return parsed


def _parse_kline_row(row: Sequence[str], row_number: int) -> Candle:
    if len(row) != len(KLINE_HEADER):
        raise M033DataError(
            f"CSV row {row_number} has {len(row)} fields; expected {len(KLINE_HEADER)}"
        )
    try:
        return Candle(
            open_time_us=_parse_unsigned_integer(row[0], "open_time"),
            open=_parse_decimal(row[1], "open"),
            high=_parse_decimal(row[2], "high"),
            low=_parse_decimal(row[3], "low"),
            close=_parse_decimal(row[4], "close"),
            volume=_parse_decimal(row[5], "volume"),
            close_time_us=_parse_unsigned_integer(row[6], "close_time"),
            quote_asset_volume=_parse_decimal(row[7], "quote_asset_volume"),
            number_of_trades=_parse_unsigned_integer(row[8], "number_of_trades"),
            taker_buy_base_asset_volume=_parse_decimal(row[9], "taker_buy_base_asset_volume"),
            taker_buy_quote_asset_volume=_parse_decimal(row[10], "taker_buy_quote_asset_volume"),
            ignore=row[11],
        )
    except M033DataError as exc:
        raise M033DataError(f"CSV row {row_number}: {exc}") from exc


def _validate_candle_values(candle: Candle, row_number: int) -> None:
    if type(candle.open_time_us) is not int or type(candle.close_time_us) is not int:
        raise M033DataError(f"bar {row_number}: timestamps must be integer microseconds")
    if type(candle.number_of_trades) is not int or candle.number_of_trades < 0:
        raise M033DataError(f"bar {row_number}: number_of_trades must be a nonnegative integer")

    prices = (candle.open, candle.high, candle.low, candle.close)
    if any(not isinstance(value, Decimal) for value in prices):
        raise M033DataError(f"bar {row_number}: OHLC prices must be Decimal values")
    if any(not value.is_finite() or value <= ZERO for value in prices):
        raise M033DataError(f"bar {row_number}: OHLC prices must be finite and positive")
    if (
        candle.high < candle.low
        or candle.high < candle.open
        or candle.high < candle.close
        or candle.low > candle.open
        or candle.low > candle.close
    ):
        raise M033DataError(f"bar {row_number}: OHLC bounds are inconsistent")

    volumes = (
        candle.volume,
        candle.quote_asset_volume,
        candle.taker_buy_base_asset_volume,
        candle.taker_buy_quote_asset_volume,
    )
    if any(not isinstance(value, Decimal) for value in volumes):
        raise M033DataError(f"bar {row_number}: volumes must be Decimal values")
    if any(not value.is_finite() or value < ZERO for value in volumes):
        raise M033DataError(f"bar {row_number}: volumes must be finite and nonnegative")
    if not isinstance(candle.ignore, str):
        raise M033DataError(f"bar {row_number}: ignore field must remain text")


def validate_daily_archive(trading_date: date, candles: Sequence[Candle]) -> None:
    """Enforce the frozen 1,440-row, UTC-microsecond daily kline contract."""

    if isinstance(trading_date, datetime) or not isinstance(trading_date, date):
        raise M033DataError("archive identity must be a calendar date")
    if len(candles) != EXPECTED_BARS_PER_DAY:
        raise M033DataError(f"{trading_date}: expected 1440 bars, found {len(candles)}")

    for index, candle in enumerate(candles):
        _validate_candle_values(candle, index)

    timestamps = [candle.open_time_us for candle in candles]
    if len(set(timestamps)) != len(timestamps):
        raise M033DataError(f"{trading_date}: duplicate open_time timestamp")
    if any(right < left for left, right in zip(timestamps, timestamps[1:], strict=False)):
        raise M033DataError(f"{trading_date}: bars are unordered or timestamps regress")

    day_start_us = _minute_open_time_us(trading_date, 0)
    for index, candle in enumerate(candles):
        expected_open_us = day_start_us + index * MICROSECONDS_PER_MINUTE
        if candle.open_time_us != expected_open_us:
            if candle.open_time_us > expected_open_us:
                detail = "missing minute or out-of-sequence timestamp"
            else:
                detail = "out-of-day or misaligned timestamp"
            raise M033DataError(
                f"{trading_date}: bar {index} {detail}; "
                f"expected {expected_open_us}, got {candle.open_time_us}"
            )
        expected_close_us = expected_open_us + CLOSE_OFFSET_MICROSECONDS
        if candle.close_time_us != expected_close_us:
            raise M033DataError(
                f"{trading_date}: bar {index} close_time mismatch; "
                f"expected {expected_close_us}, got {candle.close_time_us}"
            )


def _checksum_digest(checksum_text: str, archive_name: str) -> str:
    """Parse a SHA-256 companion containing a digest, optionally followed by name."""

    fields = checksum_text.strip().split()
    if len(fields) not in (1, 2) or _SHA256_RE.fullmatch(fields[0]) is None:
        raise M033DataError(
            "checksum companion must contain a SHA-256 digest and optional filename"
        )
    if len(fields) == 2 and fields[1].removeprefix("*") != archive_name:
        raise M033DataError("checksum companion filename does not match archive")
    return fields[0].lower()


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _parse_csv_stream(stream: io.TextIOBase, trading_date: date) -> tuple[Candle, ...]:
    reader = csv.reader(stream, strict=True)
    first_row = next(reader, None)
    if first_row is None:
        raise M033DataError(f"{trading_date}: CSV payload is empty")
    rows: Iterable[Sequence[str]]
    if tuple(first_row) == KLINE_HEADER:
        rows = reader
        first_data_row_number = 2
    else:
        rows = chain((first_row,), reader)
        first_data_row_number = 1

    candles: list[Candle] = []
    for offset, row in enumerate(rows):
        candles.append(_parse_kline_row(row, first_data_row_number + offset))
    validate_daily_archive(trading_date, candles)
    return tuple(candles)


def load_daily_archive(pair: ArchiveFilePair) -> DailyArchive:
    """Load one explicitly supplied local ZIP/checksum pair without extraction."""

    expected_name = f"BTCUSDC-1m-{pair.trading_date.isoformat()}.zip"
    if pair.archive_path.name != expected_name:
        raise M033DataError(
            f"archive identity mismatch: expected {expected_name}, got {pair.archive_path.name}"
        )
    if pair.checksum_path.name != f"{expected_name}.CHECKSUM":
        raise M033DataError("checksum object name must be the exact archive name plus .CHECKSUM")

    expected_digest = _checksum_digest(
        pair.checksum_path.read_text(encoding="utf-8"), pair.archive_path.name
    )
    actual_digest = _file_sha256(pair.archive_path)
    if actual_digest != expected_digest:
        raise M033DataError(
            f"{pair.trading_date}: archive SHA-256 does not match its checksum companion"
        )

    with zipfile.ZipFile(pair.archive_path, "r") as archive:
        try:
            corrupt_member = archive.testzip()
        except (EOFError, zipfile.BadZipFile, zlib.error) as exc:
            raise M033DataError(f"{pair.trading_date}: ZIP CRC/read validation failed") from exc
        if corrupt_member is not None:
            raise M033DataError(f"{pair.trading_date}: ZIP CRC failure in {corrupt_member}")
        csv_members = [
            info
            for info in archive.infolist()
            if not info.is_dir() and info.filename.lower().endswith(".csv")
        ]
        if len(csv_members) != 1:
            raise M033DataError(
                f"{pair.trading_date}: ZIP must contain exactly one CSV payload; "
                f"found {len(csv_members)}"
            )
        with (
            archive.open(csv_members[0], "r") as raw_stream,
            io.TextIOWrapper(raw_stream, encoding="utf-8", newline="") as text_stream,
        ):
            candles = _parse_csv_stream(text_stream, pair.trading_date)

    return DailyArchive(
        trading_date=pair.trading_date,
        candles=candles,
        evidence_kind=ArchiveEvidenceKind.LOCAL_CHECKSUM_AND_CRC_VERIFIED,
        archive_sha256=actual_digest,
        checksum_sha256=expected_digest,
        crc_verified=True,
    )


def load_m033_dataset(
    pairs: Sequence[ArchiveFilePair], *, external_admission_verified: bool = False
) -> M033Dataset:
    """Load local archives; external source, rights, and authorization admission is separate."""

    failures: list[ArchiveFailure] = []
    archives: list[DailyArchive] = []
    expected_dates = set(expected_archive_dates())
    by_date: dict[date, list[ArchiveFilePair]] = {}
    for pair in pairs:
        by_date.setdefault(pair.trading_date, []).append(pair)

    if len(pairs) != EXPECTED_ARCHIVE_COUNT:
        failures.append(
            ArchiveFailure(
                None,
                f"manifest has {len(pairs)} archive pairs; expected {EXPECTED_ARCHIVE_COUNT}",
            )
        )
    for unexpected_date in sorted(set(by_date) - expected_dates):
        failures.append(ArchiveFailure(unexpected_date, "archive date is outside frozen range"))

    for missing_date in sorted(expected_dates - set(by_date)):
        failures.append(ArchiveFailure(missing_date, "archive/checksum pair is missing"))

    paths = [
        str(path.absolute()).casefold()
        for pair in pairs
        for path in (pair.archive_path, pair.checksum_path)
    ]
    path_counts = Counter(paths)
    repeated_paths = {path for path, count in path_counts.items() if count > 1}
    if repeated_paths:
        failures.append(ArchiveFailure(None, "manifest reuses an archive or checksum object path"))

    for trading_date in expected_archive_dates():
        date_pairs = by_date.get(trading_date, [])
        if len(date_pairs) > 1:
            failures.append(ArchiveFailure(trading_date, "duplicate archive/checksum date pair"))
            continue
        if len(date_pairs) != 1:
            continue
        pair = date_pairs[0]
        pair_paths = (
            str(pair.archive_path.absolute()).casefold(),
            str(pair.checksum_path.absolute()).casefold(),
        )
        if any(path in repeated_paths for path in pair_paths):
            failures.append(
                ArchiveFailure(trading_date, "archive/checksum object path is duplicated")
            )
            continue
        try:
            archives.append(load_daily_archive(pair))
        except (OSError, UnicodeError, csv.Error, zipfile.BadZipFile, M033DataError) as exc:
            failures.append(ArchiveFailure(trading_date, str(exc)))

    return M033Dataset(
        archives=tuple(archives),
        failures=tuple(failures),
        archive_pair_count=len(pairs),
        archive_object_count=len(set(paths)),
        external_admission_verified=external_admission_verified,
    )


def compute_signal_return(previous_close: Decimal, current_close: Decimal) -> Decimal:
    """Frozen 24-hour close-to-close return using only D-1 and D 08:59 closes."""

    if not previous_close.is_finite() or previous_close <= ZERO:
        raise M033DataError("previous signal close must be finite and positive")
    if not current_close.is_finite() or current_close <= ZERO:
        raise M033DataError("current signal close must be finite and positive")
    return current_close / previous_close - ONE


def action_for_signal(signal_return: Decimal) -> Action:
    if not signal_return.is_finite():
        raise M033DataError("signal return must be finite")
    return Action.LONG if signal_return > ZERO else Action.CASH


def long_net_factor(entry_open: Decimal, exit_open: Decimal, cost_per_side: Decimal) -> Decimal:
    """Frozen NAV factor; c is combined fee/slippage applied once per side."""

    if not entry_open.is_finite() or entry_open <= ZERO:
        raise M033DataError("entry open must be finite and positive")
    if not exit_open.is_finite() or exit_open <= ZERO:
        raise M033DataError("exit open must be finite and positive")
    if not cost_per_side.is_finite() or not ZERO <= cost_per_side < ONE:
        raise M033DataError("per-side cost must be finite and in [0, 1)")
    return (exit_open / entry_open) * (ONE - cost_per_side) / (ONE + cost_per_side)


def _archive_origin(archives: Sequence[DailyArchive]) -> str:
    kinds = {archive.evidence_kind for archive in archives}
    if not kinds:
        return "NO_ARCHIVES"
    if kinds == {ArchiveEvidenceKind.SYNTHETIC_TEST_ONLY}:
        return ArchiveEvidenceKind.SYNTHETIC_TEST_ONLY.value
    if kinds == {ArchiveEvidenceKind.LOCAL_CHECKSUM_AND_CRC_VERIFIED}:
        return ArchiveEvidenceKind.LOCAL_CHECKSUM_AND_CRC_VERIFIED.value
    return "MIXED_EVIDENCE_ORIGINS"


def _decision_record(
    trading_date: date,
    bars_by_date: dict[date, dict[int, Candle]],
    archive_errors: dict[date, str],
) -> Decision:
    required_dates = (
        trading_date - timedelta(days=1),
        trading_date,
        trading_date + timedelta(days=1),
    )
    missing = [day for day in required_dates if day not in bars_by_date]
    if missing:
        reasons = [
            f"{day}: {archive_errors.get(day, 'archive is missing or invalid')}" for day in missing
        ]
        return Decision(
            decision_date=trading_date,
            action=Action.UNAVAILABLE,
            signal_return=None,
            signal_bar_close_time_utc=None,
            decision_time_utc=None,
            entry_time_utc=None,
            entry_open=None,
            exit_time_utc=None,
            exit_open=None,
            gross_return=None,
            reason="; ".join(reasons),
        )

    previous_signal_bar = bars_by_date[required_dates[0]][
        _minute_open_time_us(required_dates[0], SIGNAL_BAR_TIME.hour * 60 + SIGNAL_BAR_TIME.minute)
    ]
    current_signal_bar = bars_by_date[trading_date][
        _minute_open_time_us(trading_date, SIGNAL_BAR_TIME.hour * 60 + SIGNAL_BAR_TIME.minute)
    ]
    signal = compute_signal_return(previous_signal_bar.close, current_signal_bar.close)
    action = action_for_signal(signal)
    entry_bar = bars_by_date[trading_date][
        _minute_open_time_us(trading_date, ENTRY_BAR_TIME.hour * 60 + ENTRY_BAR_TIME.minute)
    ]
    exit_bar = bars_by_date[required_dates[2]][
        _minute_open_time_us(required_dates[2], EXIT_BAR_TIME.hour * 60 + EXIT_BAR_TIME.minute)
    ]
    return Decision(
        decision_date=trading_date,
        action=action,
        signal_return=signal,
        signal_bar_close_time_utc=_EPOCH + timedelta(microseconds=current_signal_bar.close_time_us),
        decision_time_utc=_minute_time(trading_date, DECISION_TIME),
        entry_time_utc=_minute_time(trading_date, ENTRY_BAR_TIME),
        entry_open=entry_bar.open,
        exit_time_utc=_minute_time(required_dates[2], EXIT_BAR_TIME),
        exit_open=exit_bar.open,
        gross_return=(exit_bar.open / entry_bar.open - ONE) if action is Action.LONG else ZERO,
        reason=None,
    )


def _max_drawdown(factors: Sequence[Decimal]) -> tuple[Decimal, Decimal]:
    nav = INITIAL_NAV
    peak = INITIAL_NAV
    max_drawdown = ZERO
    for factor in factors:
        nav *= factor
        if nav > peak:
            peak = nav
        if peak > ZERO:
            max_drawdown = max(max_drawdown, (peak - nav) / peak)
    return nav - INITIAL_NAV, max_drawdown


def _paired_bootstrap_ci(differences: Sequence[Decimal]) -> ConfidenceInterval:
    if len(differences) != EXPECTED_DECISION_COUNT:
        raise M033DataError("bootstrap requires exactly 30 paired daily differences")
    rng = random.Random(BOOTSTRAP_SEED)
    values = [float(value) for value in differences]
    replicate_means: list[float] = []
    for _ in range(BOOTSTRAP_REPLICATES):
        indices = _circular_block_indices(rng)
        replicate_means.append(sum(values[index] for index in indices) / EXPECTED_DECISION_COUNT)
    replicate_means.sort()
    lower = _linear_percentile(replicate_means, 0.025)
    upper = _linear_percentile(replicate_means, 0.975)
    return ConfidenceInterval(Decimal(str(lower)), Decimal(str(upper)))


def _circular_block_indices(rng: random.Random) -> tuple[int, ...]:
    starts = [rng.randrange(EXPECTED_DECISION_COUNT) for _ in range(BOOTSTRAP_BLOCK_STARTS)]
    indices = [
        (start + offset) % EXPECTED_DECISION_COUNT
        for start in starts
        for offset in range(BOOTSTRAP_BLOCK_DAYS)
    ]
    return tuple(indices[:EXPECTED_DECISION_COUNT])


def _linear_percentile(sorted_values: Sequence[float], probability: float) -> float:
    if not sorted_values:
        raise M033DataError("cannot compute a percentile from no bootstrap replicates")
    position = probability * (len(sorted_values) - 1)
    lower_index = int(position)
    upper_index = min(lower_index + 1, len(sorted_values) - 1)
    fraction = position - lower_index
    return (
        sorted_values[lower_index]
        + (sorted_values[upper_index] - sorted_values[lower_index]) * fraction
    )


def _performance(gross_factors: Sequence[Decimal], net_factors: Sequence[Decimal]) -> Performance:
    gross_return, gross_drawdown = _max_drawdown(gross_factors)
    net_return, net_drawdown = _max_drawdown(net_factors)
    return Performance(
        gross_total_return=gross_return,
        net_total_return=net_return,
        gross_max_drawdown=gross_drawdown,
        net_max_drawdown=net_drawdown,
        gross_ending_nav=INITIAL_NAV + gross_return,
        net_ending_nav=INITIAL_NAV + net_return,
    )


def _compounded_return(factors: Sequence[Decimal]) -> Decimal:
    nav = INITIAL_NAV
    for factor in factors:
        nav *= factor
    return nav - INITIAL_NAV


def _top_winner_replacements(
    decisions: Sequence[Decision],
    net_factors: Sequence[Decimal],
) -> tuple[WinnerConcentration, ...]:
    winners = [
        (index, net_factors[index] - ONE)
        for index, decision in enumerate(decisions)
        if decision.action is Action.LONG and net_factors[index] > ONE
    ]
    results: list[WinnerConcentration] = []
    for count in (2, 5):
        selected = sorted(winners, key=lambda row: (-row[1], row[0]))[:count]
        selected_indices = {row[0] for row in selected}
        adjusted = [
            ONE if index in selected_indices else factor for index, factor in enumerate(net_factors)
        ]
        results.append(
            WinnerConcentration(
                requested_top_winners=count,
                replaced_winners=len(selected),
                net_return_after_cash_replacement=_compounded_return(adjusted),
            )
        )
    return tuple(results)


def _fixed_block_returns(
    decisions: Sequence[Decision],
    candidate_gross: Sequence[Decimal],
    candidate_net: Sequence[Decimal],
    always_net: Sequence[Decimal],
) -> tuple[BlockReturn, ...]:
    by_date = {decision.decision_date: index for index, decision in enumerate(decisions)}
    results: list[BlockReturn] = []
    for start, end in FIXED_RETURN_BLOCKS:
        try:
            indices = [
                by_date[start + timedelta(days=offset)] for offset in range((end - start).days + 1)
            ]
        except KeyError:
            return ()
        results.append(
            BlockReturn(
                start_date=start,
                end_date=end,
                candidate_gross=_compounded_return([candidate_gross[index] for index in indices]),
                candidate_net=_compounded_return([candidate_net[index] for index in indices]),
                always_long_net=_compounded_return([always_net[index] for index in indices]),
            )
        )
    return tuple(results)


def _scenario(
    decisions: Sequence[Decision],
    cost_per_side: Decimal,
    sample_gates_passed: bool,
) -> CostScenario | None:
    if not decisions:
        return None

    candidate_gross: list[Decimal] = []
    candidate_net: list[Decimal] = []
    always_gross: list[Decimal] = []
    always_net: list[Decimal] = []
    cash_factors: list[Decimal] = []
    long_count = 0
    cash_count = 0
    for decision in decisions:
        if decision.entry_open is None or decision.exit_open is None:
            raise M033DataError("eligible decision is missing an entry or exit price")
        gross_long_factor = decision.exit_open / decision.entry_open
        always_gross.append(gross_long_factor)
        always_net.append(long_net_factor(decision.entry_open, decision.exit_open, cost_per_side))
        cash_factors.append(ONE)
        if decision.action is Action.LONG:
            long_count += 1
            candidate_gross.append(gross_long_factor)
            candidate_net.append(
                long_net_factor(decision.entry_open, decision.exit_open, cost_per_side)
            )
        else:
            cash_count += 1
            candidate_gross.append(ONE)
            candidate_net.append(ONE)

    candidate_performance = _performance(candidate_gross, candidate_net)
    cash_performance = _performance(cash_factors, cash_factors)
    always_performance = _performance(always_gross, always_net)
    candidate_daily_net = [factor - ONE for factor in candidate_net]
    cash_daily_net = [ZERO for _ in decisions]
    always_daily_net = [factor - ONE for factor in always_net]

    if sample_gates_passed:
        mean_vs_cash = sum(candidate_daily_net, ZERO) / len(decisions)
        mean_vs_always = sum(
            (
                candidate_return - benchmark_return
                for candidate_return, benchmark_return in zip(
                    candidate_daily_net, always_daily_net, strict=True
                )
            ),
            ZERO,
        ) / len(decisions)
        comparison_cash = PairedComparison(
            mean_daily_difference=mean_vs_cash,
            confidence_interval_95=_paired_bootstrap_ci(
                [
                    candidate - benchmark
                    for candidate, benchmark in zip(
                        candidate_daily_net, cash_daily_net, strict=True
                    )
                ]
            ),
        )
        comparison_always = PairedComparison(
            mean_daily_difference=mean_vs_always,
            confidence_interval_95=_paired_bootstrap_ci(
                [
                    candidate - benchmark
                    for candidate, benchmark in zip(
                        candidate_daily_net, always_daily_net, strict=True
                    )
                ]
            ),
        )
    else:
        comparison_cash = PairedComparison(None, None)
        comparison_always = PairedComparison(None, None)

    full_window = (
        len(decisions) == EXPECTED_DECISION_COUNT
        and tuple(decision.decision_date for decision in decisions) == expected_decision_dates()
    )
    block_returns = (
        _fixed_block_returns(
            decisions,
            candidate_gross,
            candidate_net,
            always_net,
        )
        if full_window
        else ()
    )
    concentration = _top_winner_replacements(decisions, candidate_net) if full_window else ()
    count = len(decisions)
    return CostScenario(
        cost_per_side=cost_per_side,
        candidate=candidate_performance,
        cash=cash_performance,
        always_long=always_performance,
        net_expectancy_per_eligible_date=sum(candidate_daily_net, ZERO) / Decimal(len(decisions)),
        net_expectancy_per_long_trade=(
            sum(candidate_daily_net, ZERO) / Decimal(long_count) if long_count else None
        ),
        trade_count=long_count,
        cash_decision_count=cash_count,
        decision_frequency_exposure=Decimal(long_count) / Decimal(count),
        time_exposure=(Decimal(long_count * HOLDING_MINUTES) / Decimal(count * 1_440)),
        executed_transaction_sides=long_count * 2,
        monetary_turnover=None,
        monetary_turnover_status="NOT_DEFINED_IN_FROZEN_PREREGISTRATION",
        gross_to_net_cost_drag_percentage_points=(
            candidate_performance.gross_total_return - candidate_performance.net_total_return
        )
        * Decimal(100),
        paired_vs_cash=comparison_cash,
        paired_vs_always_long=comparison_always,
        fixed_block_returns=block_returns,
        winner_concentration=concentration,
    )


def evaluate_m033(dataset: M033Dataset) -> M033Evaluation:
    """Evaluate only the frozen 30 dates from explicitly supplied local rows."""

    reasons: list[str] = []
    if dataset.archive_pair_count != EXPECTED_ARCHIVE_COUNT:
        reasons.append(
            f"archive pair count {dataset.archive_pair_count}; expected {EXPECTED_ARCHIVE_COUNT}"
        )
    if dataset.archive_object_count != EXPECTED_ARCHIVE_OBJECT_COUNT:
        reasons.append(
            f"archive/checksum object count {dataset.archive_object_count}; "
            f"expected {EXPECTED_ARCHIVE_OBJECT_COUNT}"
        )
    reasons.extend(
        f"{failure.trading_date or 'manifest'}: {failure.reason}" for failure in dataset.failures
    )

    origin = _archive_origin(dataset.archives)
    if origin == "MIXED_EVIDENCE_ORIGINS":
        reasons.append("dataset mixes synthetic and local archive evidence")
    if (
        origin == ArchiveEvidenceKind.LOCAL_CHECKSUM_AND_CRC_VERIFIED.value
        and not dataset.external_admission_verified
    ):
        reasons.append(
            "external source provenance, publication, rights, and acquisition authorization "
            "must be verified separately"
        )

    archives_by_date: dict[date, DailyArchive] = {}
    invalid_dates: dict[date, str] = {}
    duplicate_dates = {
        trading_date
        for trading_date, count in Counter(
            archive.trading_date for archive in dataset.archives
        ).items()
        if count > 1
    }
    for duplicate_date in sorted(duplicate_dates):
        invalid_dates[duplicate_date] = "duplicate archive date"
        reasons.append(f"{duplicate_date}: duplicate archive date")

    for archive in dataset.archives:
        if archive.trading_date in duplicate_dates:
            continue
        if archive.trading_date not in set(expected_archive_dates()):
            invalid_dates[archive.trading_date] = "archive date is outside frozen range"
            reasons.append(f"{archive.trading_date}: archive date is outside frozen range")
            continue
        try:
            if archive.evidence_kind is ArchiveEvidenceKind.LOCAL_CHECKSUM_AND_CRC_VERIFIED:
                if (
                    archive.archive_sha256 is None
                    or archive.checksum_sha256 is None
                    or archive.archive_sha256 != archive.checksum_sha256
                    or not archive.crc_verified
                ):
                    raise M033DataError("archive checksum/CRC evidence is incomplete")
            elif archive.evidence_kind is not ArchiveEvidenceKind.SYNTHETIC_TEST_ONLY:
                raise M033DataError("archive evidence origin is not admitted")
            validate_daily_archive(archive.trading_date, archive.candles)
            archives_by_date[archive.trading_date] = archive
        except M033DataError as exc:
            invalid_dates[archive.trading_date] = str(exc)
            reasons.append(f"{archive.trading_date}: {exc}")

    expected_dates = set(expected_archive_dates())
    for missing_date in sorted(expected_dates - set(archives_by_date)):
        if missing_date not in invalid_dates and not any(
            failure.trading_date == missing_date for failure in dataset.failures
        ):
            invalid_dates[missing_date] = "archive is missing"
            reasons.append(f"{missing_date}: archive is missing")

    bars_by_date = {
        trading_date: {candle.open_time_us: candle for candle in archive.candles}
        for trading_date, archive in archives_by_date.items()
    }
    decisions = tuple(
        _decision_record(day, bars_by_date, invalid_dates) for day in expected_decision_dates()
    )
    eligible = tuple(
        decision for decision in decisions if decision.action is not Action.UNAVAILABLE
    )
    long_count = sum(decision.action is Action.LONG for decision in eligible)

    if len(eligible) != EXPECTED_DECISION_COUNT:
        reasons.append(
            f"eligible decisions {len(eligible)}/{EXPECTED_DECISION_COUNT}; all 30 are required"
        )
    if long_count < 10:
        reasons.append(f"LONG decisions {long_count}; at least 10 are required")
    if len(archives_by_date) != EXPECTED_ARCHIVE_COUNT:
        reasons.append(f"validated archive dates {len(archives_by_date)}/{EXPECTED_ARCHIVE_COUNT}")

    status = (
        EvaluationStatus.EVALUABLE
        if not reasons
        and len(eligible) == EXPECTED_DECISION_COUNT
        and long_count >= 10
        and len(archives_by_date) == EXPECTED_ARCHIVE_COUNT
        else EvaluationStatus.INCONCLUSIVE
    )
    metrics_are_decisional = (
        status is EvaluationStatus.EVALUABLE
        and origin == ArchiveEvidenceKind.LOCAL_CHECKSUM_AND_CRC_VERIFIED.value
        and dataset.external_admission_verified
    )
    return M033Evaluation(
        status=status,
        decisions=decisions,
        eligible_decision_count=len(eligible),
        long_decision_count=long_count,
        archive_pair_count=dataset.archive_pair_count,
        archive_object_count=dataset.archive_object_count,
        evidence_scope=origin,
        metrics_are_decisional=metrics_are_decisional,
        reasons=tuple(dict.fromkeys(reasons)),
        primary_cost=_scenario(
            eligible, PRIMARY_COST_PER_SIDE, status is EvaluationStatus.EVALUABLE
        ),
        secondary_cost=_scenario(
            eligible, SECONDARY_COST_PER_SIDE, status is EvaluationStatus.EVALUABLE
        ),
        beta_attribution=None,
        beta_attribution_status="NOT_DEFINED_IN_FROZEN_PREREGISTRATION",
        turnover_definition_status="MONETARY_TURNOVER_NOT_DEFINED_IN_FROZEN_PREREGISTRATION",
    )


def classify_m033_outcome(evaluation: M033Evaluation) -> M033OutcomeClassification:
    """Apply only frozen primary-cost comparisons after all admission gates pass."""

    evidence_is_admitted = (
        evaluation.status is EvaluationStatus.EVALUABLE
        and evaluation.eligible_decision_count == EXPECTED_DECISION_COUNT
        and evaluation.long_decision_count >= 10
        and evaluation.archive_pair_count == EXPECTED_ARCHIVE_COUNT
        and evaluation.archive_object_count == EXPECTED_ARCHIVE_OBJECT_COUNT
        and not evaluation.reasons
        and evaluation.primary_cost is not None
    )
    if not evidence_is_admitted:
        return M033OutcomeClassification(
            admission_status=evaluation.status,
            frozen_rule_result=OutcomeVerdict.INCONCLUSIVE,
            is_empirical_oos_verdict=False,
            evidence_scope=evaluation.evidence_scope,
            reason="frozen data-admission or minimum-sample gate is not satisfied",
        )

    primary = evaluation.primary_cost
    if primary is None:  # Keeps the type narrowing explicit after the admission guard.
        raise M033DataError("admitted M033 evaluation is missing primary-cost results")
    candidate_return = primary.candidate.net_total_return
    if (
        candidate_return <= primary.cash.net_total_return
        or candidate_return <= primary.always_long.net_total_return
    ):
        outcome = OutcomeVerdict.OOS_FALSIFIED
        reason = "primary-cost compounded return does not strictly exceed both controls"
    else:
        outcome = OutcomeVerdict.OOS_PRELIMINARY_POSITIVE
        reason = "primary-cost compounded return strictly exceeds both controls"

    is_empirical = (
        evaluation.metrics_are_decisional
        and evaluation.evidence_scope == ArchiveEvidenceKind.LOCAL_CHECKSUM_AND_CRC_VERIFIED.value
    )
    if not is_empirical:
        reason += "; synthetic or non-admitted evidence, not an empirical OOS verdict"
    return M033OutcomeClassification(
        admission_status=evaluation.status,
        frozen_rule_result=outcome,
        is_empirical_oos_verdict=is_empirical,
        evidence_scope=evaluation.evidence_scope,
        reason=reason,
    )
