from __future__ import annotations

from datetime import datetime
from typing import Protocol

from ov1.research.models import ExternalLedgerAnchor


class ExternalAnchorProvider(Protocol):
    """External monotonic witness contract; OV1 ships no production provider."""

    @property
    def provider_id(self) -> str: ...

    def anchor(
        self,
        *,
        ledger_id: str,
        sequence: int,
        head_hash: str,
        anchored_at_utc: datetime,
    ) -> ExternalLedgerAnchor | None: ...

    def verify(
        self,
        anchor: ExternalLedgerAnchor,
        *,
        ledger_id: str,
        sequence: int,
        head_hash: str,
    ) -> bool: ...
