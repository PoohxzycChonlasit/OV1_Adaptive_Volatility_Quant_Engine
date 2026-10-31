from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from tools.ai_harness.manifest import _write_manifest, build_manifest, verify_manifest


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


class ManifestTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        _git(self.root, "init", "--quiet")
        _git(self.root, "config", "user.email", "manifest-test@example.invalid")
        _git(self.root, "config", "user.name", "Manifest Test")
        (self.root / ".gitignore").write_text(
            ".env\n.venv/\n.ai/generated/*\n.pytest_cache/\n", encoding="utf-8"
        )
        (self.root / "README.md").write_text("tracked\n", encoding="utf-8")
        (self.root / ".ai/generated").mkdir(parents=True)
        (self.root / ".ai/generated/CONTEXT_PACK.md").write_text(
            "local context\n", encoding="utf-8"
        )
        (self.root / ".env").write_text("LOCAL_SECRET=not-a-secret\n", encoding="utf-8")
        (self.root / ".venv").mkdir()
        (self.root / ".venv/marker").write_text("environment\n", encoding="utf-8")
        (self.root / "data/cache").mkdir(parents=True)
        (self.root / "data/cache/.gitkeep").write_text("", encoding="utf-8")
        (self.root / "evidence").mkdir()
        (self.root / "evidence/PARENT_STATUS.txt").write_text(
            "read-only snapshot\n", encoding="utf-8"
        )
        (self.root / "evidence/OV1-R1_EVIDENCE_RECEIPT.json").write_text("{}\n", encoding="utf-8")
        _git(self.root, "add", ".gitignore", "README.md", "evidence", "data/cache/.gitkeep")
        manifest = build_manifest(self.root)
        (self.root / "MANIFEST_SHA256.json").write_text(
            json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        _git(self.root, "add", "MANIFEST_SHA256.json")

    def tearDown(self) -> None:
        self.tempdir.cleanup()

    def test_manifest_scope_is_tracked_and_excludes_local_or_circular_artifacts(self) -> None:
        scope = set(build_manifest(self.root))
        self.assertEqual(scope, {".gitignore", "README.md", "evidence/PARENT_STATUS.txt"})
        self.assertEqual(build_manifest(self.root), build_manifest(self.root))
        self.assertEqual(verify_manifest(self.root)["result"], "PASS")

    def test_generated_manifest_uses_lf_bytes_on_windows(self) -> None:
        _write_manifest(self.root)
        manifest_bytes = (self.root / "MANIFEST_SHA256.json").read_bytes()
        self.assertNotIn(b"\r\n", manifest_bytes)
        self.assertTrue(manifest_bytes.endswith(b"\n"))

    def test_verify_reports_missing_unexpected_mismatched_and_untracked_paths(self) -> None:
        (self.root / "src.py").write_text("source\n", encoding="utf-8")
        report = verify_manifest(self.root)
        self.assertEqual(report["untracked_files"], ["src.py"])

        _git(self.root, "add", "src.py")
        (self.root / "README.md").write_text("changed after manifest\n", encoding="utf-8")
        manifest = json.loads((self.root / "MANIFEST_SHA256.json").read_text(encoding="utf-8"))
        manifest["removed.py"] = "0" * 64
        (self.root / "MANIFEST_SHA256.json").write_text(
            json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        report = verify_manifest(self.root)
        self.assertEqual(report["missing_entries"], ["src.py"])
        self.assertEqual(report["unexpected_entries"], ["removed.py"])
        self.assertEqual([item["path"] for item in report["hash_mismatches"]], ["README.md"])

        (self.root / "src.py").unlink()
        report = verify_manifest(self.root)
        self.assertEqual(report["missing_files"], ["src.py"])


if __name__ == "__main__":
    unittest.main()
