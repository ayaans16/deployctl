from app import bluegreen
from tests.fakes import fake_client

CONF = """
core {
    project_name = "myapp"
    how_to_run = "docker"
    strategy = "blue-green"
    path_for_project = "~"
    port = 3000
}
"""


def setup(monkeypatch, tmp_path, legacy=False):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "deployctl.conf").write_text(CONF)
    ran = []
    monkeypatch.setattr(bluegreen, "run_remote", lambda client, cmd: ran.append(cmd) or True)
    monkeypatch.setattr(bluegreen, "read_remote", lambda client, cmd: "id" if legacy else None)
    return fake_client(tmp_path), bluegreen.load_config(), ran


def test_standby_port_defaults_to_the_next_port(monkeypatch, tmp_path):
    _client, cfg, _ran = setup(monkeypatch, tmp_path)

    assert (cfg["blue"], cfg["green"]) == (3000, 3001)
    assert bluegreen.get_strategy() == "blue-green"


def test_strategy_defaults_to_recreate(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    assert bluegreen.get_strategy() == "recreate"


def test_first_release_starts_in_blue_and_waits(monkeypatch, tmp_path):
    client, cfg, ran = setup(monkeypatch, tmp_path)

    assert bluegreen.start(client, cfg, "myapp:r1", "r1")

    assert 'docker run -d --name myapp-blue -p 127.0.0.1:3000:3000 myapp:r1' in ran[-1]
    assert bluegreen.read_state(client, cfg)["pending"] == {"slot": "blue", "release": "r1"}


def test_next_release_uses_the_idle_slot_and_leaves_the_live_one(monkeypatch, tmp_path):
    client, cfg, ran = setup(monkeypatch, tmp_path)
    bluegreen.write_state(client, cfg, {"live": "blue", "pending": None, "nginx_sha": None})

    bluegreen.start(client, cfg, "myapp:r2", "r2")

    assert "-p 127.0.0.1:3001:3000 myapp:r2" in ran[-1]
    assert not any("myapp-blue" in cmd for cmd in ran)
    assert bluegreen.health_port(client, cfg) == 3001


def test_first_blue_green_release_avoids_the_old_single_container(monkeypatch, tmp_path):
    client, cfg, ran = setup(monkeypatch, tmp_path, legacy=True)

    bluegreen.start(client, cfg, "myapp:r1", "r1")

    assert "--name myapp-green -p 127.0.0.1:3001:3000" in ran[-1]
