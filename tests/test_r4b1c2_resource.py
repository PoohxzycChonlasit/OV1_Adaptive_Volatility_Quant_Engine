from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tools.market_data import profile_r4b1c2_resource as measurement
from tools.market_data.profile_r4a_throughput import R4_RECEIPT_SHA256

REPOSITORY = Path(__file__).resolve().parents[1]
OWNER_WRAPPER = REPOSITORY / "tools/market_data/run_r4b1c2_resource.ps1"
OWNER_WRAPPER_HELPERS = REPOSITORY / "tools/market_data/r4b1c2_resource_wrapper_helpers.ps1"
OWNER_PACKAGE_PATH = (
    REPOSITORY / "evidence/OV1-001/R4B1C2_RESOURCE_PACKAGE_004_PREP/owner-run-package.json"
)
PACKAGE_004_TERMINAL_RECEIPT_PATH = (
    REPOSITORY / "evidence/OV1-001/owner_pilot_runs/R4B1C2-FULL-CUTOFF-RESOURCE-004/"
    "owner-resource-terminal-receipt.json"
)


WINDOWS_NO_CONSOLE = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _native_powershell_environment() -> dict[str, str]:
    environment = os.environ.copy()
    if os.name != "nt":
        return environment

    system_root = environment.get("SystemRoot") or environment.get("WINDIR")
    if not system_root:
        raise RuntimeError("SystemRoot is required to resolve native Windows PowerShell modules")
    native_module_directory = (
        Path(system_root) / "System32" / "WindowsPowerShell" / "v1.0" / "Modules"
    )
    utility_manifest = (
        native_module_directory
        / "Microsoft.PowerShell.Utility"
        / "Microsoft.PowerShell.Utility.psd1"
    )
    if not utility_manifest.is_file():
        raise RuntimeError(
            f"native Windows PowerShell utility module was not found: {utility_manifest}"
        )

    normalized_native_path = os.path.normcase(os.path.normpath(str(native_module_directory)))
    existing_paths = environment.get("PSModulePath", "").split(os.pathsep)
    module_paths = [str(native_module_directory)]
    module_paths.extend(
        path
        for path in existing_paths
        if path and os.path.normcase(os.path.normpath(path)) != normalized_native_path
    )
    environment["PSModulePath"] = os.pathsep.join(module_paths)
    return environment


