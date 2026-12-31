"""
blue-green deploys for docker mode, opted into with core.strategy = "blue-green".

the app has two slots, "<project>-blue" on core.port and "<project>-green" on
core.standby_port (port + 1 by default). a new release starts in the idle slot
while the live one keeps serving, and nginx only moves over once it's healthy.

what's live and what's waiting is kept on the VPS in
<path_for_project>/<project_name>.slots.json.
"""

import hashlib
import json
import re

from pyhocon import ConfigFactory
from pyhocon.exceptions import ConfigException

from app.paths import resource_path
from app.releases import find_release, history_file, record, release_of, release_tags
from app.vps import establish_ssh_connection, read_remote, run_remote

STRATEGIES = ("recreate", "blue-green")
NGINX_DIR = "/etc/nginx"
STAGING_DIR = "/tmp"
# time for nginx to finish requests already sent to the old container
DRAIN_SECONDS = 5


def _parse_config():
    try:
        return ConfigFactory.parse_file(str(resource_path("deployctl.conf")))
    except (FileNotFoundError, ConfigException):
        return None


def get_strategy():
    """"recreate" unless the config asks for something else"""
    config = _parse_config()
    return "recreate" if config is None else config.get("core.strategy", "recreate")


def load_config():
    config = _parse_config()
    if config is None:
        print("Could not read deployctl.conf. Please check the configuration file.")
        return None

    try:
        port = int(config.get("core.port"))
        cfg = {
            "name": config.get("core.project_name"),
            "path": config.get("core.path_for_project"),
            "blue": port,
            "green": int(config.get("core.standby_port", port + 1)),
            "nginx_file": config.get("web.nginx_config_filename", "nginx.conf"),
        }
    except ConfigException:
        print("Configuration file is missing required keys. Please check the configuration file.")
        return None

    if config.get("core.how_to_run", "docker") != "docker":
        print("blue-green deploys only work in docker mode.")
        return None
    if cfg["blue"] == cfg["green"]:
        print("core.standby_port must be different from core.port.")
        return None
    return cfg


def _state_file(sftp, cfg):
    # next to the release history, outside the directory that sync replaces
    return history_file(sftp, cfg["path"], cfg["name"]).replace(".releases.jsonl", ".slots.json")


def read_state(client, cfg):
    state = {"live": None, "pending": None, "nginx_sha": None}
    sftp = client.open_sftp()
    try:
        with sftp.open(_state_file(sftp, cfg), "r") as handle:
            state.update(json.loads(handle.read().decode()))
    except FileNotFoundError:
        pass
    finally:
        sftp.close()
    return state


def write_state(client, cfg, state):
    sftp = client.open_sftp()
    try:
        with sftp.open(_state_file(sftp, cfg), "w") as handle:
            handle.write(json.dumps(state))
    finally:
        sftp.close()


def _container(cfg, slot):
    return f"{cfg['name']}-{slot}"


def _has_container(client, name):
    return read_remote(client, f"docker container inspect --format '{{{{.Id}}}}' {name}") is not None


def idle_slot(client, cfg, state):
    if state["live"]:
        return "green" if state["live"] == "blue" else "blue"
    # a container left by a recreate deploy is still serving on the blue port
    return "green" if _has_container(client, cfg["name"]) else "blue"


def start(client, cfg, image, release):
    """start image in the idle slot without sending it any traffic"""
    state = read_state(client, cfg)
    slot = idle_slot(client, cfg, state)
    name = _container(cfg, slot)

    # ignore failure — the idle slot is usually empty
    run_remote(client, f'bash -c "docker rm -f {name} || true"')

    # only reachable through nginx, so bind to localhost
    ports = f"-p 127.0.0.1:{cfg[slot]}:{cfg['blue']}"
    if not run_remote(client, f'bash -c "docker run -d --name {name} {ports} {image}"'):
        print(f"An error occurred starting {name}")
        return False

    state["pending"] = {"slot": slot, "release": release}
    write_state(client, cfg, state)
    print(f"Started {release} as {name} on port {cfg[slot]} (no traffic yet)")
    return True


def health_port(client, cfg):
    """the port to health check: the waiting release if there is one, else the live one"""
    state = read_state(client, cfg)
    slot = state["pending"]["slot"] if state["pending"] else state["live"]
    return cfg[slot or "blue"]


def point_at(text, cfg, port):
    """move any proxy address for either slot to port. returns (text, number changed)"""
    return re.subn(rf"\b(127\.0\.0\.1|localhost|0\.0\.0\.0):({cfg['blue']}|{cfg['green']})\b", rf"\g<1>:{port}", text)


def _site_path(cfg):
    return f"{NGINX_DIR}/sites-available/{cfg['name']}"


def site_exists(client, cfg):
    return read_remote(client, f"test -e {_site_path(cfg)}") is not None


def read_site(client, cfg):
    text = read_remote(client, f"cat {_site_path(cfg)}")
    return None if text is None else text + "\n"


def _move_into_place(client, cfg, text):
    staged = f"{STAGING_DIR}/{cfg['name']}.conf"
    sftp = client.open_sftp()
    try:
        with sftp.open(staged, "w") as handle:
            handle.write(text)
    finally:
        sftp.close()
    return run_remote(client, f"sudo mv {staged} {_site_path(cfg)}")


