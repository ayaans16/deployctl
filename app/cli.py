"""
deployctl command-line interface

ties together lint, build/run, nginx, and ssl into subcommands,
plus a "deploy" command that runs the whole pipeline in order,
stopping at the first step that fails.
"""

import argparse
import os
import sys
import time

from pyhocon import ConfigFactory
from pyhocon.exceptions import ConfigMissingException

from app import ui
from app.bluegreen import get_strategy, nginx_stage, switch_traffic
from app.container import run_container
from app.health import health_check
from app.init_wizard import run_init
from app.lint import run_unit_tests
from app.paths import resource_path
from app.releases import log_deploy, show_history
from app.rollback import rollback
from app.screen import create_screen
from app.screen import load_config as load_screen_config
from app.vps import establish_ssh_connection, nginx_conf, run_remote, ssl_certs

# directories/files that should never get pushed to the VPS
SYNC_EXCLUDE_DIRS = {".git", ".venv", "venv", "__pycache__", "node_modules", ".vscode"}
SYNC_EXCLUDE_FILES = {".env"}


def sync_files():
    loaded = load_screen_config()
    if loaded is None:
        return False
    project_name, _setup_command, _start_command, path_for_project = loaded

    client = establish_ssh_connection()
    if not client:
        return False

    if path_for_project.startswith("~"):
        _stdin, stdout, _stderr = client.exec_command("echo $HOME")
        remote_home = stdout.read().decode().strip()
        path_for_project = remote_home + path_for_project[1:]

    remote_root = f"{path_for_project.rstrip('/')}/{project_name}"

    # keep whatever's currently deployed as a .previous backup before
    # overwriting it, so rollback.py has something to restore; only swaps
    # if remote_root already exists (a first-ever deploy has nothing to back up)
    backup_cmd = (
        f'bash -c "if [ -d {remote_root} ]; then '
        f'rm -rf {remote_root}.previous && mv {remote_root} {remote_root}.previous; fi"'
    )
    if not run_remote(client, backup_cmd):
        print("An error occurred backing up the previous deployment")
        return False

    if not run_remote(client, f'mkdir -p {remote_root}'):
        print("An error occurred creating the remote project directory")
        return False

    local_root = str(resource_path())

    try:
        sftp = client.open_sftp()
        for dirpath, dirnames, filenames in os.walk(local_root):
            dirnames[:] = [d for d in dirnames if d not in SYNC_EXCLUDE_DIRS]

            rel_dir = os.path.relpath(dirpath, local_root)
            remote_dir = remote_root if rel_dir == "." else f"{remote_root}/{rel_dir}"

            if rel_dir != ".":
                if not run_remote(client, f'mkdir -p {remote_dir}'):
                    print(f"An error occurred creating {remote_dir}")
                    sftp.close()
                    return False

            for filename in filenames:
                if filename in SYNC_EXCLUDE_FILES:
                    continue
                local_path = os.path.join(dirpath, filename)
                remote_path = f"{remote_dir}/{filename}"
                sftp.put(local_path, remote_path)
        sftp.close()
    except Exception as e:
        print(f"An error occurred syncing files to the VPS: {e}")
        return False

    return True

def get_how_to_run():
    config_path = resource_path("deployctl.conf")
    try:
        config = ConfigFactory.parse_file(str(config_path))
    except FileNotFoundError:
        print(f"Configuration file not found at {config_path}. Please create the configuration file.")
        return None

    try:
        how_to_run = config.get('core.how_to_run')
    except ConfigMissingException:
        print("Configuration file is missing 'core.how_to_run'. Must be 'docker' or 'linux'.")
        return None

    return how_to_run

def run_app():
    how_to_run = get_how_to_run()
    if how_to_run is None:
        return False

    if how_to_run == "docker":
        return run_container()
    elif how_to_run == "linux":
        return create_screen()
    else:
        print(f"Unknown core.how_to_run value: '{how_to_run}'. Must be 'docker' or 'linux'.")
        return False

