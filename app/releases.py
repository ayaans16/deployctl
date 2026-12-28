"""
release ids and the deploy history.

a release id is "<utc timestamp>-<git sha>", with "-dirty" added when there are
uncommitted changes. docker images are tagged with it.
"""

import re
import subprocess
from datetime import datetime, timezone

from app.paths import resource_path

RELEASE_ID = re.compile(r"\d{8}-\d{6}-(?:[0-9a-f]{4,40}(?:-dirty)?|nogit)")


def _git(*args):
    try:
        done = subprocess.run(["git", *args], cwd=resource_path(), capture_output=True, text=True, check=True)
    except (OSError, subprocess.CalledProcessError):
        return None
    return done.stdout.strip()


def git_version():
    sha = _git("rev-parse", "--short", "HEAD")
    if not sha:
        return "nogit"
    return f"{sha}-dirty" if _git("status", "--porcelain") else sha


def new_release_id(now=None):
    now = now or datetime.now(timezone.utc)
    return f"{now:%Y%m%d-%H%M%S}-{git_version()}"
