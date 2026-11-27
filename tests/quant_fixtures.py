from __future__ import annotations

from datetime import datetime
from pathlib import Path

from ov1.market.normalize import (
    AuthoritativeCausalView,
    VerifiedReplaySession,
    _VerifiedReplaySessionAPI,
)


def verified_index_replay(
    directory: Path,
    session_id: str,
    observations: tuple[tuple[datetime, float, str, str], ...],
    *,
    view_at_last_observation: bool = False,
) -> tuple[_VerifiedReplaySessionAPI, AuthoritativeCausalView]:
    """Build a sealed synthetic index session and its requested replay prefix."""

    from tests.test_market_data_capture import (
        _append_market,
        _install_market_clock_override,
        _new_writer,
    )

    channel = "deribit_price_index.btc_usdc"
    writer = _new_writer(directory, session_id, channels=(channel,))
    _install_market_clock_override(
        writer, [(observed_at, observed_at, observed_at) for observed_at, _, _, _ in observations]
    )
    active: tuple[str, str] | None = None
    last_observation_sequence: int | None = None
    for index, (observed_at, price, continuity_id, connection_id) in enumerate(observations):
        next_active = (continuity_id, connection_id)
        if next_active != active:
            if active is None:
                writer.append_lifecycle(
                    "CONNECTING", continuity_id=continuity_id, connection_id=connection_id
                )
                writer.append_lifecycle(
                    "CONNECTED", continuity_id=continuity_id, connection_id=connection_id
                )
            else:
                old_continuity, old_connection = active
                writer.append_lifecycle(
                    "DISCONNECTED",
                    continuity_id=old_continuity,
                    connection_id=old_connection,
                )
                writer.append_lifecycle(
                    "GAP_DETECTED",
                    continuity_id=old_continuity,
                    connection_id=old_connection,
                    gap_class="GAP_UNKNOWN",
                )
                gap_sequence = writer.next_sequence - 1
                writer.append_lifecycle(
                    "RECONNECTING", continuity_id=continuity_id, connection_id=connection_id
                )
                writer.append_lifecycle(
                    "CONNECTING", continuity_id=continuity_id, connection_id=connection_id
                )
                writer.append_lifecycle(
                    "CONNECTED", continuity_id=continuity_id, connection_id=connection_id
                )
                writer.append_lifecycle(
                    "RECONNECTED", continuity_id=continuity_id, connection_id=connection_id
                )
                writer.append_lifecycle(
                    "GAP_CLOSED",
                    details={
                        "gap_record_sequence": gap_sequence,
                        "gap_connection_id": old_connection,
                        "resumed_connection_id": connection_id,
                    },
                    continuity_id=continuity_id,
                    connection_id=connection_id,
                )
            active = next_active
        market_record = _append_market(
            writer,
            {
                "method": "subscription",
                "params": {
                    "channel": channel,
                    "data": {
                        "timestamp": int(observed_at.timestamp() * 1000) + index,
                        "index_name": "btc_usdc",
                        "price": price,
                    },
                },
            },
            channel,
            continuity_id=continuity_id,
            connection_id=connection_id,
            received_time=observed_at,
        )
        last_observation_sequence = market_record.record_sequence
    writer.stop()
    writer.seal()
    replay = VerifiedReplaySession.from_directory(writer.directory)
    if view_at_last_observation and last_observation_sequence is None:
        raise ValueError("a last-observation view requires at least one index observation")
    target_sequence = (
        last_observation_sequence if view_at_last_observation else replay.final_arrival_sequence
    )
    assert target_sequence is not None
    while replay.current_arrival_sequence < target_sequence:
        if replay.step() is None:
            raise AssertionError("verified replay ended before the requested index observation")
    return replay, replay.authoritative_view()
