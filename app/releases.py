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

from pyhocon import ConfigFactory
from pyhocon.exceptions import ConfigMissingException

from app.paths import resource_path
from app.vps import establish_ssh_connection, read_remote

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


def release_tags(client, project_name):
    """release ids of the images on the VPS, newest first"""
    output = read_remote(client, f"docker images {project_name} --format '{{{{.Tag}}}}'")
    return sorted((tag for tag in (output or "").split() if RELEASE_ID.fullmatch(tag)), reverse=True)


def find_release(available, query):
    """match a release id or a git sha against ids sorted newest first"""
    if query in available:
        return query
    if len(query) < 4:
        return None
    for release in available:
        sha = release.split("-")[2]
        # accept a shorter or longer form of the sha than the one in the id
        if sha.startswith(query) or (sha != "nogit" and query.startswith(sha)):
            return release
    return None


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


def load_config():
    config_path = resource_path("deployctl.conf")
    try:
        config = ConfigFactory.parse_file(str(config_path))
    except FileNotFoundError:
        print(f"Configuration file not found at {config_path}. Please create the configuration file.")
        return None

    try:
        return config.get("core.project_name"), config.get("core.path_for_project")
    except ConfigMissingException:
        print("Configuration file is missing required keys. Please check the configuration file.")
        return None


def read(client, path_for_project, project_name):
    """every recorded event, oldest first"""
    sftp = client.open_sftp()
    try:
        with sftp.open(history_file(sftp, path_for_project, project_name), "r") as handle:
            text = handle.read().decode()
    except FileNotFoundError:
        return []
    finally:
        sftp.close()

    entries = []
    for line in text.splitlines():
        try:
            entries.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return entries


def history_rows(entries):
    """runs, rollbacks and discards, newest first, with deploy results and what's current"""
    rows = [e for e in entries if e.get("action") in ("run", "rollback", "discard")]
    results = {e.get("release"): e.get("result") for e in entries if e.get("action") == "deploy"}
    current = next((e for e in reversed(rows) if e["action"] != "discard"), None)
    return [
        {
            "at": entry.get("at", ""),
            "action": entry["action"],
            "release": entry.get("release", "?"),
            "result": "" if entry["action"] == "rollback" else results.get(entry.get("release"), ""),
            "current": entry is current,
        }
        for entry in reversed(rows)
    ]


def format_history(entries, limit=20):
    """a table of releases, newest first. "*" marks what is running now."""
    lines = [f"  {'WHEN (UTC)':<16}  {'ACTION':<8}  {'RELEASE':<36}  RESULT"]
    for row in history_rows(entries)[:limit]:
        marker = "*" if row["current"] else " "
        when = row["at"][:16].replace("T", " ")
        line = f"{marker} {when:<16}  {row['action']:<8}  {row['release']:<36}  {row['result']}"
        lines.append(line.rstrip())
    return "\n".join(lines)


def show_history():
    loaded = load_config()
    if loaded is None:
        return False
    project_name, path_for_project = loaded

    client = establish_ssh_connection()
    if not client:
        return False

    try:
        entries = read(client, path_for_project, project_name)
    except Exception as e:
        print(f"An error occurred reading the release history: {e}")
        return False

    print(format_history(entries) if entries else "No releases recorded yet.")
    return True


def log_deploy(release, failed_stage=None):
    """record how the pipeline ended for a release"""
    loaded = load_config()
    if loaded is None:
        return False
    project_name, path_for_project = loaded

    client = establish_ssh_connection()
    if not client:
        return False

    result = f"failed at {failed_stage}" if failed_stage else "passed"
    return record(client, path_for_project, project_name, "deploy", release, result=result)
