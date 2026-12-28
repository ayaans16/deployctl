"""
release ids and the deploy history.

a release id is "<utc timestamp>-<git sha>", with "-dirty" added when there are
uncommitted changes. docker images are tagged with it, and events are appended
to <path_for_project>/<project_name>.releases.jsonl on the VPS. the file sits
next to the project directory, not inside it, because sync moves that directory
aside on every deploy.
"""

import json
import re
import subprocess
from datetime import datetime, timezone

from app.paths import resource_path
from app.vps import read_remote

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


def history_file(sftp, path_for_project, project_name):
    # sftp has no shell to expand "~", but its default directory is the home directory
    if path_for_project.startswith("~"):
        path_for_project = sftp.normalize(".") + path_for_project[1:]
    return f"{path_for_project.rstrip('/')}/{project_name}.releases.jsonl"


def record(client, path_for_project, project_name, action, release, **details):
    """append one event. a failure only warns, so it never fails a deploy."""
    at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    entry = {"at": at, "action": action, "release": release, **details}
    try:
        sftp = client.open_sftp()
        try:
            with sftp.open(history_file(sftp, path_for_project, project_name), "a") as handle:
                handle.write(json.dumps(entry) + "\n")
        finally:
            sftp.close()
    except Exception as e:
        print(f"Warning: could not record the release history: {e}")
        return False
    return True


def release_of(client, image):
    """the newest release id tagged on an image, or None"""
    output = read_remote(client, f"docker image inspect --format '{{{{json .RepoTags}}}}' {image}")
    try:
        tags = json.loads(output or "[]") or []
    except json.JSONDecodeError:
        return None
    ids = [tag.rsplit(":", 1)[-1] for tag in tags]
    return max((i for i in ids if RELEASE_ID.fullmatch(i)), default=None)
