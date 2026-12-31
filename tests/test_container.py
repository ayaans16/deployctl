from unittest.mock import MagicMock

from app import container

CONF = """
core {
    project_name = "myapp"
    path_for_project = "/home/user/apps/"
    port = 3000
}
"""


def setup(monkeypatch, tmp_path, run_remote):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "deployctl.conf").write_text(CONF)
    monkeypatch.setattr(container, "establish_ssh_connection", lambda: MagicMock())
    monkeypatch.setattr(container, "new_release_id", lambda: "20260102-030405-abc1234")
    monkeypatch.setattr(container, "run_remote", run_remote)
    monkeypatch.setattr(container, "release_tags", lambda client, name: [])


def test_build_tags_the_image_with_latest_and_the_release(monkeypatch, tmp_path):
    ran = []
    setup(monkeypatch, tmp_path, lambda client, cmd: ran.append(cmd) or True)

    assert container.run_container() == "20260102-030405-abc1234"
    build = next(cmd for cmd in ran if "docker build" in cmd)
    assert "-t myapp:latest -t myapp:20260102-030405-abc1234" in build


def test_failed_build_returns_false(monkeypatch, tmp_path):
    setup(monkeypatch, tmp_path, lambda client, cmd: "docker build" not in cmd)

    assert container.run_container() is False


def test_only_the_newest_release_images_are_kept(monkeypatch):
    releases = [f"2026010{day}-000000-abc1234" for day in range(7, 0, -1)]
    monkeypatch.setattr(container, "release_tags", lambda client, name: releases)
    ran = []
    monkeypatch.setattr(container, "run_remote", lambda client, cmd: ran.append(cmd) or True)

    container.prune_releases(None, "myapp")

    assert ran == [f"docker rmi myapp:{release}" for release in releases[5:]]


def test_blue_green_build_leaves_latest_and_the_live_container_alone(monkeypatch, tmp_path):
    ran, started = [], []
    setup(monkeypatch, tmp_path, lambda client, cmd: ran.append(cmd) or True)
    monkeypatch.setattr(container.bluegreen, "get_strategy", lambda: "blue-green")
    monkeypatch.setattr(container.bluegreen, "load_config", lambda: {})
    monkeypatch.setattr(container.bluegreen, "check_local_nginx", lambda slots: True)

    def start(client, slots, image, release):
        started.append(image)
        return True

    monkeypatch.setattr(container.bluegreen, "start", start)

    assert container.run_container() == "20260102-030405-abc1234"

    assert started == ["myapp:20260102-030405-abc1234"]
    assert len(ran) == 1 and "docker build" in ran[0] and "myapp:latest" not in ran[0]