def _package_fixture(tmp_path: Path) -> tuple[Path, str, Path, Path]:
    root = tmp_path / "repo"
    root.mkdir()
    plan_path = root / "plan.json"
    plan_bytes = b"pinned-plan-fixture\n"
    plan_path.write_bytes(plan_bytes)
    code_path = root / "measurement.py"
    code_path.write_text("stable source\n", encoding="utf-8")
    code_sha = hashlib.sha256(code_path.read_bytes()).hexdigest()
    code_hashes = {"measurement.py": code_sha}
    for relative in (
        "tools/market_data/profile_r4b1c2_resource.py",
        "tools/market_data/run_r4b1c2_resource.ps1",
        "tools/market_data/r4b1c2_resource_wrapper_helpers.ps1",
    ):
        pinned_path = root / relative
        pinned_path.parent.mkdir(parents=True, exist_ok=True)
        pinned_path.write_text(f"pinned {relative}\n", encoding="utf-8")
        code_hashes[relative] = hashlib.sha256(pinned_path.read_bytes()).hexdigest()
    source_path = root / "source"
    source_path.mkdir()
    capture_manifest = {
        "manifest_sha256": "c" * 64,
        "capture_session_id": "20260930T120436Z-adc7adb1b7",
        "record_count": 671_670,
        "sealed": True,
    }
    session_manifest = {
        "capture_session_id": "20260930T120436Z-adc7adb1b7",
        "normalized_artifact_sha256": "d" * 64,
        "normalized_record_count": 751_085,
    }
    capture_bytes = json.dumps(capture_manifest, sort_keys=True).encode("utf-8")
    session_bytes = json.dumps(session_manifest, sort_keys=True).encode("utf-8")
    (source_path / "capture-manifest.json").write_bytes(capture_bytes)
    (source_path / "session-manifest.json").write_bytes(session_bytes)
    spool_path = root / "spool"
    spool_path.mkdir()
    spool_manifest = {
        "source_identity": "6ae97bf0d0f9284e545cf6b95f3da055eeafb95388a23ae9509f4dddb598a367",
        "capture_manifest_sha256": capture_manifest["manifest_sha256"],
        "session_manifest_sha256": hashlib.sha256(session_bytes).hexdigest(),
        "normalized_sha256": session_manifest["normalized_artifact_sha256"],
        "raw_record_count": 671_670,
        "normalized_record_count": 751_085,
    }
    spool_bytes = json.dumps(spool_manifest, sort_keys=True).encode("utf-8")
    (spool_path / "spool-manifest.json").write_bytes(spool_bytes)
    package: dict[str, Any] = {
        "package_id": measurement.PACKAGE_ID,
        "measurement_mode": "TRAVERSAL_A_FULL_CUTOFF_EOF_WITH_DIAGNOSTICS",
        "target_cutoff": 671_670,
        "expected_normalized_extent": 751_085,
        "measurement_watchdog_seconds": 3459,
        "plan_executable": False,
        "plan_t_limit_seconds": None,
        "rss_cap_bytes": measurement.RSS_CAP_BYTES,
        "io_cap_bytes": measurement.IO_CAP_BYTES,
        "max_heavy_concurrency": 1,
        "heartbeat_interval_seconds": measurement.HEARTBEAT_SECONDS,
        "external_sample_interval_milliseconds": 250,
        "traversal_b_enabled": False,
        "network_enabled": False,
        "private_api_enabled": False,
        "orders_enabled": False,
        "promotion_enabled": False,
        "owner_resource_measurement_authorization_present": True,
        "owner_capture_authorization_present": False,
        "automatic_luna_launch": True,
        "automatic_restart": False,
        "automatic_second_attempt": False,
        "automatic_r4b2_launch": False,
        "credentials_enabled": False,
        "account_access_enabled": False,
        "transfers_enabled": False,
        "paper_shadow_live_enabled": False,
        "minimum_free_ram_bytes": 1_140_850_688,
        "minimum_free_disk_during_run_bytes": 5_905_580_032,
        "free_disk_required_bytes": 9_126_805_504,
        "plan_sha256": "f" * 64,
        "plan_file_sha256": hashlib.sha256(plan_bytes).hexdigest(),
        "repository_root": str(root),
        "branch": "task/ov1-001-historical-live-readonly-feasibility",
        "upstream_ref": "origin/task/ov1-001-historical-live-readonly-feasibility",
        "upstream_relation_policy": "CACHED_BEHIND_ZERO_AHEAD_INFORMATIONAL",
        "expected_code_head": "a" * 40,
        "expected_package_parent": "a" * 40,
        "output_directory": str(root / measurement.OUTPUT_RELATIVE),
        "source_identity": "6ae97bf0d0f9284e545cf6b95f3da055eeafb95388a23ae9509f4dddb598a367",
        "source_session_id": "20260930T120436Z-adc7adb1b7",
        "source_path": str(source_path),
        "source_capture_manifest_file_sha256": hashlib.sha256(capture_bytes).hexdigest(),
        "source_session_manifest_file_sha256": hashlib.sha256(session_bytes).hexdigest(),
        "spool_path": str(spool_path),
        "r4_receipt_sha256": R4_RECEIPT_SHA256,
        "spool_manifest_sha256": hashlib.sha256(spool_bytes).hexdigest(),
        "wrapper_sha256": code_hashes["tools/market_data/run_r4b1c2_resource.ps1"],
        "helper_sha256": code_hashes["tools/market_data/r4b1c2_resource_wrapper_helpers.ps1"],
        "measurement_script_sha256": code_hashes["tools/market_data/profile_r4b1c2_resource.py"],
        "code_sha256": code_hashes,
    }
    package_path = root / "package.json"
    package_bytes = json.dumps(package, sort_keys=True).encode("utf-8")
    package_path.write_bytes(package_bytes)
    return root, hashlib.sha256(package_bytes).hexdigest(), package_path, plan_path


