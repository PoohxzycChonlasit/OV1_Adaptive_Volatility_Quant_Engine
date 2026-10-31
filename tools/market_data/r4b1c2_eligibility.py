"""Immutable package facts and separately adjudicated prelaunch eligibility."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from datetime import datetime
from typing import Any, Literal

ELIGIBILITY_SCHEMA = "ov1.r4b1c2.successor-measurement-eligibility.v1"
ELIGIBILITY_POLICY_ID = "SUCCESSOR_MEASUREMENT_ELIGIBILITY"
ELIGIBILITY_POLICY_VERSION = 1
BACKING_DEVICE_POLICY_ID = "BACKING_DEVICE_RUNTIME_MONITORING_SUFFICIENT"
BACKING_DEVICE_POLICY_VERSION = 1
PROCESS_ACCOUNTING_POLICY_ID = "PROCESS_CONTAINMENT_AND_COMPLETE_ACCOUNTING"
PROCESS_ACCOUNTING_POLICY_VERSION = 1
DEVICE_MAPPING_CONTRACT = "ov1.r4b1c2.device-mapping.v1"
DEVICE_MAPPING_SIGNATURE_ALGORITHM = "SHA256"
PROCESS_ACCOUNTING_REQUIRED_INVARIANTS = (
    "job_containment",
    "retained_process_identities_and_exit_metrics",
    "cumulative_job_accounting_reconciles",
    "zero_active_members_at_finalization",
    "process_tree_rss_enforced",
    "controlled_job_termination",
)
SUCCESSOR_REQUIRED_CODE_PATHS = frozenset(
    {
        "src/ov1/market/normalize.py",
        "src/ov1/market/replay_spool.py",
        "src/ov1/market/storage.py",
        "tools/market_data/profile_r4b1c2_resource_gap009.py",
        "tools/market_data/r4b1c2_eligibility.py",
        "tools/market_data/r4b1c2_resource_gap_helpers.ps1",
        "tools/market_data/r4b1c2_resource_gap_native.cs",
        "tools/market_data/run_r4b1c2_resource_gap.ps1",
    }
)
QUALIFICATION_EVIDENCE_KEYS = (
    "host_resource_guard",
    "backing_device_observer",
    "source_build_progress",
    "process_lifecycle",
)
RUNTIME_BOOLEAN_GATES = (
    "package_integrity_pass",
    "code_head_binding_pass",
    "worktree_clean",
    "host_resource_guard_pass",
    "required_volumes_resolved",
    "backing_device_identity_stable",
    "device_health_observation_pass",
    "event_log_baseline_established",
    "event_log_cursor_not_saturated",
    "device_event_query_succeeded",
    "device_event_attribution_complete",
    "no_relevant_event_after_baseline",
    "event_monitoring_ready",
    "runtime_progress_watchdog_active",
    "no_competing_heavy_jobs",
    "resource_limits_match_package",
)

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_GIT_SHA = re.compile(r"^[0-9a-f]{40}$")


class EligibilityContractError(ValueError):
    """A package or eligibility record does not satisfy the versioned contract."""


def _canonical_bytes(value: Any) -> bytes:
    try:
        return json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise EligibilityContractError("eligibility input is not canonical JSON data") from exc


def canonical_sha256(value: Any) -> str:
    return hashlib.sha256(_canonical_bytes(value)).hexdigest()


def _mapping_text(value: Any, *, field: str, nullable: bool = False) -> str | None:
    if value is None and nullable:
        return None
    if not isinstance(value, str):
        raise EligibilityContractError(f"device mapping field is not text: {field}")
    if nullable and not value.strip():
        return None
    if not value:
        raise EligibilityContractError(f"device mapping field is empty: {field}")
    return value


def _mapping_integer(value: Any, *, field: str, minimum: int = 0) -> int:
    if type(value) is not int or value < minimum:
        raise EligibilityContractError(f"device mapping field is not a valid integer: {field}")
    return value


def _mapping_list(value: Any, *, field: str) -> list[Any]:
    if type(value) is not list:
        raise EligibilityContractError(f"device mapping collection is invalid: {field}")
    return value


def canonical_device_mapping_payload(mapping: Mapping[str, Any]) -> dict[str, Any]:
    """Project stable volume, partition, disk, and device identity fields."""
    if (
        not isinstance(mapping, Mapping)
        or mapping.get("contract") != DEVICE_MAPPING_CONTRACT
        or mapping.get("signature_algorithm") != DEVICE_MAPPING_SIGNATURE_ALGORITHM
    ):
        raise EligibilityContractError(
            "device mapping contract or signature algorithm is unsupported"
        )

    volumes: list[dict[str, Any]] = []
    seen_roles: set[str] = set()
    for item in _mapping_list(mapping.get("volumes"), field="volumes"):
        if not isinstance(item, Mapping):
            raise EligibilityContractError("device mapping volume record is malformed")
        role = _mapping_text(item.get("role"), field="volume.role")
        assert role is not None
        if role in seen_roles:
            raise EligibilityContractError("device mapping contains a duplicate volume role")
        seen_roles.add(role)
        drive_letter = _mapping_text(item.get("drive_letter"), field="volume.drive_letter")
        assert drive_letter is not None
        if len(drive_letter) != 1 or not drive_letter.isascii() or not drive_letter.isalpha():
            raise EligibilityContractError("device mapping drive letter is malformed")
        drive_letter = drive_letter.upper()
        path_root = _mapping_text(item.get("path_root"), field="volume.path_root")
        volume_id = _mapping_text(item.get("volume_unique_id"), field="volume.volume_unique_id")
        volume_path = _mapping_text(item.get("volume_path"), field="volume.volume_path")
        file_system = _mapping_text(
            item.get("file_system"), field="volume.file_system", nullable=True
        )

        raw_disk_numbers = [
            _mapping_integer(value, field="volume.disk_numbers[]")
            for value in _mapping_list(item.get("disk_numbers"), field="volume.disk_numbers")
        ]
        disk_numbers = sorted(set(raw_disk_numbers))
        if len(disk_numbers) != len(raw_disk_numbers):
            raise EligibilityContractError("device mapping volume repeats a backing disk number")
        if not disk_numbers:
            raise EligibilityContractError("device mapping volume has no backing disk")

        partitions: list[dict[str, Any]] = []
        seen_partition_numbers: set[tuple[int, int]] = set()
        for partition in _mapping_list(item.get("partitions"), field="volume.partitions"):
            if not isinstance(partition, Mapping):
                raise EligibilityContractError("device mapping partition record is malformed")
            disk_number = _mapping_integer(
                partition.get("disk_number"), field="partition.disk_number"
            )
            partition_number = _mapping_integer(
                partition.get("partition_number"), field="partition.partition_number", minimum=1
            )
            offset = _mapping_integer(partition.get("offset_bytes"), field="partition.offset_bytes")
            size = _mapping_integer(
                partition.get("size_bytes"), field="partition.size_bytes", minimum=1
            )
            guid = _mapping_text(partition.get("guid"), field="partition.guid", nullable=True)
            unique_id = _mapping_text(
                partition.get("unique_id"), field="partition.unique_id", nullable=True
            )
            partition_type = _mapping_text(
                partition.get("type"), field="partition.type", nullable=True
            )
            if disk_number not in disk_numbers or (guid is None and unique_id is None):
                raise EligibilityContractError("device mapping partition identity is incomplete")
            partition_identity = (disk_number, partition_number)
            if partition_identity in seen_partition_numbers:
                raise EligibilityContractError("device mapping repeats a partition identity")
            seen_partition_numbers.add(partition_identity)
            partitions.append(
                {
                    "disk_number": disk_number,
                    "guid": guid,
                    "offset_bytes": offset,
                    "partition_number": partition_number,
                    "size_bytes": size,
                    "type": partition_type,
                    "unique_id": unique_id,
                }
            )
        if not partitions:
            raise EligibilityContractError("device mapping volume has no partition identity")
        partitions.sort(
            key=lambda row: (
                row["disk_number"],
                row["partition_number"],
                row["guid"] or "",
                row["unique_id"] or "",
            )
        )
        if sorted({row["disk_number"] for row in partitions}) != disk_numbers:
            raise EligibilityContractError("device mapping partition and disk identities disagree")
        volumes.append(
            {
                "disk_numbers": disk_numbers,
                "drive_letter": drive_letter,
                "file_system": file_system,
                "partitions": partitions,
                "path_root": path_root,
                "role": role,
                "volume_path": volume_path,
                "volume_unique_id": volume_id,
            }
        )
    if seen_roles != {"source", "existing_spool", "output"}:
        raise EligibilityContractError("device mapping does not bind all required volume roles")
    volumes.sort(key=lambda row: (row["role"], row["drive_letter"], row["volume_unique_id"]))

    devices: list[dict[str, Any]] = []
    seen_device_numbers: set[int] = set()
    for item in _mapping_list(mapping.get("devices"), field="devices"):
        if not isinstance(item, Mapping):
            raise EligibilityContractError("device mapping device record is malformed")
        disk_number = _mapping_integer(item.get("disk_number"), field="device.disk_number")
        if disk_number in seen_device_numbers:
            raise EligibilityContractError("device mapping contains duplicate target disks")
        seen_device_numbers.add(disk_number)
        scsi_port_value = item.get("scsi_port")
        scsi_port = (
            None
            if scsi_port_value is None
            else _mapping_integer(scsi_port_value, field="device.scsi_port")
        )
        devices.append(
            {
                "bus_type": _mapping_text(item.get("bus_type"), field="device.bus_type"),
                "disk_number": disk_number,
                "model": _mapping_text(item.get("model"), field="device.model", nullable=True),
                "path_id": _mapping_text(
                    item.get("path_id"), field="device.path_id", nullable=True
                ),
                "pnp_device_id": _mapping_text(
                    item.get("pnp_device_id"), field="device.pnp_device_id"
                ),
                "scsi_port": scsi_port,
                "serial_number": _mapping_text(
                    item.get("serial_number"), field="device.serial_number"
                ),
                "unique_id": _mapping_text(item.get("unique_id"), field="device.unique_id"),
            }
        )
    mapped_disk_numbers = {number for volume in volumes for number in volume["disk_numbers"]}
    if seen_device_numbers != mapped_disk_numbers:
        raise EligibilityContractError("device mapping target disks do not match mapped volumes")
    devices.sort(key=lambda row: (row["disk_number"], row["unique_id"], row["pnp_device_id"]))

    all_devices: list[dict[str, Any]] = []
    seen_all_disk_numbers: set[int] = set()
    for item in _mapping_list(mapping.get("all_devices"), field="all_devices"):
        if not isinstance(item, Mapping):
            raise EligibilityContractError("device mapping topology record is malformed")
        disk_number = _mapping_integer(item.get("disk_number"), field="topology.disk_number")
        if disk_number in seen_all_disk_numbers:
            raise EligibilityContractError("device mapping topology has duplicate disk numbers")
        seen_all_disk_numbers.add(disk_number)
        port_value = item.get("scsi_port")
        port = (
            None if port_value is None else _mapping_integer(port_value, field="topology.scsi_port")
        )
        all_devices.append(
            {
                "disk_number": disk_number,
                "model": _mapping_text(item.get("model"), field="topology.model", nullable=True),
                "pnp_device_id": _mapping_text(
                    item.get("pnp_device_id"), field="topology.pnp_device_id", nullable=True
                ),
                "scsi_port": port,
                "serial_number": _mapping_text(
                    item.get("serial_number"), field="topology.serial_number", nullable=True
                ),
            }
        )
    if not mapped_disk_numbers.issubset(seen_all_disk_numbers):
        raise EligibilityContractError("device mapping topology omits a mapped disk")
    all_devices.sort(
        key=lambda row: (
            row["disk_number"],
            -1 if row["scsi_port"] is None else row["scsi_port"],
        )
    )

    return {
        "all_devices": all_devices,
        "contract": DEVICE_MAPPING_CONTRACT,
        "devices": devices,
        "volumes": volumes,
    }


def canonical_device_mapping_sha256(mapping: Mapping[str, Any]) -> str:
    """Hash compact UTF-8 canonical JSON; diagnostic health and display fields are excluded."""
    return canonical_sha256(canonical_device_mapping_payload(mapping))


def _mapping_health_is_healthy(mapping: Mapping[str, Any]) -> bool:
    try:
        if _parse_utc(mapping.get("observed_at_utc")) is None:
            return False
        for volume in _mapping_list(mapping.get("volumes"), field="volumes"):
            if not isinstance(volume, Mapping):
                return False
            if volume.get("health_status") != "Healthy":
                return False
            status = volume.get("operational_status")
            if type(status) is not list or "OK" not in status:
                return False
        for device in _mapping_list(mapping.get("devices"), field="devices"):
            if not isinstance(device, Mapping):
                return False
            if device.get("health_status") != "Healthy":
                return False
            status = device.get("operational_status")
            if type(status) is not list or "Online" not in status:
                return False
        return True
    except EligibilityContractError:
        return False


def _typed_relevant_events_valid(
    value: Any,
    *,
    baseline_cursor: Any,
    current_cursor: Any,
    baseline_at: Any,
    observed_at: Any,
) -> bool:
    if type(value) is not list:
        return False
    allowed = {
        ("disk", 51),
        ("disk", 153),
        ("microsoft-windows-ntfs", 140),
        ("uaspstor", 129),
        ("microsoft-windows-uaspstor", 129),
        ("storport", 129),
        ("microsoft-windows-storport", 129),
        ("stornvme", 129),
        ("microsoft-windows-stornvme", 129),
    }
    baseline_time = _parse_utc(baseline_at)
    observed_time = _parse_utc(observed_at)
    if (
        type(baseline_cursor) is not int
        or type(current_cursor) is not int
        or baseline_time is None
        or observed_time is None
    ):
        return False
    previous_record_id = baseline_cursor
    for event in value:
        if not isinstance(event, Mapping):
            return False
        provider = event.get("provider")
        event_id = event.get("id")
        record_id = event.get("record_id")
        timestamp = _parse_utc(event.get("timestamp_utc"))
        data = event.get("data")
        values = event.get("values")
        if (
            not isinstance(provider, str)
            or type(event_id) is not int
            or (provider.casefold(), event_id) not in allowed
            or type(record_id) is not int
            or record_id <= previous_record_id
            or record_id > current_cursor
            or timestamp is None
            or timestamp < baseline_time
            or timestamp > observed_time
            or not isinstance(data, Mapping)
            or any(not isinstance(key, str) for key in data)
            or type(values) is not list
            or any(not isinstance(item, str) for item in values)
        ):
            return False
        previous_record_id = record_id
    return True


def _is_digest(value: Any) -> bool:
    return isinstance(value, str) and _SHA256.fullmatch(value) is not None


def _parse_utc(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed


def _qualification_receipts(value: Any) -> dict[str, dict[str, str]]:
    if not isinstance(value, Mapping):
        raise EligibilityContractError("qualified control evidence is missing")
    receipts: dict[str, dict[str, str]] = {}
    for key in QUALIFICATION_EVIDENCE_KEYS:
        item = value.get(key)
        if not isinstance(item, Mapping):
            raise EligibilityContractError(f"qualified control evidence is missing: {key}")
        path = item.get("path")
        digest = item.get("sha256")
        if (
            not isinstance(path, str)
            or not path
            or path.startswith(("/", "\\"))
            or ".." in path.replace("\\", "/").split("/")
            or not isinstance(digest, str)
            or not _is_digest(digest)
        ):
            raise EligibilityContractError(f"qualified control evidence is malformed: {key}")
        receipts[key] = {"path": path.replace("\\", "/"), "sha256": digest}
    return receipts


def make_successor_eligibility_contract(
    qualified_control_evidence: Mapping[str, Mapping[str, str]],
) -> dict[str, Any]:
    """Create the immutable policy declaration for a separately pinned package."""
    receipts = _qualification_receipts(qualified_control_evidence)
    return {
        "schema": ELIGIBILITY_SCHEMA,
        "policy_id": ELIGIBILITY_POLICY_ID,
        "policy_version": ELIGIBILITY_POLICY_VERSION,
        "backing_device_policy": {
            "policy_id": BACKING_DEVICE_POLICY_ID,
            "version": BACKING_DEVICE_POLICY_VERSION,
            "historical_event_rule": (
                "IGNORE_RECORD_IDS_AT_OR_BEFORE_SUCCESSFULLY_ESTABLISHED_RUN_BASELINE"
            ),
            "stability_window_seconds": 0,
            "time_wait_required": False,
        },
        "process_accounting_policy": {
            "policy_id": PROCESS_ACCOUNTING_POLICY_ID,
            "numeric_member_limit_required": False,
            "required_invariants": list(PROCESS_ACCOUNTING_REQUIRED_INVARIANTS),
        },
        "qualified_control_evidence": receipts,
    }


def validate_successor_preparation_facts(
    package: Mapping[str, Any], package_sha256: str
) -> dict[str, Any]:
    """Validate immutable package facts before runtime eligibility adjudication."""
    if not _is_digest(package_sha256):
        raise EligibilityContractError("actual immutable package SHA-256 is malformed")
    if "measurement_authorization_eligibility" in package or "authorization_eligibility" in package:
        raise EligibilityContractError(
            "eligibility decisions belong in separate runtime evidence, "
            "not immutable package fields"
        )
    package_id = package.get("package_id")
    source_identity = package.get("source_identity")
    expected_code_head = package.get("expected_code_head", package.get("code_commit"))
    code_sha256 = package.get("code_sha256")
    if not isinstance(package_id, str) or not package_id:
        raise EligibilityContractError("preparation facts lack a package identity")
    if not _is_digest(source_identity):
        raise EligibilityContractError("preparation facts lack a pinned source identity")
    if not isinstance(expected_code_head, str) or _GIT_SHA.fullmatch(expected_code_head) is None:
        raise EligibilityContractError("preparation facts lack a pinned code HEAD")
    if (
        not isinstance(code_sha256, Mapping)
        or not code_sha256
        or any(
            not isinstance(path, str) or not path or not _is_digest(digest)
            for path, digest in code_sha256.items()
        )
    ):
        raise EligibilityContractError("preparation facts lack a complete code hash map")
    minimum_free_ram = package.get("minimum_free_ram_bytes")
    minimum_commit_headroom = package.get("minimum_commit_headroom_bytes")
    if (
        type(minimum_free_ram) is not int
        or minimum_free_ram <= 0
        or type(minimum_commit_headroom) is not int
        or minimum_commit_headroom <= 0
    ):
        raise EligibilityContractError("preparation facts lack valid host memory guard thresholds")
    missing_code_paths = SUCCESSOR_REQUIRED_CODE_PATHS - set(code_sha256)
    if missing_code_paths:
        raise EligibilityContractError(
            "preparation code hash map omits required executable paths: "
            + ", ".join(sorted(missing_code_paths))
        )
    contract = package.get("successor_eligibility_contract")
    if not isinstance(contract, Mapping):
        raise EligibilityContractError("versioned successor eligibility policy is missing")
    backing_policy = contract.get("backing_device_policy")
    process_policy = contract.get("process_accounting_policy")
    if (
        contract.get("schema") != ELIGIBILITY_SCHEMA
        or contract.get("policy_id") != ELIGIBILITY_POLICY_ID
        or contract.get("policy_version") != ELIGIBILITY_POLICY_VERSION
        or not isinstance(backing_policy, Mapping)
        or backing_policy.get("policy_id") != BACKING_DEVICE_POLICY_ID
        or backing_policy.get("version") != BACKING_DEVICE_POLICY_VERSION
        or backing_policy.get("historical_event_rule")
        != "IGNORE_RECORD_IDS_AT_OR_BEFORE_SUCCESSFULLY_ESTABLISHED_RUN_BASELINE"
        or backing_policy.get("stability_window_seconds") != 0
        or backing_policy.get("time_wait_required") is not False
        or not isinstance(process_policy, Mapping)
        or process_policy.get("policy_id") != PROCESS_ACCOUNTING_POLICY_ID
        or process_policy.get("numeric_member_limit_required") is not False
        or process_policy.get("required_invariants") != list(PROCESS_ACCOUNTING_REQUIRED_INVARIANTS)
    ):
        raise EligibilityContractError("successor eligibility policy identity or version differs")
    receipts = _qualification_receipts(contract.get("qualified_control_evidence"))
    return {
        "package_id": package_id,
        "package_sha256": package_sha256,
        "source_identity": source_identity,
        "expected_code_head": expected_code_head,
        "minimum_free_ram_bytes": minimum_free_ram,
        "minimum_commit_headroom_bytes": minimum_commit_headroom,
        "code_sha256_manifest_sha256": canonical_sha256(dict(code_sha256)),
        "successor_eligibility_contract": dict(contract),
        "qualified_control_evidence": receipts,
    }


def adjudicate_successor_eligibility(
    package: Mapping[str, Any],
    *,
    package_sha256: str,
    runtime_observations: Mapping[str, Any],
) -> dict[str, Any]:
    """Adjudicate only current prelaunch observations against immutable package facts."""
    facts = validate_successor_preparation_facts(package, package_sha256)
    observations = dict(runtime_observations)
    missing = [
        field
        for field in (
            *RUNTIME_BOOLEAN_GATES,
            "delivery_head",
            "launch_head",
            "code_parent_head",
            "package_id",
            "package_sha256",
            "eligibility_policy",
            "storage_policy",
            "process_accounting_policy_state",
            "source_identity",
            "code_sha256_manifest_sha256",
            "device_mapping_contract",
            "device_mapping_signature_algorithm",
            "baseline_device_mapping_signature",
            "current_device_mapping_signature",
            "baseline_device_mapping",
            "current_device_mapping",
            "baseline_cursor_record_id",
            "current_cursor_record_id",
            "current_oldest_record_id",
            "baseline_at_utc",
            "observed_at_utc",
            "host_memory_observation",
            "host_memory_thresholds",
            "host_memory_guard_state",
            "host_guard_state",
            "relevant_new_events",
        )
        if field not in observations
    ]
    decision: Literal["ELIGIBLE", "BLOCKED", "UNRESOLVED"] = "UNRESOLVED"
    reasons: list[str] = []
    if missing:
        reasons.extend(f"RUNTIME_OBSERVATION_MISSING:{field}" for field in missing)
    else:
        false_gates = [
            field for field in RUNTIME_BOOLEAN_GATES if observations.get(field) is not True
        ]
        non_boolean_gates = [
            field for field in RUNTIME_BOOLEAN_GATES if type(observations.get(field)) is not bool
        ]
        if non_boolean_gates:
            reasons.extend(f"RUNTIME_OBSERVATION_INVALID:{field}" for field in non_boolean_gates)
        if false_gates:
            reasons.extend(f"RUNTIME_GATE_FAILED:{field}" for field in false_gates)

        delivery_head = observations.get("delivery_head")
        if not isinstance(delivery_head, str) or _GIT_SHA.fullmatch(delivery_head) is None:
            reasons.append("RUNTIME_DELIVERY_HEAD_INVALID")
        if observations.get("package_id") != facts["package_id"]:
            reasons.append("PACKAGE_ID_MISMATCH")
        if observations.get("package_sha256") != facts["package_sha256"]:
            reasons.append("PACKAGE_SHA256_MISMATCH")
        if observations.get("code_parent_head") != facts["expected_code_head"]:
            reasons.append("CODE_PARENT_HEAD_MISMATCH")
        if observations.get("launch_head") != delivery_head:
            reasons.append("DELIVERY_LAUNCH_HEAD_MISMATCH")
        if observations.get("source_identity") != facts["source_identity"]:
            reasons.append("SOURCE_IDENTITY_MISMATCH")
        if observations.get("code_sha256_manifest_sha256") != facts["code_sha256_manifest_sha256"]:
            reasons.append("CODE_HASH_MAP_MISMATCH")

        expected_eligibility_policy = {
            "policy_id": ELIGIBILITY_POLICY_ID,
            "version": ELIGIBILITY_POLICY_VERSION,
        }
        if observations.get("eligibility_policy") != expected_eligibility_policy:
            reasons.append("ELIGIBILITY_POLICY_MISMATCH")
        package_contract = facts["successor_eligibility_contract"]
        expected_storage_policy = package_contract["backing_device_policy"]
        if observations.get("storage_policy") != expected_storage_policy:
            reasons.append("STORAGE_POLICY_MISMATCH")
        expected_process_policy = package_contract["process_accounting_policy"]
        process_state = observations.get("process_accounting_policy_state")
        if not isinstance(process_state, Mapping):
            reasons.append("PROCESS_ACCOUNTING_POLICY_STATE_INVALID")
        elif (
            process_state.get("policy_id") != PROCESS_ACCOUNTING_POLICY_ID
            or process_state.get("version") != PROCESS_ACCOUNTING_POLICY_VERSION
            or process_state.get("numeric_member_limit_required")
            != expected_process_policy.get("numeric_member_limit_required")
            or process_state.get("required_invariants")
            != expected_process_policy.get("required_invariants")
            or process_state.get("state") != "NOT_STARTED"
            or process_state.get("child_started") is not False
        ):
            reasons.append("PROCESS_ACCOUNTING_POLICY_STATE_MISMATCH")

        if (
            observations.get("device_mapping_contract") != DEVICE_MAPPING_CONTRACT
            or observations.get("device_mapping_signature_algorithm")
            != DEVICE_MAPPING_SIGNATURE_ALGORITHM
        ):
            reasons.append("DEVICE_MAPPING_CONTRACT_MISMATCH")

        baseline_signature = observations.get("baseline_device_mapping_signature")
        current_signature = observations.get("current_device_mapping_signature")
        baseline_mapping = observations.get("baseline_device_mapping")
        current_mapping = observations.get("current_device_mapping")
        if (
            not _is_digest(baseline_signature)
            or not _is_digest(current_signature)
            or not isinstance(baseline_mapping, Mapping)
            or not isinstance(current_mapping, Mapping)
        ):
            reasons.append("DEVICE_MAPPING_SIGNATURE_INVALID")
        else:
            try:
                baseline_digest = canonical_device_mapping_sha256(baseline_mapping)
                current_digest = canonical_device_mapping_sha256(current_mapping)
            except EligibilityContractError:
                reasons.append("DEVICE_MAPPING_SIGNATURE_INVALID")
            else:
                if (
                    baseline_signature != baseline_digest
                    or current_signature != current_digest
                    or baseline_mapping.get("signature") != baseline_signature
                    or current_mapping.get("signature") != current_signature
                ):
                    reasons.append("DEVICE_MAPPING_SIGNATURE_MISMATCH")
                if baseline_signature != current_signature:
                    reasons.append("DEVICE_MAPPING_CHANGED")
                if not _mapping_health_is_healthy(
                    baseline_mapping
                ) or not _mapping_health_is_healthy(current_mapping):
                    reasons.append("DEVICE_MAPPING_HEALTH_FAILED")

        baseline_cursor = observations.get("baseline_cursor_record_id")
        current_cursor = observations.get("current_cursor_record_id")
        if (
            type(baseline_cursor) is not int
            or type(current_cursor) is not int
            or baseline_cursor < 0
            or current_cursor < baseline_cursor
            or baseline_cursor >= 2**63 - 1
            or current_cursor >= 2**63 - 1
        ):
            reasons.append("EVENT_LOG_CURSOR_INVALID_OR_ROLLED_BACK")
        elif observations.get("current_oldest_record_id") is None:
            reasons.append("EVENT_LOG_OLDEST_CURSOR_MISSING")
        elif (
            type(observations.get("current_oldest_record_id")) is not int
            or observations["current_oldest_record_id"] < 0
            or observations["current_oldest_record_id"] > baseline_cursor + 1
        ):
            reasons.append("EVENT_LOG_GAP_OR_ROLLOVER")

        if not isinstance(observations.get("relevant_new_events"), list):
            reasons.append("RELEVANT_EVENT_LIST_INVALID")

        baseline_at = _parse_utc(observations.get("baseline_at_utc"))
        observed_at = _parse_utc(observations.get("observed_at_utc"))
        if baseline_at is None or observed_at is None:
            reasons.append("EVENT_BASELINE_TIMESTAMP_INVALID")
        elif observed_at < baseline_at:
            reasons.append("PRELAUNCH_OBSERVATION_PREDATES_BASELINE")
        if not _typed_relevant_events_valid(
            observations.get("relevant_new_events"),
            baseline_cursor=baseline_cursor,
            current_cursor=current_cursor,
            baseline_at=observations.get("baseline_at_utc"),
            observed_at=observations.get("observed_at_utc"),
        ):
            reasons.append("RELEVANT_EVENT_RECORD_INVALID")
        elif observations["relevant_new_events"]:
            reasons.append("NEW_RELEVANT_DEVICE_EVENT")

        memory = observations.get("host_memory_observation")
        expected_memory_thresholds = {
            "minimum_free_ram_bytes": facts["minimum_free_ram_bytes"],
            "minimum_commit_headroom_bytes": facts["minimum_commit_headroom_bytes"],
        }
        if observations.get("host_memory_thresholds") != expected_memory_thresholds:
            reasons.append("HOST_MEMORY_THRESHOLD_MISMATCH")
        if not isinstance(memory, Mapping):
            reasons.append("HOST_MEMORY_OBSERVATION_INVALID")
        else:
            physical_available = memory.get("physical_available_bytes")
            physical_total = memory.get("physical_total_bytes")
            committed = memory.get("committed_bytes")
            commit_limit = memory.get("commit_limit_bytes")
            observed_commit_headroom = memory.get("commit_headroom_bytes")
            memory_at = _parse_utc(memory.get("observed_at_utc"))
            if (
                memory.get("valid") is not True
                or memory.get("commit_observation_current") is not True
                or type(physical_total) is not int
                or type(physical_available) is not int
                or type(committed) is not int
                or type(commit_limit) is not int
                or type(observed_commit_headroom) is not int
                or physical_total <= 0
                or physical_available < 0
                or physical_available > physical_total
                or committed < 0
                or commit_limit <= 0
                or committed > commit_limit
                or memory_at is None
            ):
                reasons.append("HOST_MEMORY_OBSERVATION_INVALID")
            else:
                commit_headroom = commit_limit - committed
                if observed_commit_headroom != commit_headroom:
                    reasons.append("HOST_MEMORY_COMMIT_ARITHMETIC_MISMATCH")
                if (
                    physical_available < facts["minimum_free_ram_bytes"]
                    or commit_headroom < facts["minimum_commit_headroom_bytes"]
                    or observations.get("host_memory_guard_state") != "HOST_MEMORY_OK"
                    or observations.get("host_guard_state") != "HOST_GUARD_OK"
                ):
                    reasons.append("HOST_MEMORY_GUARD_FAILED")
                if observed_at is not None and memory_at > observed_at:
                    reasons.append("HOST_MEMORY_OBSERVATION_AFTER_RUNTIME_RECORD")

        if reasons:
            decision = (
                "UNRESOLVED"
                if any(
                    reason.endswith("_MISSING") or reason.endswith("_INVALID") for reason in reasons
                )
                else "BLOCKED"
            )
        else:
            decision = "ELIGIBLE"

    try:
        observations_sha256 = canonical_sha256(observations)
    except EligibilityContractError:
        observations_sha256 = ""
        decision = "UNRESOLVED"
        reasons.append("RUNTIME_OBSERVATIONS_NOT_CANONICAL_JSON")
    baseline_signature = observations.get("baseline_device_mapping_signature")
    baseline_cursor = observations.get("baseline_cursor_record_id")
    evidence = {
        "schema": ELIGIBILITY_SCHEMA,
        "authorization_eligibility": decision,
        "policy_id": ELIGIBILITY_POLICY_ID,
        "policy_version": ELIGIBILITY_POLICY_VERSION,
        "backing_device_policy_id": BACKING_DEVICE_POLICY_ID,
        "backing_device_policy_version": BACKING_DEVICE_POLICY_VERSION,
        "process_accounting_policy_id": PROCESS_ACCOUNTING_POLICY_ID,
        "process_accounting_policy_version": PROCESS_ACCOUNTING_POLICY_VERSION,
        "package_id": facts["package_id"],
        "package_sha256": facts["package_sha256"],
        "source_identity": facts["source_identity"],
        "expected_code_head": facts["expected_code_head"],
        "delivery_head": observations.get("delivery_head"),
        "launch_head": observations.get("launch_head"),
        "code_sha256_manifest_sha256": facts["code_sha256_manifest_sha256"],
        "device_mapping_signature": baseline_signature,
        "device_mapping_contract": observations.get("device_mapping_contract"),
        "device_mapping_signature_algorithm": observations.get(
            "device_mapping_signature_algorithm"
        ),
        "event_baseline_cursor_record_id": baseline_cursor,
        "event_baseline_at_utc": observations.get("baseline_at_utc"),
        "runtime_observations_sha256": observations_sha256,
        "runtime_observations": observations,
        "reason_codes": reasons,
    }
    return evidence


def assert_measurement_entry_eligible(
    package: Mapping[str, Any],
    *,
    package_sha256: str,
    delivery_head: str,
    current_device_mapping_signature: str,
    evidence: Mapping[str, Any],
) -> dict[str, Any]:
    """Fail closed unless separate eligibility evidence binds this exact launch."""
    observations = evidence.get("runtime_observations")
    if not isinstance(observations, Mapping):
        raise EligibilityContractError("measurement entry lacks runtime eligibility observations")
    recomputed = adjudicate_successor_eligibility(
        package,
        package_sha256=package_sha256,
        runtime_observations=observations,
    )
    if (
        recomputed["authorization_eligibility"] != "ELIGIBLE"
        or dict(evidence) != recomputed
        or evidence.get("package_sha256") != package_sha256
        or evidence.get("delivery_head") != delivery_head
        or observations.get("delivery_head") != delivery_head
        or evidence.get("source_identity") != package.get("source_identity")
        or evidence.get("device_mapping_signature") != current_device_mapping_signature
        or observations.get("current_device_mapping_signature") != current_device_mapping_signature
    ):
        raise EligibilityContractError(
            "measurement entry eligibility evidence is unresolved or does not bind "
            "the package, code, HEAD, and device baseline"
        )
    return recomputed
