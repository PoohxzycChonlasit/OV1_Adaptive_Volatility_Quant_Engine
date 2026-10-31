from __future__ import annotations

from pathlib import Path

import tools.ai_harness.preflight as preflight


def test_preflight_accepts_missing_local_dotenv_when_safe_template_exists(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    monkeypatch.setattr(preflight, "ROOT", tmp_path)
    monkeypatch.setattr(preflight, "REQUIRED", [".env.example"])
    (tmp_path / ".env.example").write_text(
        "OV1_LIVE_TRADING_ENABLED=false\nOV1_OWNER_LIVE_AUTHORIZED=false\nDERIBIT_CLIENT_SECRET=\n",
        encoding="utf-8",
    )

    assert not (tmp_path / ".env").exists()
    assert preflight.main() == 0
    assert "PRE-FLIGHT PASS" in capsys.readouterr().out


def test_preflight_rejects_unsafe_live_flags_in_safe_template(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    monkeypatch.setattr(preflight, "ROOT", tmp_path)
    monkeypatch.setattr(preflight, "REQUIRED", [".env.example"])
    (tmp_path / ".env.example").write_text(
        "OV1_LIVE_TRADING_ENABLED=true\nOV1_OWNER_LIVE_AUTHORIZED=false\nDERIBIT_CLIENT_SECRET=\n",
        encoding="utf-8",
    )

    assert preflight.main() == 2
    assert "OV1_LIVE_TRADING_ENABLED=false" in capsys.readouterr().out
