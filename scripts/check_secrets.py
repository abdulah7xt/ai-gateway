#!/usr/bin/env python3
"""Check that secrets are not present in project files and .env is git-ignored."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("Google API key", re.compile(r"AIza[0-9A-Za-z_\-]{30,}")),
    ("OpenAI-style secret key", re.compile(r"sk-[A-Za-z0-9_\-]{20,}")),
    ("AWS access key id", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("GitHub token", re.compile(r"(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}")),
    ("private key block", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
]
PLACEHOLDER_HINTS = ("replace-with", "your-", "change-me", "placeholder", "example")
SKIP_DIRS = {".git", ".venv", "venv", "backups", "__pycache__", "node_modules"}


def scan_text(text: str, filename: str) -> list[tuple[str, int, str]]:
    """Return findings as (filename, line number, kind). Secrets are not echoed."""
    findings: list[tuple[str, int, str]] = []
    is_env_example = Path(filename).name == ".env.example"
    for line_number, line in enumerate(text.splitlines(), start=1):
        for kind, pattern in SECRET_PATTERNS:
            for match in pattern.finditer(line):
                token = match.group(0)
                line_lower = line.lower()
                if is_env_example and (
                    any(hint in token.lower() for hint in PLACEHOLDER_HINTS)
                    or any(hint in line_lower for hint in PLACEHOLDER_HINTS)
                ):
                    continue
                findings.append((filename, line_number, kind))
    return findings


def git(args: list[str]) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", *args], cwd=str(ROOT), capture_output=True, check=False
    )


def candidate_files() -> list[Path]:
    """Files git would see (tracked + untracked, excluding ignored ones)."""
    result = git(["ls-files", "--cached", "--others", "--exclude-standard", "-z"])
    if result.returncode == 0:
        names = [name for name in result.stdout.decode("utf-8").split("\0") if name]
        return [ROOT / name for name in names]

    # Fallback when git is unavailable: walk the project manually.
    files: list[Path] = []
    for path in ROOT.rglob("*"):
        if not path.is_file():
            continue
        if any(part in SKIP_DIRS for part in path.relative_to(ROOT).parts):
            continue
        if path.name == ".env":
            continue
        files.append(path)
    return files


def env_is_ignored() -> tuple[bool, str]:
    result = git(["check-ignore", "--no-index", "-q", ".env"])
    if result.returncode == 0:
        return True, ".env is git-ignored"
    if result.returncode == 1:
        return False, ".env is NOT ignored by git"
    # Fallback if git is unavailable.
    gitignore = ROOT / ".gitignore"
    if gitignore.is_file():
        lines = [
            line.strip()
            for line in gitignore.read_text(encoding="utf-8", errors="replace").splitlines()
        ]
        if ".env" in lines:
            return True, ".env is listed in .gitignore"
    return False, "Could not verify that .env is git-ignored"


def env_is_tracked() -> bool:
    result = git(["ls-files", "--error-unmatch", ".env"])
    return result.returncode == 0


def scan_project() -> tuple[list[tuple[str, int, str]], list[str], int]:
    findings: list[tuple[str, int, str]] = []
    problems: list[str] = []

    ignored, message = env_is_ignored()
    if not ignored:
        problems.append(message)
    if env_is_tracked():
        problems.append(".env is tracked by git; remove it from the index and commit history")

    files = candidate_files()
    scanned = 0
    for path in files:
        if not path.is_file() or path.name == ".env":
            continue
        try:
            if path.stat().st_size > 2_000_000:
                continue
            raw = path.read_bytes()
        except OSError:
            continue
        if b"\x00" in raw[:4096]:
            continue
        text = raw.decode("utf-8", errors="replace")
        findings.extend(scan_text(text, str(path.relative_to(ROOT))))
        scanned += 1

    return findings, problems, scanned


def main() -> int:
    findings, problems, scanned = scan_project()

    for problem in problems:
        print(f"[FAIL] {problem}", file=sys.stderr)
    for filename, line, kind in findings:
        print(
            f"[FAIL] Possible secret ({kind}) in {filename}:{line} - remove it and rotate the key.",
            file=sys.stderr,
        )

    if problems or findings:
        print(
            f"Secret scan FAILED: {len(problems)} config problem(s), "
            f"{len(findings)} possible secret(s) across {scanned} files.",
            file=sys.stderr,
        )
        return 1

    print(f"[OK] Secret scan passed: {scanned} files checked; .env is git-ignored.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
