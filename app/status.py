"""what the dashboard shows and does, gathered over SSH. no web code in here."""

import io
import threading
from contextlib import contextmanager, redirect_stdout

from pyhocon import ConfigFactory
from pyhocon.exceptions import ConfigException

from app import bluegreen, releases
from app.paths import resource_path
from app.rollback import rollback
from app.vps import establish_ssh_connection, read_remote

LOG_LINES = 200
_rollback_lock = threading.Lock()


class StatusError(Exception):
    """a problem with a message that is safe to show in the browser"""


def load_settings():
    try:
        config = ConfigFactory.parse_file(str(resource_path("deployctl.conf")))
        settings = {
            "project": config.get("core.project_name"),
            "path": config.get("core.path_for_project"),
        }
    except (FileNotFoundError, ConfigException):
        raise StatusError("No usable deployctl.conf in this folder. Run `deployctl init` first.") from None

    if config.get("core.how_to_run", "docker") != "docker":
        raise StatusError("The dashboard only supports docker mode.")
    settings["strategy"] = config.get("core.strategy", "recreate")
    settings["domain"] = config.get("web.domain", None)
    return settings


@contextmanager
def _server():
    settings = load_settings()
    client = establish_ssh_connection()
    if not client:
        raise StatusError("Could not connect to the VPS. The terminal running the dashboard has the details.")
    try:
        yield client, settings
    except StatusError:
        raise
    except Exception as e:
        raise StatusError(f"The VPS request failed: {e}") from e
    finally:
        client.close()


def _live_container(client, settings):
    """the name of the running container that serves traffic, or None"""
    project = settings["project"]
    running = set((read_remote(client, "docker ps --format '{{.Names}}'") or "").split())
    candidates = [project, f"{project}-blue", f"{project}-green"]
    if settings["strategy"] == "blue-green":
        live = bluegreen.read_state(client, {"name": project, "path": settings["path"]})["live"]
        if live:
            candidates.insert(0, f"{project}-{live}")
    return next((name for name in candidates if name in running), None)


def overview():
    with _server() as (client, settings):
        entries = releases.read(client, settings["path"], settings["project"])
        available = set(releases.release_tags(client, settings["project"]))
        running = _live_container(client, settings) is not None

    rows = releases.history_rows(entries)[:30]
    for row in rows:
        row["available"] = row["release"] in available
    return {
        "project": settings["project"],
        "domain": settings["domain"],
        "strategy": settings["strategy"],
        "running": running,
        "releases": rows,
    }


def logs():
    with _server() as (client, settings):
        name = _live_container(client, settings)
        if name is None:
            return ""
        return read_remote(client, f"docker logs --tail {LOG_LINES} {name} 2>&1") or ""


def roll_back_to(release):
    """run the same rollback as `deployctl rollback --to`, returning (ok, what it printed)"""
    if not releases.RELEASE_ID.fullmatch(release):
        raise StatusError("That is not a release id.")
    load_settings()
    if not _rollback_lock.acquire(blocking=False):
        raise StatusError("A rollback is already running.")
    try:
        output = io.StringIO()
        with redirect_stdout(output):
            ok = bool(rollback(release))
        return ok, output.getvalue().strip()
    finally:
        _rollback_lock.release()
