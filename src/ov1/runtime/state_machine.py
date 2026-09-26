from __future__ import annotations

from dataclasses import dataclass

from ov1.domain.enums import RuntimeState

SAFE_FOR_NEW_LIVE_RISK = {RuntimeState.NORMAL}


@dataclass
class RuntimeMachine:
    state: RuntimeState = RuntimeState.STARTING

    def transition(self, new_state: RuntimeState) -> None:
        self.state = new_state

    def can_create_new_live_risk(self) -> bool:
        return self.state in SAFE_FOR_NEW_LIVE_RISK
