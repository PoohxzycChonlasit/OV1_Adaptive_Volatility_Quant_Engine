from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from tools.ov1_eth_usdc_real_expiry_pair_013 import (
    AUTHORIZATION_EXPIRY,
    TARGET_EXPIRY,
    run_one_public_observation,
)


def test_mission013_authorization_expiry_matches_current_owner_grant() -> None:
    assert datetime(2026, 11, 10, 0, 0, tzinfo=UTC) == AUTHORIZATION_EXPIRY


class _CountingClient:
    def __init__(self) -> None:
        self.calls = 0

    def get(self, *args: object, **kwargs: object) -> object:
        self.calls += 1
        raise AssertionError("public GET must not occur in this offline test")


def test_mission013_never_requests_before_expiry(tmp_path: Path) -> None:
    client = _CountingClient()
    output = tmp_path / "not-created-before-expiry"

    with pytest.raises(RuntimeError, match="strictly after target expiry"):
        run_one_public_observation(
            evidence_dir=tmp_path / "not-read",
            output_dir=output,
            now_utc=TARGET_EXPIRY,
            client=client,
        )

    assert client.calls == 0
    assert not output.exists()


def test_mission013_never_requests_after_authorization_expiry(tmp_path: Path) -> None:
    client = _CountingClient()
    output = tmp_path / "not-created-after-authorization"
    expired = AUTHORIZATION_EXPIRY

    with pytest.raises(RuntimeError, match="authorization has expired"):
        run_one_public_observation(
            evidence_dir=tmp_path / "not-read",
            output_dir=output,
            now_utc=expired,
            client=client,
        )

    assert client.calls == 0
    assert not output.exists()
