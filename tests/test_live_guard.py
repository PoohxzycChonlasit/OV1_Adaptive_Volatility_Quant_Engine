import os
import tempfile
import unittest
from pathlib import Path

from ov1.config.settings import Settings
from ov1.runtime.guards import evaluate_live_gate


class LiveGuardTests(unittest.TestCase):
    def test_default_is_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / ".env"
            p.write_text(
                "OV1_LIVE_TRADING_ENABLED=false\nOV1_OWNER_LIVE_AUTHORIZED=false\n",
                encoding="utf-8",
            )
            # Remove process values that could override the temp file.
            old1 = os.environ.pop("OV1_LIVE_TRADING_ENABLED", None)
            old2 = os.environ.pop("OV1_OWNER_LIVE_AUTHORIZED", None)
            try:
                settings = Settings.from_env(p)
                gate = evaluate_live_gate(settings)
                self.assertFalse(gate.permitted)
            finally:
                if old1 is not None:
                    os.environ["OV1_LIVE_TRADING_ENABLED"] = old1
                if old2 is not None:
                    os.environ["OV1_OWNER_LIVE_AUTHORIZED"] = old2
