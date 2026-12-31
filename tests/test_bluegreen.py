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


SITE = "server {\n    listen 443 ssl; # managed by Certbot\n    location / { proxy_pass http://127.0.0.1:3000; }\n}\n"


def switching(monkeypatch, tmp_path, nginx_ok=True):
    """a live release on blue, a pending one on green, and an nginx site in tmp_path"""
    client, cfg, ran = setup(monkeypatch, tmp_path)
    (tmp_path / "sites-available").mkdir()
    site = tmp_path / "sites-available" / "myapp"
    site.write_text(SITE)
    monkeypatch.setattr(bluegreen, "NGINX_DIR", str(tmp_path))
    monkeypatch.setattr(bluegreen, "STAGING_DIR", str(tmp_path))

    def run(client, cmd):
        ran.append(cmd)
        if cmd.startswith("sudo mv"):
            _, _, source, target = cmd.split()
            (tmp_path / source).rename(target)
        return nginx_ok or cmd != "sudo nginx -t"

    def read(client, cmd):
        if cmd.startswith("docker container inspect"):
            return "sha256:new"
        if cmd.startswith("test -e"):
            return ""
        return site.read_text().strip() if cmd.startswith("cat") else None

    monkeypatch.setattr(bluegreen, "run_remote", run)
    monkeypatch.setattr(bluegreen, "read_remote", read)
    bluegreen.write_state(client, cfg, {"live": "blue", "pending": {"slot": "green", "release": "r2"}})
    return client, cfg, ran, site


def test_switch_moves_only_the_port_and_retires_the_old_container(monkeypatch, tmp_path):
    client, cfg, ran, site = switching(monkeypatch, tmp_path)

    assert bluegreen.switch(client, cfg)

    assert site.read_text() == SITE.replace(":3000", ":3001")  # certbot's lines survive
    assert "docker tag sha256:new myapp:latest" in ran
    assert any("docker stop myapp-blue myapp" in cmd for cmd in ran)
    state = bluegreen.read_state(client, cfg)
    assert (state["live"], state["pending"]) == ("green", None)


def test_rejected_nginx_config_is_restored_and_traffic_stays(monkeypatch, tmp_path):
    client, cfg, ran, site = switching(monkeypatch, tmp_path, nginx_ok=False)

    assert bluegreen.switch(client, cfg) is False

    assert site.read_text() == SITE
    assert not any("docker stop" in cmd or "docker tag" in cmd for cmd in ran)
    assert bluegreen.read_state(client, cfg)["live"] == "blue"


def test_switch_refuses_to_retire_a_live_release_nginx_is_not_serving(monkeypatch, tmp_path):
    client, cfg, ran, site = switching(monkeypatch, tmp_path)
    read = bluegreen.read_remote
    monkeypatch.setattr(bluegreen, "read_remote", lambda c, cmd: None if cmd.startswith("test -e") else read(c, cmd))

    assert bluegreen.switch(client, cfg) is False

    assert ran == []
    state = bluegreen.read_state(client, cfg)
    assert (state["live"], state["pending"]["release"]) == ("blue", "r2")


def test_first_ever_switch_does_not_need_an_nginx_site(monkeypatch, tmp_path):
    client, cfg, ran, site = switching(monkeypatch, tmp_path)
    bluegreen.write_state(client, cfg, {"live": None, "pending": {"slot": "blue", "release": "r1"}})
    monkeypatch.setattr(bluegreen, "read_remote", lambda c, cmd: "sha256:new" if "{{.Image}}" in cmd else None)

    assert bluegreen.switch(client, cfg)

    assert bluegreen.read_state(client, cfg)["live"] == "blue"


def test_discard_removes_only_the_waiting_container(monkeypatch, tmp_path):
    client, cfg, ran, site = switching(monkeypatch, tmp_path)

    assert bluegreen.discard(client, cfg)

    assert ran == ['bash -c "docker rm -f myapp-green || true"']
    assert site.read_text() == SITE
    assert bluegreen.read_state(client, cfg)["pending"] is None


def test_point_at_leaves_other_ports_alone():
    cfg = {"blue": 3000, "green": 3001}
    text = "proxy_pass http://localhost:3001; # http://127.0.0.1:30000 http://127.0.0.1:5432"

    updated, changed = bluegreen.point_at(text, cfg, 3000)

    assert changed == 1 and "localhost:3000;" in updated and ":30000" in updated and ":5432" in updated


def test_rollback_with_a_waiting_release_only_discards_it(monkeypatch, tmp_path):
    client, cfg, ran, site = switching(monkeypatch, tmp_path)

    assert bluegreen.rollback(client, cfg, healthy=lambda *args: True)

    assert ran == ['bash -c "docker rm -f myapp-green || true"']


def test_rollback_starts_the_previous_image_then_switches(monkeypatch, tmp_path):
    client, cfg, ran, site = switching(monkeypatch, tmp_path)
    bluegreen.write_state(client, cfg, {"live": "blue", "pending": None})
    monkeypatch.setattr(bluegreen, "release_of", lambda client, image: "r1")

    assert bluegreen.rollback(client, cfg, healthy=lambda client, port: port == 3001)

    assert any("--name myapp-green" in cmd and "myapp:previous" in cmd for cmd in ran)
    assert ":3001" in site.read_text()


def test_unhealthy_rollback_target_never_gets_traffic(monkeypatch, tmp_path):
    client, cfg, ran, site = switching(monkeypatch, tmp_path)
    bluegreen.write_state(client, cfg, {"live": "blue", "pending": None})
    monkeypatch.setattr(bluegreen, "release_of", lambda client, image: "r1")

    assert bluegreen.rollback(client, cfg, healthy=lambda *args: False) is False

    assert site.read_text() == SITE


def test_unchanged_nginx_conf_keeps_the_servers_copy(monkeypatch, tmp_path):
    client, cfg, ran, site = switching(monkeypatch, tmp_path)
    bluegreen.write_state(client, cfg, {"live": "green", "pending": None})
    (tmp_path / "nginx.conf").write_text("location / { proxy_pass http://127.0.0.1:3000; }\n")

    assert bluegreen.apply_nginx(client, cfg)
    assert "127.0.0.1:3001" in site.read_text()  # uploaded pointing at the live slot

    site.write_text(site.read_text() + "# added by certbot\n")
    assert bluegreen.apply_nginx(client, cfg)
    assert "added by certbot" in site.read_text()


def test_nginx_conf_must_proxy_to_a_slot_port(monkeypatch, tmp_path):
    client, cfg, ran = setup(monkeypatch, tmp_path)
    (tmp_path / "nginx.conf").write_text("location / { proxy_pass http://127.0.0.1:9999; }")

    assert bluegreen.apply_nginx(client, cfg) is False
    assert ran == []
