from __future__ import annotations

import re
import subprocess
from pathlib import Path

_COMMIT_PATTERN = re.compile(r"^[0-9a-f]{40,64}$")


def git_commit_exists(commit: str, repository_root: Path) -> bool:
    if not _COMMIT_PATTERN.fullmatch(commit):
        return False
    try:
        result = subprocess.run(
            ["git", "cat-file", "-e", f"{commit}^{{commit}}"],
            cwd=repository_root,
            check=False,
            capture_output=True,
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0
