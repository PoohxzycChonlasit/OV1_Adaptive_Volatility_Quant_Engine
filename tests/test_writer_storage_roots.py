import os
from pathlib import Path

import pytest

from ov1.config import paths
from ov1.market.process_lifetime import launch_owner_pilot
from ov1.runtime.__main__ import _runtime_store_path

F_ROOT_AVAILABLE = paths.DEFAULT_DATA_ROOT.is_absolute() and paths.DEFAULT_DATA_ROOT.is_dir()


@pytest.mark.skipif(
    not F_ROOT_AVAILABLE, reason="owner-selected F: persistent root is unavailable"
)
def test_default_data_root_uses_existing_f_drive_root(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(paths.DATA_ROOT_ENV_VAR, raising=False)
    monkeypatch.delenv("OV1_RUNTIME_DB", raising=False)

    expected_root = paths.DEFAULT_DATA_ROOT.resolve(strict=True)
    assert paths.resolve_data_root() == paths.DEFAULT_DATA_ROOT.resolve(strict=True)
    assert paths.default_owner_run_root() == (
        expected_root / "OV1-001" / "owner_pilot_runs"
    )
    assert _runtime_store_path() == expected_root / "runtime" / "runtime.sqlite3"


def test_explicit_data_root_environment_is_preserved(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    override = tmp_path / "ov1-data"
    override.mkdir()
    monkeypatch.setenv(paths.DATA_ROOT_ENV_VAR, str(override))

    assert paths.resolve_data_root() == override.resolve()


def test_missing_configured_data_root_fails_without_fallback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(paths.DATA_ROOT_ENV_VAR, str(tmp_path / "missing"))

    with pytest.raises(ValueError, match="unavailable"):
        paths.resolve_data_root()


def test_relative_configured_data_root_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(paths.DATA_ROOT_ENV_VAR, "relative-data")

    with pytest.raises(ValueError, match="absolute"):
        paths.resolve_data_root()


def test_relative_runtime_database_path_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OV1_RUNTIME_DB", "relative/runtime.sqlite3")

    with pytest.raises(ValueError, match="absolute"):
        _runtime_store_path()


def test_explicit_absolute_runtime_database_path_is_preserved(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    database = tmp_path / "runtime.sqlite3"
    monkeypatch.setenv("OV1_RUNTIME_DB", str(database))

    assert _runtime_store_path() == database


def test_owner_writer_rejects_relative_output_roots_before_launch() -> None:
    if os.name != "nt":
        pytest.skip("owner pilot wrapper launch is Windows-specific")
    with pytest.raises(ValueError, match="capture output root must be absolute"):
        launch_owner_pilot(
            authorization_path=Path("missing-authorization.json"),
            duration_seconds=60,
            output_root=Path("relative-capture"),
            config_path=Path("missing-config.yaml"),
            run_root=Path("relative-runs"),
        )
