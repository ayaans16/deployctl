from unittest.mock import MagicMock

import pytest

from app import releases, status

CONF = """
core { project_name = "myapp", path_for_project = "~", how_to_run = "docker", port = 3000 }
web { domain = "example.com" }
"""
NEW = "20260102-000000-bbbb222"
OLD = "20260101-000000-aaaa111"


@pytest.fixture
def server(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "deployctl.conf").write_text(CONF)
    client = MagicMock()
    monkeypatch.setattr(status, "establish_ssh_connection", lambda: client)
    entries = [{"action": "run", "release": OLD}, {"action": "run", "release": NEW}]
    monkeypatch.setattr(releases, "read", lambda *args: entries)
    monkeypatch.setattr(releases, "release_tags", lambda *args: [NEW])
    monkeypatch.setattr(status, "read_remote", lambda client, cmd: "myapp" if "docker ps" in cmd else "log line")
    return client


def test_overview_lists_releases_and_which_can_be_restored(server):
    data = status.overview()

    assert (data["project"], data["domain"], data["running"]) == ("myapp", "example.com", True)
    assert [(r["release"], r["current"], r["available"]) for r in data["releases"]] == [
        (NEW, True, True),
        (OLD, False, False),
    ]
    server.close.assert_called_once()


def test_logs_come_from_the_running_container(server):
    assert status.logs() == "log line"


def test_connection_failure_is_reported(server, monkeypatch):
    monkeypatch.setattr(status, "establish_ssh_connection", lambda: False)

    with pytest.raises(status.StatusError, match="Could not connect"):
        status.overview()


def test_linux_mode_is_not_supported(server, tmp_path):
    (tmp_path / "deployctl.conf").write_text(CONF.replace('"docker"', '"linux"'))

    with pytest.raises(status.StatusError, match="docker mode"):
        status.overview()


def test_rollback_returns_what_it_printed(server, monkeypatch):
    def fake_rollback(release):
        print(f"Rolled back to {release}")
        return True

    monkeypatch.setattr(status, "rollback", fake_rollback)

    assert status.roll_back_to(OLD) == (True, f"Rolled back to {OLD}")


def test_rollback_rejects_anything_that_is_not_a_release_id(server, monkeypatch):
    monkeypatch.setattr(status, "rollback", lambda release: pytest.fail("should not run"))

    with pytest.raises(status.StatusError):
        status.roll_back_to("latest; rm -rf /")