def _install_package_fixture(root: Path, plan_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(measurement, "ROOT", root)
    monkeypatch.setattr(measurement, "PLAN", plan_path)
    monkeypatch.setattr(measurement, "SOURCE", root / "source")
    monkeypatch.setattr(measurement, "SPOOL", root / "spool")
    spool_hash = hashlib.sha256((root / "spool/spool-manifest.json").read_bytes()).hexdigest()
    monkeypatch.setattr(measurement, "EXPECTED_SPOOL_MANIFEST_SHA256", spool_hash)
    monkeypatch.setattr(
        measurement,
        "_git",
        lambda *args: (
            "task/ov1-001-historical-live-readonly-feasibility"
            if args == ("branch", "--show-current")
            else "a" * 40 + "\n"
        ),
    )
    monkeypatch.setattr(
        measurement,
        "load_resource_plan",
        lambda *_args, **_kwargs: SimpleNamespace(
            plan_sha256="f" * 64,
            executable=False,
            t_limit_seconds=None,
            document={
                "resource_guards": {
                    "minimum_free_ram_bytes": 1_140_850_688,
                    "startup_free_disk_reserve_bytes": 5_905_580_032,
                    "estimated_spool_bytes": 3_221_225_472,
                }
            },
        ),
    )


def _rewrite_package(package_path: Path, *, package_id: str | None = None) -> str:
    package = json.loads(package_path.read_text(encoding="utf-8"))
    if package_id is not None:
        package["package_id"] = package_id
    raw = json.dumps(package, sort_keys=True).encode("utf-8")
    package_path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


def test_validate_package_accepts_all_pinned_identities(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, digest, package_path, plan_path = _package_fixture(tmp_path)
    _install_package_fixture(root, plan_path, monkeypatch)

    actual = measurement.validate_package(package_path, digest)

    assert actual["package_id"] == measurement.PACKAGE_ID


def test_validate_package_rejects_changed_measurement_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, digest, package_path, plan_path = _package_fixture(tmp_path)
    _install_package_fixture(root, plan_path, monkeypatch)
    (root / "measurement.py").write_text("changed source\n", encoding="utf-8")

    with pytest.raises(RuntimeError, match="measurement source changed"):
        measurement.validate_package(package_path, digest)


def test_validate_package_rejects_wrong_package_hash(tmp_path: Path) -> None:
    _root, _digest, package_path, _plan_path = _package_fixture(tmp_path)

    with pytest.raises(RuntimeError, match="package SHA-256"):
        measurement.validate_package(package_path, "0" * 64)


def test_measurement_output_is_one_use(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(measurement, "ROOT", tmp_path)
    output = tmp_path / measurement.OUTPUT_RELATIVE
    output.mkdir(parents=True)
    (output / measurement.PROGRESS_NAME).write_text("{}", encoding="utf-8")
    monkeypatch.setattr(measurement, "validate_package", lambda *_args: {})

    with pytest.raises(FileExistsError, match="retry and resume are forbidden"):
        measurement.run_measurement(output, tmp_path / "package.json", "0" * 64)


def test_child_refuses_a_non_wrapper_parent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(measurement, "_git", lambda *_args: "a" * 40)
    monkeypatch.setattr(os, "getppid", lambda: 22)

    with pytest.raises(RuntimeError, match="qualified owner wrapper"):
        measurement._verify_owner_invocation("a" * 40, 21)


def test_validate_package_rejects_package_id_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _digest, package_path, plan_path = _package_fixture(tmp_path)
    _install_package_fixture(root, plan_path, monkeypatch)
    digest = _rewrite_package(package_path, package_id="OV1-001-R4B1C2-FULL-CUTOFF-RESOURCE-001")

    with pytest.raises(RuntimeError, match="unexpected resource measurement package"):
        measurement.validate_package(package_path, digest)


def test_validate_package_rejects_expected_code_head_not_in_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, digest, package_path, plan_path = _package_fixture(tmp_path)
    _install_package_fixture(root, plan_path, monkeypatch)
    monkeypatch.setattr(
        measurement,
        "_git",
        lambda *args: (
            "task/ov1-001-historical-live-readonly-feasibility"
            if args == ("branch", "--show-current")
            else "b" * 40 + "\n"
        ),
    )

    with pytest.raises(RuntimeError, match="code HEAD is not an ancestor"):
        measurement.validate_package(package_path, digest)


def test_validate_package_rejects_source_manifest_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, digest, package_path, plan_path = _package_fixture(tmp_path)
    _install_package_fixture(root, plan_path, monkeypatch)
    (root / "source/capture-manifest.json").write_text("{}", encoding="utf-8")

    with pytest.raises(RuntimeError, match="source manifest identity changed"):
        measurement.validate_package(package_path, digest)


def test_validate_package_rejects_source_identity_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _digest, package_path, plan_path = _package_fixture(tmp_path)
    _install_package_fixture(root, plan_path, monkeypatch)
    package = json.loads(package_path.read_text(encoding="utf-8"))
    package["source_identity"] = "0" * 64
    package_path.write_text(json.dumps(package), encoding="utf-8")
    digest = hashlib.sha256(package_path.read_bytes()).hexdigest()

    with pytest.raises(RuntimeError, match="source identity differs"):
        measurement.validate_package(package_path, digest)


def test_validate_package_rejects_automatic_second_attempt_authority(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _digest, package_path, plan_path = _package_fixture(tmp_path)
    _install_package_fixture(root, plan_path, monkeypatch)
    package = json.loads(package_path.read_text(encoding="utf-8"))
    package["automatic_second_attempt"] = True
    package_path.write_text(json.dumps(package), encoding="utf-8")
    digest = hashlib.sha256(package_path.read_bytes()).hexdigest()

    with pytest.raises(RuntimeError, match="automatic_second_attempt"):
        measurement.validate_package(package_path, digest)


def test_validate_package_rejects_spool_manifest_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, digest, package_path, plan_path = _package_fixture(tmp_path)
    _install_package_fixture(root, plan_path, monkeypatch)
    (root / "spool/spool-manifest.json").write_text("{}", encoding="utf-8")

    with pytest.raises(RuntimeError, match="spool manifest identity changed"):
        measurement.validate_package(package_path, digest)


def test_owner_wrapper_exposes_repository_root_to_script_child(tmp_path: Path) -> None:
    wrapper_text = OWNER_WRAPPER.read_text(encoding="utf-8")
    assert "$paths = @($Repository, (Join-Path $Repository 'src'))" in wrapper_text

    probe = tmp_path / "startup_probe.py"
    probe.write_text(
        "import ov1\n"
        "from tools.market_data import profile_r4b1c2_resource, qualify_r4_replay\n"
        "print(':'.join((ov1.__name__, profile_r4b1c2_resource.__name__,\n"
        "               qualify_r4_replay.__name__)))\n",
        encoding="utf-8",
    )
    environment = os.environ.copy()
    site_packages = [path for path in sys.path if path.endswith("site-packages")]
    environment["PYTHONPATH"] = os.pathsep.join(
        [str(REPOSITORY), str(REPOSITORY / "src"), *site_packages]
    )
    result = subprocess.run(
        [getattr(sys, "_base_executable", sys.executable), str(probe)],
        creationflags=WINDOWS_NO_CONSOLE,
        cwd=REPOSITORY,
        env=environment,
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.stdout.strip() == (
        "ov1:tools.market_data.profile_r4b1c2_resource:tools.market_data.qualify_r4_replay"
    )


def test_actual_child_cli_reaches_package_validation_and_measurement_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, digest, package_path, plan_path = _package_fixture(tmp_path)
    _install_package_fixture(root, plan_path, monkeypatch)
    monkeypatch.setattr(measurement, "_verify_owner_invocation", lambda *_args: None)
    reached = {"package_validation": False, "measurement_entry": False}
    real_validate = measurement.validate_package

    def validate_and_mark(path: Path, package_sha256: str) -> dict[str, Any]:
        package = real_validate(path, package_sha256)
        reached["package_validation"] = True
        return package

    def stop_before_source_read() -> dict[str, Any]:
        reached["measurement_entry"] = True
        raise RuntimeError("synthetic stop at measurement entry")

    monkeypatch.setattr(measurement, "validate_package", validate_and_mark)
    monkeypatch.setattr(measurement, "_read_receipt", stop_before_source_read)
    output = root / measurement.OUTPUT_RELATIVE
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "profile_r4b1c2_resource.py",
            "--package",
            str(package_path),
            "--package-sha256",
            digest,
            "--output",
            str(output),
            "--expected-head",
            "a" * 40,
            "--wrapper-pid",
            "1",
        ],
    )

    assert measurement.main() == 2
    assert reached == {"package_validation": True, "measurement_entry": True}
    failure = json.loads((output / measurement.FAILURE_NAME).read_text(encoding="utf-8"))
    assert failure["stage"] == "CHILD_PREFLIGHT"
    assert failure["result"] == "FAIL"


@pytest.mark.skipif(
    shutil.which("powershell.exe") is None and shutil.which("powershell") is None,
    reason="PowerShell sample-writer finalization is Windows-specific",
)
def test_sample_hash_closes_writer_before_reading_file(tmp_path: Path) -> None:
    powershell = shutil.which("powershell.exe") or shutil.which("powershell")
    assert powershell is not None
    sample_path = tmp_path / "samples.jsonl"
    harness = tmp_path / "sample-finalization.ps1"
    helper_path = str(OWNER_WRAPPER_HELPERS).replace("'", "''")
    output_path = str(sample_path).replace("'", "''")
    harness.write_text(
        "$ErrorActionPreference='Stop'\n"
        f". '{helper_path}'\n"
        f"$path='{output_path}'\n"
        "$writer=[IO.StreamWriter]::new($path,$false,[Text.UTF8Encoding]::new($false))\n"
        "$writer.WriteLine('{\"synthetic\":true}')\n"
        "$writer.Flush()\n"
        "$actual=Get-R4B1C2SampleSha256 -Path $path -Writer ([ref]$writer)\n"
        "if ($null -ne $writer) { throw 'sample writer was not cleared after close' }\n"
        "$disk=(Get-FileHash -LiteralPath $path -Algorithm SHA256 "
        "-ErrorAction Stop).Hash.ToLowerInvariant()\n"
        "if ($actual -ne $disk) { throw 'sample hash does not match closed file' }\n"
        "Write-Output $actual\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        [powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(harness)],
        creationflags=WINDOWS_NO_CONSOLE,
        env=_native_powershell_environment(),
        check=True,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.stdout.strip() == hashlib.sha256(sample_path.read_bytes()).hexdigest()


@pytest.mark.skipif(
    shutil.which("powershell.exe") is None and shutil.which("powershell") is None,
    reason="PowerShell package hygiene checks are Windows-specific",
)
def test_cached_upstream_hygiene_records_ahead_without_pinning_it(
    tmp_path: Path,
) -> None:
    powershell = shutil.which("powershell.exe") or shutil.which("powershell")
    assert powershell is not None
    harness = tmp_path / "upstream-hygiene.ps1"
    helper_path = str(OWNER_WRAPPER_HELPERS).replace("'", "''")
    harness.write_text(
        "$ErrorActionPreference='Stop'\n"
        f". '{helper_path}'\n"
        "$first=Assert-R4B1C2CachedUpstreamHygiene -Relation '0 14' "
        "-Policy 'CACHED_BEHIND_ZERO_AHEAD_INFORMATIONAL'\n"
        "$second=Assert-R4B1C2CachedUpstreamHygiene -Relation '0 99' "
        "-Policy 'CACHED_BEHIND_ZERO_AHEAD_INFORMATIONAL'\n"
        "if ($first.local_only -ne 14 -or $second.local_only -ne 99) { "
        "throw 'ahead count was not informationally recorded' }\n"
        "$rejected=$false; try { [void](Assert-R4B1C2CachedUpstreamHygiene "
        "-Relation '1 14' -Policy 'CACHED_BEHIND_ZERO_AHEAD_INFORMATIONAL') } "
        "catch { $rejected=$true }; if (-not $rejected) { throw 'behind relation accepted' }\n"
        "$rejected=$false; try { [void](Assert-R4B1C2CachedUpstreamHygiene "
        "-Relation 'x 14' -Policy 'CACHED_BEHIND_ZERO_AHEAD_INFORMATIONAL') } "
        "catch { $rejected=$true }; if (-not $rejected) { throw 'malformed relation accepted' }\n"
        "Write-Output 'PASS'\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        [powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(harness)],
        creationflags=WINDOWS_NO_CONSOLE,
        check=True,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.stdout.strip() == "PASS"


@pytest.mark.skipif(
    shutil.which("powershell.exe") is None and shutil.which("powershell") is None,
    reason="PowerShell delivery-path checks are Windows-specific",
)
def test_delivery_path_allowlist_rejects_unapproved_change(tmp_path: Path) -> None:
    powershell = shutil.which("powershell.exe") or shutil.which("powershell")
    assert powershell is not None
    harness = tmp_path / "delivery-paths.ps1"
    helper_path = str(OWNER_WRAPPER_HELPERS).replace("'", "''")
    harness.write_text(
        "$ErrorActionPreference='Stop'\n"
        f". '{helper_path}'\n"
        "Assert-R4B1C2DeliveryPaths -ChangedPaths @('a','b') -AllowedPaths @('b','a')\n"
        "$rejected=$false; try { Assert-R4B1C2DeliveryPaths -ChangedPaths @('a','extra') "
        "-AllowedPaths @('a') } catch { $rejected=$true }; "
        "if (-not $rejected) { throw 'unapproved delivery path accepted' }\n"
        "Write-Output 'PASS'\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        [powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(harness)],
        creationflags=WINDOWS_NO_CONSOLE,
        check=True,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.stdout.strip() == "PASS"


@pytest.mark.skipif(
    shutil.which("powershell.exe") is None and shutil.which("powershell") is None,
    reason="PowerShell output-collision checks are Windows-specific",
)
def test_output_collision_is_rejected_without_mutating_the_path(tmp_path: Path) -> None:
    powershell = shutil.which("powershell.exe") or shutil.which("powershell")
    assert powershell is not None
    output = tmp_path / "already-used"
    output.mkdir()
    harness = tmp_path / "output-collision.ps1"
    helper_path = str(OWNER_WRAPPER_HELPERS).replace("'", "''")
    output_path = str(output).replace("'", "''")
    harness.write_text(
        "$ErrorActionPreference='Stop'\n"
        f". '{helper_path}'\n"
        "$rejected=$false; try { Assert-R4B1C2OutputDirectoryAbsent "
        f"-Path '{output_path}' }} catch {{ $rejected=$true }}\n"
        "if (-not $rejected -or -not (Test-Path -LiteralPath "
        f"'{output_path}')) {{ throw 'output collision was not preserved and rejected' }}\n"
        "Write-Output 'PASS'\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        [powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(harness)],
        creationflags=WINDOWS_NO_CONSOLE,
        check=True,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.stdout.strip() == "PASS"


def _run_owner_prelaunch(expected_head: str) -> subprocess.CompletedProcess[str]:
    powershell = shutil.which("powershell.exe") or shutil.which("powershell")
    assert powershell is not None
    package_sha256 = hashlib.sha256(OWNER_PACKAGE_PATH.read_bytes()).hexdigest()
    return subprocess.run(
        [
            powershell,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(OWNER_WRAPPER),
            "-Repository",
            str(REPOSITORY),
            "-ExpectedHead",
            expected_head,
            "-PackageSha256",
            package_sha256,
            "-PrelaunchOnly",
        ],
        creationflags=WINDOWS_NO_CONSOLE,
        capture_output=True,
        text=True,
        timeout=60,
    )


@pytest.mark.skipif(
    (shutil.which("powershell.exe") is None and shutil.which("powershell") is None)
    or not OWNER_PACKAGE_PATH.is_file(),
    reason="Requires the prepared Package 004 and Windows PowerShell",
)
def test_wrong_head_prelaunch_rejects_before_measurement_child() -> None:
    package = json.loads(OWNER_PACKAGE_PATH.read_text(encoding="utf-8"))
    output = Path(package["output_directory"])
    if output.exists():
        pytest.skip("Package 004 is consumed; its one-use prelaunch path cannot be reused")
    assert not output.exists()
    result = _run_owner_prelaunch("0" * 40)
    assert result.returncode != 0
    assert "Repository identity" in result.stderr
    assert not output.exists()


@pytest.mark.skipif(
    (shutil.which("powershell.exe") is None and shutil.which("powershell") is None)
    or not OWNER_PACKAGE_PATH.is_file(),
    reason="Requires the prepared Package 004 and Windows PowerShell",
)
def test_dirty_worktree_prelaunch_rejects_before_measurement_child() -> None:
    head = subprocess.run(
        ["git", "-C", str(REPOSITORY), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ).stdout.strip()
    package = json.loads(OWNER_PACKAGE_PATH.read_text(encoding="utf-8"))
    output = Path(package["output_directory"])
    if output.exists():
        pytest.skip("Package 004 is consumed; its one-use prelaunch path cannot be reused")
    dirty = REPOSITORY / f".ov1-prelaunch-dirty-test-{os.getpid()}.tmp"
    assert not dirty.exists()
    assert not output.exists()
    dirty.write_text("synthetic dirty-tree marker\n", encoding="utf-8")
    try:
        result = _run_owner_prelaunch(head)
        assert result.returncode != 0
        assert "clean committed worktree" in result.stderr
        assert not output.exists()
    finally:
        dirty.unlink(missing_ok=True)


@pytest.mark.skipif(not OWNER_PACKAGE_PATH.is_file(), reason="Requires prepared Package 004")
def test_package_004_has_no_fixed_ahead_count_or_self_reference() -> None:
    package = json.loads(OWNER_PACKAGE_PATH.read_text(encoding="utf-8"))
    assert package["package_id"] == "OV1-001-R4B1C2-FULL-CUTOFF-RESOURCE-004"
    assert package["upstream_relation_policy"] == "CACHED_BEHIND_ZERO_AHEAD_INFORMATIONAL"
    assert "cached_upstream_relation" not in package
    assert "cached_upstream_ahead" not in package
    assert package["expected_code_head"] == package["expected_package_parent"]
    assert "owner_command_expected_head" in package["expected_head_binding"]
    assert "expected_delivery_head" not in package


def test_owner_wrapper_records_nonzero_startup_exit_and_safe_finalization() -> None:
    wrapper_text = OWNER_WRAPPER.read_text(encoding="utf-8")
    assert "'CHILD_STARTUP_FAILED'" in wrapper_text
    assert "child_exit_code = $ExitCode" in wrapper_text
    assert "child_stderr_sha256 = $stderrObservation.sha256" in wrapper_text
    assert "Close-R4B1C2SampleWriter -Writer ([ref]$sampleWriter)" in wrapper_text
    assert "Get-R4B1C2SampleSha256 -Path $samplePath -Writer $SampleWriterRef" in wrapper_text
    assert "wrapper_exception_state = $wrapperExceptionState.state" in wrapper_text
    assert "wrapper_exception_occurred = $wrapperExceptionState.occurred" in wrapper_text
    assert "wrapper_exception = $wrapperExceptionState.text" in wrapper_text
    assert "wrapper_exception_absent = $wrapperExceptionState.absent_check" in wrapper_text
    assert "[AllowNull()][string]$WrapperException" not in wrapper_text
    assert "Test-R4B1C2SuccessChecks -Checks $successChecks" in wrapper_text
    assert "-WrapperExceptionOccurred $false -WrapperExceptionText $null" in wrapper_text
    assert "-WrapperExceptionOccurred $true" in wrapper_text
    assert "child_stdout_sha256 = $stdoutObservation.sha256" in wrapper_text
    assert "child_stderr_sha256 = $stderrObservation.sha256" in wrapper_text
    assert "SUCCESS_CONTRACT_UNMET" in wrapper_text
    assert "source_identity_and_pre_post_hashes" in wrapper_text
    assert "exact_cutoff_and_eof" in wrapper_text
    assert "Test-Path -LiteralPath $output" in wrapper_text
    assert "automatic_restart = $false" in wrapper_text
    assert "automatic_second_attempt = $false" in wrapper_text
    assert "R4B1C2-FULL-CUTOFF-RESOURCE-004" in wrapper_text
    assert "R4B1C2-FULL-CUTOFF-RESOURCE-001" not in wrapper_text
    assert "cached_upstream_ahead" not in wrapper_text
    assert "if ($PrelaunchOnly)" in wrapper_text
    assert wrapper_text.index("if ($PrelaunchOnly)") < wrapper_text.index("Start-Process -FilePath")


@pytest.mark.skipif(
    shutil.which("powershell.exe") is None and shutil.which("powershell") is None,
    reason="PowerShell wrapper exception semantics are Windows-specific",
)
def test_wrapper_exception_state_and_terminal_success_contract(tmp_path: Path) -> None:
    powershell = shutil.which("powershell.exe") or shutil.which("powershell")
    assert powershell is not None
    helper_path = str(OWNER_WRAPPER_HELPERS).replace("'", "''")
    harness = tmp_path / "wrapper-exception-state.ps1"
    harness.write_text(
        "$ErrorActionPreference='Stop'\n"
        f". '{helper_path}'\n"
        "$noneNull=New-R4B1C2WrapperExceptionState -Occurred:$false -Text $null\n"
        "$noneEmpty=New-R4B1C2WrapperExceptionState -Occurred:$false -Text ''\n"
        "$emptyException=New-R4B1C2WrapperExceptionState -Occurred:$true -Text ''\n"
        "$spaceException=New-R4B1C2WrapperExceptionState -Occurred:$true -Text '  '\n"
        "$textException=New-R4B1C2WrapperExceptionState -Occurred:$true -Text 'wrapper failed'\n"
        "$nullException=New-R4B1C2WrapperExceptionState -Occurred:$true -Text $null\n"
        "$noChecks=[ordered]@{child_exit_zero=$true}\n"
        "$noChecks.wrapper_exception_absent=$noneNull.absent_check\n"
        "$exceptionChecks=[ordered]@{child_exit_zero=$true}\n"
        "$exceptionChecks.wrapper_exception_absent=$emptyException.absent_check\n"
        "$childFailureChecks=[ordered]@{child_exit_zero=$false}\n"
        "$childFailureChecks.wrapper_exception_absent=$noneNull.absent_check\n"
        "$noExceptionCheck=Test-R4B1C2SuccessChecks -Checks $noChecks\n"
        "$exceptionCheck=Test-R4B1C2SuccessChecks -Checks $exceptionChecks\n"
        "$childFailureCheck=Test-R4B1C2SuccessChecks -Checks $childFailureChecks\n"
        "$contradictionRejected=$false\n"
        "try { [void](New-R4B1C2WrapperExceptionState -Occurred:$false -Text 'unexpected') }\n"
        "catch { $contradictionRejected=$true }\n"
        "$receiptFields=[ordered]@{result='PASS'; wrapper_exception_state=$noneNull.state;\n"
        "wrapper_exception_occurred=$noneNull.occurred; wrapper_exception=$noneNull.text}\n"
        "$serialized=($receiptFields|ConvertTo-Json -Compress|ConvertFrom-Json)\n"
        "$roundTrip=Get-R4B1C2WrapperExceptionStateFromReceipt -Receipt $serialized\n"
        "$legacyFields=[ordered]@{result='INCOMPLETE'; wrapper_exception=''}\n"
        "$legacyJson=$legacyFields|ConvertTo-Json -Compress\n"
        "$legacy=$legacyJson|ConvertFrom-Json\n"
        "$legacyState=Get-R4B1C2WrapperExceptionStateFromReceipt -Receipt $legacy\n"
        "$outcome=[pscustomobject]@{success_no_exception=$noExceptionCheck;\n"
        "success_with_empty_exception=$exceptionCheck; child_failure=$childFailureCheck;\n"
        "contradiction_rejected=$contradictionRejected}\n"
        "$result=@($noneNull,$noneEmpty,$emptyException,$spaceException,$textException,\n"
        "$nullException,$outcome,$serialized,$roundTrip,$legacyState)\n"
        "ConvertTo-Json -InputObject $result -Compress -Depth 8\n",
        encoding="utf-8",
    )
    completed = subprocess.run(
        [powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(harness)],
        creationflags=WINDOWS_NO_CONSOLE,
        check=True,
        capture_output=True,
        text=True,
        timeout=15,
    )
    values = json.loads(completed.stdout.strip())
    assert values[0] == {
        "state": "NO_EXCEPTION",
        "occurred": False,
        "text": None,
        "absent_check": True,
    }
    assert values[1] == values[0]
    assert values[2] == {
        "state": "EXCEPTION_OCCURRED",
        "occurred": True,
        "text": "",
        "absent_check": False,
    }
    assert values[3]["state"] == "EXCEPTION_OCCURRED"
    assert values[3]["text"] == "  "
    assert values[4]["text"] == "wrapper failed"
    assert values[5]["occurred"] is True
    assert values[5]["text"] == ""
    assert values[6] == {
        "success_no_exception": True,
        "success_with_empty_exception": False,
        "child_failure": False,
        "contradiction_rejected": True,
    }
    assert values[7]["wrapper_exception_occurred"] is False
    assert values[7]["wrapper_exception"] is None
    assert values[8]["state"] == "NO_EXCEPTION"
    assert values[9]["state"] == "LEGACY_EMPTY_TEXT_AMBIGUOUS"
    assert values[9]["occurred"] is None


@pytest.mark.skipif(
    shutil.which("powershell.exe") is None and shutil.which("powershell") is None,
    reason="Historical terminal receipt compatibility uses PowerShell JSON semantics",
)
def test_historical_package004_terminal_receipt_remains_readable(tmp_path: Path) -> None:
    powershell = shutil.which("powershell.exe") or shutil.which("powershell")
    assert powershell is not None
    if not PACKAGE_004_TERMINAL_RECEIPT_PATH.is_file():
        pytest.skip("preserved owner Package 004 receipt is not present in this checkout")
    assert (
        hashlib.sha256(PACKAGE_004_TERMINAL_RECEIPT_PATH.read_bytes()).hexdigest()
        == "8c55480ea3ed39586819e8992702b3d903afd4dfee8e9ca1b9e11bd923d2bd97"
    )
    helper_path = str(OWNER_WRAPPER_HELPERS).replace("'", "''")
    receipt_path = str(PACKAGE_004_TERMINAL_RECEIPT_PATH).replace("'", "''")
    harness = tmp_path / "historical-terminal-receipt.ps1"
    harness.write_text(
        "$ErrorActionPreference='Stop'\n"
        f". '{helper_path}'\n"
        f"$receipt=Get-Content -Raw -LiteralPath '{receipt_path}'|ConvertFrom-Json\n"
        "$legacy=Get-R4B1C2WrapperExceptionStateFromReceipt -Receipt $receipt\n"
        "$result=[pscustomobject]@{package_id=$receipt.package_id; result=$receipt.result;\n"
        "terminal_reason=$receipt.terminal_reason; wrapper_exception_state=$legacy.state;\n"
        "wrapper_exception_absent=$legacy.absent_check}\n"
        "$result|ConvertTo-Json -Compress\n",
        encoding="utf-8",
    )
    completed = subprocess.run(
        [powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(harness)],
        creationflags=WINDOWS_NO_CONSOLE,
        check=True,
        capture_output=True,
        text=True,
        timeout=15,
    )
    historical = json.loads(completed.stdout.strip())
    assert historical["package_id"] == "OV1-001-R4B1C2-FULL-CUTOFF-RESOURCE-004"
    assert historical["result"] == "INCOMPLETE"
    assert historical["terminal_reason"] == "SUCCESS_CONTRACT_UNMET"
    assert historical["wrapper_exception_state"] == "LEGACY_EMPTY_TEXT_AMBIGUOUS"
    assert historical["wrapper_exception_absent"] is None
