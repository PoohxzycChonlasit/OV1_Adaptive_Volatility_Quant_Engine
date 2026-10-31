from __future__ import annotations

import hashlib
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from tools.ai_harness.manifest import _write_manifest, build_manifest, verify_manifest


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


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

    def test_canonical_lf_checkouts_preserve_raw_manifest_semantics(self) -> None:
        attributes = b"* text=auto eol=lf\nevidence/** -text\n"
        source_bytes = b"line = 1\n"
        evidence_bytes = b"raw evidence\r\n\x00\xff"
        (self.root / ".gitattributes").write_bytes(attributes)
        (self.root / ".gitignore").write_bytes(b".env\n.venv/\n.ai/generated/*\n.pytest_cache/\n")
        (self.root / "README.md").write_bytes(b"tracked\n")
        (self.root / "evidence/PARENT_STATUS.txt").write_bytes(b"read-only snapshot\r\n")
        (self.root / "src").mkdir()
        (self.root / "src/sample.py").write_bytes(source_bytes)
        (self.root / "evidence/immutable.bin").write_bytes(evidence_bytes)
        _git(
            self.root,
            "add",
            ".gitattributes",
            ".gitignore",
            "README.md",
            "evidence/PARENT_STATUS.txt",
            "src/sample.py",
            "evidence/immutable.bin",
        )
        _write_manifest(self.root)
        _git(self.root, "add", "MANIFEST_SHA256.json")
        _git(self.root, "commit", "--quiet", "-m", "manifest portability fixture")

        with tempfile.TemporaryDirectory() as checkout_dir:
            checkout_root = Path(checkout_dir)
            checkout_a = checkout_root / "checkout-a"
            checkout_b = checkout_root / "checkout-b"
            _git(self.root, "clone", "--quiet", str(self.root), str(checkout_a))
            _git(self.root, "clone", "--quiet", str(self.root), str(checkout_b))
            for checkout in (checkout_a, checkout_b):
                _git(checkout, "config", "core.autocrlf", "false")
                _git(checkout, "config", "core.eol", "lf")

            report_a = verify_manifest(checkout_a)
            report_b = verify_manifest(checkout_b)
            self.assertEqual(report_a["result"], "PASS", report_a)
            self.assertEqual(report_b["result"], "PASS")
            self.assertEqual(report_a["expected_count"], report_a["manifest_entry_count"])
            self.assertEqual(report_b["expected_count"], report_b["manifest_entry_count"])
            self.assertIn("src/sample.py", report_a["expected_files"])
            self.assertIn("evidence/immutable.bin", report_a["expected_files"])

            manifest_a = (checkout_a / "MANIFEST_SHA256.json").read_bytes()
            manifest_b = (checkout_b / "MANIFEST_SHA256.json").read_bytes()
            self.assertEqual(manifest_a, manifest_b)
            self.assertEqual(
                hashlib.sha256(manifest_a).hexdigest(),
                hashlib.sha256(manifest_b).hexdigest(),
            )
            for checkout in (checkout_a, checkout_b):
                self.assertEqual((checkout / "src/sample.py").read_bytes(), source_bytes)
                self.assertNotIn(b"\r\n", (checkout / "src/sample.py").read_bytes())
                self.assertEqual((checkout / "evidence/immutable.bin").read_bytes(), evidence_bytes)

            # Git's text normalization sees no change, but raw-byte verification must fail.
            (checkout_a / "src/sample.py").write_bytes(b"line = 1\r\n")
            _git(checkout_a, "diff", "--quiet")
            raw_mismatch = verify_manifest(checkout_a)
            self.assertEqual(raw_mismatch["result"], "FAIL")
            self.assertEqual(
                [item["path"] for item in raw_mismatch["hash_mismatches"]],
                ["src/sample.py"],
            )

            (checkout_b / "untracked.txt").write_bytes(b"not tracked\n")
            untracked = verify_manifest(checkout_b)
            self.assertEqual(untracked["result"], "FAIL")
            self.assertEqual(untracked["untracked_files"], ["untracked.txt"])


if __name__ == "__main__":
    unittest.main()
