"""
docker logic

builds and runs the project's Docker image directly on the VPS, over the
same SSH connection used elsewhere (nginx, ssl, screen) — rather than
building locally and needing a separate way to ship the image to the VPS
afterward (a registry push/pull, or a saved tarball).

prerequisite: the synced project directory must contain a Dockerfile !!!!
"""

from pyhocon import ConfigFactory
from pyhocon.exceptions import ConfigMissingException

from app import bluegreen
from app.paths import resource_path
from app.releases import new_release_id, record, release_tags
from app.vps import establish_ssh_connection, run_remote

# older release images are removed after each run so they don't fill the disk
KEEP_RELEASES = 5


def load_config():
    # load the config
    config_path = resource_path("deployctl.conf")
    try:
        config = ConfigFactory.parse_file(str(config_path))
    except FileNotFoundError:
        # no config file with path provided
        print(f"Configuration file not found at {config_path}. Please create the configuration file.")
        return None

    try:
        project_name = config.get('core.project_name')
        path_for_project = config.get('core.path_for_project')
        port = config.get('core.port')
    except ConfigMissingException:
        # missing keys in the config file
        print("Configuration file is missing required keys. Please check the configuration file.")
        return None

    return project_name, path_for_project, port

def prune_releases(client, project_name):
    for release in release_tags(client, project_name)[KEEP_RELEASES:]:
        run_remote(client, f"docker rmi {project_name}:{release}")


def run_container():
    """returns the new release id on success, False on failure"""
    loaded = load_config()
    if loaded is None:
        return False
    project_name, path_for_project, port = loaded
    project_path = f"{path_for_project.rstrip('/')}/{project_name}"

    strategy = bluegreen.get_strategy()
    if strategy not in bluegreen.STRATEGIES:
        print(f"Unknown core.strategy value: '{strategy}'. Must be 'recreate' or 'blue-green'.")
        return False
    blue_green = strategy == "blue-green"
    if blue_green:
        slots = bluegreen.load_config()
        if slots is None or not bluegreen.check_local_nginx(slots):
            return False

    client = establish_ssh_connection()
    if not client:
        return False

    if not blue_green:
        # keep whatever is currently :latest as :previous before overwriting it,
        # so rollback.py has something to fall back to; ignore failure since the
        # very first deploy has no existing :latest to tag yet
        run_remote(client, f'bash -c "docker tag {project_name}:latest {project_name}:previous || true"')

    # assumption is a Dockerfile already exists in the synced project directory
    release = new_release_id()
    # blue-green moves :latest only once traffic has switched
    tags = f"-t {project_name}:{release}"
    if not blue_green:
        tags = f"-t {project_name}:latest {tags}"
    build_cmd = f'bash -c "cd {project_path} && docker build {tags} ."'
    if not run_remote(client, build_cmd):
        print("An error occurred building the Docker image")
        return False

    if blue_green:
        if not bluegreen.start(client, slots, f"{project_name}:{release}", release):
            return False
    else:
        # remove any existing container with the same name (or left by blue-green)
        # so redeploys don't collide; ignore failure since there may not be one
        old = f"{project_name} {project_name}-blue {project_name}-green"
        run_remote(client, f'bash -c "docker rm -f {old} || true"')

        run_cmd = f'bash -c "docker run -d --name {project_name} -p {port}:{port} {project_name}:latest"'
        if not run_remote(client, run_cmd):
            print("An error occurred starting the Docker container")
            return False
        record(client, path_for_project, project_name, "run", release)

    prune_releases(client, project_name)
    print(f"Built and started release {release}")
    return release

if __name__ == "__main__":
    container = run_container()
    if container:
        print("Docker image built and container started successfully")
