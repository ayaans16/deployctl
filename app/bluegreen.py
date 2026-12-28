"""
blue-green deploys for docker mode, opted into with core.strategy = "blue-green".

the app has two slots, "<project>-blue" on core.port and "<project>-green" on
core.standby_port (port + 1 by default). a new release starts in the idle slot
while the live one keeps serving, and nginx only moves over once it's healthy.

what's live and what's waiting is kept on the VPS in
<path_for_project>/<project_name>.slots.json.
"""

import json

from pyhocon import ConfigFactory
from pyhocon.exceptions import ConfigException

from app.paths import resource_path
from app.releases import history_file
from app.vps import read_remote, run_remote

STRATEGIES = ("recreate", "blue-green")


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