def install_site(client, cfg, text, previous=None):
    """put a site config live, restoring the previous one if nginx rejects it"""
    if not _move_into_place(client, cfg, text):
        return False

    enabled = f"{NGINX_DIR}/sites-enabled/{cfg['name']}"
    ok = (
        run_remote(client, f"sudo ln -sf {_site_path(cfg)} {enabled}")
        and run_remote(client, "sudo nginx -t")
        and run_remote(client, "sudo systemctl reload nginx")
    )
    if not ok and previous is not None:
        _move_into_place(client, cfg, previous)
    return ok


def switch(client, cfg, action="run"):
    """send traffic to the waiting release, then retire the old container"""
    state = read_state(client, cfg)
    pending = state["pending"]
    if not pending:
        print("Nothing is waiting to go live.")
        return True

    slot = pending["slot"]
    name = _container(cfg, slot)
    image = read_remote(client, f"docker container inspect --format '{{{{.Image}}}}' {name}")
    if not image:
        print(f"{name} is missing, run the release again.")
        return False

    serving = site_exists(client, cfg)
    # without a site, something other than nginx may be sending traffic to the live
    # container (or nginx was never set up), so removing it could take the app offline
    if not serving and (state["live"] or _has_container(client, cfg["name"])):
        print(f"No nginx site for {cfg['name']} on the VPS, so traffic can't be moved. The live release was kept.")
        return False
    if serving:
        site = read_site(client, cfg)
        updated, changed = point_at(site or "", cfg, cfg[slot])
        if not changed:
            print(f"The nginx config on the VPS doesn't proxy to port {cfg['blue']} or {cfg['green']}.")
            return False
        if not install_site(client, cfg, updated, previous=site):
            print("nginx could not switch over, traffic has not moved.")
            return False

    # :latest is always what's live and :previous what was live before it
    project = cfg["name"]
    run_remote(client, f'bash -c "docker tag {project}:latest {project}:previous || true"')
    if not run_remote(client, f"docker tag {image} {project}:latest"):
        print(f"Warning: could not tag {project}:latest")

    old = f"{_container(cfg, 'green' if slot == 'blue' else 'blue')} {project}"
    drain = DRAIN_SECONDS if serving else 0
    run_remote(client, f'bash -c "sleep {drain}; docker stop {old}; docker rm {old}; true"')

    state.update(live=slot, pending=None)
    write_state(client, cfg, state)
    record(client, cfg["path"], project, action, pending["release"])
    print(f"{pending['release']} is now live on port {cfg[slot]}")
    return True


def discard(client, cfg):
    """remove a release that never got traffic"""
    state = read_state(client, cfg)
    pending = state["pending"]
    if not pending:
        return False

    name = _container(cfg, pending["slot"])
    run_remote(client, f'bash -c "docker rm -f {name} || true"')
    state["pending"] = None
    write_state(client, cfg, state)
    record(client, cfg["path"], cfg["name"], "discard", pending["release"])
    print(f"Removed {pending['release']}. Traffic never left the live release.")
    return True


def rollback(client, cfg, healthy, to=None):
    """
    go back without downtime: start the old image in the idle slot and switch once
    healthy(client, port) passes. a release that never got traffic is just removed.
    """
    if not to and read_state(client, cfg)["pending"]:
        return discard(client, cfg)

    project = cfg["name"]
    if to:
        available = release_tags(client, project)
        release = find_release(available, to)
        if release is None:
            print(f"No release matching '{to}' on the VPS.")
            if available:
                print("Available releases:\n  " + "\n  ".join(available))
            return False
        image = f"{project}:{release}"
    else:
        image = f"{project}:previous"
        if not run_remote(client, f"docker image inspect {image}"):
            print(f"No previous image found ({image}) — nothing to roll back to.")
            return False
        release = release_of(client, image) or "previous"

    if not start(client, cfg, image, release):
        return False
    if not healthy(client, health_port(client, cfg)):
        print(f"{release} did not pass its health check.")
        discard(client, cfg)
        return False
    if not switch(client, cfg, action="rollback"):
        discard(client, cfg)
        return False
    return True


def check_local_nginx(cfg):
    """blue-green can only switch if nginx.conf proxies to one of the slot ports"""
    path = resource_path(cfg["nginx_file"])
    if path.exists() and point_at(path.read_text(), cfg, cfg["blue"])[1]:
        return True
    print(f"blue-green needs {cfg['nginx_file']} with a proxy_pass to http://127.0.0.1:{cfg['blue']}")
    return False


def apply_nginx(client, cfg):
    """
    upload nginx.conf pointed at the live slot. if it hasn't changed since the last
    upload, the server's copy is kept, so certbot's HTTPS lines aren't wiped.
    """
    if not check_local_nginx(cfg):
        return False

    text = resource_path(cfg["nginx_file"]).read_text()
    digest = hashlib.sha256(text.encode()).hexdigest()
    state = read_state(client, cfg)
    exists = site_exists(client, cfg)
    if exists and state["nginx_sha"] == digest:
        print("nginx.conf is unchanged, keeping the server's copy.")
        return True

    rendered, _ = point_at(text, cfg, cfg[state["live"] or "blue"])
    previous = read_site(client, cfg) if exists else None
    if not install_site(client, cfg, rendered, previous=previous):
        print("Nginx config is invalid, please verify the config")
        return False

    state["nginx_sha"] = digest
    write_state(client, cfg, state)
    return True


def _with_server(action):
    cfg = load_config()
    if cfg is None:
        return False
    client = establish_ssh_connection()
    if not client:
        return False
    return action(client, cfg)


def switch_traffic():
    return _with_server(switch)


def nginx_stage():
    return _with_server(apply_nginx)
