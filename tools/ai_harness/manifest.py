"""Generate and verify the deterministic tracked-artifact integrity manifest.

Scope is the Git index's tracked file set, hashed from the current working tree.
New non-ignored files are reported until staged. MANIFEST_SHA256.json is excluded
from itself. Local env/secrets, generated context, environments, caches/build
outputs, and evidence receipt JSON files are excluded explicitly; receipts may
record the manifest result, so hashing them would create a circular dependency.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
from pathlib import Path, PurePosixPath
from typing import Any

MANIFEST_NAME = "MANIFEST_SHA256.json"
MANIFEST_PATTERN = re.compile(r"^[0-9a-f]{64}$")
EXCLUDED_PARTS = {
    ".git",
    ".venv",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".tox",
    ".nox",
    "node_modules",
    ".cache",
    "cache",
    "build",
    "dist",
}


def _excluded(path: str) -> bool:
    pure_path = PurePosixPath(path)
    name = pure_path.name
    parts = pure_path.parts
    if path == MANIFEST_NAME or path.startswith(".ai/generated/"):
        return True
    if any(part in EXCLUDED_PARTS or part.endswith(".egg-info") for part in parts):
        return True
    if name == ".env" or (name.startswith(".env.") and name != ".env.example"):
        return True
    if name in {".coverage", "coverage.xml"}:
        return True
    return len(parts) >= 2 and parts[0] == "evidence" and name.endswith("_EVIDENCE_RECEIPT.json")


def _git_paths(root: Path, *args: str) -> list[str]:
    result = subprocess.run(
        ["git", "-C", str(root), "ls-files", *args, "-z"],
        check=True,
        capture_output=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return [item.decode("utf-8", errors="strict") for item in result.stdout.split(b"\0") if item]


def tracked_scope(root: Path) -> list[str]:
    """Return the explicitly filtered Git-index artifact set in stable order."""
    return sorted(path for path in set(_git_paths(root, "--cached")) if not _excluded(path))


def untracked_scope(root: Path) -> list[str]:
    """Return non-ignored, non-excluded files omitted until they enter the index."""
    return sorted(
        path
        for path in set(_git_paths(root, "--others", "--exclude-standard"))
        if not _excluded(path)
    )


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build_manifest(root: Path) -> dict[str, str]:
    """Hash all existing files in the tracked scope; fail if an indexed file is absent."""
    paths = tracked_scope(root)
    missing = [rel for rel in paths if not (root / rel).is_file()]
    if missing:
        raise FileNotFoundError(f"tracked manifest files missing from worktree: {missing}")
    return {rel: _sha256(root / rel) for rel in paths}


def verify_manifest(root: Path) -> dict[str, Any]:
    """Compare expected tracked files and worktree hashes against the saved manifest."""
    expected = tracked_scope(root)
    manifest_path = root / MANIFEST_NAME
    manifest: dict[str, Any]
    parse_error: str | None = None
    try:
        loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(loaded, dict) or any(not isinstance(key, str) for key in loaded):
            raise ValueError("manifest must be a JSON object with string paths")
        manifest = loaded
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        manifest = {}
        parse_error = f"{type(exc).__name__}: {exc}"

    expected_set = set(expected)
    manifest_set = set(manifest)
    missing_entries = sorted(expected_set - manifest_set)
    unexpected_entries = sorted(manifest_set - expected_set)
    missing_files = [rel for rel in expected if not (root / rel).is_file()]
    hash_mismatches = []
    for rel in sorted(expected_set & manifest_set):
        expected_hash = manifest[rel]
        if not isinstance(expected_hash, str) or MANIFEST_PATTERN.fullmatch(expected_hash) is None:
            hash_mismatches.append(
                {"path": rel, "manifest_sha256": expected_hash, "actual_sha256": None}
            )
        elif (root / rel).is_file():
            actual_hash = _sha256(root / rel)
            if actual_hash != expected_hash:
                hash_mismatches.append(
                    {"path": rel, "manifest_sha256": expected_hash, "actual_sha256": actual_hash}
                )
    untracked_files = untracked_scope(root)
    passed = not any(
        (
            parse_error,
            missing_entries,
            unexpected_entries,
            missing_files,
            hash_mismatches,
            untracked_files,
        )
    )
    return {
        "manifest": MANIFEST_NAME,
        "scope": (
            "Git-index tracked files after documented exclusions; hashes read from the worktree"
        ),
        "expected_count": len(expected),
        "manifest_entry_count": len(manifest),
        "expected_files": expected,
        "missing_entries": missing_entries,
        "unexpected_entries": unexpected_entries,
        "missing_files": missing_files,
        "hash_mismatches": hash_mismatches,
        "untracked_files": untracked_files,
        "parse_error": parse_error,
        "result": "PASS" if passed else "FAIL",
    }


def _write_manifest(root: Path) -> dict[str, str]:
    manifest = build_manifest(root)
    (root / MANIFEST_NAME).write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("generate", "verify"))
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    args = parser.parse_args(argv)
    root = args.root.resolve()
    try:
        if args.action == "generate":
            manifest = _write_manifest(root)
            report: dict[str, Any] = {
                "manifest": MANIFEST_NAME,
                "result": "GENERATED",
                "entry_count": len(manifest),
            }
        else:
            report = verify_manifest(root)
    except (OSError, subprocess.CalledProcessError, UnicodeError) as exc:
        print(json.dumps({"result": "FAIL", "error": f"{type(exc).__name__}: {exc}"}, indent=2))
        return 2
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["result"] in {"PASS", "GENERATED"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