def apply_nginx():
    return nginx_stage() if get_strategy() == "blue-green" else nginx_conf()

STEPS = [
    ("lint", run_unit_tests),
    ("sync", sync_files),
    ("run", run_app),
    ("health_check", health_check),
    ("nginx", apply_nginx),
    ("ssl", ssl_certs),
]

def pipeline():
    steps = list(STEPS)
    if get_strategy() == "blue-green":
        # traffic only moves once the new release is healthy
        names = [name for name, _ in steps]
        if "health_check" in names:
            steps.insert(names.index("health_check") + 1, ("switch", switch_traffic))
    return steps

def run_deploy():
    results = []
    started = time.monotonic()
    release = None

    steps = pipeline()
    for index, (name, step) in enumerate(steps, start=1):
        ui.stage_banner(index, len(steps), name)
        step_started = time.monotonic()
        result = step()
        ok = bool(result)
        if name == "run" and isinstance(result, str):
            release = result  # docker mode returns the release id
        elapsed = time.monotonic() - step_started
        ui.stage_result(name, ok, elapsed)
        results.append((name, "passed" if ok else "failed", elapsed))

        if ok:
            continue

        if name in ("health_check", "switch"):
            print("Rolling back to the previous version...")
            rollback_started = time.monotonic()
            rolled_back = bool(rollback())
            results.append(
                ("rollback", "passed" if rolled_back else "failed", time.monotonic() - rollback_started)
            )
            if not rolled_back:
                print("Rollback FAILED — manual intervention required.")

        results.extend((later_name, "skipped", 0.0) for later_name, _ in steps[index:])
        ui.summary(results, time.monotonic() - started)
        if release:
            log_deploy(release, failed_stage=name)
        print("Aborting deployment.")
        return False

    ui.summary(results, time.monotonic() - started)
    if release:
        log_deploy(release)
    return True

def run_dashboard(port):
    try:
        from app.dashboard import serve  # optional dependencies, so imported only when needed
    except ImportError:
        print("The dashboard needs extra packages. Install them with: pip install 'deployctl[dashboard]'")
        return False
    return serve(port)

def main():
    parser = argparse.ArgumentParser(prog="deployctl", description="zero-touch deployment CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("init", help="Interactively create deployctl.conf and .env in this directory")
    subparsers.add_parser("lint", help="Run the project's unit tests")
    subparsers.add_parser("sync", help="Push the local project files to the VPS")
    subparsers.add_parser("run", help="Build/start the app (Docker or Linux screen, per config)")
    subparsers.add_parser("health", help="Verify the app is responding on its port")
    subparsers.add_parser("switch", help="Send traffic to the newly started release (blue-green)")
    subparsers.add_parser("nginx", help="Push the nginx config and reload")
    dashboard_parser = subparsers.add_parser("dashboard", help="Open a local web dashboard (docker mode)")
    dashboard_parser.add_argument("--port", type=int, default=8765, help="local port (default: 8765)")
    subparsers.add_parser("ssl", help="Install certbot and generate an SSL certificate")
    rollback_parser = subparsers.add_parser("rollback", help="Roll back to the previously deployed version")
    rollback_parser.add_argument("--to", metavar="RELEASE", help="release id or git sha to run (docker mode)")
    subparsers.add_parser("history", help="List the releases deployed to the VPS (docker mode)")
    subparsers.add_parser(
        "deploy", help="Run the full pipeline: lint -> sync -> run -> health_check -> nginx -> ssl"
    )

    args = parser.parse_args()

    commands = {
        "init": run_init,
        "lint": run_unit_tests,
        "sync": sync_files,
        "run": run_app,
        "health": health_check,
        "nginx": apply_nginx,
        "switch": switch_traffic,
        "ssl": ssl_certs,
        "rollback": lambda: rollback(getattr(args, "to", None)),
        "history": show_history,
        "dashboard": lambda: run_dashboard(args.port),
        "deploy": run_deploy,
    }

    success = commands[args.command]()
    sys.exit(0 if success else 1)

if __name__ == "__main__":
    main()
