"""Unit tests for scripts/check_secrets.py."""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "check_secrets.py"

spec = importlib.util.spec_from_file_location("check_secrets", SCRIPT)
check_secrets = importlib.util.module_from_spec(spec)
assert spec and spec.loader
spec.loader.exec_module(check_secrets)


class SecretScanTests(unittest.TestCase):
    def test_scanner_detects_high_confidence_secret_shapes(self) -> None:
        examples = {
            "Google API key": "AIza" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7",
            "OpenAI-style secret key": "sk-" + "x" * 24,
            "AWS access key id": "AKIA" + "A" * 16,
            "GitHub token": "ghp_" + "a" * 36,
            "private key block": "-----BEGIN " + "RSA PRIVATE KEY-----",
        }
        for expected_kind, token in examples.items():
            with self.subTest(kind=expected_kind):
                findings = check_secrets.scan_text(
                    f"line one\napi = {token!r}\n", "config.txt"
                )
                self.assertIn(("config.txt", 2, expected_kind), findings)

    def test_placeholders_in_env_example_are_skipped(self) -> None:
        token = "sk-" + "replace-with-your-secret-value"
        self.assertTrue(check_secrets.scan_text(f"KEY={token}", ".env.example") == [])
        self.assertTrue(check_secrets.scan_text(f"KEY={token}", "config.yaml"))

    def test_normal_code_is_not_flagged(self) -> None:
        text = 'master_key = os.environ["LITELLM_MASTER_KEY"]\ntoken = "sk-short"\n'
        self.assertEqual(check_secrets.scan_text(text, "app.py"), [])

    def test_project_has_no_secret_findings(self) -> None:
        findings, problems, scanned = check_secrets.scan_project()
        self.assertEqual(problems, [])
        self.assertEqual(findings, [])
        self.assertGreater(scanned, 5)

    def test_env_is_git_ignored(self) -> None:
        ignored, message = check_secrets.env_is_ignored()
        self.assertTrue(ignored, message)

    def test_env_is_not_tracked(self) -> None:
        self.assertFalse(check_secrets.env_is_tracked())


if __name__ == "__main__":
    unittest.main()
