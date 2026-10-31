from __future__ import annotations

import re
import subprocess

from ov1.research.trust import ProjectRepositoryIdentity

_COMMIT_PATTERN = re.compile(r"^[0-9a-f]{40,64}$")


def git_commit_exists(commit: str, identity: ProjectRepositoryIdentity) -> bool:
    """Check a full commit ID only inside a bootstrap-verified repository identity."""
    if not isinstance(identity, ProjectRepositoryIdentity) or not _COMMIT_PATTERN.fullmatch(commit):
        return False
    try:
        result = subprocess.run(
            ["git", "cat-file", "-e", f"{commit}^{{commit}}"],
            cwd=identity.root,
            check=False,
            capture_output=True,
            timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0
