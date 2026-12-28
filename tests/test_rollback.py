from unittest.mock import MagicMock

from app import rollback

DOCKER_CONF = """
core {
    project_name = "myapp"
    how_to_run = "docker"
    port = 3000
    path_for_project = "/home/user/apps/"
    start_command = "gunicorn app:app"
}
"""

LINUX_CONF = """
core {
    project_name = "myapp"
    how_to_run = "linux"
    port = 3000
    path_for_project = "/home/user/apps/"
    start_command = "gunicorn app:app"
}
"""


def test_docker_rollback_runs_previous_tag(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "deployctl.conf").write_text(DOCKER_CONF)
    monkeypatch.setattr(rollback, "establish_ssh_connection", lambda: MagicMock())

    ran_commands = []

    def fake_run_remote(client, cmd):
        ran_commands.append(cmd)
        return True  # previous image exists, rm succeeds, run succeeds

    monkeypatch.setattr(rollback, "run_remote", fake_run_remote)
    monkeypatch.setattr(rollback, "release_of", lambda client, image: "20260101-000000-aaaa111")
    recorded = []
    monkeypatch.setattr(rollback, "record", lambda *args: recorded.append(args[1:]))

    assert rollback.rollback() is True
    assert recorded == [("/home/user/apps/", "myapp", "rollback", "20260101-000000-aaaa111")]
    assert "docker image inspect myapp:previous" in ran_commands[0]
    assert any("docker run -d --name myapp" in c and "myapp:previous" in c for c in ran_commands)
    assert ran_commands[-1] == "docker tag myapp:previous myapp:latest"


def test_docker_rollback_fails_when_no_previous_image(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "deployctl.conf").write_text(DOCKER_CONF)
    monkeypatch.setattr(rollback, "establish_ssh_connection", lambda: MagicMock())
    # the very first run_remote call (the existence check) fails
    monkeypatch.setattr(rollback, "run_remote", lambda client, cmd: False)

    assert rollback.rollback() is False


def test_linux_rollback_restores_previous_directory(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "deployctl.conf").write_text(LINUX_CONF)
    monkeypatch.setattr(rollback, "establish_ssh_connection", lambda: MagicMock())

    ran_commands = []

    def fake_run_remote(client, cmd):
        ran_commands.append(cmd)
        return True

    monkeypatch.setattr(rollback, "run_remote", fake_run_remote)

    assert rollback.rollback() is True
    assert "test -d /home/user/apps/myapp.previous" in ran_commands[0]
    assert any("mv /home/user/apps/myapp.previous /home/user/apps/myapp" in c for c in ran_commands)
    assert any(c.startswith("screen -dmS myapp") for c in ran_commands)


def test_linux_rollback_fails_when_no_previous_directory(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "deployctl.conf").write_text(LINUX_CONF)
    monkeypatch.setattr(rollback, "establish_ssh_connection", lambda: MagicMock())
    monkeypatch.setattr(rollback, "run_remote", lambda client, cmd: False)

    assert rollback.rollback() is False


RELEASES = ["20260103-000000-cccc333-dirty", "20260102-000000-bbbb222", "20260101-000000-aaaa111"]


def release_setup(monkeypatch, tmp_path, conf=DOCKER_CONF):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "deployctl.conf").write_text(conf)
    monkeypatch.setattr(rollback, "establish_ssh_connection", lambda: MagicMock())
    monkeypatch.setattr(rollback, "release_tags", lambda client, name: RELEASES)
    ran, recorded = [], []
    monkeypatch.setattr(rollback, "run_remote", lambda client, cmd: ran.append(cmd) or True)
    monkeypatch.setattr(rollback, "record", lambda *args: recorded.append(args[-1]))
    return ran, recorded


def test_rollback_to_a_git_sha_starts_that_release(monkeypatch, tmp_path):
    ran, recorded = release_setup(monkeypatch, tmp_path)

    assert rollback.rollback("bbbb222") is True

    assert any("docker run -d --name myapp" in c and "myapp:20260102-000000-bbbb222" in c for c in ran)
    assert ran[-1] == "docker tag myapp:20260102-000000-bbbb222 myapp:latest"
    assert recorded == ["20260102-000000-bbbb222"]


def test_rollback_to_an_unknown_release_leaves_the_app_running(monkeypatch, tmp_path, capsys):
    ran, recorded = release_setup(monkeypatch, tmp_path)

    assert rollback.rollback("ffff999") is False

    assert ran == [] and recorded == []
    assert "20260101-000000-aaaa111" in capsys.readouterr().out


def test_rollback_to_is_rejected_in_linux_mode(monkeypatch, tmp_path):
    ran, _ = release_setup(monkeypatch, tmp_path, LINUX_CONF)

    assert rollback.rollback("bbbb222") is False
    assert ran == []
